"""The hub in front of strangers (0.31.0): a stranger gets the same plain 401 whatever is wrong; nothing a stranger types reaches
the log as it is; a flood of unknown connections cannot take the places signed-in long polls need; the hub can listen on a Unix
socket that nobody else on the machine can take, and it never asks the resolver for its own name."""
import json
import os
import socket
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from sampan import hubproto as hp
from sampan.hub import server as hub_server
from sampan.hub.auth import StubVerifier
from sampan.hub.server import HubServer, UnixSocketError, prepare_socket
from tests.hub_helpers import Clock, new_hub
from tests.loopback import needs_loopback

UA = hp.user_agent("0.31.0")
GOOD = f"User-Agent: {UA}\r\nAuthorization: Bearer stub.client-laptop.s\r\n"


def talk(address, data, *, wait=3.0, family=socket.AF_INET):
    s = socket.socket(family, socket.SOCK_STREAM)
    s.settimeout(wait)
    s.connect(address)
    s.sendall(data)
    out = b""
    try:
        while chunk := s.recv(4096):
            out += chunk
    except (socket.timeout, ConnectionError):
        pass
    s.close()
    return out


def split(raw):
    head, _, body = raw.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    headers = {k.lower(): v for k, _, v in (ln.partition(": ") for ln in lines[1:])}
    headers.pop("date", None)
    return lines[0], headers, body


class Case(unittest.TestCase):
    def setUp(self):
        self.hub, self.clock, self.db = new_hub(Clock())
        self.addCleanup(self.hub.close)
        self.logs = []

    def server(self, address=("127.0.0.1", 0), **kw):
        kw.setdefault("max_poll_wait", 0.3)
        srv = HubServer(address, self.hub, kw.pop("verifier", StubVerifier()), log=self.logs.append, **kw)
        srv.start()
        self.addCleanup(srv.stop)
        return srv


