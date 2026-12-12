"""A channel message to a member who is offline (what the hub last said): nothing is queued unless the user chose to
send it as mail (when_offline="mail"); no knowledge of their state sends as before, with a warning."""
import dataclasses
from datetime import timedelta

from sampan import actionlog, channel, channel_remote, dispatch
from sampan.send import Caller
from tests.test_channel_client import ID, NOW, Joined


def entry(sessions):
    return {"name": "team", "paused": False, "members": [
        {"handle": "alice", "sessions": []}, {"handle": "bob", "sessions": sessions}]}


def s(name, status, primary=False):
    return {"session": name, "status": status, "primary": primary}


class StatusTest(Joined):
    def say(self, sessions, now=NOW):
        channel.save_directory(self.cfg, self.store, [entry(sessions)], "alice", now)

    def status(self, public="", now=NOW):
        return channel.target_status(self.store, now, "team", "bob", public)

    def test_a_named_session_is_the_one_that_counts(self):
        self.say([s("web", "offline"), s("api", "idle")])
        self.assertEqual((self.status("web"), self.status("api")), ("offline", "online"))

    def test_without_a_name_the_primary_counts(self):
        self.say([s("web", "offline", primary=True), s("api", "busy")])
        self.assertEqual(self.status(), "offline")
        self.say([s("web", "idle", primary=True), s("api", "offline")])
        self.assertEqual(self.status(), "online")

    def test_without_a_primary_every_session_must_be_offline(self):
        self.say([s("web", "offline"), s("api", "offline")])
        self.assertEqual(self.status(), "offline")
        self.say([s("web", "offline"), s("api", "busy")])
        self.assertEqual(self.status(), "online")

    def test_not_known(self):
        self.say([])  # nobody of theirs is connected
        self.assertIsNone(self.status())
        self.say([s("web", "")])  # a blank state
        self.assertIsNone(self.status())
        self.say([s("web", "offline")])
        self.assertIsNone(self.status("nope"))  # no such session
        self.assertIsNone(self.status("web", now=NOW + timedelta(seconds=121)))  # an old list


class SubmitTest(Joined):
    def setUp(self):
        super().setUp()
        self.row = dataclasses.replace(self.row, name="api")
        self.caller = Caller("api", "alice", "claude", "%2", id=ID)
        self.cfg = dataclasses.replace(self.cfg, mcp_confirm=True)

    def say(self, sessions, now=NOW):
        channel.save_directory(self.cfg, self.store, [entry(sessions)], "alice", now)

    def send(self, to="@bob/web", now=NOW, **kw):
        return channel_remote.submit(self.cfg, None, self.caller, "team", to, "hello bob", now=now, store=self.store,
                                     status_fn=lambda cfg, run: [self.row], permission=lambda *a: None, **kw)

    def queued(self):
        return dispatch.load(self.cfg.state_dir)

    def test_offline_is_refused_with_the_question_and_nothing_is_queued(self):
        self.say([s("web", "offline")])
        got = self.send()
        self.assertIsInstance(got, str)
        self.assertTrue(got.startswith("offline："), got)
        self.assertIn("要改成寄信嗎", got)
        self.assertIn('when_offline="mail"', got)
        self.assertEqual(self.queued(), [])
        self.assertEqual(self.store.outbox_pending(), [])

    def test_the_refusal_is_one_line_in_the_action_log_without_the_text(self):
        self.say([s("web", "offline")])
        self.send()
        text = (actionlog.log_path(self.cfg)).read_text()
        self.assertEqual(sum("沒有送出" in line for line in text.splitlines()), 1)
        self.assertNotIn("hello bob", text)

    def test_mail_queues_it_and_says_so(self):
        self.say([s("web", "offline")])
        said = {}
        d = self.send(when_offline="mail", remark=lambda k, t: said.update({k: t}))
        self.assertNotIsInstance(d, str)
        self.assertEqual(said, {"note": channel_remote.OFFLINE_MAILED})
        self.assertEqual([x.id for x in self.queued()], [d.id])

    def test_an_online_member_is_sent_to_without_a_remark(self):
        self.say([s("web", "idle")])
        said = {}
        d = self.send(remark=lambda k, t: said.update({k: t}))
        self.assertNotIsInstance(d, str)
        self.assertEqual(said, {})

    def test_an_old_list_sends_with_a_warning(self):
        self.say([s("web", "offline")], now=NOW - timedelta(seconds=300))
        said = {}
        d = self.send(remark=lambda k, t: said.update({k: t}))
        self.assertNotIsInstance(d, str)
        self.assertEqual(said, {"warning": channel_remote.OFFLINE_UNKNOWN})

    def test_only_mail_is_a_value_of_when_offline(self):
        self.say([s("web", "offline")])
        for bad in ("queue", "", "MAIL"):
            got = self.send(when_offline=bad)
            self.assertIsInstance(got, str, bad)
            self.assertIn("when_offline", got)
        self.assertEqual(self.queued(), [])
