"""0.32: signed-in people and their machines: registration, the machine secret, consent, approval, revocation."""
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

from sampan import hubproto as hp
from sampan.hub.core import Principal
from tests.hub_helpers import Clock, hello_payload, message, new_hub, principal
from tests.hub_person import PUBLIC, Device, enroll, machine_row, person_hub, person_row


class Case(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.hub, _, self.path = person_hub(self.clock)
        self.addCleanup(self.hub.close)

    def refused(self, code, fn, *args, **kw):
        with self.assertRaises(hp.ProtoError) as e:
            fn(*args, **kw)
        self.assertEqual(e.exception.code, code, e.exception.detail)
        return e.exception

    def snapshot(self):
        return [[tuple(r) for r in self.hub.db.execute(f"SELECT * FROM {t} ORDER BY 1")]
                for t in ("people", "machines", "audit", "published", "envelopes")]


class RegisterTest(Case):
    def test_a_first_hello_makes_a_pending_person_and_machine_and_no_machine_code(self):
        d = Device("alice")
        answer = d.hello(self.hub)
        self.assertEqual(answer["state"], "person-pending")
        self.assertRegex(answer["pcode"], r"^[0-9A-F]{6}$")
        self.assertNotIn("code", answer)
        self.assertNotIn("owner", answer)
        row = machine_row(self.hub, d)
        self.assertEqual((row["state"], row["kind"], row["code"]), ("pending", "person", None))
        self.assertTrue(row["owner"].startswith("pending:"))
        self.assertEqual(row["commit_hash"], hp.commit_of(d.key))
        self.assertNotIn(d.code(), json.dumps(self.hub.machines()))
        self.refused("person-pending", self.hub.peers, d.who())

    def test_the_secret_is_checked_on_every_request_and_every_refusal_is_the_same(self):
        d = enroll(self.hub, Device("alice"), "alice")
        env = message(self.clock)
        calls = (lambda w: self.hub.peers(w), lambda w: self.hub.fetch(w), lambda w: self.hub.poll(w, 0),
                 lambda w: self.hub.ack(w, [], "taken"), lambda w: self.hub.cancel(w, "x"), lambda w: self.hub.send(w, env),
                 lambda w: self.hub.hello(w, d.payload(self.hub, commit=None)))
        bad = (d.who(key=""), d.who(key="0" * 64), d.who(machine_id="id-nobody"), d.who(machine_id="a~b"), d.who(machine_id=""))
        before = self.snapshot()
        for call in calls[:-1]:
            for who in bad:
                self.assertEqual(self.refused("unauthorized", call, who).status, 401)
        for who in bad:
            self.refused("unauthorized", self.hub.hello, who, d.payload(self.hub, commit=None))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.hub.peers(d.who()), [])

    def test_a_lost_secret_gets_its_own_answer_and_changes_nothing(self):
        d = enroll(self.hub, Device("alice"), "alice")
        lost = Device("alice")
        before = machine_row(self.hub, d)
        e = self.refused("machine-key-lost", self.hub.hello, lost.who(), lost.payload(self.hub))
        self.assertIn("hub 網址", e.message)
        self.refused("machine-key-lost", self.hub.hello, lost.who(), lost.payload(self.hub))
        self.assertEqual(machine_row(self.hub, d), before)
        self.assertEqual(len(self.hub.audit_log(action="machine-key-lost")), 1)
        self.refused("unauthorized", self.hub.hello, lost.who(), lost.payload(self.hub, commit=hp.commit_of(d.key)))
        self.refused("unauthorized", self.hub.hello, lost.who(key=d.who().machine_key), lost.payload(self.hub))
        self.refused("unauthorized", self.hub.peers, lost.who())
        other = Device("bob", machine_id=d.machine_id)
        self.refused("unauthorized", self.hub.hello, other.who(), other.payload(self.hub, commit=None))

    def test_the_database_itself_refuses_a_person_machine_without_a_commit(self):
        import sqlite3
        with self.assertRaises(sqlite3.IntegrityError):
            self.hub.db.execute("INSERT INTO machines(client_id,machine_id,name,state,kind) VALUES('x','y','z','pending','person')")

    def test_pending_limits(self):
        for i in range(3):
            Device("alice", f"m{i}").hello(self.hub)
        d = Device("alice", "m3")
        self.refused("rate-limited", d.hello, self.hub)
        for name in ("bob", "carol", "dan", "erin"):
            Device(name).hello(self.hub)
        self.refused("rate-limited", Device("frank").hello, self.hub)

    def test_a_pending_strangers_name_does_not_collide_with_the_owners(self):
        self.hub.hello(principal("laptop"), hello_payload("laptop"))
        self.assertEqual(Device("alice").hello(self.hub)["state"], "person-pending")
        self.assertEqual(Device("bob").hello(self.hub)["state"], "person-pending")


