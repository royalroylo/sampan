"""An agent's reattach of a big conversation: 400k refused, above 250k only with a context_k that is not too low
(ctxcheck), at the send, at the batch, at resend and once more when the launch is claimed. A person's are not looked at."""
import dataclasses
import json
import unittest
from unittest import mock

from sampan import ctxcheck, dispatch, mcp_server, send
from sampan.send import TERMINAL, Caller
from sampan.status import State
from tests import test_mcp_server as mcp
from tests.fakes import FakeRunner
from tests.helpers import status_row
from tests.test_send import ID_B, NOW, SID_B, TID_C, later
from tests.test_send_restore import ID_D, SID_D2, RestoreBase, stopped

AGENT = Caller("a", "alice", "claude", "%1", id="aaaaaaaa-0000-4000-8000-000000000001")
UNREGISTERED = Caller(None, "", "claude", None, kind="unregistered")


class Sizes:
    """Context tokens by conversation id, standing in for the conversation files."""

    def __init__(self, testcase, sizes):
        self.sizes = dict(sizes)
        p = mock.patch("sampan.ctxcheck.context_tokens", side_effect=lambda cfg, agent, profile, sid: self.sizes.get(sid))
        self.mock = p.start()
        testcase.addCleanup(p.stop)


class SubmitTest(RestoreBase):
    def setUp(self):
        super().setUp()
        self.sizes = Sizes(self, {SID_B: 100_000})

    def go(self, tokens, **kw):
        self.sizes.sizes[SID_B] = tokens
        return self.submit(restore=True, caller=kw.pop("caller", AGENT), **kw)

    def test_up_to_the_soft_limit_needs_nothing(self):
        for tokens in (0, 100_000, 250_000):
            with self.subTest(tokens):
                self.assertNotIsInstance(self.go(tokens), str)

    def test_above_the_soft_limit_needs_a_context_k_that_is_not_low(self):
        why = self.go(250_001)
        self.assertIsInstance(why, str)
        self.assertIn("context_k", why)
        self.assertIn("251k", why)  # the measured number, rounded up, tells the agent what to send
        low = self.go(300_000, context_k=299)
        self.assertIn("context_k=299", low)
        self.assertIn("300", low)
        self.assertEqual(dispatch.load(self.cfg.state_dir), [])

    def test_a_number_that_is_enough_goes_through_and_is_kept(self):
        d = self.go(300_000, context_k=300)
        self.assertNotIsInstance(d, str, d)
        self.assertEqual(self.stored(d.id).extra["context_k"], 300)
        d = self.go(300_001, context_k=301)
        self.assertNotIsInstance(d, str, d)
        self.assertIn("context_k", self.go(300_001, context_k=300))  # rounded up: 300001 needs 301

    def test_above_the_hard_limit_nothing_is_enough(self):
        why = self.go(400_001, context_k=999)
        self.assertIn("只有人能接回", why)
        self.assertNotIn("context_k", why)
        self.assertNotIsInstance(self.go(400_000, context_k=400), str)  # exactly the limit is allowed (with its number)

    def test_a_size_that_cannot_be_measured_does_not_refuse(self):
        self.sizes.sizes.pop(SID_B)
        self.assertNotIsInstance(self.submit(restore=True, caller=AGENT), str)

    def test_a_person_at_the_terminal_is_not_looked_at(self):
        self.assertNotIsInstance(self.go(900_000, caller=TERMINAL), str)
        self.sizes.mock.assert_not_called()

    def test_an_unregistered_agent_is_held_to_the_limits_too(self):
        self.assertIn("只有人能接回", self.go(450_000, caller=UNREGISTERED))

    def test_a_target_that_is_running_is_not_held_to_the_restore_limits(self):
        # 0.39: the send-time check (ctxguard, default warn) measures a running target once and only warns; the restore
        # limits above (context_k, hard_ctx) are for a stopped one
        self.up()
        self.sizes.sizes[SID_B] = 900_000
        self.assertNotIsInstance(self.submit(restore=True, caller=AGENT), str)
        self.assertEqual(self.sizes.mock.call_count, 1)

    def test_the_limits_come_from_the_tree_section_without_the_switch(self):
        cfg = dataclasses.replace(self.cfg, tree=dataclasses.replace(self.cfg.tree, soft_ctx=50_000, hard_ctx=60_000))
        self.cfg = cfg
        self.assertFalse(cfg.tree.enabled)
        self.assertIn("context_k", self.go(55_000))
        self.assertIn("只有人能接回", self.go(65_000))

    def test_a_context_k_is_not_kept_without_restore(self):
        self.up()
        d = self.submit(caller=AGENT, context_k=5)
        self.assertEqual(self.stored(d.id).extra, {})