class StrangerTest(Case):
    def refusals(self, srv):
        """Every way a stranger can be wrong, as the (status line, headers, body) that comes back."""
        bad_ua = "User-Agent: Python-urllib/3.12\r\nAuthorization: Bearer stub.client-laptop.s\r\n"
        cases = {
            "no token": f"User-Agent: {UA}\r\n",
            "bad token": f"User-Agent: {UA}\r\nAuthorization: Bearer nonsense\r\n",
            "wrong user agent": bad_ua,
            "no user agent": "Authorization: Bearer stub.client-laptop.s\r\n",
            "unknown path, no token": f"User-Agent: {UA}\r\n",
        }
        out = {}
        for name, headers in cases.items():
            path = "/v1/nothing/here" if name.startswith("unknown") else "/v1/peers"
            out[name] = split(talk(srv.server_address[:2], f"GET {path} HTTP/1.0\r\n{headers}\r\n".encode()))
        return out

    @needs_loopback
    def test_every_refusal_before_login_is_the_same_plain_401(self):
        # an OIDC-like verifier that refuses everything, as one with no keys or a wrong audience does
        def nobody(token):
            raise hp.ProtoError("unauthorized", "no-keys")
        srv = self.server(verifier=nobody)
        got = self.refusals(srv)
        self.assertEqual({v[0] for v in got.values()}, {"HTTP/1.0 401 Unauthorized"})
        self.assertEqual(len({(v[0], json.dumps(v[1], sort_keys=True), v[2]) for v in got.values()}), 1,
                         "two refusals differ: a stranger could tell the reasons apart")
        for name, (status, headers, body) in got.items():
            self.assertEqual(json.loads(body), {"error": "unauthorized", "message": hp.ERRORS["unauthorized"][1]}, name)
            self.assertEqual(headers["www-authenticate"], "Bearer")

    @needs_loopback
    def test_the_server_header_names_no_product_and_no_version(self):
        srv = self.server()
        for raw in (talk(srv.server_address[:2], b"GET /health HTTP/1.0\r\n\r\n"),
                    talk(srv.server_address[:2], f"GET /v1/peers HTTP/1.0\r\nUser-Agent: {UA}\r\n\r\n".encode())):
            head = raw.partition(b"\r\n\r\n")[0].decode().lower()
            self.assertIn("server: hub", head)
            for word in ("sampan", "python", "basehttp", "0.3"):
                self.assertNotIn(word, head)

    @needs_loopback
    def test_the_reason_goes_to_the_log_not_to_the_stranger(self):
        srv = self.server(reject_proxied=True)
        out = talk(srv.server_address[:2], f"GET /v1/peers HTTP/1.0\r\n{GOOD}CF-Connecting-IP: 1.2.3.4\r\n\r\n".encode())
        self.assertNotIn(b"dev", out.split(b"\r\n\r\n")[1])
        self.assertTrue(any("401" in line and "proxy" in line for line in self.logs), self.logs)

    @needs_loopback
    def test_an_unknown_path_is_a_401_to_a_stranger_and_a_404_to_a_signed_in_caller(self):
        srv = self.server()
        stranger = talk(srv.server_address[:2], f"GET /v1/secret-admin HTTP/1.0\r\nUser-Agent: {UA}\r\n\r\n".encode())
        self.assertTrue(stranger.startswith(b"HTTP/1.0 401"), stranger[:30])
        self.hub.hello(hub_principal("laptop"), hello("laptop"))
        known = talk(srv.server_address[:2], f"GET /v1/secret-admin HTTP/1.0\r\n{GOOD}\r\n".encode())
        self.assertTrue(known.startswith(b"HTTP/1.0 404"), known[:30])

    @needs_loopback
    def test_after_login_a_known_path_with_another_method_is_a_json_405_and_the_rest_a_404(self):
        srv = self.server()
        self.hub.hello(hub_principal("laptop"), hello("laptop"))
        for method, path, want in (("GET", "/v1/send", 405), ("POST", "/v1/peers", 405), ("PUT", "/v1/hello", 405), ("DELETE", "/v1/poll", 405),
                                   ("OPTIONS", "/v1/ack", 405), ("POST", "/health", 405), ("GET", "/v1/hello/", 404), ("GET", "/V1/peers", 404),
                                   ("GET", "/v1/../health", 404), ("GET", "/v1/%2e%2e/health", 404), ("GET", "/v1/%70eers", 404),
                                   ("GET", "/v1/./peers", 404), ("GET", "/v1//peers", 404)):
            out = talk(srv.server_address[:2], f"{method} {path} HTTP/1.0\r\n{GOOD}Content-Length: 0\r\n\r\n".encode())
            self.assertTrue(out.startswith(f"HTTP/1.0 {want}".encode()), (method, path, out[:30]))
            head, _, body = out.partition(b"\r\n\r\n")
            self.assertIn(b"application/json", head)
            self.assertNotIn(b"<html", out.lower())
            self.assertEqual(json.loads(body)["error"], {405: "method-not-allowed", 404: "not-found"}[want])
        # and before login all of them are the same 401
        for method, path in (("GET", "/v1/send"), ("POST", "/v1/peers"), ("GET", "/v1/../health"), ("POST", "/health"), ("GET", "/v1/%2e%2e/health")):
            out = talk(srv.server_address[:2], f"{method} {path} HTTP/1.0\r\nUser-Agent: {UA}\r\nContent-Length: 0\r\n\r\n".encode())
            self.assertTrue(out.startswith(b"HTTP/1.0 401"), (method, path, out[:30]))

    @needs_loopback
    def test_an_absolute_form_target_or_a_doubled_leading_slash_is_not_a_route(self):
        srv = self.server()
        self.hub.hello(hub_principal("laptop"), hello("laptop"))
        for target in ("http://x/v1/peers", "http://x/health"):  # (the standard library itself turns a leading // into /)
            stranger = talk(srv.server_address[:2], f"GET {target} HTTP/1.0\r\nUser-Agent: {UA}\r\n\r\n".encode())
            self.assertTrue(stranger.startswith(b"HTTP/1.0 401"), (target, stranger[:30]))
            known = talk(srv.server_address[:2], f"GET {target} HTTP/1.0\r\n{GOOD}\r\n".encode())
            self.assertTrue(known.startswith(b"HTTP/1.0 404"), (target, known[:30]))

    @needs_loopback
    def test_traversal_in_a_path_is_not_interpreted(self):
        srv = self.server()
        for path in ("/v1/../health", "/v1/%2e%2e/health", "/v1/./peers/../peers"):
            out = talk(srv.server_address[:2], f"GET {path} HTTP/1.0\r\nUser-Agent: {UA}\r\n\r\n".encode())
            self.assertTrue(out.startswith(b"HTTP/1.0 401"), (path, out[:30]))  # not /health's 200, not a route
        ok = talk(srv.server_address[:2], b"GET /health HTTP/1.0\r\n\r\n")
        self.assertTrue(ok.startswith(b"HTTP/1.0 200"))