class ConsentTest(Case):
    def test_table_of_consent_conditions(self):
        d = Device("alice")
        before = self.snapshot()
        e = self.refused("consent-required", d.hello, self.hub, consent=False)
        self.assertEqual(e.extra["notice_text"], hp.default_notice())
        self.assertEqual(e.extra["notice_id"], hp.notice_id(e.extra["notice_text"]))
        self.assertEqual(e.extra["notice_label"], "default-1")
        self.refused("consent-mismatch", self.hub.hello, d.who(), d.payload(self.hub, consent={"notice": "0" * 64}))
        self.assertEqual(self.snapshot()[:2], before[:2])
        d.hello(self.hub)
        row = person_row(self.hub, d)
        self.assertEqual((row["notice_label"], row["notice_at"], row["notice_ok"]), ("default-1", hp.iso(self.clock()), True))
        self.assertEqual(machine_row(self.hub, d)["notice_id"], d.shown)
        self.assertTrue(self.hub.audit_log(action="consent-accepted"))
        d.hello(self.hub, consent=False)  # an existing machine, the person current: nothing more needed
        self.refused("consent-mismatch", self.hub.hello, d.who(), d.payload(self.hub, consent={"notice": "0" * 64}))
        self.refused("consent-required", Device("alice", "desktop").hello, self.hub, consent=False)  # every new machine shows it

    def new_version(self, label, text, edit=False):
        path = Path(tempfile.mkdtemp()) / "notice.txt"
        path.write_text(text, encoding="utf-8")
        return self.hub.set_notice(str(path), label, edit=edit), path

    def test_a_declared_new_version_stops_every_person_machine_until_agreed_again(self):
        d = enroll(self.hub, Device("alice"), "alice")
        self.hub.hello(principal("laptop"), hello_payload("laptop"))
        self.hub.approve("self/laptop")
        self.new_version("v2", "new words\n")
        self.assertTrue(self.hub.audit_log(action="notice-changed"))
        before = self.snapshot()
        self.refused("unauthorized", self.hub.peers, d.who(key="0" * 64))  # no secret: not even told about the notice
        self.refused("unauthorized", self.hub.hello, d.who(key="0" * 64), d.payload(self.hub, commit=None))
        self.assertEqual(self.snapshot(), before)
        for call in (lambda: self.hub.peers(d.who()), lambda: self.hub.fetch(d.who()), lambda: self.hub.cancel(d.who(), "x")):
            self.refused("consent-required", call)
        e = self.refused("consent-required", d.hello, self.hub, consent=False)
        self.assertEqual(e.extra["notice_text"], "new words\n")
        self.assertEqual(d.hello(self.hub)["state"], "active")
        self.assertTrue(self.hub.audit_log(action="consent-renewed"))
        self.assertEqual(self.hub.peers(d.who()), [])
        self.assertEqual(self.hub.peers(principal("laptop")), [])  # the old way is never asked

    def test_edits_need_the_flag_and_keep_consent(self):
        _, path = self.new_version("v1", "worbs\n")
        d = enroll(self.hub, Device("alice"), "alice")
        path.write_text("words\n", encoding="utf-8")
        warnings = self.hub.set_notice(str(path), "v1")
        self.assertTrue(warnings)
        self.assertEqual(self.hub.current_notice()["text"], "worbs\n")
        self.assertTrue(self.hub.audit_log(action="notice-edit-ignored"))
        self.assertTrue(self.hub.notice_warning())
        self.assertEqual(self.hub.set_notice(str(path), "v1", edit=True), [])
        self.assertEqual(self.hub.current_notice()["text"], "words\n")
        self.assertFalse(self.hub.notice_warning())
        self.assertTrue(self.hub.audit_log(action="notice-edited"))
        self.assertEqual(self.hub.peers(d.who()), [])
        self.assertEqual(self.hub.db.execute("SELECT COUNT(*) FROM notices").fetchone()[0], 3)  # default, v1, v1 edited

    def test_a_file_that_cannot_be_used_never_falls_back_to_the_default(self):
        _, path = self.new_version("v1", "words\n")
        for content in (None, "a\tb\n"):
            if content is None:
                os.unlink(path)
            else:
                path.write_text(content)
            self.assertTrue(self.hub.set_notice(str(path), "v2"))
            self.assertEqual(self.hub.current_notice()["label"], "v1")
        hub, _, _ = new_hub(self.clock)
        self.addCleanup(hub.close)
        hub.set_public_origin(PUBLIC)
        self.assertTrue(hub.set_notice(str(path) + ".gone", "v1"))
        d = Device("alice")
        self.refused("notice-unavailable", hub.hello, d.who(), d.payload(hub, consent=False))
        self.assertEqual(hub.hello(principal("laptop"), hello_payload("laptop"))["state"], "pending")