class BatchTest(RestoreBase):
    def setUp(self):
        super().setUp()
        self.rows["d"] = stopped("d", ID_D, SID_D2)
        self.sizes = Sizes(self, {SID_B: 300_000, SID_D2: 100_000})

    def batch(self, **kw):
        return send.submit_batch(self.cfg, FakeRunner(strict=True), kw.pop("caller", AGENT), ["b", "d"], "hi", raw=False,
                                 notify=False, now=NOW, status_fn=self.status_fn, restore=True, **kw)

    def test_each_target_is_judged_on_its_own_number(self):
        b = self.batch()
        self.assertEqual([d.to_name for d in b.items], ["d"])
        self.assertEqual([n for n, _w in b.skipped], ["b"])
        self.assertIn("context_k", b.skipped[0][1])
        b = self.batch(context_k={"b": 300, "d": 1})
        self.assertEqual({d.to_name: d.extra.get("context_k") for d in b.items}, {"b": 300, "d": 1})
        b = self.batch(context_k={"b": 10})
        self.assertEqual([n for n, _w in b.skipped], ["b"])
        self.assertIn("context_k=10", b.skipped[0][1])

    def test_over_the_hard_limit_is_skipped(self):
        self.sizes.sizes[SID_B] = 500_000
        b = self.batch(context_k={"b": 999})
        self.assertEqual([n for n, _w in b.skipped], ["b"])
        self.assertIn("只有人能接回", b.skipped[0][1])

    def test_nobody_left_is_not_a_batch(self):
        self.sizes.sizes[SID_D2] = 500_000
        why = self.batch()
        self.assertIsInstance(why, str)
        self.assertIn("沒有可以送的 session", why)

    def test_a_person_is_not_looked_at(self):
        b = self.batch(caller=TERMINAL)
        self.assertEqual(sorted(d.to_name for d in b.items), ["b", "d"])


class ClaimTest(RestoreBase):
    """The size is measured once more when the launch is claimed: a dispatch sent while the target ran and not asked
    about then, or one whose conversation grew."""

    def setUp(self):
        super().setUp()
        self.sizes = Sizes(self, {SID_B: 100_000})

    def sent_while_running(self, caller=AGENT, **kw):
        self.up()
        d = self.submit(restore=True, caller=caller, **kw)
        self.assertNotIsInstance(d, str, d)
        self.set_row("b", state=State.STOPPED, agent_status="-", pane=None, tmux_alive=False)
        return d

    def test_an_agents_dispatch_over_the_soft_limit_fails_by_itself_at_the_claim(self):
        d = self.sent_while_running()
        self.sizes.sizes[SID_B] = 300_000
        d = self.advance(FakeRunner(strict=True), d.id)
        self.assertEqual(d.state, "failed")
        self.assertIn("context_k", d.reason)
        self.start.assert_not_called()

    def test_over_the_hard_limit_fails_whatever_number_was_given(self):
        d = self.sent_while_running(context_k=999)
        self.sizes.sizes[SID_B] = 450_000
        d = self.advance(FakeRunner(strict=True), d.id)
        self.assertEqual(d.state, "failed")
        self.assertIn("只有人能接回", d.reason)
        self.start.assert_not_called()

    def test_a_number_that_still_holds_passes_and_the_launch_goes_on(self):
        d = self.sent_while_running(context_k=300)
        self.sizes.sizes[SID_B] = 300_000
        d = self.advance(FakeRunner(strict=True), d.id)
        self.assertEqual((d.state, self.phase(d.id)), ("queued", "starting"))
        self.start.assert_called_once()

    def test_only_the_dispatch_that_is_too_big_fails_the_rest_of_the_group_goes_on(self):
        agent_d = self.sent_while_running()
        person_d = self.submit(restore=True, caller=TERMINAL, message="from me")
        self.assertNotIsInstance(person_d, str, person_d)
        self.sizes.sizes[SID_B] = 300_000
        self.advance(FakeRunner(strict=True), agent_d.id)
        self.assertEqual(self.stored(agent_d.id).state, "failed")
        self.assertEqual((self.stored(person_d.id).state, self.phase(person_d.id)), ("queued", "starting"))
        self.start.assert_called_once()

    def test_a_person_sent_dispatch_is_never_measured(self):
        d = self.sent_while_running(caller=TERMINAL)
        self.sizes.sizes[SID_B] = 900_000
        d = self.advance(FakeRunner(strict=True), d.id)
        self.assertEqual((d.state, self.phase(d.id)), ("queued", "starting"))
        self.sizes.mock.assert_not_called()

    def test_it_is_measured_once_not_every_round(self):
        d = self.restore_submit(caller=AGENT)
        self.advance(FakeRunner(strict=True), d.id)
        self.advance(FakeRunner(strict=True), d.id, later(5))
        self.advance(FakeRunner(strict=True), d.id, later(10))
        # one at the send, one at the claim; the rounds that only wait measure nothing
        self.assertEqual(self.sizes.mock.call_count, 2)


