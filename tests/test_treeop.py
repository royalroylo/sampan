"""stop_child: the record, the helper that does the stop, the MCP tool (0.37 stage 7)."""
import os
import unittest
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from unittest import mock

from sampan import dispatch, send, tree, treegate, treeop, update
from sampan.registry import write_rows
from sampan.send import Caller
from sampan.status import State
from tests import test_mcp_server as mcp
from tests.fakes import FakeRunner, cp
from tests.helpers import status_row
from tests.test_treegate import NOW, S1, S2, S3, S4, SINGLE, rows
from tests.test_treegate import Base as GateBase


class RecordTest(GateBase):
    def setUp(self):
        super().setUp()
        write_rows(self.cfg.registry_path, rows(), "t", self.cfg.history_dir)
        self.lead, self.w1 = rows()[0], rows()[1]

    def make_op(self):
        return treeop.create(self.cfg, self.lead, self.w1, "stop", NOW)

    def test_the_record_is_a_sent_dispatch_marked_as_an_op(self):
        d = self.make_op()
        got = dispatch.load(self.cfg.state_dir)[0]
        self.assertEqual((got.state, got.from_id, got.to_id, got.notify, got.extra[treeop.TREE_OP]), ("sent", S1, S2, True, "stop"))
        self.assertTrue(treeop.is_tree_op(got))
        self.assertEqual(got.id, d.id)

    def test_it_is_not_mail_for_the_target_and_cannot_be_resent(self):
        d = self.make_op()
        self.assertFalse(send.needs_settling(d, S2))
        self.assertIn("重新呼叫", send.resend_refusal(d))
        self.assertIn("停止 w1", send.notice_text(replace(d, state="done")))
        self.assertIn("失敗", send.notice_text(replace(d, state="failed", reason="x")))

    def test_it_can_be_cancelled_until_committed(self):
        d = self.make_op()
        self.assertIsNone(send.cancel_refusal(d))
        d.extra[treeop.STATE] = "committed"
        self.assertIn("不能取消", send.cancel_refusal(d))

    def advance(self, did, now, helper_alive=True):
        with mock.patch.object(treeop, "helper_alive", lambda run, h: helper_alive):
            return send.advance(self.cfg, FakeRunner(strict=True), did, sleep=lambda s: None, status_fn=lambda c, r, snapshot_fn=None: [],
                                now=now)

    def test_a_record_without_a_helper_is_given_a_grace_period(self):
        d = self.make_op()
        self.assertEqual(self.advance(d.id, NOW + timedelta(seconds=treeop.GRACE_S - 1)).state, "sent")
        late = self.advance(d.id, NOW + timedelta(seconds=treeop.GRACE_S + 1))
        self.assertEqual(late.state, "failed")
        self.assertIn("沒有啟動", late.reason)

    def test_a_dead_helper_fails_the_record_and_a_live_one_does_not(self):
        d = self.make_op()
        treeop._set_helper(self.cfg, d.id, 4242, "start")
        self.assertEqual(self.advance(d.id, NOW + timedelta(minutes=5), helper_alive=True).state, "sent")
        dead = self.advance(d.id, NOW + timedelta(minutes=5), helper_alive=False)
        self.assertEqual(dead.state, "failed")
        self.assertIn("結果不明", dead.reason)

    def test_helper_alive_compares_the_start_time(self):
        run = FakeRunner().on(["ps", "-o", "lstart="], cp(out="Sun Dec 13 12:00:00 2026\n"))
        self.assertTrue(treeop.helper_alive(run, {"pid": 5, "start": "2026-12-13T12:00:00"}))
        self.assertFalse(treeop.helper_alive(run, {"pid": 5, "start": "2026-12-13T11:00:00"}))  # a reused pid
        self.assertFalse(treeop.helper_alive(run, None))
        self.assertFalse(treeop.helper_alive(FakeRunner().on(["ps", "-o", "lstart="], cp(rc=1)), {"pid": 5, "start": "x"}))

    def test_spawn_records_the_pid_at_once_and_a_failed_start_says_so(self):
        d = self.make_op()
        proc = mock.Mock(pid=777)
        run = FakeRunner().on(["ps", "-o", "lstart="], cp(out="Sun Dec 13 12:00:00 2026\n"))
        calls = []
        pid = treeop.spawn_helper(self.cfg, run, d.id, popen=lambda *a, **k: calls.append((a, k)) or proc)
        self.assertEqual(pid, 777)
        (argv,), kw = calls[0]
        self.assertEqual(argv[-3:], ["tree-op", "run", d.id])
        self.assertTrue(kw["start_new_session"])
        self.assertNotIn("CLAUDECODE", kw["env"])
        self.assertEqual(kw["env"]["SAMPAN_STATE_DIR"], str(self.cfg.state_dir))
        self.assertEqual(dispatch.load(self.cfg.state_dir)[0].extra[treeop.HELPER]["pid"], 777)

        def boom(*a, **k):
            raise OSError("no")
        self.assertIsNone(treeop.spawn_helper(self.cfg, run, d.id, popen=boom))


