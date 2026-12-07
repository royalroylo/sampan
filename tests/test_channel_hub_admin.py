"""What the administrator does with channels on the hub host."""
import unittest

from sampan import hubproto as hp
from tests.channel_helpers import channel_hub


def code(fn, *args, **kw):
    try:
        fn(*args, **kw)
    except hp.ProtoError as e:
        return e.code
    return None


class AdminTest(unittest.TestCase):
    def setUp(self):
        self.hub, self.clock, self.alice, self.bob = channel_hub(self, channel=None)

    def actions(self):
        return [a["action"] for a in self.hub.audit_log(100)]

    def test_create_add_list(self):
        self.hub.channel_create("team", "be kind\nno secrets")
        self.hub.channel_add("team", "alice")
        self.hub.channel_add("team", "bob")
        (row,) = self.hub.channel_list()
        self.assertEqual((row["name"], row["paused"], [m["handle"] for m in row["members"]]), ("team", False, ["alice", "bob"]))
        self.assertEqual([a for a in self.actions() if a.startswith("channel-")],
                         ["channel-member-added", "channel-member-added", "channel-created"])

    def test_names(self):
        for bad in ("a b", "x" * 33, "", "a/b", "名"):
            self.assertEqual(code(self.hub.channel_create, bad), "bad-request", repr(bad))
        self.hub.channel_create("team")
        self.assertEqual(code(self.hub.channel_create, "team"), "bad-request")

    def test_the_charter_cannot_act_on_a_terminal(self):
        self.assertEqual(code(self.hub.channel_create, "team", "a\x1b[2Jb"), "bad-request")
        self.assertEqual(code(self.hub.channel_create, "team", "x" * (hp.NOTICE_MAX + 1)), "bad-request")

    def test_only_active_people_with_a_plain_handle(self):
        from tests.hub_person import Device, enroll
        self.hub.channel_create("team")
        self.assertEqual(code(self.hub.channel_add, "team", "nobody"), "not-found")
        self.assertEqual(code(self.hub.channel_add, "nochannel", "alice"), "not-found")
        enroll(self.hub, Device("carol"), "車 carol")  # a handle the hub allows, a channel does not
        self.assertEqual(code(self.hub.channel_add, "team", "車 carol"), "bad-request")
        self.hub.revoke_person("bob")
        self.assertEqual(code(self.hub.channel_add, "team", "bob"), "bad-request")

    def test_remove_pause_resume(self):
        self.hub.channel_create("team")
        self.hub.channel_add("team", "alice")
        self.hub.channel_pause("team", True)
        self.assertTrue(self.hub.channel_list()[0]["paused"])
        self.hub.channel_pause("team", False)
        self.hub.channel_remove("team", "alice")
        self.assertEqual(self.hub.channel_list()[0]["members"], [])
        self.assertEqual(code(self.hub.channel_remove, "team", "alice"), "not-found")
        for action in ("channel-paused", "channel-resumed", "channel-member-removed"):
            self.assertIn(action, self.actions())

    def test_revoking_a_person_takes_their_memberships_away_for_good(self):
        self.hub.channel_create("team")
        self.hub.channel_add("team", "bob")
        self.hub.revoke_person("bob")
        self.assertEqual(self.hub.channel_list()[0]["members"], [])


if __name__ == "__main__":
    unittest.main()