class ResendTest(RestoreBase):
    def setUp(self):
        super().setUp()
        self.sizes = Sizes(self, {SID_B: 300_000})

    def failed(self, **kw):
        d = self.submit(restore=True, caller=AGENT, context_k=300, **kw)
        self.assertNotIsInstance(d, str, d)
        with dispatch.transaction(self.cfg.state_dir) as items:
            x = next(i for i in items if i.id == d.id)
            x.state, x.status, x.reason = "failed", "failed", "boom"
        return d

    def test_the_old_number_never_carries_over(self):
        d = self.failed()
        self.assertEqual(self.stored(d.id).extra["context_k"], 300)
        self.sizes.sizes[SID_B] = 100_000
        r = send.resend(self.cfg, d.id, now=NOW, row=self.rows["b"])
        self.assertNotIsInstance(r, str, r)
        self.assertNotIn("context_k", self.stored(d.id).extra)

    def test_a_stopped_target_over_the_soft_limit_needs_a_new_number(self):
        d = self.failed()
        why = send.resend(self.cfg, d.id, now=NOW, row=self.rows["b"])
        self.assertIn("context_k", why)
        self.assertEqual(self.stored(d.id).state, "failed")
        ok = send.resend(self.cfg, d.id, now=NOW, row=self.rows["b"], context_k=300)
        self.assertNotIsInstance(ok, str, ok)
        self.assertEqual(self.stored(d.id).extra["context_k"], 300)

    def test_without_the_row_the_claim_decides(self):
        d = self.failed()
        r = send.resend(self.cfg, d.id, now=NOW)
        self.assertNotIsInstance(r, str, r)
        self.assertNotIn("context_k", self.stored(d.id).extra)
        d = self.advance(FakeRunner(strict=True), d.id)
        self.assertEqual(d.state, "failed")  # measured again at the claim, and no number now
        self.assertIn("context_k", d.reason)

    def test_a_person_resending_an_agents_reattach_is_told_to_reattach_first(self):
        d = self.failed()
        why = send.resend(self.cfg, d.id, now=NOW, row=self.rows["b"], by_person=True)
        self.assertIn("先 sampan restore", why)
        self.assertNotIn("context_k", why)
        self.sizes.sizes[SID_B] = 900_000
        self.assertIn("先 sampan restore", send.resend(self.cfg, d.id, now=NOW, row=self.rows["b"], by_person=True))

    def test_a_dispatch_a_person_sent_is_resent_without_a_look(self):
        d = self.submit(restore=True, caller=TERMINAL)
        with dispatch.transaction(self.cfg.state_dir) as items:
            x = next(i for i in items if i.id == d.id)
            x.state, x.status = "failed", "failed"
        self.sizes.mock.reset_mock()
        self.sizes.sizes[SID_B] = 900_000
        r = send.resend(self.cfg, d.id, now=NOW, row=self.rows["b"])
        self.assertNotIsInstance(r, str, r)
        self.sizes.mock.assert_not_called()


