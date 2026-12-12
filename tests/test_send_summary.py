"""The `summary` the sending agent writes for whoever approves a send (0.34.3): required on send, send_batch,
new_session and resend (not for a raw send), kept on the sender's dispatch only, never sent to the other side."""
import json

from sampan import channel_local, dispatch, mcp_server, send
from sampan.send import Caller
from tests import test_send as ts
from tests.test_doorbell import SID_B, later, runner
from tests.test_local_channel_flow import FlowBase
from tests.test_mcp_server import NOW, Base, Client, call, init, tmux_runner, tool_json, tool_text

TEXT = "給核准的人：要請 b 重新跑一次建置，主要是確認昨天的修正有效。"


def err(c, rid):
    r = c.response(rid)["result"]
    assert r["isError"], r
    return tool_text(c.response(rid))


class RequiredTest(Base):
    def run_tool(self, name, args, **kw):
        c = self.serve(Client([init(1), call(2, name, args, summary=False)]), run=tmux_runner(), confirm=False, **kw)
        return c

    def test_the_four_tools_refuse_a_missing_summary_in_chinese(self):
        for name, args in (("send", {"session": "b", "message": "hi"}),
                           ("send_batch", {"sessions": ["b"], "message": "hi"}),
                           ("new_session", {"name": "n1", "target": "claude", "cwd": "/tmp", "message": "hi"}),
                           ("resend", {"dispatch_id": "ab12"})):
            text = err(self.run_tool(name, args), 2)
            self.assertIn("summary", text, name)
            self.assertIn("缺少", text, name)
        self.assertEqual(self.dispatches(), [])

    def test_blank_too_long_wrong_type_and_control_characters_are_refused(self):
        for bad, needle in (("   ", "缺少"), ("x" * 301, "太長"), (5, "字串"), ("a\x1b[31mb", "不能顯示")):
            text = err(self.run_tool("send", {"session": "b", "message": "hi", "summary": bad}), 2)
            self.assertIn("summary", text)
            self.assertIn(needle, text)
        self.assertEqual(self.dispatches(), [])

    def test_a_raw_send_needs_no_summary_and_a_300_character_one_is_fine(self):
        c = self.run_tool("send", {"session": "b", "message": "/compact", "raw": True})
        self.assertFalse(c.response(2)["result"]["isError"])
        c = self.run_tool("send", {"session": "b", "message": "hi", "summary": "字" * 300})
        self.assertFalse(c.response(2)["result"]["isError"])

    def test_a_non_raw_send_with_raw_false_still_needs_one(self):
        text = err(self.run_tool("send", {"session": "b", "message": "hi", "raw": False}), 2)
        self.assertIn("summary", text)

    def test_the_schema_puts_summary_first_and_required_where_it_is(self):
        tools = {t["name"]: t["inputSchema"] for t in mcp_server.tools_list(True)}
        for name in ("send", "send_batch", "new_session", "resend"):
            self.assertEqual(list(tools[name]["properties"])[0], "summary", name)
            self.assertEqual(tools[name]["required"][0], "summary", name)
        for name in ("channel_send", "local_channel_send"):
            self.assertIn("summary", tools[name]["properties"])
            self.assertNotIn("summary", tools[name]["required"])


class KeptTest(Base):
    def test_the_summary_is_kept_and_dispatch_result_shows_it(self):
        c = self.serve(Client([init(1), call(2, "send", {"session": "b", "message": "hi", "summary": TEXT})]),
                       run=tmux_runner(), confirm=False)
        d = tool_json(c.response(2))["dispatch"]
        [x] = self.dispatches()
        self.assertEqual(x.extra[send.SUMMARY], TEXT)
        c = self.serve(Client([init(1), call(2, "dispatch_result", {"id": d})]), confirm=False)
        body = tool_json(c.response(2))
        self.assertEqual((body["summary"], body["summary_note"]), (TEXT, "寄件 agent 的說明"))

    def test_the_summary_is_not_in_the_text_the_other_session_gets(self):
        self.serve(Client([init(1), call(2, "send", {"session": "b", "message": "hi", "summary": TEXT})]),
                   run=tmux_runner(), confirm=False)
        [x] = self.dispatches()
        self.assertNotIn(TEXT, x.text)

    def test_a_batch_puts_it_on_every_item(self):
        self.serve(Client([init(1), call(2, "send_batch", {"sessions": ["b"], "message": "hi", "summary": TEXT})]),
                   run=tmux_runner(), confirm=False)
        self.assertTrue(self.dispatches())
        self.assertTrue(all(d.extra[send.SUMMARY] == TEXT for d in self.dispatches()))

    def test_resend_replaces_it_and_keeps_the_one_before(self):
        a = Caller("a", "alice", "claude", "%1", id="a" * 32)
        d = send.submit(self.cfg, tmux_runner(), a, "b", "hi", notify=False, now=NOW, status_fn=self.status_fn)
        send.set_summary(self.cfg, [d.id], "first")
        with dispatch.transaction(self.cfg.state_dir) as items:
            [x] = [y for y in items if y.id == d.id]
            x.state = "failed"
        send.resend(self.cfg, d.id, now=NOW, summary="second")
        [x] = [y for y in dispatch.load(self.cfg.state_dir) if y.id == d.id]
        self.assertEqual((x.extra[send.SUMMARY], x.extra[send.SUMMARY_BEFORE]), ("second", "first"))

    def test_show_prints_it_line_by_line_without_control_characters(self):
        a = Caller("a", "alice", "claude", "%1", id="a" * 32)
        d = send.submit(self.cfg, tmux_runner(), a, "b", "hi", notify=False, now=NOW, status_fn=self.status_fn)
        send.set_summary(self.cfg, [d.id], "第一行\n第二行 ‮")
        lines = []
        send.cmd_show(self.cfg, tmux_runner(), lines.append, d.id, status_fn=self.status_fn, now_fn=lambda: NOW)
        text = "\n".join(lines)
        self.assertIn("寄件 agent 的說明：", text)
        self.assertIn("  第一行", text)
        self.assertIn("  第二行 \\u202e", text)
        self.assertNotIn("‮", text)

    def test_the_list_note_shows_the_start_of_it(self):
        from sampan.ui import dispatch_watch
        a = Caller("a", "alice", "claude", "%1", id="a" * 32)
        d = send.submit(self.cfg, tmux_runner(), a, "b", "hi", notify=False, now=NOW, status_fn=self.status_fn)
        send.set_summary(self.cfg, [d.id], "要 b 重跑建置")
        [x] = [y for y in dispatch.load(self.cfg.state_dir) if y.id == d.id]
        self.assertEqual(dispatch_watch.dispatch_cells(x)[5], "說明：要 b 重跑建置")


class NotSentTest(FlowBase):
    def test_a_local_channel_send_keeps_it_on_the_senders_dispatch_only(self):
        did = self.send_tool(message="what is 2+2", summary=TEXT)["dispatch"]
        [d] = self.dispatches()
        self.assertEqual(d.extra[send.SUMMARY], TEXT)
        self.assertNotIn(TEXT, d.text)
        self.assertNotIn(TEXT, json.dumps(d.extra["local"], ensure_ascii=False))
        self.assertNotIn(TEXT, channel_local.render_incoming(d))
        self.advance(runner(), did, later(1))
        ring = self.rings()[-1]
        self.transcript(SID_B, [ts.user(dispatch.outbox_path(self.cfg.state_dir, f"ring-{ring['id']}").read_text())])
        text = self.take(at=5)  # what the receiving session is shown
        self.assertNotIn(TEXT, text)
        self.assertIn("what is 2+2", text)