class HelperTest(GateBase):
    def setUp(self):
        super().setUp()
        write_rows(self.cfg.registry_path, rows(), "t", self.cfg.history_dir)
        self.d = treeop.create(self.cfg, rows()[0], rows()[1], "stop", NOW)
        self.msgs, self.stops, self.empty = [], [], True

    def stop_fn(self, ok=True, why="忙碌中", timed=False):
        def wrapper(cfg, run, out, **kw):
            self.stops.append((kw["names"], kw["timeout"], tree.stopping_of(tree.load_runtime(cfg.state_dir), S2, NOW) is not None))
            if ok:
                kw["stopped"].extend(kw["names"])
                return
            kw["why"][kw["names"][0]] = why
            if timed:
                kw["timed"].extend(kw["names"])
        return wrapper

    def world_fn(self, **over):
        return lambda cfg, run, now, items=None: self.world(items=items or (), **over)

    def runner(self):
        return FakeRunner(strict=True).on(["ps", "-o", "lstart="], cp(out="Sun Dec 13 12:00:00 2026\n"))

    def go(self, **kw):
        defaults = dict(world_fn=self.world_fn(), empty_fn=lambda cfg, run, st: self.empty, stop_fn=self.stop_fn(), now_fn=lambda: NOW)
        defaults.update(kw)
        return treeop.run_stop(self.cfg, self.runner(), self.d.id, self.msgs.append, sleep=lambda s: None, **defaults)

    def record(self):
        return next(x for x in dispatch.load(self.cfg.state_dir) if x.id == self.d.id)

    def runtime(self):
        return tree.load_runtime(self.cfg.state_dir)

    def test_a_stop_that_works_records_who_stopped_it_and_finishes(self):
        with mock.patch.object(treegate, "stop_record", lambda cfg, row, by: {"by": by, "session_id": row.session_id}):
            self.assertEqual(self.go(), 0, self.msgs)
        d = self.record()
        self.assertEqual((d.state, d.extra[treeop.STATE]), ("done", "committed"))
        self.assertIn("已停止 w1", d.reply)
        rt = self.runtime()
        self.assertEqual(rt.targets[S2]["stopped_by"]["by"], f"agent:{S1}")
        self.assertNotIn("stopping", rt.targets[S2])
        self.assertEqual(len(rt.events_of("target", S2, "stop")), 1)
        self.assertEqual(self.stops[0][0], ["w1"])
        self.assertTrue(self.stops[0][2])  # the mark was on while the stop ran

    def test_the_calls_own_record_does_not_block_its_own_rule_7(self):
        self.assertEqual(self.go(world_fn=lambda cfg, run, now, items=None: self.world(items=items)), 0)

    def test_a_rule_that_stopped_holding_refuses_and_sends_nothing(self):
        self.assertEqual(self.go(world_fn=self.world_fn(st={S2: {"agent_status": "busy"}})), 2)
        self.assertEqual(self.stops, [])
        d = self.record()
        self.assertEqual(d.state, "failed")
        self.assertIn("忙碌", d.reason)
        self.assertFalse(self.runtime().targets.get(S2, {}).get("stopping"))
        self.assertNotIn(treeop.STATE, d.extra)  # not committed

    def test_an_input_box_with_text_is_not_wiped(self):
        self.empty = False
        self.assertEqual(self.go(), 2)
        self.assertEqual(self.stops, [])
        self.assertIn("輸入框", self.record().reason)

    def test_a_cancelled_record_is_left_alone(self):
        with dispatch.transaction(self.cfg.state_dir) as items:
            send._finish(items[0], "cancelled", NOW, "已取消")
        self.assertEqual(self.go(), 2)
        self.assertEqual(self.stops, [])
        self.assertEqual(self.record().state, "cancelled")

    def test_only_a_fresh_unclaimed_stop_record_is_run(self):
        self.assertEqual(self.go(now_fn=lambda: NOW + timedelta(seconds=treeop.START_S + 5)), 2)
        self.assertIn("太舊", "\n".join(self.msgs))
        self.assertEqual(self.stops, [])
        self.assertEqual(treeop.run_stop(self.cfg, self.runner(), "zzzz", self.msgs.append, now_fn=lambda: NOW), 2)

    def test_a_record_that_is_not_a_stop_is_not_run(self):
        with dispatch.transaction(self.cfg.state_dir) as items:
            items[0].extra = {}
        self.assertEqual(self.go(), 2)
        self.assertEqual(self.stops, [])

    def test_a_second_helper_cannot_claim_it(self):
        self.assertEqual(self.go(), 0)
        self.assertEqual(self.go(), 2)  # already done
        d2 = treeop.create(self.cfg, rows()[0], rows()[1], "stop", NOW)
        treeop._set_helper(self.cfg, d2.id, os.getppid(), "x")
        with mock.patch.object(treeop, "helper_alive", lambda run, h: True):
            self.d = d2
            self.assertEqual(self.go(), 2)
        self.assertIn("別的 helper", "\n".join(self.msgs))

    def test_a_stop_that_did_not_happen_fails_the_record_and_clears_the_mark(self):
        self.assertEqual(self.go(stop_fn=self.stop_fn(ok=False, why="忙碌中")), 2)
        d = self.record()
        self.assertEqual(d.state, "failed")
        self.assertIn("忙碌中", d.reason)
        self.assertNotIn("stopping", self.runtime().targets.get(S2, {}))
        self.assertNotIn("stopped_by", self.runtime().targets.get(S2, {}))

    def test_a_timeout_says_the_exit_may_still_be_in_the_input_box(self):
        self.assertEqual(self.go(stop_fn=self.stop_fn(ok=False, why="90 秒內沒結束", timed=True)), 2)
        self.assertIn("輸入框裡", self.record().reason)
        self.assertIn("stopping", self.runtime().targets.get(S2, {}))  # left to run out, nothing is pasted meanwhile

    def test_an_unexpected_error_still_fails_the_record_and_clears_the_mark(self):
        def boom(*a, **k):
            raise RuntimeError("x")
        self.assertEqual(self.go(stop_fn=boom), 2)
        self.assertEqual(self.record().state, "failed")
        self.assertNotIn("stopping", self.runtime().targets.get(S2, {}))

    def test_a_stop_that_worked_but_could_not_be_recorded_says_so(self):
        with mock.patch.object(treegate, "stop_record", side_effect=OSError("disk")):
            self.assertEqual(self.go(), 0)
        d = self.record()
        self.assertEqual(d.state, "done")
        self.assertIn("沒記下", d.reply)

    def test_the_action_log_has_the_start_and_the_result(self):
        from sampan import actionlog
        with mock.patch.object(treegate, "stop_record", lambda cfg, row, by: {"by": by}):
            self.go()
        text = actionlog.log_path(self.cfg).read_text()
        self.assertIn("stop_child w1", text)
        self.assertIn("結果=ok", text)


