"""0.32 at the edges: HTTP headers and answers, connection shares, the token check, `hub serve` and the admin commands."""
import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from sampan import cli, hubcmd
from sampan import hubproto as hp
from sampan.hub.auth import StubVerifier
from sampan.hub.server import HubServer
from tests.hub_helpers import Clock, hello_payload, principal
from tests.hub_person import PUBLIC, Device, enroll, machine_row, person_hub, person_row
from tests.loopback import needs_loopback
from tests.test_hub032_migrate import v1_database

UA = hp.user_agent("0.32.0")


class HttpCase(unittest.TestCase):
    def setUp(self):
        self.hub, self.clock, self.path = person_hub(Clock())
        self.addCleanup(self.hub.close)

    def serve(self, **kw):
        server = HubServer(("127.0.0.1", 0), self.hub, StubVerifier(device_client="sampan-device"), **{"max_poll_wait": 3, **kw})
        server.start()
        self.addCleanup(server.stop)
        return server

    def call(self, server, path, device=None, *, body=None, token=None, key=None, headers=()):
        h = {"User-Agent": UA, "Authorization": f"Bearer {token or 'stub.sampan-device.' + device.sub}"}
        if device is not None:
            h.update({"X-Sampan-Machine": device.machine_id, "X-Sampan-Machine-Key": device.key if key is None else key})
        h.update(headers)
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(server.url + path, data=data, method="GET" if data is None else "POST", headers=h)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()


class HeadersTest(HttpCase):
    @needs_loopback
    def test_a_person_registers_over_http_and_no_code_comes_back(self):
        server, d = self.serve(), Device("alice")
        status, body = self.call(server, "/v1/hello", d, body=d.payload(self.hub, consent=False))
        answer = json.loads(body)
        self.assertEqual((status, answer["error"]), (403, "consent-required"))
        self.assertEqual(answer["notice_id"], hp.notice_id(answer["notice_text"]))
        status, body = self.call(server, "/v1/hello", d, body=d.payload(self.hub))
        self.assertEqual((status, json.loads(body)["state"]), (200, "person-pending"))
        self.assertNotIn(b'"code"', body)
        self.assertNotIn(d.code().encode(), body)

    @needs_loopback
    def test_every_wrong_secret_answer_is_byte_identical(self):
        server = self.serve()
        d = enroll(self.hub, Device("alice"), "alice")
        answers = {self.call(server, "/v1/peers", d, key=""), self.call(server, "/v1/peers", d, key="0" * 64),
                   self.call(server, "/v1/peers", Device("alice", "nobody")),
                   self.call(server, "/v1/peers", token=f"stub.sampan-device.{d.sub}"),
                   self.call(server, "/v1/hello", d, key="0" * 64, body=d.payload(self.hub)),
                   self.call(server, "/v1/peers", token="garbage")}
        self.assertEqual(len(answers), 1, answers)
        self.assertEqual(next(iter(answers))[0], 401)
        self.assertEqual(self.call(server, "/v1/peers", d), (200, b'{"peers": [], "channels": []}'))

    @needs_loopback
    def test_an_owner_has_a_share_of_the_connections_and_a_stranger_takes_none_of_it(self):
        server = self.serve(max_per_owner=1, max_pending_conns=1)
        d = enroll(self.hub, Device("alice"), "alice")
        t = threading.Thread(target=self.call, args=(server, "/v1/poll?wait=1.5", d))
        t.start()
        time.sleep(0.4)
        self.assertEqual(self.call(server, "/v1/peers", d)[0], 429)
        self.assertEqual(self.call(server, "/v1/peers", d, key="0" * 64)[0], 401)  # counted with the strangers
        t.join(5)
        self.assertEqual(self.call(server, "/v1/peers", d)[0], 200)