class ApproveTest(Case):
    def test_person_then_machine(self):
        d = Device("alice")
        pcode = d.hello(self.hub)["pcode"]
        ref = person_row(self.hub, d)["ref"]
        self.assertEqual(person_row(self.hub, d)["pcode"], pcode)
        self.refused("bad-request", self.hub.approve_person, f"#{ref}", "000000", "alice")
        self.refused("bad-request", lambda: self.hub.approve(f"#{machine_row(self.hub, d)['ref']}", code=d.code()))  # person first
        self.hub.approve_person(f"#{ref}", pcode, "alice", note="met\x1b in person")
        row = person_row(self.hub, d)
        self.assertEqual((row["state"], row["handle"], row["pcode"]), ("active", "alice", None))
        self.assertRegex(row["owner"], r"^o-[0-9a-z]{6}$")
        m = machine_row(self.hub, d)
        self.assertEqual((m["state"], m["owner"]), ("pending", row["owner"]))
        self.assertNotIn("\x1b", self.hub.audit_log(action="person-approved")[0]["detail"])
        self.refused("bad-request", self.hub.approve, f"#{m['ref']}")  # core itself wants the code
        self.refused("bad-request", lambda: self.hub.approve(f"#{m['ref']}", code=d.code()[:6]))
        audit = self.hub.audit_log(action="code-mismatch")[0]
        self.assertNotIn(d.code()[:4], audit["detail"] + audit["subject"])
        self.hub.approve(f"#{m['ref']}", code=d.code().lower())
        answer = d.hello(self.hub)
        self.assertEqual((answer["state"], answer["owner"]), ("active", row["owner"]))

    def test_first_machine_with_a_wrong_code_changes_nothing(self):
        d = Device("alice")
        pcode = d.hello(self.hub)["pcode"]
        p, m = person_row(self.hub, d)["ref"], machine_row(self.hub, d)["ref"]
        before = self.snapshot()[:2]
        self.refused("bad-request", self.hub.approve_person, f"#{p}", pcode, "alice", first_machine=f"#{m}",
                     machine_code="0000-0000-0000-0000")
        self.assertEqual(self.snapshot()[:2], before)
        self.refused("bad-request", self.hub.approve_person, f"#{p}", pcode, "alice", first_machine=f"#{m}")
        self.refused("bad-request", self.hub.approve_person, f"#{p}", pcode, "alice", first_machine="laptop", machine_code=d.code())
        self.assertEqual(self.snapshot()[:2], before)

    def test_a_relay_makes_the_two_codes_differ(self):
        d = Device("alice", origin="https://evil.example.com")  # hello relayed verbatim to the real hub
        d.hello(self.hub)
        ref = machine_row(self.hub, d)["ref"]
        self.assertNotEqual(d.code(), self.hub.expected_code(f"#{ref}"))

    def test_a_notice_the_user_never_saw_makes_the_codes_differ(self):
        d = Device("alice")
        d.hello(self.hub)
        ref = machine_row(self.hub, d)["ref"]
        self.assertEqual(d.code(), self.hub.expected_code(f"#{ref}"))
        d.shown = ""
        self.assertNotEqual(d.code(), self.hub.expected_code(f"#{ref}"))

    def test_without_current_consent_a_person_is_not_approved(self):
        d = Device("alice")
        pcode = d.hello(self.hub)["pcode"]
        ref = person_row(self.hub, d)["ref"]
        path = Path(tempfile.mkdtemp()) / "n.txt"
        path.write_text("v2\n")
        self.hub.set_notice(str(path), "v2")
        os.unlink(path)  # approving reads the database, not the file
        self.assertFalse(person_row(self.hub, d)["notice_ok"])
        self.refused("bad-request", self.hub.approve_person, f"#{ref}", pcode, "alice")
        d.hello(self.hub)
        self.hub.approve_person(f"#{ref}", pcode, "alice")

    def test_handles_are_unique_and_never_released(self):
        enroll(self.hub, Device("alice"), "alice")
        self.hub.revoke_person("alice")
        d = Device("bob")
        pcode = d.hello(self.hub)["pcode"]
        self.refused("bad-request", self.hub.approve_person, f"#{person_row(self.hub, d)['ref']}", pcode, "alice")
        a = Device("alice")
        ref = next(p["ref"] for p in self.hub.people() if p["handle"] == "alice")
        pcode = next(p for p in self.hub.people() if p["handle"] == "alice")
        self.assertEqual(pcode["state"], "revoked")
        self.refused("revoked", a.hello, self.hub)
        code = self.hub._pcode(a.sub)
        self.hub.approve_person(f"#{ref}", code, None)
        self.assertEqual(a.hello(self.hub)["state"], "pending")

    def test_joining_an_owner_needs_confirming_and_clashing_names_stop_it(self):
        self.hub.hello(principal("laptop"), hello_payload("laptop"))
        self.hub.approve("laptop")
        d = Device("alice")
        pcode = d.hello(self.hub)["pcode"]
        ref = f"#{person_row(self.hub, d)['ref']}"
        self.refused("bad-request", self.hub.approve_person, ref, pcode, "alice", join_owner="self")
        self.refused("bad-request", self.hub.approve_person, ref, pcode, "alice", join_owner="o-nobody", confirm_join=True)
        before = self.snapshot()[:2]
        self.refused("name-taken", self.hub.approve_person, ref, pcode, "alice", join_owner="self", confirm_join=True)
        self.assertEqual(self.snapshot()[:2], before)
        d.name = "notebook"
        d.hello(self.hub)
        self.hub.approve_person(ref, pcode, "alice", join_owner="self", confirm_join=True)
        self.assertTrue(self.hub.audit_log(action="owner-joined"))


