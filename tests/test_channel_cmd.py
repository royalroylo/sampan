"""`sampan channel join / leave / list`, and the two channel tools of the MCP server."""
import contextlib
import dataclasses
import io
import json
import unittest
from unittest import mock

from sampan import channel, channelcmd, cli, dispatch, heartbeat, mcp_install, mcp_server, send
from sampan.send import Caller, CallerUnsure
from sampan.status import State
from tests.channel_box import Pair


class Case(unittest.TestCase):
    def setUp(self):
        self.p = Pair(self)
        self.a, self.b = self.p.alice, self.p.bob
        self.register(self.b)

    def register(self, box, name=None, agent="claude"):
        from sampan.registry import Row, write_rows  # the registry is what join looks the session up in
        write_rows(box.cfg.registry_path, [Row(tmux=name or box.session, agent=agent, profile="alice", session_id=box.sid,
                                              cwd="/w", id=box.id)], self.p.clock().isoformat(), box.cfg.state_dir / "history")


class JoinTest(Case):
    def setUp(self):
        super().setUp()
        self.b.store.unbind("team", self.b.id)
        self.b.refresh()
        self.asked, self.said = [], []

    def join(self, answer="yes", tty=True, session="api", name="team", **kw):
        def ask(question):
            self.asked.append(question)
            return answer
        kw.setdefault("sleep", self.daemon)
        return channelcmd.cmd_join(self.b.cfg, self.b.run, self.said.append, ask, name, session, stdin_tty=tty,
                                   status_fn=self.b.status_fn, now_fn=self.p.clock, **kw)

    def daemon(self, seconds):
        """What `sampan connect` does while join waits."""
        self.p.clock.advance(seconds=seconds)
        self.b.tick()

    def text(self):
        return "\n".join(self.said)

    def refused(self, why, **kw):
        self.said.clear()
        self.assertEqual(self.join(**kw), 2, self.text())
        self.assertIn(why, self.text())
        self.assertEqual((self.asked, self.b.store.bindings()), ([], []))

    def test_no_success_for_a_membership_that_changed_under_it(self):
        self.p.hub.channel_remove("team", "bob")
        self.p.hub.channel_add("team", "bob")  # this machine's list still has the old seat
        self.assertEqual(self.join(), 2, self.text())
        self.assertNotIn("✔", self.text())
        self.assertIn("再執行一次", self.text())
        self.assertEqual(self.b.store.bindings(), [])
        self.said.clear()
        self.assertEqual(self.join(), 0, self.text())

    def test_no_success_without_the_hubs_word(self):
        waited = []
        self.assertEqual(self.join(sleep=waited.append), 1, self.text())
        self.assertNotIn("✔", self.text())
        self.assertIn("還沒確認", self.text())
        self.assertEqual((sum(waited), len(self.b.store.bindings())), (channelcmd.CONFIRM_S, 1))

    def test_a_list_fetched_before_the_hub_heard_of_this_join_does_not_count(self):
        self.assertEqual(self.join(), 0, self.text())

        def list_only(seconds):
            self.p.clock.advance(seconds=seconds)
            self.b.conn._refresh_peers({})
        self.said.clear()
        self.assertEqual(self.join(sleep=list_only), 1, self.text())
        self.assertNotIn("✔", self.text())

    def test_shows_the_risks_and_joins_on_yes_alone(self):
        self.assertEqual(self.join(answer="y"), 1)
        self.assertEqual(self.b.store.bindings(), [])
        self.assertEqual(self.join(), 0, self.text())
        for line in channelcmd.RISKS:
            self.assertIn(line, self.text())
        self.assertIn("別人看到的名字：api（和本機的 session 名稱相同", self.text())
        (b,) = self.b.store.bindings()
        self.assertEqual((b["channel"], b["public"], b["handle"], b["primary_at"]), ("team", "api", "bob", ""))
        self.b.tick()  # the change makes a hello due at once
        self.a.refresh()
        self.assertEqual(self.p.hub.channel_list()[0]["members"][1]["sessions"], ["api"])

    def test_the_charter_is_quoted(self):
        seat = channel.cached(self.b.store, self.p.clock())["channels"]["team"]["seat"]
        channel.save_directory(self.b.cfg, self.b.store, [{"name": "team", "seat": seat, "charter": "be kind\n", "members": []}],
                               "bob", self.p.clock())
        self.assertEqual(self.join(answer="同意", public="builder", primary=True), 0, self.text())
        self.assertIn("│ be kind", self.text())
        (b,) = self.b.store.bindings()
        self.assertEqual((b["public"], bool(b["primary_at"])), ("builder", True))

    def test_refusals_write_nothing(self):
        self.refused("終端機", tty=False)
        self.refused("找不到 session", session="nope")
        self.refused("你不在頻道", name="other")
        self.refused("--as", public="has space")
        self.b.mode("bypassPermissions")
        self.refused("bypassPermissions")
        self.b.mode("auto")
        self.b.beat(version="0.99.0")
        self.refused("sampan mcp install")
        self.b.beat()
        self.b.set_row(state=State.STOPPED)
        self.refused("沒在執行")
        self.b.set_row(state=State.RUNNING)
        self.p.clock.advance(minutes=5)
        self.refused(channel.REASON_STALE)

    def test_codex_and_confirm_off(self):
        self.register(self.b, agent="codex")
        self.refused("只支援 Claude")
        self.b.cfg = dataclasses.replace(self.b.cfg, mcp_confirm=False)
        self.refused("confirm")

    def test_there_is_no_yes_flag(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.build_parser().parse_args(["channel", "join", "team", "api", "--yes"])

    def test_an_agent_cannot_join_or_leave(self):
        agent = Caller("api", "alice", "claude", "%2", id=self.b.id)
        for argv in (["join", "team", "api"], ["leave", "team", "api"]):
            args = cli.build_parser().parse_args(["channel", *argv])
            with mock.patch("sampan.send.command_caller", return_value=agent), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli._cmd_channel(self.b.cfg, self.b.run, args), 2)