class VerifierTest(unittest.TestCase):
    def test_the_stub_keeps_the_two_kinds_apart(self):
        v = StubVerifier(device_client="sampan-device")
        self.assertEqual((v("stub.sampan-device.sub-a").kind, v("stub.client-x.sub-x").kind), ("person", "client"))
        with self.assertRaises(hp.ProtoError):
            v("stub.person:abc.sub-a")


class ServeFlagsTest(unittest.TestCase):
    BASE = ["hub", "serve", "--issuer", "https://idp.example.com", "--audience", "sampan-hub", "--jwks-url",
            "https://idp.example.com/certs", "--client", "client-laptop"]
    PERSON = ["--device-client", "sampan-device", "--roles-claim", "roles", "--require-role", "sampan-user", "--public-url", PUBLIC]

    def run_serve(self, extra):
        out = []
        args = cli.build_parser().parse_args(self.BASE + ["--db", str(Path(tempfile.mkdtemp()) / "x" / "hub.db")] + extra)
        with mock.patch("sampan.hub.auth.OidcVerifier", side_effect=RuntimeError("reached the verifier")):
            return hubcmd.cmd_serve(args, out.append), "\n".join(out), args

    def test_the_person_flags_come_together(self):
        for i in range(0, len(self.PERSON), 2):
            rc, text, args = self.run_serve(self.PERSON[:i] + self.PERSON[i + 2:])
            self.assertEqual(rc, 2)
            self.assertIn(self.PERSON[i], text)
        self.assertIn("reached the verifier", self.run_serve(self.PERSON)[1])

    def test_refusals(self):
        for extra, needle in ((["--client", "sampan-device"], "sampan-device"), (["--client", "person:x"], "person:"),
                              (["--notice-file", "/nope"], "--notice-version"), (["--notice-version", "v1"], "--notice-file"),
                              (["--notice-edit"], "--notice-file"), (["--notice-file", "/n", "--notice-version", "default-1"], "default-1"),
                              (["--notice-file", "/nope", "--notice-version", "a b"], "--notice-version"),
                              (["--public-url", "https://u@hub.example.com"], "--public-url")):
            rc, text, _ = self.run_serve(self.PERSON + extra)
            self.assertEqual(rc, 2, extra)
            self.assertIn(needle, text, extra)

    def test_install_print_keeps_the_flags_and_warns_when_the_notice_would_be_lost(self):
        installed = Path(tempfile.mkdtemp()) / "hub.plist"
        installed.write_text("<string>--notice-file</string><string>/etc/n.txt</string>")
        parse = cli.build_parser().parse_args

        def printed(extra):
            out = []
            args = parse(["hub", "install", "--print", "--user", "hubuser", "--issuer", "https://idp.example.com",
                          "--audience", "a", "--jwks-url", "https://idp.example.com/c"] + self.PERSON + extra)
            self.assertEqual(hubcmd.cmd_hub_install(None, args, out.append, installed=installed), 0)
            return "\n".join(out)
        text = printed(["--notice-file", "/etc/n.txt", "--notice-version", "v2", "--notice-edit"])
        for word in self.PERSON + ["--notice-file", "/etc/n.txt", "--notice-version", "v2"]:
            self.assertIn(word, text)
        self.assertNotIn("--notice-edit</string>", text)
        self.assertNotIn("少了 --notice-file", text)
        self.assertIn("少了 --notice-file", printed([]))


