"""Channel envelopes at the hub: who may send what to whom, what the other person is handed, and the limits."""
import json
import unittest
from datetime import timedelta, timezone

from sampan import hubproto as hp
from tests.channel_helpers import binding, channel_hub, fetch, hello, message, receipt, reply, seats, send
from tests.hub_person import Device, enroll

ALLOWED = {"v", "id", "kind", "to", "channel", "from", "in_reply_to", "ref", "created", "expires", "body", "body_len", "stamp",
           "attempt", "status", "reason", "phase"}


def refused(hub, device, env):
    try:
        send(hub, device, env)
    except hp.ProtoError as e:
        return e.code, e.message
    return None


class Case(unittest.TestCase):
    def setUp(self):
        self.hub, self.clock, self.alice, self.bob = channel_hub(self, join=True)

    def owner(self, device):
        return next(m["owner"] for m in self.hub.machines() if m["machine_id"] == device.machine_id)

    def second_machine(self, who, name="desktop"):
        other = Device(who, name)
        other.hello(self.hub)
        ref = next(m["ref"] for m in self.hub.machines() if m["machine_id"] == other.machine_id)
        self.hub.approve(f"#{ref}", code=other.code())
        other.hello(self.hub)
        return other

    def deliver(self, **kw):
        env = message(self.clock, **kw)
        send(self.hub, self.alice, env)
        (got,) = fetch(self.hub, self.bob)
        return env, got

    def ack(self, device, env, result="taken", reason=""):
        return self.hub.ack(device.who(), [env["id"]], result, reason)

    def assert_nothing_of(self, device, env):
        text = json.dumps(env)
        for secret in (device.machine_id, device.sub, self.owner(device), '"sid-a"' if device is self.alice else '"sid-b"'):
            self.assertNotIn(secret, text)


class RoundTripTest(Case):
    def test_message_receipt_reply(self):
        sent, got = self.deliver()
        self.assertLessEqual(set(got), ALLOWED)
        self.assertEqual((got["channel"], got["from"], got["to"], got["body"], got["stamp"]),
                         ("team", {"person": "alice", "session": "web"}, {"machine": self.bob.machine_id, "session": "sid-b"},
                          "hello", {"hub": False}))
        self.assert_nothing_of(self.alice, got)
        self.ack(self.bob, sent)
        (taken,) = fetch(self.hub, self.alice)
        self.assertEqual((taken["kind"], taken["phase"], taken["ref"], taken["stamp"], taken["from"]),
                         ("receipt", "taken", sent["id"], {"hub": True}, {"person": "bob", "session": "api"}))
        self.assert_nothing_of(self.bob, taken)
        self.assertEqual(taken["to"], {"machine": self.alice.machine_id, "session": "sid-a"})
        self.ack(self.alice, taken)
        send(self.hub, self.bob, receipt(self.clock, sent["id"]))
        send(self.hub, self.bob, reply(self.clock, sent["id"], "on it"))
        got = fetch(self.hub, self.alice)
        self.assertEqual([(e["kind"], e["from"]["person"], e.get("body")) for e in got],
                         [("receipt", "bob", ""), ("reply", "bob", "on it")])
        for e in got:
            self.assertLessEqual(set(e), ALLOWED)
            self.assert_nothing_of(self.bob, e)

    def test_the_same_envelope_again_gets_the_same_answer(self):
        env = message(self.clock)
        first = send(self.hub, self.alice, env)
        again = send(self.hub, self.alice, env)
        self.assertEqual((again["duplicate"], again["accepted_at"]), (True, first["accepted_at"]))
        self.assertIsNotNone(refused(self.hub, self.alice, dict(env, body="changed", body_len=7)))

    def test_times_are_kept_in_one_spelling_so_an_offset_cannot_stretch_the_life(self):
        env = message(self.clock)
        east = timezone(timedelta(hours=14))
        for key in ("created", "expires"):
            env[key] = hp.parse_time(env[key]).astimezone(east).isoformat()
        send(self.hub, self.alice, env)
        self.clock.advance(hours=48, seconds=1)
        hello(self.hub, self.bob, [binding("sid-b", "api")])
        self.assertEqual(fetch(self.hub, self.bob), [])

    def test_the_client_cannot_name_itself(self):
        env = dict(message(self.clock), from_session="local-name", stamp={"hub": True})
        send(self.hub, self.alice, env)
        (got,) = fetch(self.hub, self.bob)
        self.assertNotIn("local-name", json.dumps(got))
        self.assertEqual(got["stamp"], {"hub": False})

    def test_to_the_person_alone_goes_to_the_primary_session(self):
        hello(self.hub, self.bob, [binding("sid-b", "api"), binding("sid-c", "docs", primary="2026-11-21T12:00:00Z")])
        send(self.hub, self.alice, message(self.clock, session=""))
        (got,) = fetch(self.hub, self.bob)
        self.assertEqual(got["to"]["session"], "sid-c")