class UniformTest(Case):
    @needs_loopback
    def test_every_method_and_every_malformed_request_gets_a_small_json_not_the_standard_pages(self):
        srv = self.server()
        for method in ("HEAD", "PUT", "DELETE", "PATCH", "OPTIONS", "GET", "POST"):
            out = talk(srv.server_address[:2], f"{method} /v1/peers HTTP/1.0\r\nUser-Agent: {UA}\r\n\r\n".encode())
            self.assertTrue(out.startswith(b"HTTP/1.0 401"), (method, out[:40]))
            self.assertNotIn(b"Python", out)
            self.assertNotIn(b"<html", out.lower())
        # HEAD gets headers only
        head = talk(srv.server_address[:2], b"HEAD /health HTTP/1.0\r\n\r\n")  # a load balancer's probe: headers only
        self.assertTrue(head.startswith(b"HTTP/1.0 200"))
        self.assertEqual(head.partition(b"\r\n\r\n")[2], b"")
        head = talk(srv.server_address[:2], f"HEAD /v1/peers HTTP/1.0\r\nUser-Agent: {UA}\r\n\r\n".encode())
        self.assertTrue(head.startswith(b"HTTP/1.0 401"))
        self.assertEqual(head.partition(b"\r\n\r\n")[2], b"")
        for raw in (b"GARBAGE\r\n\r\n", b"GET /x HTTP/9.9\r\n\r\n", b"GET /" + b"a" * 70000 + b" HTTP/1.0\r\n\r\n",
                    b"GET /x HTTP/1.0\r\n" + b"X: 1\r\n" * 150 + b"\r\n", b"GET <script>alert(1)</script> HTTP/1.0\r\n\r\n"):
            out = talk(srv.server_address[:2], raw)
            self.assertNotIn(b"Python", out)
            self.assertNotIn(b"<script", out)
            self.assertNotIn(b"<html", out.lower())
            self.assertNotIn(b"Error response", out)
            head, sep, body = out.partition(b"\r\n\r\n")
            if sep:  # (a request line with one word is read as HTTP/0.9, which has no headers: the bare body is all there is)
                self.assertIn(b"application/json", head)
            else:
                body = out
            keys = set(json.loads(body))
            self.assertTrue({"error"} <= keys <= {"error", "message"}, keys)

    @needs_loopback
    def test_a_target_urlsplit_cannot_parse_is_a_401_to_a_stranger(self):
        srv = self.server()
        out = talk(srv.server_address[:2], f"GET http://[x HTTP/1.1\r\nUser-Agent: {UA}\r\nHost: x\r\n\r\n".encode())
        self.assertTrue(out.startswith(b"HTTP/1.0 401") or out.startswith(b"HTTP/1.1 401"), out[:40])
        self.hub.hello(hub_principal("laptop"), hello("laptop"))
        out = talk(srv.server_address[:2], f"GET http://[x HTTP/1.1\r\n{GOOD}Host: x\r\n\r\n".encode())
        self.assertIn(b" 404 ", out.split(b"\r\n")[0] + b" ")

    @needs_loopback
    def test_a_failing_audit_write_does_not_turn_a_401_into_a_500(self):
        srv = self.server()
        with mock.patch.object(self.hub, "note_auth_failed", side_effect=OSError("disk full")):
            out = talk(srv.server_address[:2], f"GET /v1/peers HTTP/1.0\r\nUser-Agent: {UA}\r\nAuthorization: Bearer nope\r\n\r\n".encode())
        self.assertTrue(out.startswith(b"HTTP/1.0 401"), out[:30])


class ClockTest(Case):
    @needs_loopback
    def test_verifying_who_it_is_is_not_held_to_the_short_clock(self):
        def slow(token):  # a key set being fetched, say
            time.sleep(1.5)
            return hub_principal("laptop")
        srv = self.server(verifier=slow, preauth_timeout=0.5, request_timeout=10)
        self.hub.hello(hub_principal("laptop"), hello("laptop"))
        out = talk(srv.server_address[:2], f"GET /v1/peers HTTP/1.0\r\n{GOOD}\r\n".encode(), wait=8)
        self.assertTrue(out.startswith(b"HTTP/1.0 403") or out.startswith(b"HTTP/1.0 200"), out[:40])  # answered, not cut

    def test_a_clock_that_was_replaced_does_nothing_when_it_fires(self):
        handler = hub_server._Handler.__new__(hub_server._Handler)
        handler.connection = mock.Mock()
        handler._gen = 2
        handler._cut_off(1)
        handler.connection.shutdown.assert_not_called()
        handler._cut_off(2)
        handler.connection.shutdown.assert_called_once()

    @needs_loopback
    def test_the_places_come_back_when_no_thread_can_be_started(self):
        srv = self.server(max_connections=2, max_unauth=2)
        with mock.patch("socketserver.ThreadingMixIn.process_request", side_effect=RuntimeError("can't start new thread")):
            s = socket.create_connection(srv.server_address[:2])
            time.sleep(0.3)
            s.close()
        self.assertEqual(srv._unauth_held, set())
        out = talk(srv.server_address[:2], b"GET /health HTTP/1.0\r\n\r\n")
        out2 = talk(srv.server_address[:2], b"GET /health HTTP/1.0\r\n\r\n")
        self.assertTrue(out.startswith(b"HTTP/1.0 200") and out2.startswith(b"HTTP/1.0 200"))


def hub_principal(name):
    from sampan.hub.core import Principal
    return Principal(f"client-{name}", f"sub-{name}")


def hello(name):
    return {"machine_id": f"id-{name}", "name": name, "version": "0.31.0", "proto_min": 1, "proto_max": 1, "published": []}