class LeaveListTest(Case):
    def test_list_then_leave(self):
        said = []
        channelcmd.cmd_list(self.b.cfg, said.append, now_fn=self.p.clock)
        self.assertIn("本機 api 以 api 已接上", "\n".join(said))
        self.assertIn("@alice　web", "\n".join(said))
        self.p.message()
        said.clear()
        self.assertEqual(channelcmd.cmd_leave(self.b.cfg, said.append, "team", "api", now_fn=self.p.clock), 0)
        self.assertEqual(self.b.store.bindings(), [])
        self.assertEqual(self.b.dispatches()[0].reason, "not-joined")
        self.assertEqual(channelcmd.cmd_leave(self.b.cfg, said.append, "team", "api", now_fn=self.p.clock), 1)


class LeaveTheRightOneTest(Case):
    def test_the_sessions_own_binding_before_a_public_name_spelled_like_it(self):
        self.b.store.bind("team", "another-session", "aaa", "bob")  # sorted before "zzz"
        self.b.store.unbind("team", self.b.id)
        self.b.store.bind("team", self.b.id, "zzz", "bob")
        self.b.store.bind("team", "another-session", "api", "bob")
        channelcmd.cmd_leave(self.b.cfg, lambda line: None, "team", "api", now_fn=self.p.clock)
        self.assertEqual([b["public"] for b in self.b.store.bindings()], ["api"])


class ToolTest(Case):
    def make(self, box, client="claude-code", **kw):
        s = mcp_server.Server(box.cfg, box.run, io.StringIO(), io.StringIO(),
                              **{"caller": box.caller, "parent_agent": True, "status_fn": box.status_fn, "now_fn": self.p.clock, **kw})
        s.client_name = client
        return s

    def send(self, server, **kw):
        return server.tool_channel_send({"channel": "team", "to": "@bob/api", "message": "hi", **kw})

    def refused(self, server):
        with self.assertRaises(mcp_server.ToolError) as caught:
            self.send(server)
        self.assertEqual(self.a.store.outbox_pending(), [])
        return str(caught.exception)

    def test_the_summary_is_kept_on_the_senders_dispatch_and_is_not_in_the_signed_envelope(self):
        text = "給核准的人：說明文字，只留在寄件端。"
        out = self.send(self.make(self.a), summary=text)
        [d] = [x for x in dispatch.load(self.a.cfg.state_dir) if x.id == out["dispatch"]]
        self.assertEqual(d.extra[send.SUMMARY], text)
        self.assertNotIn(text, json.dumps(d.extra["remote"]["env"], ensure_ascii=False))
        self.assertNotIn(text, d.text)
        self.assertNotIn(text, json.dumps(self.a.store.outbox_pending(), ensure_ascii=False, default=str))

    def test_list_shows_only_the_channels_this_session_joined(self):
        got = self.make(self.a).tool_channel_list({})
        (c,) = got["channels"]
        self.assertEqual((c["channel"], c["me"], [m["to"] for m in c["members"]]), ("team", "@alice/web", ["@bob"]))
        self.a.store.unbind("team", self.a.id)
        self.assertEqual(self.make(self.a).tool_channel_list({})["channels"], [])

    def bob_is(self, status):
        """The channel list alice's machine holds says bob's api session is `status`."""
        self.a.refresh()
        data = self.a.store.get(channel.CACHE)
        for m in data["items"][0]["members"]:
            if m["handle"] == "bob":
                m["sessions"] = [{"session": "api", "status": status, "primary": True}]
        self.a.store.put(channel.CACHE, data)

    def test_an_offline_member_is_not_sent_to_until_the_user_chose_mail(self):
        server = self.make(self.a)
        self.bob_is("offline")
        text = self.refused(server)
        self.assertTrue(text.startswith("offline："), text)
        self.assertIn("要改成寄信嗎", text)
        self.assertEqual(self.a.dispatches(), [])
        with self.assertRaises(mcp_server.ToolError) as bad:
            self.send(server, when_offline="queue")
        self.assertIn("when_offline", str(bad.exception))
        got = self.send(server, when_offline="mail")
        self.assertIn("48 小時", got["note"])
        self.assertEqual(len(self.a.dispatches()), 1)

    def test_an_online_member_gets_no_note_or_warning(self):
        server = self.make(self.a)
        self.bob_is("idle")
        got = self.send(server)
        self.assertNotIn("note", got)
        self.assertNotIn("warning", got)

    def test_send_and_result(self):
        server = self.make(self.a)
        got = self.send(server)
        self.assertEqual(got["to"], "頻道 team @bob/api")
        self.a.tick()
        self.b.tick()
        self.b.pump()
        d = self.b.inbound()[0]
        self.b.take()
        self.b.reply(d.id, "yes")
        self.b.end_turn(d.id)
        self.p.settle()
        result = server.tool_dispatch_result({"id": got["dispatch"]})
        self.assertIn("│ yes", result["reply"])
        self.assertEqual((result["remote"]["channel"], result["remote"]["person"]), ("team", "bob"))
        self.a.mode("bypassPermissions")
        result = server.tool_dispatch_result({"id": got["dispatch"]})
        self.assertEqual((result["reply"], result["reply_withheld"]), (None, channel.REASON_BYPASS))

    def test_who_may_not_send(self):
        self.assertIn("Claude Code", self.refused(self.make(self.a, client="codex-mcp-client")))
        self.assertIn("Claude Code", self.refused(self.make(self.a, parent_agent=False)))
        self.assertIn("登記", self.refused(self.make(self.a, caller=Caller(None, "", "claude", None, kind="unregistered"))))

        def unsure():
            raise CallerUnsure("tmux unreadable", "claude")
        self.assertIn("認不出", self.refused(self.make(self.a, resolve=unsure)))  # the earlier identity is not used
        self.a.mode("bypassPermissions")
        self.assertEqual(self.refused(self.make(self.a)), channel.REASON_BYPASS)
        self.a.mode("auto")
        self.a.cfg = dataclasses.replace(self.a.cfg, mcp_confirm=False)
        self.assertEqual(self.refused(self.make(self.a)), channel.REASON_CONFIRM_OFF)

    def test_the_server_says_it_knows_the_channel_rules(self):
        server = self.make(self.a, start_of=lambda pid: "2026-10-26T08:00:00")
        server.beat()
        with dispatch.transaction(self.a.cfg.state_dir) as items:
            versions = [r["version"] for r in items.conn.execute("SELECT version FROM inboxes WHERE nonce=?", (server.nonce,))]
        self.assertEqual([v.endswith(heartbeat.CHANNEL_MARK + heartbeat.LOCAL_MARK) for v in versions], [True])

    def test_send_does_not_ask_the_user(self):
        tools = {t["name"]: t for t in mcp_server.tools_list(True)}
        self.assertNotIn("_meta", tools["channel_send"])
        self.assertIn("_meta", tools["send"])