class RefusalTest(Case):
    def test_every_refusal_reads_the_same(self):
        carol = enroll(self.hub, Device("carol"), "carol")
        same = {
            "no channel": refused(self.hub, self.alice, message(self.clock, channel="nope")),
            "not a member": refused(self.hub, carol, message(self.clock)),
            "target not a member": refused(self.hub, self.alice, message(self.clock, person="carol")),
            "no such person": refused(self.hub, self.alice, message(self.clock, person="dave")),
            "not joined": refused(self.hub, self.alice, message(self.clock, session="docs")),
            "sender not joined": refused(self.hub, self.alice, message(self.clock, from_session_id="sid-x")),
        }
        self.hub.channel_pause("team", True)
        same["paused, not a member"] = refused(self.hub, carol, message(self.clock))
        self.hub.channel_pause("team", False)
        self.hub.revoke_person("bob")
        same["revoked"] = refused(self.hub, self.alice, message(self.clock))
        self.assertEqual(len(set(same.values())), 1, same)
        self.assertEqual(same["revoked"][0], "unknown-target")

    def test_a_member_is_told_the_channel_is_paused(self):
        self.hub.channel_pause("team", True)
        self.assertEqual(refused(self.hub, self.alice, message(self.clock))[0], "channel-paused")

    def test_never_to_yourself(self):
        other = self.second_machine("alice")
        hello(self.hub, other, [binding("sid-a2", "other")])
        self.assertEqual(refused(self.hub, self.alice, message(self.clock, person="alice", session="other"))[0], "unknown-target")

    def test_only_the_receiving_machine_answers_once(self):
        sent, _ = self.deliver()
        other = self.second_machine("bob")
        hello(self.hub, other, [binding("sid-c", "docs")])
        self.assertEqual(refused(self.hub, other, reply(self.clock, sent["id"]))[0], "unknown-target")
        self.assertEqual(refused(self.hub, self.alice, reply(self.clock, sent["id"]))[0], "unknown-target")
        self.ack(self.bob, sent)
        first = reply(self.clock, sent["id"])
        send(self.hub, self.bob, first)
        self.assertTrue(send(self.hub, self.bob, first)["duplicate"])
        self.assertEqual(refused(self.hub, self.bob, reply(self.clock, sent["id"], "again"))[0], "bad-envelope")
        send(self.hub, self.bob, receipt(self.clock, sent["id"]))
        self.assertEqual(refused(self.hub, self.bob, receipt(self.clock, sent["id"]))[0], "bad-envelope")

    def test_a_message_not_handed_out_cannot_be_answered(self):
        env = message(self.clock)
        send(self.hub, self.alice, env)
        self.assertEqual(refused(self.hub, self.bob, reply(self.clock, env["id"]))[0], "unknown-target")


