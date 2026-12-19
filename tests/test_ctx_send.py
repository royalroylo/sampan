"""0.39 P2 stage 3: the size check before a send (judge, submit, submit_batch, resend, the MCP warning)."""
import dataclasses
import unittest
from unittest import mock

from sampan import config, ctxguard, ctxstore, dispatch, send, tree
from sampan.status import State
from tests.test_send import CALLER_A, ID_A, ID_B, NOW, SID_B, Base

BIG, SMALL = 320_000, 100_000


def cfg_with(base, mode="warn", limit=250_000, roles=(("pm", 400_000),)):
    return dataclasses.replace(base, ctx=config.CtxCfg(mode, limit, roles, True))


class Measured(Base):
    """tokens of every target: self.tokens (a number, or None = cannot be read); counts the measurements."""

    def setUp(self):
        super().setUp()
        self.tokens, self.measured = BIG, 0
        p = mock.patch("sampan.ctxcheck.context_tokens", side_effect=self._tokens)
        p.start()
        self.addCleanup(p.stop)

    def _tokens(self, cfg, agent, profile, sid):
        self.measured += 1
        return self.tokens

    def mode(self, mode, **kw):
        self.cfg = cfg_with(self.cfg, mode, **kw)


class JudgeTest(Measured):
    def judge(self, kind="session", row=None, **kw):
        return ctxguard.judge(self.cfg, kind, row or self.rows["b"], **kw)

    def test_under_the_limit_is_ok(self):
        self.tokens = 250_000
        self.assertEqual(self.judge().action, "ok")

    def test_over_is_warn_by_default_and_block_in_block_mode(self):
        self.assertEqual(self.judge().action, "warn")
        self.mode("block")
        self.assertEqual(self.judge().action, "block")

    def test_a_terminal_is_never_checked_and_nothing_is_measured(self):
        self.mode("block")
        self.assertEqual(self.judge("terminal").action, "ok")
        self.assertEqual(self.measured, 0)

    def test_a_remote_sender_is_checked(self):
        self.mode("block")
        self.assertEqual(self.judge("unregistered").action, "block")

    def test_clear_and_compact_raw_are_free_other_raw_is_judged(self):
        self.mode("block")
        for text in ("/clear", "/compact", "/compact keep the tests", "  /clear "):
            self.assertEqual(self.judge(raw_text=text).action, "ok", text)
        self.assertEqual(self.judge(raw_text="/context").action, "block")
        self.assertEqual(self.judge(raw_text="/compactor").action, "block")

    def test_codex_and_stopped_targets_are_not_checked(self):
        self.mode("block")
        self.assertEqual(self.judge(row=self.rows["c"]).action, "ok")
        self.set_row("b", state=State.STOPPED)
        self.assertEqual(self.judge().action, "ok")
        self.assertEqual(self.measured, 0)

    def test_unknown_size_and_a_missing_row_let_it_through(self):
        self.mode("block")
        self.tokens = None
        self.assertEqual(self.judge().action, "ok")
        self.assertEqual(ctxguard.judge(self.cfg, "session", None).action, "ok")

    def test_a_check_that_raises_lets_the_send_through(self):
        self.mode("block")
        self.assertEqual(self.judge(tokens_fn=mock.Mock(side_effect=RuntimeError)).action, "ok")

    def test_session_limit_and_role_change_the_threshold(self):
        self.mode("block")
        ctxstore.set_field(self.cfg.state_dir, ID_B, "limit", 350_000)
        self.assertEqual(self.judge().action, "ok")
        ctxstore.set_field(self.cfg.state_dir, ID_B, "limit", None)
        ctxstore.set_field(self.cfg.state_dir, ID_B, "role", "pm")
        self.assertEqual(self.judge().action, "ok")  # 320k <= pm 400k
        self.tokens = 420_000
        self.assertEqual(self.judge().action, "block")

    def put_parent(self, child, parent, confirmed=True):
        def fn(t):
            e = t.ensure(child)
            e.parent, e.set_by = parent, "human"
            e.confirmed_at = "2026-12-12T00:00:00Z" if confirmed else ""
        tree.edit(self.cfg.state_dir, fn)

    def test_rule_7_child_to_its_confirmed_parent_only_warns(self):
        self.mode("block")
        self.put_parent(ID_A, ID_B)
        self.assertEqual(self.judge(sender_id=ID_A).action, "warn")

    def test_rule_7_is_one_way_and_needs_a_confirmed_edge(self):
        self.mode("block")
        self.put_parent(ID_B, ID_A)  # B is A's child: A -> B is parent -> child
        self.assertEqual(self.judge(sender_id=ID_A).action, "block")
        self.put_parent(ID_A, ID_B, confirmed=False)
        self.assertEqual(self.judge(sender_id=ID_A).action, "block")

    def test_a_broken_tree_json_counts_as_no_tree(self):
        self.mode("block")
        self.cfg.state_dir.mkdir(parents=True, exist_ok=True)
        (self.cfg.state_dir / "tree.json").write_text("{nope")
        self.assertEqual(self.judge(sender_id=ID_A).action, "block")

    def test_remote_text_fits_what_connect_keeps(self):
        v = self.judge()
        self.assertLessEqual(len(v.remote_text()), 100)

    def test_the_text_names_the_target_the_size_and_the_limit(self):
        v = self.judge()
        self.assertIn("b", v.text())
        self.assertIn("320k", v.text())
        self.assertIn("250k", v.text())