class AdminTest(unittest.TestCase):
    def setUp(self):
        self.hub, self.clock, self.path = person_hub(Clock())
        self.addCleanup(self.hub.close)

    def run_cmd(self, argv, db=None):
        out = []
        args = cli.build_parser().parse_args(["hub", *argv, "--db", str(db or self.path)])
        fn = {"machines": hubcmd.cmd_machines, "approve": hubcmd.cmd_approve, "revoke": hubcmd.cmd_revoke,
              "audit": hubcmd.cmd_audit, "people": hubcmd.cmd_people}[argv[0]]
        return fn(args, out.append), "\n".join(out)

    def test_people_approve_and_revoke_from_the_command_line(self):
        d = Device("alice")
        pcode = d.hello(self.hub)["pcode"]
        p, m = person_row(self.hub, d)["ref"], machine_row(self.hub, d)["ref"]
        rc, text = self.run_cmd(["people"])
        self.assertEqual(rc, 0)
        self.assertIn(pcode, text)
        self.assertIn("default-1", text)
        rc, text = self.run_cmd(["machines"])
        self.assertIn("向本人取得", text)
        self.assertNotIn(d.code(), text)
        rc, text = self.run_cmd(["machines", "--json"])
        [row] = json.loads(text)
        self.assertEqual((row["ref"], row["kind"], row["code"], row["owner"]), (m, "person", None, "pending"))
        rc, text = self.run_cmd(["people", "approve", f"#{p}", "--code", pcode, "--handle", "alice", "--and-first-machine", f"#{m}",
                                 "--machine-code", "1111-1111-1111-1111"])
        self.assertEqual(rc, 2)
        self.assertNotIn(d.code(), text)
        rc, text = self.run_cmd(["people", "approve", f"#{p}", "--code", pcode, "--handle", "alice", "--and-first-machine", f"#{m}",
                                 "--machine-code", d.code(), "--note", "met"])
        self.assertEqual(rc, 0, text)
        rc, text = self.run_cmd(["people", "--json"])
        [person] = json.loads(text)
        self.assertEqual((person["state"], person["handle"], person["pcode"], person["notice_label"], person["notice_ok"]),
                         ("active", "alice", None, "default-1", True))
        self.assertNotIn(d.sub, text)
        rc, text = self.run_cmd(["people", "revoke", "alice", "--reason", "left"])
        self.assertEqual(rc, 0)
        self.assertEqual(person_row(self.hub, d)["state"], "revoked")

    def test_client_machines_take_an_owner_and_show_it(self):
        self.hub.hello(principal("laptop"), hello_payload("laptop"))
        code = self.hub.machines()[0]["code"]
        rc, text = self.run_cmd(["approve", "laptop", "--code", code, "--owner", "work"])
        self.assertEqual(rc, 0, text)
        rc, text = self.run_cmd(["machines"])
        self.assertIn("work/laptop", text)
        self.assertIn("#1", text)

    def test_on_a_version_1_database(self):
        old = v1_database(tempfile.mkdtemp())
        for argv in (["machines"], ["machines", "--json"], ["audit"]):
            rc, text = self.run_cmd(argv, db=old)
            self.assertEqual(rc, 0, argv)
        self.assertIn("v1", self.run_cmd(["machines"], db=old)[1])
        self.assertEqual(json.loads(self.run_cmd(["machines", "--json"], db=old)[1])[0]["name"], "laptop")
        for argv in (["approve", "desktop", "--code", "x"], ["people"], ["people", "revoke", "x"]):
            rc, text = self.run_cmd(argv, db=old)
            self.assertEqual(rc, 2, argv)
            self.assertIn("重啟", text)
        self.assertEqual(self.run_cmd(["revoke", "laptop"], db=old)[0], 0)
        from sampan.hub import schema
        self.assertEqual(schema.version(old), 1)

    def test_status_warns_about_subjects_and_the_notice(self):
        self.hub.hello(principal("laptop"), hello_payload("laptop"))
        self.hub.approve("laptop")
        from sampan.hub.core import Principal
        self.hub.peers(Principal("client-laptop", "sub-other"))
        self.hub.set_notice("/nonexistent", "v9")
        out = []
        args = cli.build_parser().parse_args(["hub", "status", "--host", "--db", str(self.path)])
        hubcmd.cmd_hub_status(args, out.append, run=lambda a: (1, "", ""), platform="linux", fetch=lambda url: None, now=self.clock())
        text = "\n".join(out)
        self.assertIn("機器 client 的 sub 異常 1 次", text)
        self.assertIn("須知", text)


if __name__ == "__main__":
    unittest.main()