class RevokeTest(Case):
    def test_a_revoked_machine_can_register_again_as_a_new_pending_row(self):
        d = enroll(self.hub, Device("alice"), "alice")
        old = machine_row(self.hub, d)["ref"]
        self.hub.revoke(f"#{old}")
        self.refused("unauthorized", self.hub.peers, d.who())
        self.assertEqual(d.hello(self.hub)["state"], "pending")
        self.assertGreater(machine_row(self.hub, d)["ref"], old)

    def test_revoking_a_person_stops_every_machine_and_ends_a_waiting_poll(self):
        d = enroll(self.hub, Device("alice"), "alice")
        d2 = Device("alice", "desktop")
        d2.hello(self.hub)
        self.hub.approve(f"#{machine_row(self.hub, d2)['ref']}", code=d2.code())
        out = []

        def wait():
            try:
                self.hub.poll(d.who(), 10)
            except hp.ProtoError as e:
                out.append(e.code)
        t = threading.Thread(target=wait)
        t.start()
        time.sleep(0.2)
        start = time.monotonic()
        self.hub.revoke_person("alice", reason="left")
        t.join(5)
        self.assertLess(time.monotonic() - start, 1.5)
        self.assertEqual(out, ["revoked"])
        for device in (d, d2):
            self.refused("revoked", self.hub.peers, device.who())
            self.refused("revoked", device.hello, self.hub)