class ToolTest(mcp.Base, GateBase):
    """The MCP tool, with the helper not really started."""
    EXTRA = SINGLE

    def setUp(self):
        mcp.Base.setUp(self)
        self.tmp = Path(self._tmp.name)
        pv = mock.patch.object(update, "current_version", lambda: "0.37.0")
        pv.start()
        self.addCleanup(pv.stop)
        self.make(SINGLE)
        write_rows(self.cfg.registry_path, rows(), "t", self.cfg.history_dir)
        self.caller = Caller("lead", "alice", "claude", "%1", id=S1)
        self.spawned = []
        p = mock.patch.object(treeop, "spawn_helper", lambda cfg, run, did, **k: self.spawned.append(did) or 4242)
        p.start()
        self.addCleanup(p.stop)

    def status_fn(self, cfg, run, snapshot_fn=None):
        mk = lambda n, i, **kw: status_row(n, State.RUNNING, id=i, agent_status="idle", last=mcp.NOW - timedelta(hours=3), sid="x", pane="%1", **kw)  # noqa: E731
        return [mk("lead", S1), mk("w1", S2), mk("w2", S3), mk("keep", S4)]

    def call(self, session="w1", caller=None, seen=True, **kw):
        c = self.serve(mcp.Client([mcp.init(1), mcp.call(2, "stop_child", {"session": session})]), run=FakeRunner(strict=True),
                       caller=caller or self.caller, resolve=lambda: caller or self.caller, **kw)
        return c.response(2)

    def seen_ok(self):  # nobody attached, but the lights want a look (seen.json) so the target is not 待看
        from sampan import lights
        for n in ("lead", "w1", "w2", "keep"):
            lights.mark_seen(self.cfg.state_dir, n, mcp.NOW)

    def run_call(self, session="w1", **kw):
        self.seen_ok()
        with mock.patch.object(treegate.Tmux, "attach_times", lambda self_: {}):
            return self.call(session, **kw)

    def test_a_call_that_passes_records_the_op_and_starts_the_helper(self):
        r = self.run_call()
        self.assertFalse(r["result"]["isError"], mcp.tool_text(r))
        out = mcp.tool_json(r)
        self.assertEqual((out["state"], out["session"]), ("sent", "w1"))
        self.assertEqual(self.spawned, [out["dispatch"]])
        [d] = [x for x in self.dispatches() if x.id == out["dispatch"]]
        self.assertEqual((d.from_id, d.to_id), (S1, S2))

    def test_it_is_not_an_acting_tool_so_no_approval_mark(self):
        tools = {t["name"]: t for t in mcp_tools()}
        self.assertNotIn("_meta", tools["stop_child"])

    def test_switch_off_refuses_and_writes_no_file(self):
        self.make(SINGLE.replace("enabled = true", "enabled = false"))
        r = self.run_call()
        self.assertTrue(r["result"]["isError"])
        self.assertIn("總開關", mcp.tool_text(r))
        self.assertFalse((self.cfg.state_dir / "tree-runtime.json").exists())
        self.assertEqual(self.spawned, [])

    def test_a_server_not_started_by_an_agent_refuses(self):
        r = self.run_call(parent_agent=False)
        self.assertTrue(r["result"]["isError"])
        self.assertEqual(self.spawned, [])

    def test_an_unregistered_or_unsure_caller_refuses(self):
        for caller in (Caller(None, "", "claude", None, kind="unregistered"), Caller("x", "alice", "claude", "%1", id="")):
            r = self.run_call(caller=caller)
            self.assertTrue(r["result"]["isError"])
        self.assertEqual(self.spawned, [])

    def test_a_target_that_is_not_a_child_is_refused_and_still_counted(self):
        r = self.run_call("keep")
        self.assertIn("直屬下級", mcp.tool_text(r))
        r = self.run_call("nope")
        self.assertTrue(r["result"]["isError"])
        self.assertEqual(len(tree.load_runtime(self.cfg.state_dir).events_of("caller", S1, "call")), 2)

    def test_the_hourly_limit_applies_to_calls_that_would_pass(self):
        for _ in range(6):
            self.run_call("keep")
        r = self.run_call("w1")
        self.assertIn("每小時最多", mcp.tool_text(r))
        self.assertEqual(self.spawned, [])

    def test_a_busy_child_is_refused_without_using_the_quota(self):
        rows_ = self.status_fn
        self.status_fn = lambda cfg, run, snapshot_fn=None: [replace(s, agent_status="busy") if s.id == S2 else s for s in rows_(cfg, run)]
        for _ in range(8):
            r = self.run_call("w1")
            self.assertIn("忙碌", mcp.tool_text(r))
        self.assertEqual(len(tree.load_runtime(self.cfg.state_dir).events_of("caller", S1, "call")), 0)

    def test_restore_child_refuses_what_the_caller_did_not_stop(self):
        out = self.serve(mcp.Client([mcp.init(1), mcp.call(2, "restore_child", {"session": "w1"})]), run=FakeRunner(strict=True),
                         caller=self.caller, resolve=lambda: self.caller).response(2)
        self.assertTrue(out["result"]["isError"])
        self.assertEqual(self.spawned, [])


