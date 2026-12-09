"""0.34.1: changing a channel's charter, and archiving a channel, at the hub."""
import json
import unittest
from unittest import mock

from sampan import hubproto as hp
from tests.channel_helpers import binding, channel_hub, fetch, hello, message, reply, seats, send

OLD, NEW = "be kind\nno secrets", "new rule one\nnew rule two"


def code(fn, *args, **kw):
    try:
        fn(*args, **kw)
    except hp.ProtoError as e:
        return e.code, e.message
    return None


class Base(unittest.TestCase):
    def setUp(self):
        self.hub, self.clock, self.alice, self.bob = channel_hub(self, channel=None)
        self.hub.channel_create("team", OLD)
        self.hub.channel_add("team", "alice")
        self.hub.channel_add("team", "bob")
        hello(self.hub, self.alice, [binding("sid-a", "web")])
        hello(self.hub, self.bob, [binding("sid-b", "api")])

    def state(self, env_id):
        return self.hub.db.execute("SELECT state, reason, body FROM envelopes WHERE id=?", (env_id,)).fetchone()

    def bindings(self, channel="team"):
        return self.hub.db.execute("SELECT COUNT(*) FROM channel_bindings WHERE channel=?", (channel,)).fetchone()[0]

    def member_seats(self, channel="team"):
        return {r["sub_key"]: r["seat"] for r in self.hub.db.execute("SELECT sub_key, seat FROM channel_members WHERE channel=?", (channel,))}

    def members(self, channel="team"):
        return sorted(m["handle"] for m in self.hub.channel_list(all=True)[0]["members"]) if channel == "team" else None

    def audit(self, action=None):
        return [a for a in self.hub.audit_log(500) if action is None or a["action"] == action]

    def three_kinds(self):
        """alice → bob: one taken, one delivered, one queued; bob → alice: one delivered. (ids)"""
        taken = message(self.clock, body="taken one")
        send(self.hub, self.alice, taken)
        fetch(self.hub, self.bob)
        self.hub.ack(self.bob.who(), [taken["id"]], "taken")
        delivered = message(self.clock, body="delivered one")
        send(self.hub, self.alice, delivered)
        fetch(self.hub, self.bob)
        queued = message(self.clock, body="queued one")
        send(self.hub, self.alice, queued)
        back = message(self.clock, person="alice", session="web", from_session_id="sid-b", body="from bob")
        send(self.hub, self.bob, back)
        fetch(self.hub, self.alice)
        return taken["id"], delivered["id"], queued["id"], back["id"]

    def receipts_to(self, device, ref):
        return self.hub.db.execute("SELECT phase, reason FROM envelopes WHERE kind='receipt' AND ref=? AND to_machine=?"
                                   " ORDER BY rowid", (ref, device.machine_id)).fetchall()


