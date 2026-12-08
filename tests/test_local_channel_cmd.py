"""`sampan local-channel create / list / join / leave / remove / pause / resume`, the consent, who may run what, one kind of
channel per session, and `mcp install` asking each profile by itself."""
import contextlib
import dataclasses
import io
import json
import sqlite3
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from sampan import channel_local, cli, localcmd, mcp_install
from sampan.registry import Row, write_rows
from sampan.remote_store import RemoteStore
from sampan.send import Caller
from sampan.status import State
from tests import test_send as ts
from tests.test_doorbell import ID_B, SID_B, STARTED, runner
from tests.test_local_channel_paths import ID_A, SID_A, LocalBase
from tests.test_mcp_install import SP
from tests.test_mcp_install import Base as InstallBase


class CmdBase(LocalBase):
    """b is running with a heartbeat that knows the local rules; nobody is a member yet; a channel "team" exists."""

    def setUp(self):
        super().setUp()
        for sid in (ID_A, ID_B):
            self.store.local_del_member(sid)
        for k in self.rows:  # the running agents say their own conversation ids
            self.rows[k] = dataclasses.replace(self.rows[k], sid_live=True)
        self.heartbeat()
        self.said, self.asked = [], []
        patch = mock.patch("sampan.channel.permission_problem", return_value=None)
        patch.start()
        self.addCleanup(patch.stop)

    def ask(self, *answers):
        queue = list(answers)

        def ask(question):
            self.asked.append(question)
            return queue.pop(0) if queue else ""
        return ask

    def cmd(self, *answers, session="b", name="team", tty=True, **kw):
        kw.setdefault("alive", lambda pid, sig: None)
        return localcmd.cmd_join(self.cfg, runner(), self.said.append, self.ask(*(answers or ("yes",))), name, session,
                                 stdin_tty=tty, status_fn=lambda cfg, run: list(self.rows.values()), now_fn=lambda: ts.NOW, **kw)

    def text(self):
        return "\n".join(self.said)

    def joined(self, *names):
        """These sessions (a, b) joined through the command, each with a heartbeat of its own."""
        for name, sid, conv in (("a", ID_A, SID_A), ("b", ID_B, SID_B)):
            if name in names:
                self.heartbeat(sid, conv)
                self.assertEqual(self.cmd(session=name), 0, self.text())
        self.said.clear()

    def member(self, sid=ID_B):
        return self.store.local_member(sid)


class CreateTest(CmdBase):
    def test_create_needs_a_person_and_a_good_name(self):
        for name, tty in (("team2", False), ("bad name", True), ("x" * 40, True)):
            self.assertEqual(localcmd.cmd_create(self.cfg, self.said.append, name, stdin_tty=tty), 2, name)
        self.assertIsNone(self.store.local_channel("team2"))
        self.assertEqual(localcmd.cmd_create(self.cfg, self.said.append, "team2", stdin_tty=True), 0)
        self.assertIsNotNone(self.store.local_channel("team2"))
        self.assertEqual(localcmd.cmd_create(self.cfg, self.said.append, "team2", stdin_tty=True), 1)  # already there

    def test_create_is_shut_while_confirm_is_off(self):
        self.cfg = dataclasses.replace(self.cfg, mcp_confirm=False)
        self.assertEqual(localcmd.cmd_create(self.cfg, self.said.append, "team2", stdin_tty=True), 2)
        self.assertIsNone(self.store.local_channel("team2"))