def mcp_tools():
    from sampan import mcp_server
    return mcp_server.tools_list(True)


if __name__ == "__main__":
    unittest.main()


class RestoreRecordTest(GateBase):
    def setUp(self):
        super().setUp()
        write_rows(self.cfg.registry_path, rows(), "t", self.cfg.history_dir)
        self.lead, self.w1 = rows()[0], rows()[1]

    def test_the_wake_record_is_an_ordinary_reattach_marked_as_a_tree_wake(self):
        d = treeop.create_restore(self.cfg, self.lead, self.w1, NOW)
        got = dispatch.load(self.cfg.state_dir)[0]
        self.assertEqual((got.state, got.from_id, got.to_id, got.raw), ("queued", S1, S2, True))
        self.assertTrue(got.extra["restore"] and got.extra["wake"] and got.extra["tree"])
        self.assertEqual(got.id, d.id)

    def test_a_second_call_for_the_same_target_is_a_conflict(self):
        treeop.create_restore(self.cfg, self.lead, self.w1, NOW)
        with self.assertRaises(treeop.Conflict):
            treeop.create_restore(self.cfg, self.lead, self.w1, NOW)

    def test_a_persons_reattach_already_waiting_is_not_doubled(self):
        with dispatch.transaction(self.cfg.state_dir) as items:
            did = dispatch.new_id(items.ids)
            dispatch.write_outbox(self.cfg.state_dir, did, "hi")
            items.append(dispatch.Dispatch(did, "p", "", "claude", "w1", "claude", "", "hi", "queued", "2026-12-13T00:00:00",
                                           to_id=S2, from_kind="session", extra={"restore": True}))
        with self.assertRaises(treeop.Conflict):
            treeop.create_restore(self.cfg, self.lead, self.w1, NOW)

    def test_a_wake_is_not_inbox_mail_and_not_part_of_a_line(self):
        treeop.create_restore(self.cfg, self.lead, self.w1, NOW)
        items = dispatch.load(self.cfg.state_dir)
        self.assertEqual(send._next_group(items, items[0], replace(self.w1_row(), agent="claude")), [])

    def w1_row(self):
        return status_row("w1", State.RUNNING, id=S2, agent_status="idle", sid="x", pane="%2")

    def test_a_running_target_finishes_the_wake_without_pasting(self):
        d = treeop.create_restore(self.cfg, self.lead, self.w1, NOW)
        run = FakeRunner(strict=True)
        got = send.advance(self.cfg, run, d.id, sleep=lambda s: None, now=NOW,
                           status_fn=lambda c, r, snapshot_fn=None: [self.w1_row()])
        self.assertEqual(got.state, "done")
        self.assertIn("已接回", got.reply)
        self.assertEqual([c for c in run.calls if "send-keys" in c["args"] or "paste-buffer" in c["args"]], [])