class LogTest(Case):
    @needs_loopback
    def test_a_path_a_stranger_made_up_is_not_in_the_log(self):
        srv = self.server()
        talk(srv.server_address[:2], f"GET /wp-login.php?x=1 HTTP/1.0\r\nUser-Agent: {UA}\r\n\r\n".encode())
        talk(srv.server_address[:2], f"POST /v1/hello HTTP/1.0\r\nUser-Agent: {UA}\r\nContent-Length: 0\r\n\r\n".encode())
        self.assertTrue(any(line.startswith("GET - 401") for line in self.logs), self.logs)
        self.assertTrue(any(line.startswith("POST /v1/hello 401") for line in self.logs), self.logs)  # a path this hub serves
        self.assertFalse(any("wp-login" in line for line in self.logs))

    @needs_loopback
    def test_a_signed_in_callers_path_is_cut_to_100_characters_and_cannot_forge_a_line(self):
        srv = self.server()
        self.hub.hello(hub_principal("laptop"), hello("laptop"))
        long = "/v1/" + "a" * 300
        talk(srv.server_address[:2], f"GET {long} HTTP/1.0\r\n{GOOD}\r\n".encode())
        line = next(line for line in self.logs if line.startswith("GET /v1/aaa"))
        self.assertLessEqual(len(line), 130)
        self.assertTrue(line.split()[1].endswith("..."))
        # %0a and %1b decode to a newline and ESC in the path component urlsplit returns? they stay escaped; raw bytes cannot be sent
        talk(srv.server_address[:2], f"GET /v1/x%0a%1bFAKE HTTP/1.0\r\n{GOOD}\r\n".encode())
        talk(srv.server_address[:2], "GET /v1/é HTTP/1.0\r\n{}\r\n".format(GOOD).encode("utf-8"))
        for line in self.logs:
            self.assertEqual(line, line.splitlines()[0])
            self.assertTrue(all(" " <= c < "\x7f" for c in line), repr(line))

    def test_the_log_path_function_escapes_control_and_non_ascii(self):
        handler = hub_server._Handler.__new__(hub_server._Handler)
        handler._authed = True
        handler.path = "/v1/a\x00b\x1bc\x7fé"  # (urlsplit itself drops a newline or tab)
        self.assertEqual(handler._log_path(), "/v1/a\\x00b\\x1bc\\x7f\\xe9")
        handler._authed = False
        self.assertEqual(handler._log_path(), "-")
        handler.path = "/v1/peers"
        self.assertEqual(handler._log_path(), "/v1/peers")
        handler.path = "http://[::1"  # not even a URL: urlsplit raises
        self.assertEqual(handler._log_path(), "-")


class LimitTest(Case):
    @needs_loopback
    def test_unknown_connections_cannot_take_the_places_signed_in_long_polls_need(self):
        self.hub.hello(hub_principal("laptop"), hello("laptop"))
        self.hub.approve("laptop")
        self.hub.hello(hub_principal("laptop"), hello("laptop"))
        srv = self.server(max_connections=8, max_unauth=3, request_timeout=20, preauth_timeout=20, max_poll_wait=2)
        loiterers = []
        for _ in range(3):  # three connections that say nothing: all the unknown places
            s = socket.create_connection(srv.server_address[:2], timeout=3)
            loiterers.append(s)
        time.sleep(0.3)
        self.addCleanup(lambda: [s.close() for s in loiterers])
        # a fourth stranger is turned away at once ...
        refused = talk(srv.server_address[:2], b"GET /health HTTP/1.0\r\n\r\n", wait=3)
        self.assertTrue(refused.startswith(b"HTTP/1.0 503"), refused[:30])
        # ... and when one of them goes, a signed-in client gets its place and its long poll runs to its end
        loiterers.pop().close()
        time.sleep(0.3)
        started = time.monotonic()
        out = talk(srv.server_address[:2], f"GET /v1/poll?wait=1 HTTP/1.0\r\n{GOOD}\r\n".encode(), wait=6)
        self.assertTrue(out.startswith(b"HTTP/1.0 204"), out[:30])
        self.assertGreaterEqual(time.monotonic() - started, 0.9)

    @needs_loopback
    def test_a_signed_in_long_poll_does_not_count_among_the_unknown(self):
        self.hub.hello(hub_principal("laptop"), hello("laptop"))
        self.hub.approve("laptop")
        self.hub.hello(hub_principal("laptop"), hello("laptop"))
        srv = self.server(max_connections=8, max_unauth=1, max_poll_wait=2)
        results = []
        t = threading.Thread(target=lambda: results.append(talk(srv.server_address[:2], f"GET /v1/poll?wait=1 HTTP/1.0\r\n{GOOD}\r\n".encode(), wait=6)))
        t.start()
        time.sleep(0.4)  # the poll is waiting; if it still held the only unknown place this would be a 503
        health = talk(srv.server_address[:2], b"GET /health HTTP/1.0\r\n\r\n")
        t.join()
        self.assertTrue(health.startswith(b"HTTP/1.0 200"), health[:30])
        self.assertTrue(results[0].startswith(b"HTTP/1.0 204"), results[0][:30])

    @needs_loopback
    def test_the_places_come_back_after_every_kind_of_end(self):
        srv = self.server(max_connections=4, max_unauth=2)
        for _ in range(10):
            talk(srv.server_address[:2], b"GET /health HTTP/1.0\r\n\r\n")  # answered
            talk(srv.server_address[:2], f"GET /v1/peers HTTP/1.0\r\nUser-Agent: {UA}\r\n\r\n".encode())  # refused
            s = socket.create_connection(srv.server_address[:2])
            s.close()  # hung up without a word
        out = talk(srv.server_address[:2], b"GET /health HTTP/1.0\r\n\r\n")
        self.assertTrue(out.startswith(b"HTTP/1.0 200"), out[:30])
        end = time.monotonic() + 5  # the handler thread gives its place back just after the client saw the end of its answer
        while srv._unauth_held and time.monotonic() < end:
            time.sleep(0.02)
        self.assertEqual(srv._unauth_held, set())

    @needs_loopback
    def test_a_connection_that_never_finishes_its_headers_is_cut_off_at_the_short_clock(self):
        srv = self.server(request_timeout=15, preauth_timeout=1)
        started = time.monotonic()
        out = talk(srv.server_address[:2], b"GET /v1/peers HTTP/1.0\r\nUser-Agent: x\r\n", wait=8)  # headers never end
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(out, b"")

    def test_a_flood_of_bad_tokens_does_not_queue_on_the_cores_lock(self):
        self.hub.note_auth_failed()  # the window's first line is written
        done = []
        with self.hub._lock:  # someone holds the lock every real request needs
            t = threading.Thread(target=lambda: ([self.hub.note_auth_failed() for _ in range(200)], done.append(1)))
            t.start()
            t.join(2)
        self.assertEqual(done, [1], "counting a bad token waited for the core's lock")
        self.hub._auth_start -= 61
        self.hub.tick()
        actions = [a["action"] for a in self.hub.audit_log()]
        self.assertEqual(actions.count("auth-failed"), 1)
        self.assertIn("200 more", next(a["detail"] for a in self.hub.audit_log() if a["action"] == "auth-failed-count"))