class CharterTest(Base):
    def test_the_default_takes_effect_in_one_transaction(self):
        taken, delivered, queued, back = self.three_kinds()
        before = self.member_seats()
        self.assertEqual(self.hub.channel_charter("team", NEW.encode()), {"changed": True, "reconsent": True})
        self.assertEqual(self.bindings(), 0)
        after = self.member_seats()
        self.assertEqual(set(before), set(after))
        self.assertTrue(all(before[k] != after[k] for k in before))
        self.assertEqual(self.members(), ["alice", "bob"])
        for i in (taken, delivered, queued, back):
            self.assertEqual(tuple(self.state(i))[:3], ("rejected", "not-joined", None), i)
        self.assertEqual(self.hub.channel_show("team")["charter"], NEW)
        self.assertEqual([a["action"] for a in self.audit() if a["action"] == "channel-member-removed"], [])

    def test_the_machine_that_was_handed_a_message_is_told_whoever_sent_it(self):
        taken, delivered, queued, back = self.three_kinds()
        self.hub.channel_charter("team", NEW.encode())
        for ref in (taken, delivered):  # alice sent: bob's machine holds them
            self.assertIn(("rejected", "not-joined"), [tuple(r) for r in self.receipts_to(self.bob, ref)], ref)
        self.assertIn(("rejected", "not-joined"), [tuple(r) for r in self.receipts_to(self.alice, back)])  # bob sent: alice's machine holds it
        for ref in (taken, delivered, queued):  # and each sender is told too
            self.assertIn(("rejected", "not-joined"), [tuple(r) for r in self.receipts_to(self.alice, ref)], ref)

    def test_the_receipts_come_after_the_voiding_and_are_not_voided(self):
        taken, delivered, queued, back = self.three_kinds()
        self.hub.channel_charter("team", NEW.encode())
        n = self.hub.db.execute("SELECT COUNT(*) FROM envelopes WHERE kind='receipt' AND channel='team' AND state='rejected'"
                                " AND phase='rejected' AND hub=1").fetchone()[0]
        self.assertEqual(n, 0)  # none of the hub's words is itself voided

    def test_nothing_goes_between_the_old_sessions_before_any_machine_heard(self):
        self.hub.channel_charter("team", NEW.encode())
        self.assertIsNotNone(code(send, self.hub, self.alice, message(self.clock)))  # old session sends: refused
        self.assertIsNotNone(code(send, self.hub, self.bob, message(self.clock, person="alice", session="web", from_session_id="sid-b")))

    def test_a_reply_and_its_receipt_after_the_change_do_not_get_through(self):
        sent = message(self.clock)
        send(self.hub, self.alice, sent)
        (got,) = fetch(self.hub, self.bob)
        self.hub.ack(self.bob.who(), [sent["id"]], "taken")
        self.hub.channel_charter("team", NEW.encode())
        self.assertIsNotNone(code(send, self.hub, self.bob, reply(self.clock, sent["id"], from_session_id="sid-b")))
        self.assertEqual([e for e in fetch(self.hub, self.alice) if e["kind"] == "reply"], [])

    def test_a_taken_message_does_not_leave_its_words(self):
        taken, *_ = self.three_kinds()
        self.hub.channel_charter("team", NEW.encode())
        self.assertIsNone(self.state(taken)["body"])
        text = json.dumps([dict(r) for r in self.hub.db.execute("SELECT * FROM envelopes WHERE channel='team'")])
        self.assertNotIn("taken one", text)
        self.assertNotIn("delivered one", text)

    def test_an_answered_message_is_not_told_to_its_sender_again(self):
        sent = message(self.clock)
        send(self.hub, self.alice, sent)
        fetch(self.hub, self.bob)
        self.hub.ack(self.bob.who(), [sent["id"]], "taken")
        send(self.hub, self.bob, reply(self.clock, sent["id"], from_session_id="sid-b"))
        fetch(self.hub, self.alice)
        (rep,) = [dict(r) for r in self.hub.db.execute("SELECT * FROM envelopes WHERE kind='reply'")]
        self.hub.ack(self.alice.who(), [rep["id"]], "taken")
        self.hub.channel_charter("team", NEW.encode())
        self.assertEqual(self.state(rep["id"])["state"], "taken")  # the reply already in hand stays
        self.assertNotIn(("rejected", "not-joined"), [tuple(r) for r in self.receipts_to(self.alice, sent["id"])])

    def test_a_machine_that_was_away_does_not_bring_the_old_binding_back(self):
        old = seats(self.hub, self.bob)["team"]
        self.hub.channel_charter("team", NEW.encode())
        for _ in range(3):
            hello(self.hub, self.bob, [dict(binding("sid-b", "api"), seat=old)])
        self.assertEqual(self.bindings(), 0)
        lines = [a for a in self.audit("channel-binding-ignored") if "seat-changed" in a["detail"]]
        self.assertEqual(len(lines), 1)  # once for the machine and channel, not each hello
        self.assertEqual(lines[0]["detail"], "seat-changed bob/api")
        hello(self.hub, self.bob, [binding("sid-b", "api")])  # joined again with the new seat: this one stands
        self.assertEqual(self.bindings(), 1)

    def test_a_member_removed_or_a_new_registration_is_not_a_seat_change(self):
        old = seats(self.hub, self.bob)["team"]
        self.hub.channel_remove("team", "bob")
        hello(self.hub, self.bob, [dict(binding("sid-b", "api"), seat=old)])  # not a member: seat None
        self.assertEqual([a for a in self.audit("channel-binding-ignored")], [])
        self.hub.channel_add("team", "bob")  # removed and added: a new seat, that is another matter than a charter
        hello(self.hub, self.bob, [dict(binding("sid-b", "api"), seat=old.partition(".")[0] + ".other-ref")])
        self.assertEqual(len(self.audit("channel-binding-ignored")), 1)  # an earlier seat of a member: said once

    def test_no_reconsent_changes_the_text_only(self):
        taken, delivered, queued, back = self.three_kinds()
        before, bound = self.member_seats(), self.bindings()
        waiting = [tuple(self.state(i))[0] for i in (taken, delivered, queued, back)]
        self.assertEqual(self.hub.channel_charter("team", NEW.encode(), reconsent=False), {"changed": True, "reconsent": False})
        self.assertEqual((self.member_seats(), self.bindings()), (before, bound))
        self.assertEqual([tuple(self.state(i))[0] for i in (taken, delivered, queued, back)], waiting)
        self.assertEqual(self.hub.channel_show("team")["charter"], NEW)
        self.assertIn("reconsent=no", self.audit("channel-charter-changed")[0]["detail"])

    def test_the_same_text_changes_nothing(self):
        before = self.member_seats()
        self.assertEqual(self.hub.channel_charter("team", OLD.encode()), {"changed": False, "reconsent": False})
        self.assertEqual((self.member_seats(), self.bindings(), self.audit("channel-charter-changed")), (before, 2, []))

    def test_what_is_refused_changes_nothing(self):
        before = (self.member_seats(), self.bindings())
        cases = {"too big": b"x" * (hp.NOTICE_MAX + 1), "not utf-8": b"\xff\xfe abc", "cut in a character": "好好".encode()[:-1],
                 "empty": b"", "blank": b" \n\n", "a control char": b"a\x1b[2Jb"}
        for what, raw in cases.items():
            result = code(self.hub.channel_charter, "team", raw)
            self.assertEqual(result and result[0], "bad-request", what)
            self.assertIn("公約", result[1], what)
        self.assertEqual(code(self.hub.channel_charter, "nope", NEW.encode())[0], "not-found")
        self.assertEqual((self.member_seats(), self.bindings(), self.hub.channel_show("team")["charter"]), (*before, OLD))
        self.assertEqual(self.audit("channel-charter-changed"), [])

    def test_a_paused_channel_can_change_its_charter(self):
        self.hub.channel_pause("team", True)
        self.assertTrue(self.hub.channel_charter("team", NEW.encode())["changed"])
        self.assertTrue(self.hub.channel_show("team")["paused"])

    def test_the_audit_trail_has_no_charter_text(self):
        self.hub.channel_charter("team", NEW.encode())
        (line,) = self.audit("channel-charter-changed")
        text = json.dumps([line, *self.audit()])
        for secret in ("new rule", "be kind", "no secrets"):
            self.assertNotIn(secret, text)
        self.assertLessEqual(len(line["detail"]), 200)
        self.assertRegex(line["detail"], r"^old=[0-9a-f]{12} new=[0-9a-f]{12} len=18->25 reconsent=yes$")

    def test_the_fingerprint_is_keyed_with_the_hubs_secret(self):
        import hashlib
        self.hub.channel_charter("team", NEW.encode())
        (line,) = self.audit("channel-charter-changed")
        self.assertNotIn(hashlib.sha256(NEW.encode()).hexdigest()[:12], line["detail"])

    def test_it_is_all_or_nothing(self):
        taken, delivered, queued, back = self.three_kinds()
        before = (self.member_seats(), self.bindings(), [tuple(self.state(i))[0] for i in (taken, delivered, queued, back)])
        with mock.patch.object(type(self.hub), "_fingerprint", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self.hub.channel_charter("team", NEW.encode())
        self.assertEqual((self.member_seats(), self.bindings(), [tuple(self.state(i))[0] for i in (taken, delivered, queued, back)]), before)
        self.assertEqual(self.hub.channel_show("team")["charter"], OLD)

    def test_another_channel_is_left_alone(self):
        self.hub.channel_create("other")
        self.hub.channel_add("other", "bob")
        hello(self.hub, self.bob, [binding("sid-b", "api"), binding("sid-c", "ops", channel="other")])
        other = self.member_seats("other")
        self.hub.channel_charter("team", NEW.encode())
        self.assertEqual((self.member_seats("other"), self.bindings("other")), (other, 1))


class ArchiveTest(Base):
    def test_archive(self):
        taken, delivered, queued, back = self.three_kinds()
        self.assertEqual(self.hub.channel_archive("team"), {"name": "team", "already": False})
        self.assertEqual((self.members(), self.bindings()), ([], 0))
        row = self.hub.channel_list(all=True)[0]
        self.assertEqual((row["paused"], row["archived"]), (True, True))
        for i in (taken, delivered, queued, back):
            self.assertEqual(self.state(i)["state"], "rejected")
        self.assertIsNotNone(code(send, self.hub, self.alice, message(self.clock)))
        self.assertEqual(self.hub.channel_list(), [])
        self.assertEqual(self.hub.channel_list(all=True)[0]["name"], "team")
        self.assertEqual(self.hub.channel_show("team")["charter"], OLD)
        self.assertEqual(self.hub.channel_archive("team"), {"name": "team", "already": True})
        self.assertEqual(len(self.audit("channel-archived")), 1)
        self.assertIsNotNone(self.hub.meta("channel-archived:team"))

    def test_the_name_is_not_used_again_and_nothing_changes_it(self):
        self.hub.channel_archive("team")
        self.assertEqual(code(self.hub.channel_create, "team")[0], "bad-request")
        for call in (lambda: self.hub.channel_add("team", "alice"), lambda: self.hub.channel_pause("team", False),
                     lambda: self.hub.channel_pause("team", True), lambda: self.hub.channel_remove("team", "alice"),
                     lambda: self.hub.channel_charter("team", NEW.encode())):
            result = code(call)
            self.assertEqual(result and result[0], "bad-request")
            self.assertIn("已封存", result[1])

    def test_a_paused_channel_without_members_is_not_archived(self):
        self.hub.channel_remove("team", "alice")
        self.hub.channel_remove("team", "bob")
        self.hub.channel_pause("team", True)
        self.assertFalse(self.hub.channel_list()[0]["archived"])
        self.hub.channel_pause("team", False)
        self.hub.channel_add("team", "alice")
        self.assertEqual(self.members(), ["alice"])

    def test_create_pause_add_as_before(self):
        self.hub.channel_create("fresh")
        self.hub.channel_pause("fresh", True)
        self.hub.channel_add("fresh", "alice")
        (row,) = [c for c in self.hub.channel_list() if c["name"] == "fresh"]
        self.assertEqual((row["paused"], [m["handle"] for m in row["members"]]), (True, ["alice"]))

    def test_a_member_never_sees_an_archived_channel(self):
        self.hub.channel_archive("team")
        self.assertEqual(self.hub.directory(self.alice.who())["channels"], [])


class ShowTest(Base):
    def test_show(self):
        row = self.hub.channel_show("team")
        self.assertEqual(row["charter"], OLD)
        self.assertEqual([(m["handle"], m["sessions"]) for m in row["members"]], [("alice", ["web"]), ("bob", ["api"])])
        self.assertNotIn("seat", json.dumps(row))

    def test_an_unknown_channel_lists_the_known_ones(self):
        result = code(self.hub.channel_show, "nope")
        self.assertEqual(result[0], "not-found")
        self.assertIn("team", result[1])


if __name__ == "__main__":
    unittest.main()