class LimitsBlockTest(unittest.TestCase):
    def test_block_turns_a_count_warning_into_a_refusal(self):
        from sampan import limits
        cnt = mock.Mock(total=5, by_owner={})
        lim = mock.Mock(count_mode="warn", owners=(), pressure_guard=False)
        self.assertEqual(limits.decide(cnt, lim, 5, "x", 1, False).kind, "warn")
        self.assertEqual(limits.decide(cnt, lim, 5, "x", 1, False, block=True).kind, "refuse")


class RecheckTest(GateBase):
    def setUp(self):
        super().setUp()
        write_rows(self.cfg.registry_path, rows(), "t", self.cfg.history_dir)
        self.d = treeop.create_restore(self.cfg, rows()[0], rows()[1], NOW)

    def test_a_record_that_waited_too_long_is_not_launched(self):
        why = treeop.recheck_restore(self.cfg, FakeRunner(strict=True), self.d, NOW + timedelta(seconds=treeop.WAKE_MAX_AGE_S + 1))
        self.assertIn("放太久", why)

    def test_a_rule_that_stopped_holding_gives_its_reason(self):
        with mock.patch.object(treegate, "gate_restore", lambda w, c, t: treegate.deny("不是你停的")):
            why = treeop.recheck_restore(self.cfg, FakeRunner(strict=True), self.d, NOW, world_fn=lambda cfg, run, now, items=None: self.world(items=items))
        self.assertIn("不是你停的", why)

    def test_an_unreadable_state_is_a_no(self):
        def boom(*a, **k):
            raise OSError("x")
        self.assertIn("讀不到", treeop.recheck_restore(self.cfg, FakeRunner(strict=True), self.d, NOW, world_fn=boom))

    def test_fail_wake_finishes_only_a_queued_record(self):
        treeop.fail_wake(self.cfg, self.d.id, "no", NOW)
        got = dispatch.load(self.cfg.state_dir)[0]
        self.assertEqual((got.state, got.reason), ("failed", "no"))


