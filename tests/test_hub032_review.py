"""0.32: what the review of the hub side found."""
import argparse
import json
import shutil
import socket
import tempfile
import unittest
from pathlib import Path

from sampan import cli, hubcmd
from sampan import hubproto as hp
from sampan.hub import schema
from sampan.hub.auth import StubVerifier
from sampan.hub.server import HubServer
from tests.hub_helpers import Clock, hello_payload, principal
from tests.hub_person import Device, enroll, person_hub, person_row
from tests.test_hub032_migrate import v1_database


class Case(unittest.TestCase):
    def setUp(self):
        self.hub, self.clock, self.path = person_hub(Clock())
        self.addCleanup(self.hub.close)

    def count(self, table):
        return self.hub.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def test_a_failed_request_leaves_nothing_half_written(self):
        d = Device("alice")
        with self.assertRaises(hp.ProtoError):
            d.hello(self.hub, proto_max=2**64)
        self.assertFalse(self.hub.db.in_transaction)
        self.assertEqual((self.count("people"), self.count("machines")), (0, 0))
        self.hub.hello(principal("laptop"), hello_payload("laptop"))
        broken = self.hub._record_consent

        def boom(*a):
            raise RuntimeError("boom")
        self.hub._record_consent = boom
        with self.assertRaises(RuntimeError):
            d.hello(self.hub)
        self.hub._record_consent = broken
        self.assertFalse(self.hub.db.in_transaction)
        self.assertEqual((self.count("people"), self.count("machines")), (0, 1))

    def test_one_person_cannot_fill_the_audit_by_changing_the_machine_id(self):
        before = self.count("audit")
        for i in range(50):
            d = Device("alice", machine_id=f"id-{i}")
            for kw in ({"consent": {"notice": "0" * 64}}, {"proto_min": 9, "proto_max": 9}):
                with self.assertRaises(hp.ProtoError):
                    d.hello(self.hub, **kw)
        self.assertLessEqual(self.count("audit") - before, 2)

    def test_a_revoked_person_can_be_approved_again_after_a_new_notice(self):
        d = enroll(self.hub, Device("alice"), "alice")
        self.hub.revoke_person("alice")
        path = Path(tempfile.mkdtemp()) / "n.txt"
        path.write_text("v2\n")
        self.hub.set_notice(str(path), "v2")
        self.hub.approve_person("alice", None, None)
        with self.assertRaises(hp.ProtoError) as e:
            d.hello(self.hub, consent=False)
        self.assertEqual(e.exception.code, "consent-required")
        self.assertEqual(d.hello(self.hub)["state"], "pending")

    def test_an_owner_given_to_a_machine_client_is_not_a_persons_nor_pending(self):
        enroll(self.hub, Device("alice"), "alice")
        self.hub.hello(principal("desk"), hello_payload("desk"))
        for owner in (person_row(self.hub, Device("alice"))["owner"], "pending"):
            with self.assertRaises(hp.ProtoError):
                self.hub.approve("desk", owner=owner)

    def test_limit_hits_are_audited_once(self):
        self.hub.limits.max_pending_per_person = 1
        Device("alice").hello(self.hub)
        for i in range(3):
            with self.assertRaises(hp.ProtoError):
                Device("alice", f"m{i}").hello(self.hub)
        self.assertEqual(len(self.hub.audit_log(action="limit")), 1)
        server = HubServer(("127.0.0.1", 0), self.hub, StubVerifier(), max_per_owner=0)
        self.addCleanup(server.server_close)
        for _ in range(3):
            self.assertFalse(server.take_share("o-x", False))
            self.hub.note_limit("o-x", "connections")
        self.assertEqual(len(self.hub.audit_log(action="limit")), 2)

    def run_cmd(self, fn, argv, db):
        out = []
        args = cli.build_parser().parse_args(["hub", *argv, "--db", str(db)])
        return fn(args, out.append), "\n".join(out)

    def test_machines_json_gives_a_clients_sub_and_never_a_persons(self):
        self.hub.hello(principal("laptop"), hello_payload("laptop"))
        Device("alice").hello(self.hub)
        rows = json.loads(self.run_cmd(hubcmd.cmd_machines, ["machines", "--json"], self.path)[1])
        self.assertEqual([r["sub"] for r in rows], ["sub-laptop", None])

    def test_an_active_persons_machine_unseen_for_long_is_pointed_out(self):
        enroll(self.hub, Device("alice"), "alice")
        self.hub.db.execute("UPDATE machines SET last_seen='2000-01-01T00:00:00Z'")
        self.hub.db.commit()
        self.assertIn("很久沒連線", self.run_cmd(hubcmd.cmd_machines, ["machines"], self.path)[1])

    def test_status_names_a_pending_persons_machine_by_ref(self):
        Device("alice").hello(self.hub)
        out = []
        args = cli.build_parser().parse_args(["hub", "status", "--host", "--db", str(self.path)])
        hubcmd.cmd_hub_status(args, out.append, run=lambda a: argparse.Namespace(returncode=1, stdout=""), platform="linux",
                              fetch=lambda url: None, now=self.clock())
        self.assertIn("等核准的機器：#2", "\n".join(out))


class ServeStartTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(dir="/tmp"))
        self.addCleanup(shutil.rmtree, self.dir, True)

    def serve(self, db, listen):
        out = []
        args = cli.build_parser().parse_args(["hub", "serve", "--dev", "--db", str(db), "--listen", listen])
        return hubcmd.cmd_serve(args, out.append), "\n".join(out)

    def test_an_older_hub_on_the_address_or_another_serve_leaves_the_database_alone(self):
        db = v1_database(self.dir)
        before = db.read_bytes()
        with socket.socket() as old:
            old.bind(("127.0.0.1", 0))
            old.listen()
            self.assertEqual(self.serve(db, f"127.0.0.1:{old.getsockname()[1]}")[0], 2)
        self.assertEqual(db.read_bytes(), before)
        held = hubcmd._serve_lock(db)
        self.addCleanup(held.close)
        rc, text = self.serve(db, "127.0.0.1:0")
        self.assertEqual(rc, 2)
        self.assertIn("另一個 hub serve", text)
        self.assertEqual((db.read_bytes(), schema.version(db)), (before, 1))

    def test_a_file_that_is_no_database_is_said_not_thrown(self):
        db = self.dir / "hub.db"
        db.write_bytes(b"not a database" * 200)
        rc, text = self.serve(db, "127.0.0.1:0")
        self.assertEqual(rc, 2, text)
        self.assertEqual(self.run_revoke(db)[0], 2)

    def run_revoke(self, db):
        out = []
        args = cli.build_parser().parse_args(["hub", "revoke", "laptop", "--db", str(db)])
        return hubcmd.cmd_revoke(args, out.append), out

    def test_revoke_on_version_1_takes_owner_slash_name(self):
        db = v1_database(self.dir)
        self.assertEqual(self.run_revoke(db)[0], 0)
        self.assertTrue(schema.revoke_v1(db, "self/laptop")["already"])
        with self.assertRaises(hp.ProtoError):
            schema.revoke_v1(db, "other/desktop")


if __name__ == "__main__":
    unittest.main()
