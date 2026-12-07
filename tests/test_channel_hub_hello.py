"""What a machine says about its joined sessions, and what a member is shown."""
import json
import unittest
from unittest import mock

from sampan.hub import channels
from tests.channel_helpers import binding, channel_hub, hello
from tests.hub_helpers import hello_payload, principal
from tests.hub_person import Device, enroll


class Case(unittest.TestCase):
    def setUp(self):
        self.hub, self.clock, self.alice, self.bob = channel_hub(self)

    def team(self, device):
        (c,) = self.hub.directory(device.who())["channels"]
        return c

    def sessions(self, device, handle):
        return next(m["sessions"] for m in self.team(device)["members"] if m["handle"] == handle)


class HelloTest(Case):
    def test_the_answer_says_who_you_are(self):
        self.assertEqual(hello(self.hub, self.alice)["handle"], "alice")

    def test_a_member_sees_the_public_names(self):
        hello(self.hub, self.bob, [binding("sid-b", "api", status="busy")])
        self.assertEqual(self.sessions(self.alice, "bob"), [{"session": "api", "status": "busy", "primary": True}])
        self.assertEqual(self.team(self.bob)["bound"], ["sid-b"])
        self.assertEqual(self.team(self.alice)["bound"], [])

    def test_only_what_is_in_order_is_kept(self):
        carol = enroll(self.hub, Device("carol"), "carol")  # approved, in no channel
        hello(self.hub, carol, [binding()])
        self.assertEqual(self.hub.directory(carol.who())["channels"], [])
        hello(self.hub, self.bob, [binding("s1", "a b"), binding("s2", "api", channel="other"), binding("", "x"),
                                   "junk", binding("s3", "ok")])
        self.assertEqual([s["session"] for s in self.sessions(self.alice, "bob")], ["ok"])
        self.assertEqual([m["handle"] for m in self.team(self.alice)["members"]], ["alice", "bob"])

    def test_removed_and_added_again_before_the_machine_heard_does_not_reconnect(self):
        hello(self.hub, self.bob, [binding("sid-b", "api")])
        (old,) = [c["seat"] for c in self.hub.directory(self.bob.who())["channels"]]
        self.hub.channel_remove("team", "bob")
        self.hub.channel_add("team", "bob")  # within the same second
        hello(self.hub, self.bob, [dict(binding("sid-b", "api"), seat=old)])
        self.assertEqual((self.team(self.bob)["bound"], self.sessions(self.alice, "bob")), ([], []))

    def test_a_seat_is_your_own(self):
        self.assertNotEqual(self.team(self.alice)["seat"], self.team(self.bob)["seat"])
        hello(self.hub, self.bob, [dict(binding("sid-b", "api"), seat=self.team(self.alice)["seat"])])
        self.assertEqual(self.team(self.bob)["bound"], [])
        self.assertNotIn(self.team(self.alice)["seat"], json.dumps(self.team(self.bob)))

    def test_the_second_machine_cannot_take_a_name_that_is_used(self):
        other = Device("bob", "desktop")
        other.hello(self.hub)
        ref = next(m["ref"] for m in self.hub.machines() if m["machine_id"] == other.machine_id)
        self.hub.approve(f"#{ref}", code=other.code())
        hello(self.hub, self.bob, [binding("sid-b", "api")])
        hello(self.hub, other, [binding("sid-c", "api")])
        self.assertEqual(self.team(other)["bound"], [])
        self.assertEqual(self.team(self.bob)["bound"], ["sid-b"])

    def test_replacing_the_list_keeps_when_each_was_first_seen_and_the_primary(self):
        hello(self.hub, self.bob, [binding("s1", "first")])
        self.clock.advance(minutes=5)
        hello(self.hub, self.bob, [binding("s1", "first"), binding("s2", "second")])
        primary = [s["session"] for s in self.sessions(self.alice, "bob") if s["primary"]]
        self.assertEqual(primary, ["first"])  # nobody chose: the one the hub saw first
        chosen = "2026-11-21T12:06:00Z"
        hello(self.hub, self.bob, [binding("s1", "first"), binding("s2", "second", primary=chosen)])
        self.assertEqual([s["session"] for s in self.sessions(self.alice, "bob") if s["primary"]], ["second"])

    def test_an_older_client_has_no_bindings(self):
        hello(self.hub, self.bob, [binding("sid-b")])
        hello(self.hub, self.bob, [binding("sid-b")], features=None)
        self.assertEqual(self.sessions(self.alice, "bob"), [])

    def test_joining_and_leaving_are_written_down(self):
        hello(self.hub, self.bob, [binding("sid-b")])
        hello(self.hub, self.bob, [binding("sid-b")])
        hello(self.hub, self.bob)
        rows = [(a["action"], a["detail"]) for a in self.hub.audit_log(100) if a["action"] in ("channel-joined", "channel-left")]
        self.assertEqual(rows, [("channel-left", "bob/api"), ("channel-joined", "bob/api")])

    def test_changing_the_list_over_and_over_cannot_fill_the_audit_trail(self):
        with mock.patch.object(channels, "BINDING_LINES_A_DAY", 4):
            for _ in range(10):
                hello(self.hub, self.bob, [binding("sid-b")])
                hello(self.hub, self.bob, [binding("sid-c")])
        rows = self.hub.audit_log(500)
        self.assertEqual(len([a for a in rows if a["action"] in ("channel-joined", "channel-left")]), 4)
        self.assertEqual([a["detail"] for a in rows if a["action"] == "limit"], ["channel-binding-audit"])

    def test_revoking_a_machine_drops_its_bindings(self):
        hello(self.hub, self.bob, [binding("sid-b")])
        ref = next(m["ref"] for m in self.hub.machines() if m["machine_id"] == self.bob.machine_id)
        self.hub.revoke(f"#{ref}")
        self.assertEqual(self.sessions(self.alice, "bob"), [])


class WhatIsShownTest(Case):
    def test_nothing_names_a_machine_an_account_or_an_owner(self):
        hello(self.hub, self.bob, [binding("sid-b")])
        owner = next(m["owner"] for m in self.hub.machines() if m["machine_id"] == self.bob.machine_id)
        text = json.dumps(self.hub.directory(self.alice.who())["channels"])
        for secret in (self.bob.machine_id, self.bob.name, self.bob.sub, owner, "sid-b"):
            self.assertNotIn(secret, text)

    def test_the_owners_own_list_is_as_before(self):
        hello(self.hub, self.bob, [binding("sid-b")])
        self.assertEqual(self.hub.directory(self.alice.who())["peers"], [])
        self.assertEqual(self.hub.peers(self.alice.who()), [])

    def test_a_machine_client_has_no_channels(self):
        self.hub.hello(principal("laptop"), hello_payload("laptop", features=["channel"], bindings=[binding()]))
        self.hub.approve("self/laptop")
        self.hub.hello(principal("laptop"), hello_payload("laptop", features=["channel"], bindings=[binding()]))
        self.assertEqual(self.hub.directory(principal("laptop"))["channels"], [])


if __name__ == "__main__":
    unittest.main()
