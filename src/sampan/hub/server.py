"""The hub over HTTP: a thin layer. The wire is JSON; every answer is JSON or empty; nothing here decides anything the core
does not (it only turns requests into core calls and ProtoErrors into status codes).

http.server on the standard library, one thread per request (a long poll holds its thread). It listens where it is told
(127.0.0.1 behind the tunnel). It never logs a header, a body or a token: a line is the method, the path and the status.
"""
import json
import os
import socket
import socketserver
import stat
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .. import hubproto as hp

REQUEST_TIMEOUT = 15
PREAUTH_TIMEOUT = 5  # seconds a connection has to get its request line and headers in, before anyone knows who it is
MAX_CONNECTIONS = 64
MAX_UNAUTH = 16  # of those, how many may not have proved who they are yet (a flood of bad requests cannot fill all 64)
MAX_PER_OWNER = 12  # signed-in connections of one owner: a long poll per machine (8) and a few sends
MAX_PENDING_CONNECTIONS = 8  # all who are not approved yet, together
LOG_PATH_MAX = 100
SOCKET_PATH_MAX = 103  # sockaddr_un.sun_path is 104 bytes on macOS (with the end byte), 108 on Linux
SOCKET_MODE = 0o600
PROXY_HEADERS = ("CF-Connecting-IP", "X-Forwarded-For", "X-Real-IP", "Forwarded", "CF-Ray", "X-Forwarded-Host")


class UnixSocketError(Exception):
    """The Unix socket path cannot be used; the message says why (it is shown to whoever starts the hub)."""


def prepare_socket(path, check_only=False):
    """Check that `path` can be bound as the hub's Unix socket and clear a dead one left by a crashed hub. Raises
    UnixSocketError. Refuses: a path that is not absolute or too long; a folder that is a link, not owned by this user or
    writable by anyone else; a path that is a link or not a socket; a socket something still answers on."""
    if not isinstance(path, str) or not os.path.isabs(path) or any(c.isspace() or c == "\0" for c in path):
        raise UnixSocketError("socket 的路徑要是絕對路徑，不含空白")
    if len(os.fsencode(path)) > SOCKET_PATH_MAX:
        raise UnixSocketError(f"socket 的路徑太長（上限 {SOCKET_PATH_MAX} 位元組）：換短一點的資料夾")
    folder = os.path.dirname(path)
    try:
        st = os.lstat(folder)
    except OSError:
        raise UnixSocketError(f"socket 的資料夾不存在：{folder}") from None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise UnixSocketError(f"{folder} 要是真正的資料夾（不能是符號連結）")
    if st.st_uid != os.geteuid():
        raise UnixSocketError(f"{folder} 的擁有者要是執行 hub 的使用者")
    if st.st_mode & 0o022:
        raise UnixSocketError(f"{folder} 的權限是 {st.st_mode & 0o777:o}，群組或其他人寫得進去（要 700 或 750）")
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    if stat.S_ISLNK(st.st_mode):
        raise UnixSocketError(f"{path} 是符號連結：不跟隨，請先移除")
    if not stat.S_ISSOCK(st.st_mode):
        raise UnixSocketError(f"{path} 已經存在而且不是 socket：不覆蓋")
    if check_only:
        return
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    probe.settimeout(2)
    try:
        probe.connect(path)
    except (ConnectionRefusedError, FileNotFoundError):
        os.unlink(path)  # nothing listens: what a crashed hub left behind
        return
    except OSError as e:
        raise UnixSocketError(f"{path} 不能確認有沒有人在用（{type(e).__name__}）：不覆蓋") from None
    finally:
        probe.close()
    raise UnixSocketError(f"{path} 已經有 hub 在用（有東西在那個 socket 上回應）：不啟動第二個")