class AllowTest(Case):
    def test_its_own_consent_and_uninstall_removes_it(self):
        profile = self.a.cfg.profiles["alice"].config_dir

        def allow():
            try:
                return json.loads((profile / "settings.json").read_text())["permissions"]["allow"]
            except FileNotFoundError:
                return []
        from datetime import datetime
        mcp_install.allow_inbox(profile, now=datetime(2026, 12, 7))
        self.assertEqual(allow(), list(mcp_install.ALLOW))
        mcp_install.allow_channel(profile, now=datetime(2026, 12, 7, 0, 0, 1))
        self.assertEqual(allow(), list(mcp_install.ALLOW + mcp_install.CHANNEL_ALLOW))
        mcp_install.remove_inbox_allow(profile, now=datetime(2026, 12, 7, 0, 0, 2))
        self.assertEqual(allow(), [])

    def test_an_agent_is_not_even_asked(self):
        for argv in (["--allow-channel"], []):
            args = cli.build_parser().parse_args(["mcp", "install", *argv])
            agent = Caller("web", "alice", "claude", "%2", id=self.a.id)
            asked = []
            with mock.patch("sampan.send.command_caller", return_value=agent), mock.patch.object(mcp_install, "install", return_value=0) as install, \
                    mock.patch("sys.stdin.isatty", return_value=True), mock.patch("sampan.doctor.current_sampan", return_value="/x/sampan"), \
                    mock.patch.object(cli, "_want_channel_allow", side_effect=lambda *a, **k: asked.append(1)), \
                    mock.patch.object(cli, "_want_inbox_allow", return_value=False), contextlib.redirect_stdout(io.StringIO()):
                rc = cli._dispatch(self.a.cfg, args)
            self.assertEqual((rc, asked), (2, []) if argv else (0, []))
            if not argv:
                self.assertFalse(install.call_args.kwargs["allow_channel"])

    def test_the_question_defaults_to_no_and_is_separate(self):
        self.assertFalse(cli._want_channel_allow(False, isatty=lambda: True, ask=lambda q: ""))
        self.assertFalse(cli._want_channel_allow(False, isatty=lambda: False, ask=lambda q: "y"))
        asked = []
        self.assertTrue(cli._want_channel_allow(False, isatty=lambda: True, ask=lambda q: asked.append(q) or "y"))
        self.assertEqual(asked, [cli.CHANNEL_QUESTION])


if __name__ == "__main__":
    unittest.main()