class JoinTest(CmdBase):
    def test_the_screen_says_it_is_only_a_guard_and_every_risk_word_for_word(self):
        self.assertEqual(self.cmd(), 0, self.text())
        shown = self.said
        self.assertTrue(shown[0].startswith("同意只是防呆，不是邊界"), shown[0])
        for line in localcmd.RISKS:
            self.assertIn(line, shown)
        self.assertEqual(len(localcmd.RISKS), 7)  # the lead-in and the six risks of the spec
        self.assertIn("要接上的 session：b　profile：alice", shown)
        self.assertEqual(self.asked, ["同意請輸入 yes（或「同意」），其他任何輸入都取消："])

    def test_yes_writes_the_record_with_the_identity_it_saw(self):
        self.assertEqual(self.cmd("同意"), 0, self.text())
        m = self.member()
        self.assertEqual((m["channel"], m["profile"], m["conversation"], m["screen_version"], m["paused"]),
                         ("team", "alice", SID_B, channel_local.LOCAL_CONSENT_VERSION, 0))
        self.assertEqual((m["hb_started"], m["membership_id"] is not None, m["consented_at"] is not None), (STARTED, True, True))

    def test_anything_else_is_no(self):
        for answer in ("", "y", "ok", "no"):
            self.said.clear()
            self.assertEqual(self.cmd(answer), 1, answer)
            self.assertIsNone(self.member())

    def test_there_is_no_yes_flag(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            cli.build_parser().parse_args(["local-channel", "join", "team", "b", "--yes"])

    def refused(self, why, **kw):
        self.said.clear()
        self.assertEqual(self.cmd(**kw), 2, self.text())
        self.assertIn(why, self.text())
        self.assertIsNone(self.member())
        self.assertEqual(self.asked, [])  # refused before anything was asked

    def test_not_at_a_terminal(self):
        self.refused("要你本人在終端機", tty=False)

    def test_confirm_off(self):
        self.cfg = dataclasses.replace(self.cfg, mcp_confirm=False)
        self.refused("confirm")

    def test_no_such_channel_or_session(self):
        self.refused("沒有本機頻道 nope", name="nope")
        self.refused("找不到 session", session="ghost")

    def test_codex_is_refused(self):
        write_rows(self.cfg.registry_path, [Row("b", "codex", "alice", SID_B, "/c", id=ID_B)], "t", self.cfg.history_dir)
        self.refused("只支援 Claude")

    def test_a_session_that_does_not_run(self):
        self.rows["b"] = dataclasses.replace(self.rows["b"], state=State.STOPPED)
        self.refused("沒在執行")

    def test_an_mcp_that_does_not_know_local_channels_is_refused(self):
        self.heartbeat(version="0.33.0;channel")
        self.refused("沒有支援本機頻道")
        self.heartbeat(version="0.33.0")
        self.refused("沒有支援本機頻道")

    def test_a_session_that_skips_permissions_is_refused(self):
        with mock.patch("sampan.channel.permission_problem", return_value="這個 session 完全略過權限"):
            self.refused("完全略過權限")

    def test_a_session_in_another_local_channel_is_refused(self):
        self.store.local_put_channel("other")
        self.store.local_put_member(ID_B, channel="other", profile="alice", membership_id="m", screen_version=1)
        self.said.clear()
        self.assertEqual(self.cmd(), 2, self.text())
        self.assertIn("已在本機頻道 other", self.text())
        self.assertEqual(self.member()["channel"], "other")

    def test_a_session_already_in_a_hub_channel_is_refused_even_unconfirmed(self):
        self.store.bind("hubteam", ID_B, "bob", "bob", seat="")  # written before the hub has said anything
        self.refused("hub 頻道")

    def test_a_conversation_only_the_registry_knows_is_not_recorded(self):
        for k in self.rows:
            self.rows[k] = dataclasses.replace(self.rows[k], sid_live=False)
        self.said.clear()
        self.assertEqual(self.cmd(), 2, self.text())
        self.assertIn("現場的對話 id", self.text())
        self.assertIsNone(self.member())
        self.assertEqual(self.asked, [])

    def test_a_hub_join_that_lands_during_the_answer_is_found_when_writing(self):
        def ask(question):
            self.store.bind("hubteam", ID_B, "bob", "bob", seat="")  # another terminal, while this one waits for the person
            return "yes"
        rc = localcmd.cmd_join(self.cfg, runner(), self.said.append, ask, "team", "b", stdin_tty=True,
                               status_fn=lambda cfg, run: list(self.rows.values()), now_fn=lambda: ts.NOW,
                               alive=lambda pid, sig: None)
        self.assertEqual((rc, self.member()), (2, None))
        self.assertIn("剛接上了 hub 頻道", self.text())

    def test_joining_twice(self):
        self.assertEqual(self.cmd(), 0)
        self.said.clear()
        self.assertEqual(self.cmd(), 1)
        self.assertIn("已經在 team", self.text())


class ExclusiveTest(unittest.TestCase):
    """Two terminals joining the same session at once, one to a hub channel and one to a local channel: one wins. Two store
    instances, each its own connection, as two processes would be."""

    def setUp(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.one = RemoteStore.at(self.dir, clock=lambda: ts.NOW)
        self.two = RemoteStore.at(self.dir, clock=lambda: ts.NOW)
        self.addCleanup(self.one.close)
        self.addCleanup(self.two.close)
        self.one.local_put_channel("team")

    def race(self, immediate):
        """First: a local join that, right after its check, lets a hub join start on the other connection. Returns what
        each said, and the order things happened in."""
        events, result = [], {}

        def second():
            events.append("second-start")
            try:
                result["second"] = self.two.bind_exclusive("hubteam", "s1", "bob", "bob", _immediate=immediate)
            except sqlite3.OperationalError as e:
                result["second"] = f"error: {e}"
            events.append("second-done")

        def hook():
            t = threading.Thread(target=second)
            result["thread"] = t
            t.start()
            time.sleep(0.4)  # long enough for the second one to get as far as it can while the first still holds its transaction
            events.append("first-check-done")

        try:
            result["first"] = self.one.local_join_exclusive("s1", _after_select=hook, _immediate=immediate, channel="team",
                                                             profile="alice", membership_id="m", screen_version=1)
        except sqlite3.OperationalError as e:
            result["first"] = f"error: {e}"
        events.append("first-committed")
        result["thread"].join(10)
        return result, events

    def test_the_second_waits_for_the_first_and_then_finds_its_record(self):
        result, events = self.race(True)
        self.assertIsNone(result["first"])
        self.assertEqual(result["second"], "local")  # refused: it saw the first one's row, not an empty table
        self.assertLess(events.index("first-committed"), events.index("second-done"))
        self.assertEqual(self.two.bindings(), [])
        self.assertIsNotNone(self.two.local_member("s1"))

    def test_the_same_test_fails_with_a_transaction_that_does_not_take_the_lock_first(self):
        """The check that the test above checks something: with a plain BEGIN the second one is not held, and the two
        do not end as one refused and one written."""
        result, _events = self.race(False)
        clean = result["first"] is None and result["second"] == "local"
        self.assertFalse(clean, result)

    def test_the_other_order(self):
        self.assertIsNone(self.one.bind_exclusive("hubteam", "s1", "bob", "bob"))
        self.assertEqual(self.two.local_join_exclusive("s1", channel="team", profile="alice", membership_id="m",
                                                       screen_version=1), "hub")
        self.assertIsNone(self.two.local_member("s1"))

    def test_one_local_channel_only_and_the_channel_must_exist(self):
        self.one.local_put_channel("other")
        self.assertIsNone(self.one.local_join_exclusive("s1", channel="team", profile="alice", membership_id="m", screen_version=1))
        self.assertEqual(self.one.local_join_exclusive("s1", channel="other", profile="alice", membership_id="m2",
                                                       screen_version=1), "other-channel")
        self.assertEqual(self.one.local_join_exclusive("s2", channel="nope", profile="alice", membership_id="m3",
                                                       screen_version=1), "no-channel")
        self.assertIsNone(self.one.local_join_exclusive("s1", channel="team", profile="alice", membership_id="m",
                                                        screen_version=1, paused=0))  # the same channel again: fine

    def test_a_failure_inside_rolls_everything_back(self):
        def boom():
            raise RuntimeError("x")
        with self.assertRaises(RuntimeError):
            self.one.local_join_exclusive("s1", _after_select=boom, channel="team", profile="alice", membership_id="m",
                                          screen_version=1)
        self.assertIsNone(self.one.local_member("s1"))
        self.assertIsNone(self.two.bind_exclusive("hubteam", "s1", "bob", "bob"))  # and the lock is free


class PauseResumeTest(CmdBase):
    def setUp(self):
        super().setUp()
        self.joined("b", "a")
        self.mid_b = self.member()["membership_id"]
        self.said.clear()

    def test_pausing_the_channel_pauses_every_member_together(self):
        self.assertEqual(localcmd.cmd_pause(self.cfg, self.said.append, "team", now_fn=lambda: ts.NOW), 0)
        self.assertEqual(self.store.local_channel("team")["paused"], 1)
        for sid in (ID_A, ID_B):
            self.assertEqual((self.member(sid)["paused"], self.member(sid)["paused_why"]), (1, "channel-paused"))

    def test_pausing_one_member(self):
        self.assertEqual(localcmd.cmd_pause(self.cfg, self.said.append, "team", "b", now_fn=lambda: ts.NOW), 0)
        self.assertEqual((self.member()["paused"], self.member(ID_A)["paused"]), (1, 0))

    def test_resuming_the_channel_only_lifts_its_own_flag(self):
        localcmd.cmd_pause(self.cfg, self.said.append, "team", now_fn=lambda: ts.NOW)
        self.said.clear()
        self.assertEqual(localcmd.cmd_resume(self.cfg, self.said.append, "team", stdin_tty=True), 0)
        self.assertEqual(self.store.local_channel("team")["paused"], 0)
        self.assertEqual((self.member()["paused"], self.member(ID_A)["paused"]), (1, 1))  # each must consent again
        self.assertIn("join team b --resume", self.text())

    def test_resume_is_for_a_person(self):
        localcmd.cmd_pause(self.cfg, self.said.append, "team", now_fn=lambda: ts.NOW)
        self.assertEqual(localcmd.cmd_resume(self.cfg, self.said.append, "team", stdin_tty=False), 2)
        self.assertEqual(self.store.local_channel("team")["paused"], 1)

    def test_a_member_cannot_come_back_while_the_channel_is_paused(self):
        localcmd.cmd_pause(self.cfg, self.said.append, "team", now_fn=lambda: ts.NOW)
        self.assertEqual(self.cmd(resume=True), 2)
        self.assertIn("先 sampan local-channel resume team", self.text())
        self.assertEqual(self.member()["paused"], 1)

    def test_resuming_a_member_asks_again_and_keeps_the_membership_and_writes_the_present(self):
        localcmd.cmd_pause(self.cfg, self.said.append, "team", "b", now_fn=lambda: ts.NOW)
        self.store.local_put_member(ID_B, profile="old", conversation="stale", hb_pid=7, hb_started="x", screen_version=0)
        self.asked.clear()
        self.assertEqual(self.cmd("yes", resume=True), 0, self.text())
        m = self.member()
        self.assertEqual((m["paused"], m["paused_why"], m["membership_id"]), (0, None, self.mid_b))
        self.assertEqual((m["profile"], m["conversation"], m["hb_started"], m["screen_version"]),
                         ("alice", SID_B, STARTED, channel_local.LOCAL_CONSENT_VERSION))
        self.assertEqual(len(self.asked), 1)  # nothing was waiting: no second question

    def test_resume_without_the_consent_changes_nothing(self):
        localcmd.cmd_pause(self.cfg, self.said.append, "team", "b", now_fn=lambda: ts.NOW)
        self.assertEqual(self.cmd("no", resume=True), 1)
        self.assertEqual(self.member()["paused"], 1)

    def test_resume_needs_a_paused_member(self):
        self.assertEqual(self.cmd(resume=True), 1)
        self.assertEqual(self.cmd(session="a", resume=True), 1)
        self.store.local_del_member(ID_B)
        self.assertEqual(self.cmd(resume=True), 2)

    def test_what_waited_is_dropped_by_default_and_before_the_pause_is_lifted(self):
        did = self.local("old", sender=("a", ID_A), to=("b", ID_B), membership={ID_A: self.member(ID_A)["membership_id"], ID_B: self.mid_b})
        localcmd.cmd_pause(self.cfg, self.said.append, "team", "b", now_fn=lambda: ts.NOW)
        seen = {}

        def between():
            seen["paused"] = self.member()["paused"]
            seen["state"] = self.row(did).state

        self.said.clear()
        self.assertEqual(self.cmd("yes", "", resume=True, _between=between), 0, self.text())
        self.assertEqual(seen, {"paused": 1, "state": "failed"})  # dropped first, the pause still on
        self.assertEqual(self.member()["paused"], 0)
        self.assertEqual(self.row(did).reason, "other")
        self.assertIn("暫停期間排了 1 則", self.asked[-1])

    def test_leaving_while_the_person_answers_is_not_undone_by_the_resume(self):
        localcmd.cmd_pause(self.cfg, self.said.append, "team", "b", now_fn=lambda: ts.NOW)

        def ask(question):
            self.asked.append(question)
            localcmd.cmd_leave(self.cfg, lambda line: None, "team", "b", now_fn=lambda: ts.NOW)  # an agent, meanwhile
            return "yes"
        self.said.clear()
        rc = localcmd.cmd_join(self.cfg, runner(), self.said.append, ask, "team", "b", stdin_tty=True, resume=True,
                               status_fn=lambda cfg, run: list(self.rows.values()), now_fn=lambda: ts.NOW,
                               alive=lambda pid, sig: None)
        self.assertEqual(rc, 2, self.text())
        self.assertIsNone(self.member())  # not written back with the old membership_id
        self.assertIn("被移出", self.text())

    def test_leaving_and_joining_again_while_answering_is_another_membership(self):
        localcmd.cmd_pause(self.cfg, self.said.append, "team", "b", now_fn=lambda: ts.NOW)

        def ask(question):
            localcmd.cmd_leave(self.cfg, lambda line: None, "team", "b", now_fn=lambda: ts.NOW)
            self.store.local_put_member(ID_B, channel="team", profile="alice", membership_id="a-new-one", screen_version=1)
            return "yes"
        rc = localcmd.cmd_join(self.cfg, runner(), self.said.append, ask, "team", "b", stdin_tty=True, resume=True,
                               status_fn=lambda cfg, run: list(self.rows.values()), now_fn=lambda: ts.NOW,
                               alive=lambda pid, sig: None)
        self.assertEqual((rc, self.member()["membership_id"]), (2, "a-new-one"))

    def test_keep_keeps_them(self):
        did = self.local("old", sender=("a", ID_A), to=("b", ID_B), membership={ID_A: self.member(ID_A)["membership_id"], ID_B: self.mid_b})
        localcmd.cmd_pause(self.cfg, self.said.append, "team", "b", now_fn=lambda: ts.NOW)
        self.assertEqual(self.cmd("yes", "keep", resume=True), 0)
        self.assertEqual((self.row(did).state, self.member()["paused"]), ("queued", 0))

    def test_a_failure_between_the_drop_and_the_unpause_leaves_the_member_paused_and_the_message_gone(self):
        did = self.local("old", sender=("a", ID_A), to=("b", ID_B), membership={ID_A: self.member(ID_A)["membership_id"], ID_B: self.mid_b})
        localcmd.cmd_pause(self.cfg, self.said.append, "team", "b", now_fn=lambda: ts.NOW)

        def crash():
            raise RuntimeError("stopped here")
        with self.assertRaises(RuntimeError):
            self.cmd("yes", "", resume=True, _between=crash)
        self.assertEqual((self.member()["paused"], self.row(did).state), (1, "failed"))


class LeaveRemoveTest(CmdBase):
    def setUp(self):
        super().setUp()
        self.joined("b", "a")

    def test_an_agent_may_leave_and_the_record_and_the_waiting_go(self):
        did = self.local("hi", sender=("a", ID_A), to=("b", ID_B), membership={ID_A: self.member(ID_A)["membership_id"],
                                                                           ID_B: self.member()["membership_id"]})
        self.assertEqual(localcmd.cmd_leave(self.cfg, self.said.append, "team", "b", now_fn=lambda: ts.NOW), 0)
        self.assertIsNone(self.member())
        self.assertEqual(self.row(did).state, "failed")

    def test_leave_names_only_a_member_of_this_channel(self):
        self.store.local_del_member(ID_A)
        self.assertEqual(localcmd.cmd_leave(self.cfg, self.said.append, "team", "a"), 1)
        self.assertEqual(localcmd.cmd_leave(self.cfg, self.said.append, "other", "b"), 1)
        self.assertIsNotNone(self.member())

    def test_remove_without_a_session_takes_the_whole_channel(self):
        self.assertEqual(localcmd.cmd_remove(self.cfg, self.said.append, "team", now_fn=lambda: ts.NOW), 0)
        self.assertEqual((self.store.local_channel("team"), self.member()), (None, None))
        self.assertEqual(localcmd.cmd_remove(self.cfg, self.said.append, "team"), 1)

    def test_list_shows_the_members_and_their_state(self):
        localcmd.cmd_pause(self.cfg, self.said.append, "team", "b", now_fn=lambda: ts.NOW)
        self.said.clear()
        self.assertEqual(localcmd.cmd_list(self.cfg, self.said.append), 0)
        self.assertIn("team", self.said[0])
        self.assertTrue(any("b（alice）" in s and "暫停中" in s for s in self.said), self.said)
        self.assertTrue(any("已暫停" in s for s in self.said), self.said)  # the reason in Chinese, "paused" is not shown raw
        self.assertFalse(any("（paused）" in s for s in self.said), self.said)


class WhoMayRunWhatTest(CmdBase):
    """Through the real command line: a person's terminal and an agent's shell."""

    def run_cli(self, argv, caller, tty=True):
        args = cli.build_parser().parse_args(["local-channel", *argv])
        self.said.clear()
        with mock.patch("sampan.send.command_caller", return_value=caller), mock.patch("sys.stdin.isatty", return_value=tty), \
                mock.patch.object(cli, "out", self.said.append), mock.patch("builtins.input", return_value="yes"), \
                mock.patch("sampan.channel.permission_problem", return_value=None):
            return cli._dispatch(self.cfg, args)

    AGENT = Caller("web", "alice", "claude", "%2", id="x")
    PERSON = Caller(None, None, None, None)

    def test_an_agent_cannot_create_join_or_resume_but_can_leave_pause_and_remove(self):
        for argv in (["create", "t2"], ["join", "team", "b"], ["join", "team", "b", "--resume"], ["resume", "team"]):
            self.assertEqual(self.run_cli(argv, self.AGENT), 2, argv)
        self.assertEqual((self.store.local_channel("t2"), self.member()), (None, None))
        self.assertEqual(self.run_cli(["pause", "team"], self.AGENT), 0)
        self.assertEqual(self.run_cli(["remove", "team"], self.AGENT), 0)

    def test_a_person_can(self):
        self.assertEqual(self.run_cli(["create", "t2"], self.PERSON), 0, self.text())
        self.assertIsNotNone(self.store.local_channel("t2"))

    def test_usage_is_said_when_a_word_is_missing(self):
        self.assertEqual(self.run_cli(["join", "team"], self.PERSON), 2)
        self.assertEqual(self.run_cli(["create"], self.PERSON), 2)
        self.assertIn("用法", self.text())


class McpInstallLocalTest(InstallBase):
    """`sampan mcp install` and the local channel tools: each profile by itself."""

    def settings(self, name):
        return Path(self.cfg.profiles[name].config_dir) / "settings.json"

    def allowed(self, name):
        try:
            return json.loads(self.settings(name).read_text())["permissions"]["allow"]
        except FileNotFoundError:
            return []

    def test_only_the_named_profiles_get_the_entries(self):
        r = self.runner()
        mcp_install.install(self.cfg, r, self.o, sampan_path=SP, allow_local_channel=["work"])
        self.assertEqual(self.allowed("work"), list(mcp_install.LOCAL_CHANNEL_ALLOW))
        self.assertEqual(self.allowed("alice"), [])
        self.assertTrue(any("work：settings.json 已建立，允許 local_channel_list、local_channel_send" in s for s in self.out), self.out)

    def test_uninstall_removes_them_with_the_others(self):
        self.settings("work").parent.mkdir(parents=True, exist_ok=True)
        self.settings("work").write_text(json.dumps({"permissions": {"allow": ["Read", *mcp_install.EVERY_ALLOW]}}))
        mcp_install.uninstall(self.cfg, self.runner(), self.o)
        self.assertEqual(self.allowed("work"), ["Read"])

    def test_the_question_is_asked_for_every_profile_and_a_yes_is_for_that_one(self):
        asked = []
        args = cli.build_parser().parse_args(["mcp", "install"])
        yes = cli._want_local_channel_allow(self.cfg, args, isatty=lambda: True,
                                            ask=lambda q: asked.append(q) or ("y" if "work" in q else ""))
        self.assertEqual(yes, ["work"])
        self.assertEqual(len(asked), 2)
        self.assertTrue(all("{name}" not in q for q in asked))
        self.assertEqual([q for q in asked if "alice" in q and "work" in q], [])  # never one question for both

    def test_the_question_defaults_to_no_and_needs_a_terminal(self):
        args = cli.build_parser().parse_args(["mcp", "install"])
        self.assertEqual(cli._want_local_channel_allow(self.cfg, args, isatty=lambda: True, ask=lambda q: ""), [])
        self.assertEqual(cli._want_local_channel_allow(self.cfg, args, isatty=lambda: False, ask=lambda q: "y"), [])
        dry = cli.build_parser().parse_args(["mcp", "install", "--dry-run"])
        self.assertEqual(cli._want_local_channel_allow(self.cfg, dry, isatty=lambda: True, ask=lambda q: "y"), [])

    def test_the_flag_needs_a_profile_and_a_person(self):
        for argv, caller, rc in ((["--allow-local-channel"], "person", 2),
                                 (["--allow-local-channel", "--profile", "work"], "agent", 2),
                                 (["--allow-local-channel", "--profile", "work"], "person", 0)):
            args = cli.build_parser().parse_args(["mcp", "install", *argv])
            who = Caller("web", "alice", "claude", "%2", id="x") if caller == "agent" else Caller(None, None, None, None)
            with mock.patch("sampan.send.command_caller", return_value=who), \
                    mock.patch.object(mcp_install, "install", return_value=0) as install, \
                    mock.patch("sys.stdin.isatty", return_value=True), mock.patch("sampan.doctor.current_sampan", return_value="/x/sampan"), \
                    mock.patch.object(cli, "_want_channel_allow", return_value=False), \
                    mock.patch.object(cli, "_want_inbox_allow", return_value=False), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli._dispatch(self.cfg, args), rc, (argv, caller))
            if rc == 0:
                self.assertEqual(list(install.call_args.kwargs["allow_local_channel"]), ["work"])  # only the named profile


if __name__ == "__main__":
    unittest.main()