class ResolverTest(Case):
    @needs_loopback
    def test_the_hub_never_asks_for_its_full_name(self):
        with mock.patch("socket.getfqdn", side_effect=AssertionError("getfqdn called")):
            srv = self.server()
            out = talk(srv.server_address[:2], b"GET /health HTTP/1.0\r\n\r\n")
        self.assertTrue(out.startswith(b"HTTP/1.0 200"))
        self.assertEqual(srv.server_name, "127.0.0.1")

    def test_a_resolver_that_hangs_does_not_delay_the_start(self):
        def slow(*a):
            time.sleep(30)
            return "x"
        with mock.patch("socket.getfqdn", slow):
            started = time.monotonic()
            self.server()
            self.assertLess(time.monotonic() - started, 5)


class SocketTest(Case):
    def folder(self, mode=0o700):
        d = Path(tempfile.mkdtemp(prefix="hs"))
        d.chmod(mode)
        self.addCleanup(lambda: [p.unlink() for p in d.glob("*") if not p.is_dir()] and None)
        self.addCleanup(lambda: d.rmdir() if d.exists() and not any(d.iterdir()) else None)
        return d

    @needs_loopback
    def test_the_hub_answers_on_a_unix_socket_with_a_private_mode_and_removes_it_at_the_end(self):
        d = self.folder()
        path = str(d / "hub.sock")
        srv = self.server(path)
        self.assertEqual(srv.url, f"unix:{path}")
        st = os.lstat(path)
        self.assertTrue(stat.S_ISSOCK(st.st_mode))
        self.assertEqual(stat.S_IMODE(st.st_mode), 0o600)
        self.assertEqual(st.st_uid, os.geteuid())
        out = talk(path, b"GET /health HTTP/1.0\r\n\r\n", family=socket.AF_UNIX)
        self.assertTrue(out.startswith(b"HTTP/1.0 200"), out[:30])
        self.assertEqual(json.loads(out.partition(b"\r\n\r\n")[2]), {"ok": True, "proto": 1})
        stranger = talk(path, f"GET /v1/peers HTTP/1.0\r\nUser-Agent: {UA}\r\n\r\n".encode(), family=socket.AF_UNIX)
        self.assertTrue(stranger.startswith(b"HTTP/1.0 401"))
        srv.stop()
        self.assertFalse(os.path.lexists(path))

    @needs_loopback
    def test_the_mode_can_be_widened_on_purpose_and_is_exactly_that(self):
        d = self.folder(0o750)
        path = str(d / "hub.sock")
        self.server(path, socket_mode=0o660)
        self.assertEqual(stat.S_IMODE(os.lstat(path).st_mode), 0o660)

    @needs_loopback
    def test_no_moment_with_a_loose_mode_even_under_a_loose_umask(self):
        d = self.folder()
        path = str(d / "hub.sock")
        old = os.umask(0o000)
        self.addCleanup(os.umask, old)
        seen = []
        real_chmod = os.chmod

        def watch(p, mode, *a, **kw):
            if p == path:
                seen.append(stat.S_IMODE(os.lstat(path).st_mode))  # the mode it had before the chmod
            return real_chmod(p, mode, *a, **kw)
        with mock.patch("os.chmod", watch):
            self.server(path)
        self.assertEqual(seen, [0o600])
        self.assertEqual(os.umask(old), 0o000)  # and the umask is back as it was

    @needs_loopback
    def test_a_socket_something_still_answers_on_is_never_taken_over(self):
        d = self.folder()
        path = str(d / "hub.sock")
        first = self.server(path)
        with self.assertRaises(UnixSocketError) as e:
            HubServer(path, self.hub, StubVerifier())
        self.assertIn("已經有 hub 在用", str(e.exception))
        out = talk(path, b"GET /health HTTP/1.0\r\n\r\n", family=socket.AF_UNIX)  # the first one is untouched
        self.assertTrue(out.startswith(b"HTTP/1.0 200"))
        first.stop()

    @needs_loopback
    def test_a_second_hub_is_refused_by_the_lock_even_when_the_probe_says_nobody_answers(self):
        d = self.folder()
        path = str(d / "hub.sock")
        first = self.server(path)
        self.assertTrue(os.path.exists(path + ".lock"))
        real = socket.socket.connect

        def refused(self_, addr, *a, **kw):
            if addr == path:
                raise ConnectionRefusedError  # what a live socket with a full backlog answers on macOS
            return real(self_, addr, *a, **kw)
        with mock.patch.object(socket.socket, "connect", refused):
            with self.assertRaises(UnixSocketError) as e:
                HubServer(path, self.hub, StubVerifier())
        self.assertIn("鎖檔", str(e.exception))
        out = talk(path, b"GET /health HTTP/1.0\r\n\r\n", family=socket.AF_UNIX)
        self.assertTrue(out.startswith(b"HTTP/1.0 200"), "the first hub lost its socket")
        first.stop()
        self.assertFalse(os.path.exists(path + ".lock"), "the lock file is removed with the server")
        again = self.server(path)  # and the path can be used again
        again.stop()

    def test_a_widest_mode_of_660_is_enforced_not_only_documented(self):
        from sampan import hubcmd
        d = self.folder()
        for mode in ("670", "770", "700", "666", "601", "777"):
            out = []
            args = CommandTest.args(self, listen=f"unix:{d / 'x.sock'}", socket_mode=mode, db=str(d / "hub.db"))
            self.assertEqual(hubcmd.cmd_serve(args, out.append), 2, mode)
            self.assertIn("660", "\n".join(out))
        out = []
        args = CommandTest.args(self, socket="/srv/hub.sock", socket_mode="770", issuer="https://i.example.com", audience="a", jwks_url="https://i.example.com/k")
        self.assertEqual(hubcmd.cmd_hub_install(None, args, out.append), 2)
        self.assertNotIn("<plist", "\n".join(out))

    def test_a_path_with_a_space_is_refused_by_the_hub_itself(self):
        d = self.folder()
        with self.assertRaises(UnixSocketError):
            prepare_socket(str(d / "a b.sock"))

    @needs_loopback
    def test_a_dead_socket_left_by_a_crash_is_cleared_and_the_hub_starts(self):
        d = self.folder()
        path = str(d / "hub.sock")
        dead = socket.socket(socket.AF_UNIX)
        dead.bind(path)
        dead.close()  # the file stays, nothing listens
        self.assertTrue(os.path.lexists(path))
        srv = self.server(path)
        out = talk(path, b"GET /health HTTP/1.0\r\n\r\n", family=socket.AF_UNIX)
        self.assertTrue(out.startswith(b"HTTP/1.0 200"))
        srv.stop()

    @needs_loopback
    def test_a_path_that_is_not_a_socket_or_is_a_link_is_not_touched(self):
        d = self.folder()
        regular = d / "hub.sock"
        regular.write_text("precious")
        with self.assertRaises(UnixSocketError) as e:
            prepare_socket(str(regular))
        self.assertIn("不是 socket", str(e.exception))
        self.assertEqual(regular.read_text(), "precious")
        regular.unlink()
        target = d / "elsewhere"
        target.write_text("x")
        (d / "hub.sock").symlink_to(target)
        with self.assertRaises(UnixSocketError) as e:
            prepare_socket(str(d / "hub.sock"))
        self.assertIn("符號連結", str(e.exception))
        self.assertTrue(target.exists())
        (d / "hub.sock").unlink()
        target.unlink()

    @needs_loopback
    def test_the_folder_must_be_private_real_and_ours(self):
        for mode in (0o770, 0o707, 0o777, 0o722):
            d = self.folder(mode)
            with self.assertRaises(UnixSocketError, msg=oct(mode)) as e:
                prepare_socket(str(d / "hub.sock"))
            self.assertIn("寫得進去", str(e.exception))
        d = self.folder()
        link = Path(tempfile.mkdtemp(prefix="hl"))
        self.addCleanup(link.rmdir)
        (link / "real").symlink_to(d)
        with self.assertRaises(UnixSocketError) as e:
            prepare_socket(str(link / "real" / "hub.sock"))
        self.assertIn("符號連結", str(e.exception))
        (link / "real").unlink()
        with self.assertRaises(UnixSocketError):
            prepare_socket(str(d / "missing" / "hub.sock"))
        with mock.patch("os.geteuid", return_value=os.geteuid() + 1):
            with self.assertRaises(UnixSocketError) as e:
                prepare_socket(str(d / "hub.sock"))
        self.assertIn("擁有者", str(e.exception))

    def test_a_path_that_is_relative_or_too_long_is_refused_before_anything_is_made(self):
        with self.assertRaises(UnixSocketError):
            prepare_socket("hub.sock")
        d = self.folder()
        with self.assertRaises(UnixSocketError) as e:
            prepare_socket(str(d / ("x" * 120)))
        self.assertIn("太長", str(e.exception))
        self.assertEqual(list(d.iterdir()), [])

    @needs_loopback
    def test_a_server_that_stops_removes_only_its_own_socket(self):
        d = self.folder()
        path = str(d / "hub.sock")
        srv = self.server(path)
        os.unlink(path)  # someone replaced it meanwhile
        other = socket.socket(socket.AF_UNIX)
        other.bind(path)
        self.addCleanup(other.close)
        srv.stop()
        self.assertTrue(os.path.lexists(path), "the stopping server removed a socket that is not its own")
        os.unlink(path)