def lock_socket_path(path):
    """One hub per socket path: an exclusive lock on `<path>.lock`, held for as long as the server lives. Returns the open
    file, or raises UnixSocketError when another hub holds it. This is what tells two hubs starting at once, or a live hub
    whose backlog is full, from a dead socket. The lock file is removed with the server (after taking the lock, the file
    must still be the one at that path, or another starter has replaced it and we try again)."""
    import fcntl
    lock = path + ".lock"
    for _ in range(5):
        try:
            fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)  # never wait on a FIFO
        except OSError as e:
            raise UnixSocketError(f"鎖檔 {lock} 打不開（{e.strerror or type(e).__name__}）：是不是別的使用者（例如 root）留下的？") from None
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid():
            os.close(fd)
            raise UnixSocketError(f"鎖檔 {lock} 不是這個使用者的一般檔案：移除它再啟動")
        fh = os.fdopen(fd, "w")
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            raise UnixSocketError(f"{path} 已經有 hub 在用（鎖檔 {lock} 被另一個 hub 持有）：不啟動第二個") from None
        try:
            same = os.fstat(fh.fileno()).st_ino == os.stat(lock).st_ino
        except OSError:
            same = False
        if same:
            return fh
        fh.close()
    raise UnixSocketError(f"{lock} 一直在被換掉：有別的 hub 同時在啟動，稍後再試")


class HubServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128  # a burst must wait in the queue, not be refused (a refused connect also looks like "nobody home")

    def __init__(self, address, core, verifier, *, max_poll_wait=hp.POLL_WAIT, require_ua=True, log=None,
                 request_timeout=REQUEST_TIMEOUT, max_connections=MAX_CONNECTIONS, reject_proxied=False,
                 max_unauth=MAX_UNAUTH, preauth_timeout=PREAUTH_TIMEOUT, socket_mode=SOCKET_MODE,
                 max_per_owner=MAX_PER_OWNER, max_pending_conns=MAX_PENDING_CONNECTIONS):
        """address: (host, port), or the path of a Unix socket (a str): then the socket is made with mode `socket_mode`."""
        self.unix_path = address if isinstance(address, str) else None
        self.socket_mode = socket_mode
        self._socket_lock = None
        if self.unix_path is not None:
            self.address_family = socket.AF_UNIX
            prepare_socket(self.unix_path, check_only=True)  # the cheap refusals first (nothing is made or removed)
            self._socket_lock = lock_socket_path(self.unix_path)
            try:
                prepare_socket(self.unix_path)
            except BaseException:
                self._drop_lock()
                raise
        try:
            super().__init__(address, _Handler)
        except BaseException:
            self._drop_lock()
            raise
        self.core, self.verifier, self.max_poll_wait = core, verifier, max_poll_wait
        self.require_ua, self.log = require_ua, log or (lambda line: None)
        self.request_timeout = request_timeout  # seconds a client has to send its request (reading); a long poll waits elsewhere
        self.preauth_timeout = min(preauth_timeout, request_timeout)
        self.reject_proxied = reject_proxied  # --dev: a test-token hub must never sit behind a proxy or tunnel
        self._slots = threading.BoundedSemaphore(max_connections)
        self._unauth = threading.BoundedSemaphore(max(1, min(max_unauth, max_connections)))
        self._unauth_lock, self._unauth_held = threading.Lock(), set()
        self.max_per_owner, self.max_pending_conns = max_per_owner, max_pending_conns
        self._shares_lock, self._shares, self._waiting = threading.Lock(), {}, 0

    def take_share(self, owner, waiting):
        """One of the owner's places (and, for who is not approved yet, one of the places all of those share)."""
        with self._shares_lock:
            if self._shares.get(owner, 0) >= self.max_per_owner or (waiting and self._waiting >= self.max_pending_conns):
                return False
            self._shares[owner] = self._shares.get(owner, 0) + 1
            self._waiting += bool(waiting)
            return True

    def give_share(self, owner, waiting):
        with self._shares_lock:
            self._shares[owner] -= 1
            if not self._shares[owner]:
                del self._shares[owner]
            self._waiting -= bool(waiting)

    def _drop_lock(self):
        if self._socket_lock is not None:
            try:
                if os.stat(self.unix_path + ".lock").st_ino == os.fstat(self._socket_lock.fileno()).st_ino:  # only its own file
                    os.unlink(self.unix_path + ".lock")
            except OSError:
                pass
            self._socket_lock.close()
            self._socket_lock = None

    def server_bind(self):
        # not HTTPServer.server_bind: it asks the resolver for this host's full name (getfqdn), which can take many seconds
        # where reverse lookups are slow, and nothing here needs that name
        if self.unix_path is None:
            socketserver.TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address[0], self.server_address[1]
            return
        old = os.umask(0o177)  # never a moment with a looser mode than 0600
        try:
            socketserver.TCPServer.server_bind(self)
        finally:
            os.umask(old)
        os.chmod(self.unix_path, self.socket_mode)
        st = os.lstat(self.unix_path)
        if st.st_uid != os.geteuid() or not stat.S_ISSOCK(st.st_mode) or stat.S_IMODE(st.st_mode) != self.socket_mode:
            raise UnixSocketError(f"{self.unix_path} 建好之後的擁有者或權限不對")
        self._socket_id = (st.st_dev, st.st_ino)
        self.server_name, self.server_port = "unix", 0

    def server_close(self):
        super().server_close()
        if self.unix_path is not None and getattr(self, "_socket_id", None):
            try:
                st = os.lstat(self.unix_path)
                if (st.st_dev, st.st_ino) == self._socket_id:  # only the socket this server made
                    os.unlink(self.unix_path)
            except OSError:
                pass
        self._drop_lock()  # the lock goes only after the socket is gone

    def process_request(self, request, client_address):
        """One thread per connection, at most max_connections at once, and at most max_unauth of them still unknown (nobody
        has proved who they are): past either the answer is 503 and the connection closes at once, so idle, slow or hostile
        clients cannot use up the threads that signed-in long polls need."""
        if not self._slots.acquire(blocking=False):
            return self._refuse(request)
        if not self._unauth.acquire(blocking=False):
            self._slots.release()
            return self._refuse(request)
        with self._unauth_lock:
            self._unauth_held.add(request)
        try:
            super().process_request(request, client_address)
        except BaseException:  # no thread could be started: the places go back, and the connection is closed
            self.release_unauth(request)
            self._slots.release()
            raise

    def _refuse(self, request):
        try:
            request.settimeout(1)
            request.sendall(b"HTTP/1.0 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        except OSError:
            pass
        self.shutdown_request(request)

    def release_unauth(self, request):
        """This connection is known (or over): give its place among the unknown ones back, once."""
        with self._unauth_lock:
            if request not in self._unauth_held:
                return
            self._unauth_held.discard(request)
        self._unauth.release()

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.release_unauth(request)
            self._slots.release()

    def start(self):
        """Serve in a background thread; the thread (stop() ends it)."""
        t = threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        t.start()
        self._thread = t
        return t

    def stop(self):
        self.shutdown()
        self.server_close()
        t = getattr(self, "_thread", None)
        if t is not None:
            t.join(5)

    @property
    def url(self):
        if self.unix_path is not None:
            return f"unix:{self.unix_path}"
        host, port = self.server_address[:2]
        return f"http://{host}:{port}"


class _Handler(BaseHTTPRequestHandler):
    server_version = "hub"
    sys_version = ""

    def version_string(self):
        return "hub"  # no product name, no version, no Python version

    def setup(self):
        self.timeout = self.server.request_timeout  # one read waits at most this long...
        super().setup()
        # ...and the whole request (line, headers, body) has this long in total: a client that sends a byte just before
        # each read would give up would otherwise hold its connection, and so one of the few slots, for ever
        self._authed = False
        self._watchdog, self._gen = None, 0
        self._arm(self.server.preauth_timeout)  # reading the request line and headers has the shorter clock

    def _arm(self, seconds):
        """(Re)start the clock: when it runs out the connection is cut. A clock that was already running when it was replaced
        does nothing (it carries the number of the one it belongs to)."""
        if self._watchdog is not None:
            self._watchdog.cancel()
        self._gen += 1
        self._watchdog = threading.Timer(seconds, self._cut_off, args=(self._gen,))
        self._watchdog.daemon = True
        self._watchdog.start()

    def _cut_off(self, gen=None):
        if gen is not None and gen != self._gen:
            return
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def _request_read(self):
        """The request has been read in full: stop the clock (a long poll that waits for mail is not a slow client)."""
        self._gen += 1
        self._watchdog.cancel()

    def finish(self):
        self._gen += 1
        self._watchdog.cancel()
        self.server.release_unauth(self.request)
        super().finish()

    def log_message(self, *args):  # the default would print the client address and the request line
        pass

    def handle_one_request(self):
        try:
            super().handle_one_request()
        except (socket.timeout, TimeoutError, ConnectionError):
            self.close_connection = True  # a client too slow to finish its request

    # ---------- plumbing ----------

    def _send(self, status, payload=None, headers=None):
        body = b"" if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        if body:
            self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)
        self.server.release_unauth(self.request)
        note = getattr(self, "_note", "")
        self.server.log(f"{self.command or '-'} {self._log_path()} {status}" + (f" ({note})" if note else ""))

    def _log_path(self):
        """The path as it goes in the log: only what this hub serves, or anything once the caller is signed in; to someone
        who is not, an unknown path is `-` (it is theirs to make up). Cut to 100 characters, with anything that is not plain
        printable ASCII written as \\xNN, so a path cannot forge a log line."""
        try:
            path = urlsplit(getattr(self, "path", "") or "").path  # a request line that did not parse has no path
        except ValueError:
            return "-"
        if path not in KNOWN_PATHS and not self._authed:
            return "-"
        text = "".join(c if " " < c < "\x7f" else f"\\x{ord(c):02x}" for c in path[:LOG_PATH_MAX])
        return text + ("..." if len(path) > LOG_PATH_MAX else "")

    def _error(self, err):
        if err.code == "unauthorized":
            # nothing about why: not the user agent, not the key set, not which claim; the reason goes to the log
            self._note = err.detail  # goes on the same log line as the status
            return self._send(err.status, {"error": "unauthorized", "message": hp.ERRORS["unauthorized"][1]}, {"WWW-Authenticate": "Bearer"})
        self._send(err.status, {**err.extra, "error": err.code, "message": err.message, "detail": err.detail})

    def _body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise hp.ProtoError("bad-request", "Content-Length") from None
        if length < 0:
            raise hp.ProtoError("bad-request", "Content-Length 不能是負的")
        if length > hp.MAX_REQUEST:
            raise hp.ProtoError("too-large", "請求本文太大")
        raw = self.rfile.read(length) if length else b""
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            raise hp.ProtoError("bad-request", "不是 JSON") from None
        return data

    def _principal(self):
        try:
            auth = self.headers.get("Authorization") or ""
            if not auth.startswith("Bearer ") or len(auth) > 8192:
                raise hp.ProtoError("unauthorized")
            who = self.server.verifier(auth[7:].strip())
        except hp.ProtoError as e:
            if e.code == "unauthorized":
                try:
                    self.server.core.note_auth_failed()  # a count, never what was sent
                except Exception:  # noqa: BLE001  a full disk is the operator's problem, not a different answer for a stranger
                    pass
            raise
        self._authed = True
        self.server.release_unauth(self.request)  # known now: the long poll that follows is not one of the unknown few
        self._arm(self.server.request_timeout)  # the rest of the request (the body) has the full time
        if who.kind == "person":
            who = replace(who, machine_id=self.headers.get("X-Sampan-Machine") or "",
                          machine_key=self.headers.get("X-Sampan-Machine-Key") or "")
        return who

    def _route(self):
        self._arm(self.server.request_timeout)  # the headers are in: verifying who it is (a key set to fetch) is not "slow"
        try:
            parts = urlsplit(self.path)
            path, query = parts.path, parse_qs(parts.query)
        except ValueError:
            path, query = "\0unparsable", {}  # not a path this hub serves: a 401 to a stranger, a 404 after login
        raw = getattr(self, "path", "") or ""
        if not raw.startswith("/") or raw.startswith("//"):  # an absolute-form target or a doubled slash is not a path we serve
            path, query = "\0unparsable", {}
        if path == "/health" and self.command in ("GET", "HEAD"):
            return self._send(200, {"ok": True, "proto": hp.PROTO})
        try:
            # who is asking comes first, and every refusal before it is the same plain 401 (the reason only in the log):
            # a stranger learns nothing about the user agent we want, the proxy headers we turn away, which paths exist
            if self.server.reject_proxied and any(self.headers.get(h) for h in PROXY_HEADERS):
                raise hp.ProtoError("unauthorized", "--dev hub behind a proxy")
            if self.server.require_ua and not (self.headers.get("User-Agent") or "").startswith(hp.USER_AGENT_PREFIX + "/"):
                raise hp.ProtoError("unauthorized", "user agent")
            who = self._principal()
            handler = ROUTES.get((self.command, path))
            if handler is None:
                # signed in: a path this hub serves with another method is a 405, anything else a 404 (exact match: no
                # `..`, no percent-decoding, no trailing-slash guessing)
                raise hp.ProtoError("method-not-allowed" if path in KNOWN_PATHS else "not-found")
            body = self._body() if self.command == "POST" else {}
            self._request_read()
            share = self.server.core.connection_group(who)
            if not self.server.take_share(*share):
                self.server.core.note_limit(share[0], "connections")
                raise hp.ProtoError("rate-limited", "同時連線太多")
            try:
                result = handler(self.server, who, body, query)
            finally:
                self.server.give_share(*share)
        except hp.ProtoError as e:
            return self._error(e)
        except Exception:  # noqa: BLE001  never leak what went wrong, only that it did
            return self._send(500, {"error": "internal"})
        if result is None:
            return self._send(204)
        return self._send(202 if path == "/v1/send" else 200, result)

    do_GET = do_POST = do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _route

    def send_error(self, code, message=None, explain=None):
        """The standard library's error page names Python and repeats what the client sent; every error it would make (a bad
        request line, too long a header) is the same small JSON instead."""
        self.close_connection = True
        self._send(code, {"error": "bad-request" if code < 500 else "internal"})