class PauseRemoveTest(Case):
    def test_paused_messages_wait_and_replies_go_on(self):
        sent, _ = self.deliver()
        self.ack(self.bob, sent)
        second = message(self.clock)
        send(self.hub, self.alice, second)
        self.hub.channel_pause("team", True)
        self.assertEqual(fetch(self.hub, self.bob), [])
        send(self.hub, self.bob, reply(self.clock, sent["id"]))
        self.assertIn("reply", [e["kind"] for e in fetch(self.hub, self.alice)])
        self.hub.channel_pause("team", False)
        self.assertEqual([e["id"] for e in fetch(self.hub, self.bob)], [second["id"]])

    def test_removing_the_receiver_drops_what_waits_and_tells_the_sender(self):
        env = message(self.clock)
        send(self.hub, self.alice, env)
        self.hub.channel_remove("team", "bob")
        self.assertEqual(fetch(self.hub, self.bob), [])
        (told,) = fetch(self.hub, self.alice)
        self.assertEqual((told["phase"], told["reason"], told["ref"]), ("rejected", "not-joined", env["id"]))

    def test_removing_the_sender_drops_what_waits_and_replies_are_refused(self):
        sent, _ = self.deliver()
        self.ack(self.bob, sent)
        second = message(self.clock)
        send(self.hub, self.alice, second)
        self.hub.channel_remove("team", "alice")
        # only that the one already handed over no longer stands; the one still waiting is never delivered
        self.assertEqual([(e["kind"], e["ref"], e["body"]) for e in fetch(self.hub, self.bob)], [("receipt", sent["id"], "")])
        self.assertEqual(fetch(self.hub, self.alice), [])
        self.assertEqual(refused(self.hub, self.bob, reply(self.clock, sent["id"]))[0], "unknown-target")

    def test_revoking_the_receiving_machine_tells_the_sender_in_a_code_and_takes_no_more_answers(self):
        sent, _ = self.deliver()
        self.ack(self.bob, sent)
        second = message(self.clock)
        send(self.hub, self.alice, second)
        ref = next(m["ref"] for m in self.hub.machines() if m["machine_id"] == self.bob.machine_id)
        fetch(self.hub, self.alice)
        self.hub.revoke(f"#{ref}")
        told = fetch(self.hub, self.alice)
        self.assertEqual(sorted((e["ref"], e["phase"], e["reason"]) for e in told),
                         sorted([(second["id"], "rejected", "other"), (sent["id"], "rejected", "not-joined")]))

    def again(self, handle):
        """Out of the channel, back in, and the same session joined again."""
        self.hub.channel_remove("team", handle)
        self.hub.channel_add("team", handle)
        device, entry = (self.bob, binding("sid-b", "api")) if handle == "bob" else (self.alice, binding("sid-a", "web"))
        hello(self.hub, device, [entry])

    def test_what_was_taken_before_a_removal_is_never_answered_after_it(self):
        for handle in ("bob", "alice"):  # the receiver, then the sender
            with self.subTest(removed=handle):
                self.setUp()
                sent, _ = self.deliver()
                self.ack(self.bob, sent)
                fetch(self.hub, self.alice)  # the "taken" receipt
                self.again(handle)
                self.assertEqual(refused(self.hub, self.bob, reply(self.clock, sent["id"]))[0], "unknown-target")
                self.assertEqual(refused(self.hub, self.bob, receipt(self.clock, sent["id"]))[0], "unknown-target")
                told = [(e["ref"], e["phase"], e["reason"]) for e in fetch(self.hub, self.alice)]
                self.assertEqual(told, [(sent["id"], "rejected", "not-joined")] if handle == "bob" else [])

    def test_a_reply_already_in_the_senders_hands_is_not_taken_back(self):
        sent, _ = self.deliver()
        self.ack(self.bob, sent)
        fetch(self.hub, self.alice)
        send(self.hub, self.bob, reply(self.clock, sent["id"]))
        got = fetch(self.hub, self.alice)
        self.hub.ack(self.alice.who(), [e["id"] for e in got], "taken", "")
        self.hub.channel_remove("team", "bob")
        self.assertEqual(fetch(self.hub, self.alice), [])

    def test_the_receiver_is_told_when_the_sender_of_what_it_holds_is_out(self):
        def removed():
            self.again("alice")

        def revoked():
            self.hub.revoke(f"#{next(m['ref'] for m in self.hub.machines() if m['machine_id'] == self.alice.machine_id)}")
        for gone in (removed, revoked):
            for acked in (True, False):
                with self.subTest(gone=gone.__name__, acked=acked):
                    self.setUp()
                    sent, _ = self.deliver()
                    if acked:
                        self.ack(self.bob, sent)
                    gone()
                    told = [(e["ref"], e["phase"], e["reason"], e["from"]["person"], e["stamp"]["hub"])
                            for e in fetch(self.hub, self.bob)]
                    self.assertEqual(told, [(sent["id"], "rejected", "not-joined", "alice", True)])

    def test_the_hubs_word_to_who_stays_survives_another_removal(self):
        sent, _ = self.deliver()
        self.ack(self.bob, sent)
        fetch(self.hub, self.alice)
        self.again("alice")  # bob has not fetched the withdrawal yet
        self.hub.channel_remove("team", "alice")
        self.assertEqual([(e["ref"], e["phase"]) for e in fetch(self.hub, self.bob)], [(sent["id"], "rejected")])
        self.setUp()
        env = message(self.clock)
        send(self.hub, self.alice, env)
        self.again("bob")  # alice has not fetched the failure yet
        self.hub.channel_remove("team", "bob")
        self.assertEqual([(e["ref"], e["phase"]) for e in fetch(self.hub, self.alice)], [(env["id"], "rejected")])

    def test_a_revoked_machine_signing_in_again_answers_nothing_from_before(self):
        for who in ("bob", "alice"):  # the receiving machine, then the sending one
            with self.subTest(revoked=who):
                self.setUp()
                sent, _ = self.deliver()
                self.ack(self.bob, sent)
                device = getattr(self, who)
                old = seats(self.hub, device)["team"]
                self.hub.revoke(f"#{next(m['ref'] for m in self.hub.machines() if m['machine_id'] == device.machine_id)}")
                device.hello(self.hub)  # the same machine id, a new registration
                ref = next(m["ref"] for m in self.hub.machines() if m["machine_id"] == device.machine_id)
                self.hub.approve(f"#{ref}", code=device.code())
                entry = binding("sid-b", "api") if who == "bob" else binding("sid-a", "web")
                hello(self.hub, device, [dict(entry, seat=old)])  # it did not hear it was revoked
                self.assertEqual([c["bound"] for c in self.hub.directory(device.who())["channels"]], [[]])
                self.assertNotEqual(seats(self.hub, device)["team"], old)
                hello(self.hub, device, [entry])
                self.assertEqual(refused(self.hub, self.bob, reply(self.clock, sent["id"]))[0], "unknown-target")

    def test_reasons_are_codes(self):
        sent, _ = self.deliver()
        self.ack(self.bob, sent, "rejected", "proj-secret 沒在執行")
        (told,) = fetch(self.hub, self.alice)
        self.assertEqual(told["reason"], "other")
        self.assertNotIn("proj-secret", json.dumps([dict(r) for r in self.hub.db.execute("SELECT * FROM envelopes")]))

    def test_expiry_is_48_hours_and_says_so(self):
        send(self.hub, self.alice, message(self.clock))
        self.clock.advance(hours=48, seconds=1)
        hello(self.hub, self.alice, [binding("sid-a", "web")])
        self.hub.tick()
        (told,) = fetch(self.hub, self.alice)
        self.assertEqual((told["phase"], told["reason"]), ("expired", "expired"))

    def test_a_client_that_says_nothing_of_channels_is_handed_none(self):
        send(self.hub, self.alice, message(self.clock))
        hello(self.hub, self.bob, features=None)
        self.assertEqual(fetch(self.hub, self.bob), [])

    def test_the_sender_may_take_back_what_waits(self):
        env = message(self.clock)
        send(self.hub, self.alice, env)
        with self.assertRaises(hp.ProtoError):
            self.hub.cancel(self.bob.who(), env["id"])
        self.assertTrue(self.hub.cancel(self.alice.who(), env["id"])["cancelled"])
        self.assertEqual(fetch(self.hub, self.bob), [])