class CommandTest(Case):
    """sampan hub serve / install --print / status --host with a Unix socket, and the log file."""

    def args(self, **kw):
        from types import SimpleNamespace
        base = dict(listen=None, dev=True, db=None, issuer=None, audience=None, jwks_url=None, client=None, clients_file=None,
                    socket_mode="600", log_file=None, max_unauth=16, socket=None, print_only=True, user="hubuser")
        base.update(kw)
        return SimpleNamespace(**base)

    def test_parse_listen(self):
        from sampan.hubcmd import parse_listen
        self.assertEqual(parse_listen(None), ("tcp", ("127.0.0.1", 8787)))
        self.assertEqual(parse_listen("[::1]:9000"), ("tcp", ("[::1]", 9000)))
        self.assertEqual(parse_listen("unix:/srv/hub/hub.sock"), ("unix", "/srv/hub/hub.sock"))
        self.assertIsNone(parse_listen("0.0.0.0:8787")[0])
        self.assertIsNone(parse_listen("127.0.0.1:abc")[0])
        self.assertIsNone(parse_listen("example.com:80")[0])

    @needs_loopback
    def test_serve_refuses_what_it_cannot_do_before_it_starts(self):
        from sampan import hubcmd
        d = Path(tempfile.mkdtemp(prefix="hs"))
        d.chmod(0o700)
        self.addCleanup(d.rmdir)
        db = str(d / "hub.db")
        busy = self.server(str(d / "hub.sock"))
        for kw, needle in (({"listen": "0.0.0.0:8787"}, "只聽本機"), ({"listen": f"unix:{d / 'hub.sock'}"}, "已經有 hub 在用"),
                           ({"listen": f"unix:{d / 'x.sock'}", "socket_mode": "666"}, "其他人"),
                           ({"listen": f"unix:{d / 'x.sock'}", "socket_mode": "abc"}, "八進位"),
                           ({"listen": "unix:relative.sock"}, "絕對路徑")):
            out = []
            self.assertEqual(hubcmd.cmd_serve(self.args(db=db, **kw), out.append), 2, kw)
            self.assertIn(needle, "\n".join(out))
        busy.stop()
        for name in ("hub.db", "hub.db-wal", "hub.db-shm", "audit.log"):
            (d / name).unlink(missing_ok=True)

    def test_install_print_with_a_socket(self):
        from sampan import hubcmd
        base = dict(issuer="https://idp.example.com", audience="hub", jwks_url="https://idp.example.com/certs")
        out = []
        self.assertEqual(hubcmd.cmd_hub_install(None, self.args(socket="", **base), out.append), 0)
        text = "\n".join(out)
        self.assertRegex(text, r"<string>unix:/(Users|home)/hubuser/\.local/state/sampan-hub/hub\.sock</string>")
        self.assertIn("<string>--log-file</string>", text)
        self.assertIn("hub.log</string>", text)
        self.assertNotIn("--socket-mode", text)
        self.assertNotIn("/opt/homebrew", text)
        self.assertNotIn("--dev", text)
        self.assertIn("Unix socket", text)
        # the hub runs the hub user's own sampan, not the one of whoever prints this
        self.assertRegex(text, r"<string>/(Users|home)/hubuser/\.local/bin/sampan</string>")
        self.assertNotIn(sys.executable, text)
        out = []
        self.assertEqual(hubcmd.cmd_hub_install(None, self.args(socket="/srv/hub/hub.sock", program="/opt/hub/bin/sampan", **base), out.append), 0)
        self.assertIn("<string>/opt/hub/bin/sampan</string>", "\n".join(out))
        out = []
        self.assertEqual(hubcmd.cmd_hub_install(None, self.args(socket="/srv/hub/hub.sock", socket_mode="660", **base), out.append), 0)
        text = "\n".join(out)
        self.assertIn("<string>unix:/srv/hub/hub.sock</string>", text)
        self.assertIn("<string>--socket-mode</string>", text)
        self.assertIn("<string>660</string>", text)
        for kw in ({"socket": "relative.sock"}, {"socket": "/srv/with space/hub.sock"}, {"socket": "/" + "x" * 120},
                   {"socket": "/srv/hub.sock", "listen": "127.0.0.1:8787"}, {"listen": "unix:/a b/hub.sock"}):
            out = []
            self.assertEqual(hubcmd.cmd_hub_install(None, self.args(**{**base, **kw}), out.append), 2, kw)
            self.assertNotIn("<plist", "\n".join(out))

    def test_install_print_refuses_a_program_that_is_not_absolute_and_a_dotted_user(self):
        from sampan import hubcmd
        base = dict(issuer="https://idp.example.com", audience="hub", jwks_url="https://idp.example.com/certs")
        for kw in ({"program": "sampan"}, {"program": "/opt/my hub/sampan"}, {"user": ".."}, {"user": "."}, {"user": "usér"}):
            out = []
            self.assertEqual(hubcmd.cmd_hub_install(None, self.args(**{**base, **kw}), out.append), 2, kw)
            self.assertNotIn("<plist", "\n".join(out))

    @needs_loopback
    def test_a_lock_file_that_is_not_ours_stops_the_start_with_a_clear_reason(self):
        d = self.folder() if hasattr(self, "folder") else None
        d = Path(tempfile.mkdtemp(prefix="hs"))
        d.chmod(0o700)
        self.addCleanup(lambda: [p.unlink() for p in d.glob("*")] and None)
        self.addCleanup(lambda: d.rmdir() if d.exists() and not any(d.iterdir()) else None)
        path = str(d / "hub.sock")
        os.mkfifo(path + ".lock")  # would hang a blocking open for ever
        with self.assertRaises(UnixSocketError) as e:
            HubServer(path, self.hub, StubVerifier())
        self.assertIn("鎖檔", str(e.exception))  # a FIFO cannot be opened without waiting: refused, not hung
        os.unlink(path + ".lock")
        os.symlink("/nonexistent", path + ".lock")
        with self.assertRaises(UnixSocketError) as e:
            HubServer(path, self.hub, StubVerifier())
        self.assertIn("鎖檔", str(e.exception))
        os.unlink(path + ".lock")

    def test_install_print_without_a_socket_still_listens_on_loopback_and_logs_to_a_rotated_file(self):
        from sampan import hubcmd
        out = []
        self.assertEqual(hubcmd.cmd_hub_install(None, self.args(issuer="https://idp.example.com", audience="hub",
                                                                jwks_url="https://idp.example.com/certs"), out.append), 0)
        text = "\n".join(out)
        self.assertIn("<string>127.0.0.1:8787</string>", text)
        self.assertIn("<string>--log-file</string>", text)
        self.assertNotIn("unix:", text.split("# 放在")[0])

    @needs_loopback
    def test_hub_status_over_a_unix_socket_checks_the_socket_and_asks_health_through_it(self):
        from sampan import hubcmd
        d = Path(tempfile.mkdtemp(prefix="hs"))
        d.chmod(0o700)
        db = d / "hub.db"
        from sampan.hub.core import HubCore
        core = HubCore(db)
        self.addCleanup(core.close)
        srv = HubServer(str(d / "hub.sock"), core, StubVerifier(), log=lambda line: None)
        srv.start()
        self.addCleanup(srv.stop)
        out = []
        hubcmd.cmd_hub_status(self.args(listen=f"unix:{d / 'hub.sock'}", db=str(db)), out.append, run=mock.Mock(), uid=os.getuid(), platform="linux")
        text = "\n".join(out)
        self.assertIn("/health 只回 ok 與 proto", text)
        self.assertIn("Unix socket", text)
        self.assertIn("擁有者與權限正確", text)
        self.assertNotIn("沒有檢查", text)
        os.chmod(d / "hub.sock", 0o666)  # someone widened it
        out = []
        self.assertEqual(hubcmd.cmd_hub_status(self.args(listen=f"unix:{d / 'hub.sock'}", db=str(db)), out.append, run=mock.Mock(),
                                               uid=os.getuid(), platform="linux"), 1)
        self.assertIn("其他人讀寫得到", "\n".join(out))
        srv.stop()
        out = []
        hubcmd.cmd_hub_status(self.args(listen=f"unix:{d / 'hub.sock'}", db=str(db)), out.append, run=mock.Mock(), uid=os.getuid(), platform="linux")
        self.assertIn("不存在", "\n".join(out))  # the hub is not running: no socket, said plainly

    def test_the_log_file_is_private_rotated_and_keeps_three_old_files(self):
        from sampan import hubcmd
        d = Path(tempfile.mkdtemp(prefix="hs"))
        old = os.umask(0o022)
        self.addCleanup(os.umask, old)
        log = hubcmd._rotating_log(str(d / "hub.log"), max_bytes=400)
        for i in range(60):
            log(f"GET /v1/peers 200 {i}")
        files = sorted(p.name for p in d.iterdir())
        self.assertEqual(files, ["hub.log", "hub.log.1", "hub.log.2", "hub.log.3"])
        for p in d.iterdir():
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600, p.name)
        self.assertTrue((d / "hub.log").read_text().strip().splitlines()[-1].endswith("GET /v1/peers 200 59"))
        import logging
        for h in list(logging.getLogger(f"sampan.hub.{d / 'hub.log'}").handlers):
            h.close()
        for p in d.iterdir():
            p.unlink()
        d.rmdir()


if __name__ == "__main__":
    unittest.main()