def _hello(server, who, body, query):
    return server.core.hello(who, body)


def _send(server, who, body, query):
    return server.core.send(who, body)


def _poll(server, who, body, query):
    try:
        wait = float((query.get("wait") or ["0"])[0])
    except ValueError:
        raise hp.ProtoError("bad-request", "wait") from None
    items = server.core.poll(who, min(max(wait, 0.0), server.max_poll_wait))
    return {"items": items} if items else None


def _ack(server, who, body, query):
    if not isinstance(body, dict):
        raise hp.ProtoError("bad-request")
    return server.core.ack(who, body.get("ids"), body.get("result"), str(body.get("reason") or ""))


def _cancel(server, who, body, query):
    if not isinstance(body, dict) or not isinstance(body.get("id"), str):
        raise hp.ProtoError("bad-request")
    return server.core.cancel(who, body["id"])


def _peers(server, who, body, query):
    return {"peers": server.core.peers(who)}


KNOWN_PATHS = frozenset({"/health", "/v1/hello", "/v1/send", "/v1/poll", "/v1/ack", "/v1/cancel", "/v1/peers"})
ROUTES = {
    ("POST", "/v1/hello"): _hello, ("POST", "/v1/send"): _send, ("GET", "/v1/poll"): _poll,
    ("POST", "/v1/ack"): _ack, ("POST", "/v1/cancel"): _cancel, ("GET", "/v1/peers"): _peers,
}