class IsolationTest(Case):
    def setUp(self):
        super().setUp()
        self.a1 = enroll(self.hub, Device("alice", "laptop"), "alice")
        self.b1 = enroll(self.hub, Device("bob", "laptop"), "bob")
        self.a2, self.b2 = Device("alice", "desktop"), Device("bob", "desktop")
        for d in (self.a2, self.b2):
            d.hello(self.hub)
            self.hub.approve(f"#{machine_row(self.hub, d)['ref']}", code=d.code())
            d.hello(self.hub)

    def msg(self, sender, target, **kw):
        return hp.sign(
            hp.new_envelope("message", target.machine_id, "proj-a", "hi", now=self.clock(), **kw), {"k": b"k" * 32}, "k",
            sender.machine_id)

    def error(self, fn, *args):
        try:
            return fn(*args)
        except hp.ProtoError as e:
            return (e.code, e.detail, e.status)

    def test_peers_and_send_stay_inside_an_owner(self):
        self.assertEqual([p["machine_id"] for p in self.hub.peers(self.a1.who())], [self.a2.machine_id])
        self.hub.send(self.a1.who(), self.msg(self.a1, self.a2))
        nobody = Device("zed")
        self.assertEqual(self.error(self.hub.send, self.a1.who(), self.msg(self.a1, self.b1)),
                         self.error(self.hub.send, self.a1.who(), self.msg(self.a1, nobody)))

    def test_another_owners_envelope_id_cannot_be_probed(self):
        env = self.msg(self.b1, self.b2)
        self.hub.send(self.b1.who(), env)
        probe = self.msg(self.a1, self.a2)
        probe["id"] = env["id"]
        unknown = self.error(self.hub.send, self.a1.who(), self.msg(self.a1, Device("zed")))
        self.assertEqual(self.error(self.hub.send, self.a1.who(), probe), unknown)
        old = self.msg(self.a1, self.a2)
        self.clock.advance(days=8)
        self.b1.hello(self.hub)
        with_known_id = dict(old, id=env["id"])
        self.assertEqual(self.error(self.hub.send, self.a1.who(), with_known_id), self.error(self.hub.send, self.a1.who(), old))

    def test_an_integrity_error_is_the_same_answer_not_a_500(self):
        import sqlite3
        db = self.hub.db

        class Raising:
            def __getattr__(self, name):
                return getattr(db, name)

            def execute(self, sql, *a):
                if sql.startswith("INSERT INTO envelopes"):
                    raise sqlite3.IntegrityError("unique")
                return db.execute(sql, *a)
        self.hub.db = Raising()
        try:
            self.assertEqual(self.error(self.hub.send, self.a1.who(), self.msg(self.a1, self.a2))[0], "unknown-target")
        finally:
            self.hub.db = db

    def test_ack_cancel_fetch_and_receipts(self):
        env = self.msg(self.b1, self.b2)
        self.hub.send(self.b1.who(), env)
        self.assertEqual(self.hub.fetch(self.a1.who()), [])
        self.assertEqual(self.hub.ack(self.a2.who(), [env["id"]], "taken"), self.hub.ack(self.a2.who(), ["nope"], "taken"))
        self.assertEqual(self.error(self.hub.cancel, self.a1.who(), env["id"]), self.error(self.hub.cancel, self.a1.who(), "nope"))
        self.assertEqual(len(self.hub.fetch(self.b2.who())), 1)
        self.hub.ack(self.b2.who(), [env["id"]], "taken")
        self.assertEqual([e["kind"] for e in self.hub.fetch(self.b1.who())], ["receipt"])
        self.assertEqual(self.hub.fetch(self.a1.who()), [])

    def test_addressing_wants_the_owner_when_names_repeat(self):
        before = self.snapshot()[:2]
        e = self.refused("bad-request", self.hub.revoke, "laptop")
        self.assertIn("#", e.detail)
        self.assertEqual(self.snapshot()[:2], before)
        owner = person_row(self.hub, self.a1)["owner"]
        self.hub.revoke(f"{owner}/laptop")
        self.refused("revoked", lambda: self.hub.approve(f"{owner}/laptop", code="x"))
        self.hub.revoke(f"{person_row(self.hub, self.b1)['owner']}/laptop")
        self.refused("bad-request", self.hub.revoke, "laptop")  # two revoked ones, in two owners
        self.assertEqual({k[1] for k in self.hub.skews()} - {"desktop"}, set())

    def test_owner_limits(self):
        self.hub.limits.daily_messages = 1
        self.hub.limits.owner_factor = 1
        self.hub.send(self.a1.who(), self.msg(self.a1, self.a2))
        self.refused("rate-limited", self.hub.send, self.a2.who(), self.msg(self.a2, self.a1))
        self.hub.send(self.b1.who(), self.msg(self.b1, self.b2))
        self.hub.limits.owner_factor, self.hub.limits.daily_messages = 4, 500
        self.hub.limits.owner_mailbox_bytes = 10
        self.refused("mailbox-full", self.hub.send, self.b1.who(), self.msg(self.b1, self.b2))
        self.hub.limits.owner_machines = 2
        self.refused("rate-limited", Device("alice", "third").hello, self.hub)