class LimitTest(Case):
    def flood(self, n, take=True, sender=None, **kw):
        sender = sender or self.alice
        to = self.bob if sender is self.alice else self.alice
        for _ in range(n):
            env = message(self.clock, **kw)
            send(self.hub, sender, env)
            if take:
                for got in fetch(self.hub, to):
                    self.ack(to, got)

    def limits_noted(self):
        return [a["detail"] for a in self.hub.audit_log(500) if a["action"] == "limit"]

    def assert_limited(self, what, sender=None, **kw):
        got = refused(self.hub, sender or self.alice, message(self.clock, **kw))
        self.assertEqual(got[0], "channel-limit", got)
        self.assertIn(what, self.limits_noted())

    def test_thirty_an_hour_and_replies_do_not_count(self):
        self.flood(30)
        self.assert_limited("channel-hourly")
        self.flood(1, sender=self.bob, person="alice", session="web", from_session_id="sid-b")  # bob has his own thirty
        self.clock.advance(hours=1, seconds=1)
        hello(self.hub, self.alice, [binding("sid-a", "web")])
        send(self.hub, self.alice, message(self.clock))

    def test_a_hundred_a_day_and_two_hundred_for_the_channel(self):
        def hours(sender, rounds, **kw):
            for _ in range(rounds):
                self.clock.advance(hours=1, seconds=1)
                hello(self.hub, self.alice, [binding("sid-a", "web")])
                hello(self.hub, self.bob, [binding("sid-b", "api")])
                self.flood(25, sender=sender, **kw)
        hours(self.alice, 4)
        self.clock.advance(hours=1, seconds=1)
        hello(self.hub, self.alice, [binding("sid-a", "web")])
        self.assert_limited("channel-daily")
        hours(self.bob, 4, person="alice", session="web", from_session_id="sid-b")
        carol = enroll(self.hub, Device("carol"), "carol")
        self.hub.channel_add("team", "carol")
        hello(self.hub, carol, [binding("sid-k", "cli")])
        hello(self.hub, self.bob, [binding("sid-b", "api")])
        self.assert_limited("channel-total", sender=carol, from_session_id="sid-k")

    def test_twenty_untaken_to_one_person(self):
        self.flood(20, take=False)
        self.assert_limited("channel-untaken")

    def test_the_channel_mailbox_is_apart_from_your_own(self):
        other = self.second_machine("bob")
        for _ in range(100):  # what carol and friends could fill, put there directly: the per-sender limits come first
            self.hub.db.execute("INSERT INTO envelopes(id,kind,owner,to_machine,to_session,created,expires,state,channel,size,hub)"
                                " VALUES(?,'message',?,?,'sid-b',?,?,'queued','team',10,0)",
                                (hp.new_id(), self.owner(self.bob), self.bob.machine_id, hp.iso(self.clock()), hp.iso(self.clock())))
        self.hub.db.commit()
        self.assert_limited("channel-mailbox")
        own = hp.new_envelope("message", self.bob.machine_id, "proj-a", "mine", now=self.clock())
        self.assertFalse(self.hub.send(other.who(), own)["duplicate"])


class OwnPathTest(Case):
    def test_a_plain_envelope_still_never_crosses_owners(self):
        env = hp.new_envelope("message", self.bob.machine_id, "proj-a", "hi", now=self.clock())
        self.assertEqual(refused(self.hub, self.alice, env)[0], "unknown-target")

    def test_a_plain_reply_cannot_point_at_a_channel_message(self):
        sent, _ = self.deliver()
        env = hp.new_envelope("reply", self.alice.machine_id, "x", "hi", now=self.clock(), in_reply_to=sent["id"])
        self.assertEqual(refused(self.hub, self.bob, env)[0], "unknown-target")


if __name__ == "__main__":
    unittest.main()
