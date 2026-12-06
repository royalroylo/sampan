"""0.32: what the second review of the hub side found."""
import tempfile
import unittest
from pathlib import Path

from sampan import hubproto as hp
from sampan.hub import schema
from tests.hub_helpers import Clock, hello_payload, principal
from tests.hub_person import Device, enroll, person_hub, person_row
from tests.test_hub032_migrate import v1_database


class Case(unittest.TestCase):
    def setUp(self):
        self.hub, self.clock, self.path = person_hub(Clock())
        self.addCleanup(self.hub.close)

    def refused(self, code, fn):
        with self.assertRaises(hp.ProtoError) as e:
            fn()
        self.assertEqual(e.exception.code, code, e.exception.detail)
        return e.exception

    def new_notice(self, label):
        path = Path(tempfile.mkdtemp()) / "n.txt"
        path.write_text(f"{label}\n")
        self.assertEqual(self.hub.set_notice(str(path), label), [])

    def log(self):
        path = self.path.parent / "audit.log"
        return path.read_text() if path.exists() else ""

    def test_a_person_revoked_before_ever_being_approved_still_needs_their_code(self):
        d = Device("alice")
        pcode = d.hello(self.hub)["pcode"]
        ref = f"#{person_row(self.hub, d)['ref']}"
        self.hub.revoke_person(ref)
        self.refused("bad-request", lambda: self.hub.approve_person(ref, None, "alice"))
        self.hub.approve_person(ref, pcode, "alice")

    def test_the_code_of_a_never_approved_revoked_person_stays_listed(self):
        d = Device("alice")
        d.hello(self.hub)
        self.hub.revoke_person(f"#{person_row(self.hub, d)['ref']}")
        row = person_row(self.hub, d)
        self.assertIsNotNone(row["pcode"])  # they are refused now, so this is the only place left to read it
        self.hub.approve_person(f"#{row['ref']}", row["pcode"], "alice")
        self.hub.revoke_person("alice")
        self.assertIsNone(person_row(self.hub, d)["pcode"])

    def test_a_commit_that_fails_leaves_no_line_for_later(self):
        import sqlite3
        self.hub.hello(principal("desk"), hello_payload("desk"))
        db = self.hub.db

        class FailingCommit:
            def __init__(self, rolled_back):
                self.rolled_back = rolled_back

            def __getattr__(self, name):
                return getattr(db, name)

            def commit(self):
                if self.rolled_back:  # sqlite may have undone the transaction itself (a full disk)
                    db.rollback()
                raise sqlite3.OperationalError("disk I/O error")
        for rolled_back in (True, False):
            self.hub.db = FailingCommit(rolled_back)
            with self.assertRaises(sqlite3.OperationalError):
                self.hub.approve("desk")
            self.hub.db = db
            self.assertFalse(db.in_transaction)
            self.hub.set_meta("x", "1")
            self.assertNotIn("machine-approved", self.log())
            self.assertEqual(self.hub.machines()[0]["state"], "pending")

    def test_re_approval_records_the_notice_the_person_really_agreed_to(self):
        enroll(self.hub, Device("alice"), "alice")
        self.hub.revoke_person("alice")
        self.new_notice("v2")
        self.hub.approve_person("alice", None, None)
        self.assertIn("notice=default-1", self.hub.audit_log(action="person-approved")[0]["detail"])

    def test_going_back_into_a_shared_owner_needs_confirming_again(self):
        self.hub.hello(principal("desk"), hello_payload("desk"))
        self.hub.approve("desk")
        d = Device("alice")
        pcode = d.hello(self.hub)["pcode"]
        self.hub.approve_person(f"#{person_row(self.hub, d)['ref']}", pcode, "alice", join_owner="self", confirm_join=True)
        self.hub.revoke_person("alice")
        self.refused("bad-request", lambda: self.hub.approve_person("alice", None, None))
        self.hub.approve_person("alice", None, None, confirm_join=True)
        self.assertEqual(len(self.hub.audit_log(action="owner-joined")), 2)

    def test_an_owner_of_their_own_needs_no_confirming_unless_someone_joined_it(self):
        d = enroll(self.hub, Device("alice"), "alice")
        owner = person_row(self.hub, d)["owner"]
        self.hub.revoke_person("alice")
        self.hub.approve_person("alice", None, None)
        b = Device("bob")
        pcode = b.hello(self.hub)["pcode"]
        self.hub.approve_person(f"#{person_row(self.hub, b)['ref']}", pcode, "bob", join_owner=owner, confirm_join=True)
        self.hub.revoke_person("alice")
        self.refused("bad-request", lambda: self.hub.approve_person("alice", None, None))

    def test_audit_log_only_holds_what_was_committed(self):
        d = Device("alice")

        def boom(*a):
            raise RuntimeError("boom")
        self.hub._set_published = boom
        pcode = d.hello(self.hub)["pcode"]
        ref = f"#{person_row(self.hub, d)['ref']}"
        before = self.log()
        self.hub._cond.notify_all = boom  # after the commit: the line is there
        with self.assertRaises(RuntimeError):
            self.hub.approve_person(ref, pcode, "alice")
        self.assertIn("person-approved", self.log()[len(before):])
        before = self.log()
        real = self.hub._revoke_row

        def revoke_then_fail(*a):
            real(*a)
            raise RuntimeError("boom")
        self.hub._revoke_row = revoke_then_fail
        with self.assertRaises(RuntimeError):
            self.hub.revoke_person("alice")
        self.assertEqual(self.log(), before)
        self.hub.set_meta("x", "1")  # a later commit does not bring the dropped lines back
        self.assertEqual(self.log(), before)

    def test_several_revoked_machines_of_one_name_are_listed_not_guessed(self):
        for client in ("a", "b"):
            self.hub.hello(principal(client), hello_payload("laptop"))
            self.hub.revoke("laptop")
        e = self.refused("bad-request", lambda: self.hub.revoke("laptop"))
        self.assertIn("#1", e.detail)
        self.assertIn("#2", e.detail)

    def test_dropping_the_notice_file_warns_at_start(self):
        self.new_notice("v2")
        [warning] = self.hub.set_notice(None, None)
        self.assertIn("v2", warning)
        self.assertIn("重新同意", warning)
        self.assertTrue(self.hub.notice_warning())
        self.assertEqual(self.hub.current_notice()["label"], "default-1")
        self.assertEqual(self.hub.set_notice(None, None), [])


class V1Test(unittest.TestCase):
    def test_several_old_rows_of_one_name_are_not_guessed(self):
        import sqlite3
        db = v1_database(tempfile.mkdtemp())
        con = sqlite3.connect(db)
        con.execute("INSERT INTO machines(client_id,machine_id,name,state,note) VALUES('c2','m~2','old~revoked~bb','revoked',"
                    "'{\"was\": {\"name\": \"old\"}}')")
        con.commit()
        con.close()
        with self.assertRaises(hp.ProtoError) as e:
            schema.revoke_v1(db, "old")
        self.assertEqual(e.exception.code, "bad-request")


if __name__ == "__main__":
    unittest.main()