class SubTest(Case):
    def setUp(self):
        super().setUp()
        self.hub.hello(principal("laptop"), hello_payload("laptop"))
        self.hub.approve("laptop")

    def test_a_different_sub_passes_and_is_written_down_once_an_hour(self):
        other = Principal("client-laptop", "sub-other")
        for _ in range(3):
            self.hub.peers(other)
        [line] = self.hub.audit_log(action="sub-mismatch")
        self.assertNotIn("sub-other", line["detail"])
        self.assertEqual(self.hub.event_counts("2000-01-01")["sub-mismatch"], 1)

    def test_a_missing_sub_is_bound_by_the_first_request(self):
        self.hub.db.execute("UPDATE machines SET sub=''")
        self.hub.peers(principal("laptop"))
        self.assertEqual(self.hub.machines()[0]["sub"], "sub-laptop")
        self.assertTrue(self.hub.audit_log(action="sub-bound"))

    def test_a_persons_sub_on_a_machine_client_is_refused(self):
        d = Device("alice")
        d.hello(self.hub)
        stolen = Principal("client-laptop", d.sub)
        for _ in range(2):
            self.refused("unauthorized", self.hub.peers, stolen)
        self.assertEqual(self.hub.event_counts("2000-01-01")["sub-is-person"], 1)
        self.hub.approve_person(f"#{person_row(self.hub, d)['ref']}", self.hub._pcode(d.sub), "alice")
        self.refused("unauthorized", self.hub.peers, stolen)
        self.hub.revoke_person("alice")
        self.refused("unauthorized", self.hub.peers, stolen)
        self.hub.peers(principal("laptop"))


class WritesTest(Case):
    def test_last_seen_is_written_at_most_every_30_seconds(self):
        self.hub.hello(principal("laptop"), hello_payload("laptop"))
        self.hub.approve("laptop")
        changes = self.hub.db.total_changes
        for _ in range(20):
            self.clock.advance(seconds=1)
            self.hub.fetch(principal("laptop"))
        self.assertLessEqual(self.hub.db.total_changes - changes, 1)
        self.clock.advance(seconds=31)
        self.hub.fetch(principal("laptop"))
        self.assertEqual(self.hub.machines()[0]["last_seen"], hp.iso(self.clock()))


if __name__ == "__main__":
    unittest.main()