class MeasureTest(unittest.TestCase):
    def test_codex_is_measured_from_its_rollout(self):
        from tests.test_send import Base

        class T(Base):
            def runTest(self):
                pass
        t = T()
        t.setUp()
        self.addCleanup(t._tmp.cleanup)
        t.rollout(TID_C, [{"type": "event_msg", "payload": {"type": "token_count", "info": {
            "last_token_usage": {"input_tokens": 321_000}, "model_context_window": 900_000}}}])
        self.assertEqual(ctxcheck.context_tokens(t.cfg, "codex", "codex", TID_C), 321_000)
        self.assertIsNone(ctxcheck.context_tokens(t.cfg, "codex", "codex", "00000000-0000-0000-0000-000000000000"))

    def test_an_unreadable_conversation_is_unknown_not_a_crash(self):
        with mock.patch("sampan.status._activity", side_effect=OSError("gone")):
            self.assertIsNone(ctxcheck.context_tokens(None, "claude", "alice", "sid"))

    def test_the_number_is_rounded_up_to_the_thousand(self):
        self.assertEqual([ctxcheck.need_k(n) for n in (1, 1000, 1001, 250_001)], [1, 1, 2, 251])

    def test_problem_without_a_number_to_give(self):
        import tempfile
        from pathlib import Path

        from tests.helpers import make_env
        cfg = make_env(Path(tempfile.mkdtemp()))
        self.assertIn("負責人", ctxcheck.problem(cfg, 300_000, 999, ask_number=False))
        self.assertIsNone(ctxcheck.problem(cfg, 250_000, None, ask_number=False))
        self.assertIsNone(ctxcheck.problem(cfg, None, None))

    def test_a_bool_is_not_a_number(self):
        import tempfile
        from pathlib import Path

        from tests.helpers import make_env
        cfg = make_env(Path(tempfile.mkdtemp()))
        self.assertIn("context_k", ctxcheck.problem(cfg, 300_000, True))