class ConcurrentStopTest(GateBase):
    def setUp(self):
        super().setUp()
        write_rows(self.cfg.registry_path, rows(), "t", self.cfg.history_dir)
        self.lead, self.w1 = rows()[0], rows()[1]

    def test_a_second_stop_record_for_the_same_target_is_refused(self):
        treeop.create(self.cfg, self.lead, self.w1, "stop", NOW)
        with self.assertRaises(treeop.Conflict):
            treeop.create(self.cfg, self.lead, self.w1, "stop", NOW)
        treeop.create(self.cfg, self.lead, rows()[2], "stop", NOW)  # another target is fine

    def test_a_finished_stop_record_does_not_block_the_next(self):
        d = treeop.create(self.cfg, self.lead, self.w1, "stop", NOW)
        treeop._done(self.cfg, d.id, NOW, "ok")
        treeop.create(self.cfg, self.lead, self.w1, "stop", NOW)

    def test_gate_stop_refuses_while_a_stop_record_is_open_but_not_for_its_own(self):
        d = treeop.create(self.cfg, self.lead, self.w1, "stop", NOW)
        w = self.world(items=dispatch.load(self.cfg.state_dir))
        self.assertIn("已經有一個", treegate.gate_stop(w, S1, S2).reason)
        self.assertTrue(treegate.gate_stop(w, S1, S2, ignore=(d.id,)).ok)

    def test_an_open_wake_record_counts_as_unfinished_work(self):
        treeop.create_restore(self.cfg, self.lead, self.w1, NOW)
        self.assertIn("已經有一個", treegate.gate_stop(self.world(items=dispatch.load(self.cfg.state_dir)), S1, S2).reason)

    def test_gate_stop_refuses_while_a_stopping_mark_is_live(self):
        tree.edit_runtime(self.cfg.state_dir, lambda rt: rt.target(S2).__setitem__("stopping", {"pid": 1, "start": "x", "at": NOW.isoformat(), "op": "stop"}), now=NOW)
        self.assertIn("正在被停止", treegate.gate_stop(self.world(), S1, S2).reason)

    def test_a_helper_clears_only_its_own_mark(self):
        mark = {"pid": os.getpid() + 1, "start": "x", "at": NOW.isoformat(), "op": "stop"}
        tree.edit_runtime(self.cfg.state_dir, lambda rt: rt.target(S2).__setitem__("stopping", mark), now=NOW)
        treeop._unmark(self.cfg, S2, lambda: NOW)
        self.assertEqual(tree.load_runtime(self.cfg.state_dir).targets[S2]["stopping"], mark)
        mine = {**mark, "pid": os.getpid()}
        tree.edit_runtime(self.cfg.state_dir, lambda rt: rt.target(S2).__setitem__("stopping", mine), now=NOW)
        treeop._unmark(self.cfg, S2, lambda: NOW)
        self.assertNotIn("stopping", tree.load_runtime(self.cfg.state_dir).targets.get(S2, {}))


class HeartbeatTest(GateBase):
    def test_a_beat_renews_only_this_processs_mark(self):
        old = (NOW - timedelta(seconds=100)).isoformat()
        mine = {"pid": os.getpid(), "start": "x", "at": old, "op": "stop"}
        tree.edit_runtime(self.cfg.state_dir, lambda rt: rt.target(S2).__setitem__("stopping", mine), now=NOW)
        treeop._Heartbeat(self.cfg, S2, lambda: NOW).beat()
        self.assertEqual(tree.load_runtime(self.cfg.state_dir).targets[S2]["stopping"]["at"], NOW.astimezone(__import__("datetime").timezone.utc).isoformat(timespec="seconds"))
        other = {**mine, "pid": os.getpid() + 1}
        tree.edit_runtime(self.cfg.state_dir, lambda rt: rt.target(S2).__setitem__("stopping", other), now=NOW)
        treeop._Heartbeat(self.cfg, S2, lambda: NOW).beat()
        self.assertEqual(tree.load_runtime(self.cfg.state_dir).targets[S2]["stopping"]["at"], old)

    def test_the_thread_beats_until_stopped(self):
        import time as t
        mine = {"pid": os.getpid(), "start": "x", "at": (NOW - timedelta(seconds=100)).isoformat(), "op": "stop"}
        tree.edit_runtime(self.cfg.state_dir, lambda rt: rt.target(S2).__setitem__("stopping", mine), now=NOW)
        hb = treeop._Heartbeat(self.cfg, S2, lambda: NOW, every=0.05)
        hb.start()
        t.sleep(0.3)
        hb.stop()
        self.assertNotEqual(tree.load_runtime(self.cfg.state_dir).targets[S2]["stopping"]["at"], mine["at"])