class SubmitCtxTest(Measured):
    def test_warn_sends_and_records_the_warning(self):
        d = self.submit()
        self.assertIsInstance(d, dispatch.Dispatch)
        self.assertEqual(self.stored(d.id).extra[ctxguard.WARN_KEY], {"tokens": BIG, "limit": 250_000, "source": "default"})
        self.assertIn("320k", ctxguard.warning_of(self.stored(d.id)))

    def test_block_returns_text_and_creates_nothing(self):
        self.mode("block")
        r = self.submit()
        self.assertIsInstance(r, str)
        self.assertIn("320k", r)
        self.assertEqual(dispatch.load(self.cfg.state_dir), [])
        self.assertEqual(list((self.cfg.state_dir / "outbox").glob("*")) if (self.cfg.state_dir / "outbox").exists() else [], [])

    def test_under_the_limit_has_no_warning_key(self):
        self.tokens = SMALL
        self.assertNotIn(ctxguard.WARN_KEY, self.submit().extra)

    def test_measured_once_per_send(self):
        self.submit()
        self.assertEqual(self.measured, 1)

    def test_terminal_caller_is_not_checked(self):
        self.mode("block")
        self.assertIsInstance(self.submit(caller=send.TERMINAL), dispatch.Dispatch)

    def test_raw_clear_goes_even_in_block_mode(self):
        self.mode("block")
        self.assertIsInstance(self.submit(message="/clear", raw=True), dispatch.Dispatch)

    def test_restore_true_on_a_running_target_is_still_checked(self):
        self.mode("block")
        self.assertIsInstance(self.submit(restore=True), str)


class BatchCtxTest(Measured):
    def batch(self, names=("b",), **kw):
        return send.submit_batch(self.cfg, mock.Mock(), CALLER_A, list(names), "hi", raw=False, notify=False, now=NOW,
                                 status_fn=self.status_fn, **kw)

    def test_warn_goes_with_its_own_warning(self):
        b = self.batch()
        self.assertEqual([ctxguard.warning_of(self.stored(d.id)) != "" for d in b.items], [True])

    def test_block_skips_that_target_and_not_the_others(self):
        self.mode("block")
        self.rows["d"] = dataclasses.replace(self.rows["b"], name="d", id="dddddddd-0000-4000-8000-000000000004", sid="d" * 8)
        self.tokens = BIG
        with mock.patch("sampan.ctxcheck.context_tokens", side_effect=lambda cfg, a, p, sid: BIG if sid == SID_B else SMALL):
            b = self.batch(("b", "d"))
        self.assertEqual([d.to_name for d in b.items], ["d"])
        self.assertEqual([n for n, _ in b.skipped], ["b"])
        self.assertIn("320k", b.skipped[0][1])

    def test_all_blocked_makes_no_batch(self):
        self.mode("block")
        r = self.batch()
        self.assertIsInstance(r, str)
        self.assertEqual(dispatch.load(self.cfg.state_dir), [])


class ResendCtxTest(Measured):
    def failed(self):
        d = self.submit()
        dispatch_failed = self.stored(d.id)
        with dispatch.transaction(self.cfg.state_dir) as items:
            x = next(i for i in items if i.id == d.id)
            x.state, x.status = "failed", "failed"
        return dispatch_failed.id

    def test_cli_resend_is_the_terminal_and_is_not_checked(self):
        did = self.failed()
        self.mode("block")
        r = send.resend(self.cfg, did, now=NOW, row=self.rows["b"], by_person=True)
        self.assertIsInstance(r, dispatch.Dispatch)

    def test_an_agents_resend_is_checked_block_and_warn(self):
        did = self.failed()
        self.mode("block")
        r = send.resend(self.cfg, did, now=NOW, row=self.rows["b"], caller_kind="session")
        self.assertIsInstance(r, str)
        self.assertEqual(self.stored(did).state, "failed")  # untouched
        self.mode("warn")
        r = send.resend(self.cfg, did, now=NOW, row=self.rows["b"], caller_kind="session")
        self.assertIsInstance(r, dispatch.Dispatch)
        self.assertIn(ctxguard.WARN_KEY, self.stored(did).extra)

    def test_no_row_means_not_measured(self):
        did = self.failed()
        self.mode("block")
        before = self.measured
        self.assertIsInstance(send.resend(self.cfg, did, now=NOW, caller_kind="session"), dispatch.Dispatch)
        self.assertEqual(self.measured, before)


if __name__ == "__main__":
    unittest.main()


class McpCtxTest(unittest.TestCase):
    """The MCP tools: a warn comes back as `warning`, a block as the tool error; nothing is created on a block."""

    def setUp(self):
        from tests import test_mcp_server as m
        self.m = m
        self.base = m.Base("setUp")
        self.base.setUp()
        self.addCleanup(self.base.doCleanups)
        p = mock.patch("sampan.ctxcheck.context_tokens", return_value=BIG)
        p.start()
        self.addCleanup(p.stop)

    def run_tool(self, name, args, mode="warn"):
        m, b = self.m, self.base
        b.cfg = cfg_with(b.cfg, mode)
        c = b.serve(m.Client([m.init(1), m.call(2, name, args)]), run=m.tmux_runner(), confirm=False)
        return c.response(2)

    def test_send_warns(self):
        r = self.run_tool("send", {"session": "b", "message": "hi"})
        self.assertFalse(r["result"]["isError"])
        self.assertIn("320k", self.m.tool_json(r)["warning"])
        self.assertEqual(len(self.base.dispatches()), 1)

    def test_send_blocks_with_the_text_and_no_dispatch(self):
        r = self.run_tool("send", {"session": "b", "message": "hi"}, mode="block")
        self.assertTrue(r["result"]["isError"])
        self.assertIn("320k", r["result"]["content"][0]["text"])
        self.assertEqual(self.base.dispatches(), [])

    def test_send_batch_items_carry_their_warning(self):
        r = self.run_tool("send_batch", {"sessions": ["b"], "message": "hi"})
        [item] = self.m.tool_json(r)["items"]
        self.assertIn("320k", item["warning"])