class McpTest(mcp.Base):
    def setUp(self):
        super().setUp()
        self.rows["b"] = status_row("b", State.STOPPED, sid=SID_B, agent_status="-", id=ID_B)
        self.rows["d"] = status_row("d", State.STOPPED, sid=SID_D2, agent_status="-", id=ID_D)
        self.sizes = Sizes(self, {SID_B: 300_000, SID_D2: 100_000})

    def run_tools(self, *calls):
        c = self.serve(mcp.Client([mcp.init(1)] + [mcp.call(i + 2, n, a) for i, (n, a) in enumerate(calls)]),
                       run=FakeRunner(strict=True), confirm=False)
        return [c.response(i + 2) for i in range(len(calls))]

    def test_send_asks_for_the_number_and_takes_it(self):
        refused, ok = self.run_tools(("send", {"session": "b", "message": "hi", "restore": True}),
                                     ("send", {"session": "b", "message": "hi", "restore": True, "context_k": 300}))
        self.assertTrue(refused["result"]["isError"])
        self.assertIn("context_k", mcp.tool_text(refused))
        self.assertFalse(ok["result"]["isError"])
        [d] = self.dispatches()
        self.assertEqual(d.extra["context_k"], 300)

    def test_a_bad_number_is_an_argument_error(self):
        for bad in (0, -1, "300", 1.5, True):
            with self.subTest(bad):
                [r] = self.run_tools(("send", {"session": "b", "message": "hi", "restore": True, "context_k": bad}))
                self.assertTrue(r["result"]["isError"])
                self.assertIn("context_k", mcp.tool_text(r))
        self.assertEqual(self.dispatches(), [])

    def test_send_batch_takes_numbers_by_session(self):
        [r] = self.run_tools(("send_batch", {"sessions": ["b", "d"], "message": "hi", "restore": True,
                                             "context_k": {"b": 300}}))
        body = mcp.tool_json(r)
        self.assertEqual([i["session"] for i in body["items"]], ["b", "d"])
        self.assertEqual({d.to_name: d.extra.get("context_k") for d in self.dispatches()}, {"b": 300, "d": None})

    def test_send_batch_skips_the_one_without_a_number(self):
        [r] = self.run_tools(("send_batch", {"sessions": ["b", "d"], "message": "hi", "restore": True}))
        body = mcp.tool_json(r)
        self.assertEqual([i["session"] for i in body["items"]], ["d"])
        self.assertEqual([s["session"] for s in body["skipped"]], ["b"])
        self.assertIn("context_k", body["skipped"][0]["reason"])

    def test_send_batch_context_k_must_be_an_object_of_numbers(self):
        for bad in (300, [300], {"b": "x"}, {"b": 0}):
            with self.subTest(bad):
                [r] = self.run_tools(("send_batch", {"sessions": ["b"], "message": "hi", "restore": True,
                                                     "context_k": bad}))
                self.assertTrue(r["result"]["isError"])

    def test_resend_takes_a_new_number_and_drops_the_old(self):
        d = send.submit(self.cfg, FakeRunner(strict=True), mcp.CALLER_A, "b", "hi", notify=False, now=NOW,
                        status_fn=self.status_fn, restore=True, context_k=300)
        self.assertNotIsInstance(d, str, d)
        with dispatch.transaction(self.cfg.state_dir) as items:
            x = next(i for i in items if i.id == d.id)
            x.state, x.status, x.reason = "failed", "failed", "boom"
            x.from_id = ""
        # the first is refused (stopped, 300k, no number now); a second call, after it, carries a new number
        c = self.serve(mcp.Client([mcp.init(1), mcp.call(2, "resend", {"dispatch_id": d.id})]),
                       run=FakeRunner(strict=True), confirm=False)
        self.assertTrue(c.response(2)["result"]["isError"])
        self.assertIn("context_k", mcp.tool_text(c.response(2)))
        c = self.serve(mcp.Client([mcp.init(1), mcp.call(2, "resend", {"dispatch_id": d.id, "context_k": 301})]),
                       run=FakeRunner(strict=True), confirm=False)
        self.assertFalse(c.response(2)["result"]["isError"], c.response(2))
        self.assertEqual(next(x for x in self.dispatches() if x.id == d.id).extra["context_k"], 301)

    def test_two_keys_for_one_session_are_refused(self):
        [r] = self.run_tools(("send_batch", {"sessions": ["b"], "message": "hi", "restore": True,
                                             "context_k": {"b": 300, ID_B: 310}}))
        self.assertTrue(r["result"]["isError"])
        self.assertIn("同一個 session", mcp.tool_text(r))
        self.assertEqual(self.dispatches(), [])

    def test_resend_with_an_unreadable_registry_is_not_a_tool_error(self):
        d = send.submit(self.cfg, FakeRunner(strict=True), mcp.CALLER_A, "d", "hi", notify=False, now=NOW,
                        status_fn=self.status_fn, restore=True)
        self.assertNotIsInstance(d, str, d)
        with dispatch.transaction(self.cfg.state_dir) as items:
            x = next(i for i in items if i.id == d.id)
            x.state, x.status, x.reason = "failed", "failed", "boom"
            x.from_id = ""
        from sampan.registry import RegistryError

        real, calls = self.status_fn, []

        def broken_once(cfg, run, snapshot_fn=None):  # the look at the target fails; what comes after reads fine
            calls.append(1)
            if len(calls) == 1:
                raise RegistryError("unreadable")
            return real(cfg, run, snapshot_fn=snapshot_fn)
        with mock.patch.object(self, "status_fn", broken_once):
            c = self.serve(mcp.Client([mcp.init(1), mcp.call(2, "resend", {"dispatch_id": d.id})]),
                           run=FakeRunner(strict=True), confirm=False)
        self.assertGreaterEqual(len(calls), 1)
        self.assertNotIn("unreadable", mcp.tool_text(c.response(2)))

    def test_the_limits_in_a_message_are_not_rounded_down(self):
        import tempfile
        from pathlib import Path

        from tests.helpers import make_env
        cfg = make_env(Path(tempfile.mkdtemp()))
        cfg = dataclasses.replace(cfg, tree=dataclasses.replace(cfg.tree, soft_ctx=250_500, hard_ctx=400_500))
        self.assertIn("250.5k", ctxcheck.problem(cfg, 260_000, None))
        self.assertIn("400.5k", ctxcheck.problem(cfg, 410_000, None))

    def test_the_schemas_describe_the_number(self):
        tools = {t["name"]: t for t in mcp_server.tools_list(True)}
        for name in ("send", "send_batch", "resend"):
            prop = tools[name]["inputSchema"]["properties"]["context_k"]
            for word in ("250k", "400k", "核准"):
                self.assertIn(word, prop["description"], (name, word))
            self.assertNotIn("context_k", tools[name]["inputSchema"]["required"])
        self.assertEqual(tools["send_batch"]["inputSchema"]["properties"]["context_k"]["type"], "object")
        json.dumps(tools)  # serialisable


if __name__ == "__main__":
    unittest.main()
