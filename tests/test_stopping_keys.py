"""0.37: while a stop of a session is in progress (the `stopping` mark in tree-runtime.json) no key is pressed
into its pane by a delivery, a ring, a completion notice or `sampan rc`; the marks are forgotten when something else
stops or starts the session; a stop record stays valid only while the conversation has not moved."""
import ast
import json
import os
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from sampan import clock, dispatch, lights, rc, send, tree, treegate, treemarks
from sampan.registry import Row, load_rows
from tests import test_session_stop as stop_tests
from tests.fakes import FakeRunner
from tests.helpers import make_env, status_row
from tests.test_send import (
    CALLER_A,
    ID_A,
    ID_B,
    NOW,
    SID_A,
    SID_B,
    Base,
    assistant,
    later,
    tmux_runner,
    tmux_writes,
    user,
)


class StoppingBase(Base):
    def mark(self, target=ID_B, at=None, **more):
        at = at or NOW
        tree.edit_runtime(self.cfg.state_dir, lambda rt: rt.target(target).update(
            stopping={"pid": 1, "start": "s", "at": at.isoformat(), "op": "d1", **more}), now=at)

    def runtime_file(self):
        return Path(self.cfg.state_dir) / tree.RUNTIME_FILE


class DeliverTest(StoppingBase):
    def test_a_target_being_stopped_gets_no_paste_ring_or_key(self):
        d = self.submit()
        self.mark()
        run = tmux_runner()
        d = self.advance(run, d.id)
        self.assertEqual((d.state, d.reason), ("queued", send.REASON_STOPPING))
        self.assertEqual(tmux_writes(run), [])
        self.assertEqual(run.calls, [])  # not even a look at its screen

    def test_without_the_mark_the_same_dispatch_goes(self):
        d = self.submit()
        run = tmux_runner()
        d = self.advance(run, d.id)
        self.assertEqual(d.state, "sent")
        self.assertTrue(tmux_writes(run))

    def test_the_mark_of_another_session_does_not_matter(self):
        d = self.submit()
        self.mark(target=ID_A)
        self.assertEqual(self.advance(tmux_runner(), d.id).state, "sent")

    def test_a_mark_written_just_after_the_rounds_clock_still_counts(self):
        d = self.submit()
        self.mark(at=NOW + timedelta(seconds=2))
        self.assertEqual(self.advance(tmux_runner(), d.id).state, "queued")
        self.mark(at=NOW + timedelta(seconds=tree.STOPPING_SKEW_S + 30))  # a mark from the far future is not one
        self.assertEqual(self.advance(tmux_runner(), d.id).state, "sent")

    def test_an_old_mark_is_none(self):
        d = self.submit()
        self.mark()
        d = self.advance(tmux_runner(), d.id, later(tree.STOPPING_S + 5))
        self.assertEqual(d.state, "sent")

    def test_a_dispatch_that_waited_goes_once_the_mark_is_gone(self):
        d = self.submit()
        self.mark()
        self.advance(tmux_runner(), d.id)
        tree.clear_target(self.cfg.state_dir, ID_B, now=NOW)
        self.assertEqual(self.advance(tmux_runner(), d.id, later(3)).state, "sent")

    def test_codex_targets_are_not_queued_into_either(self):
        self.rows["c"] = dataclass_replace(self.rows["c"], id="cccccccc-0000-4000-8000-000000000003")
        d = self.submit(to="c")
        self.mark(target="cccccccc-0000-4000-8000-000000000003")
        run = FakeRunner(strict=True)
        d = self.advance(run, d.id)
        self.assertEqual((d.state, d.reason), ("queued", send.REASON_STOPPING))
        self.assertEqual(run.calls, [])

    def test_no_runtime_file_is_ever_created_by_sending(self):
        d = self.submit()
        self.advance(tmux_runner(), d.id)
        self.assertFalse(self.runtime_file().exists())

    def test_a_broken_runtime_file_counts_as_no_mark(self):
        self.runtime_file().parent.mkdir(parents=True, exist_ok=True)
        self.runtime_file().write_text("not json")
        d = self.submit()
        self.assertEqual(self.advance(tmux_runner(), d.id).state, "sent")


class NotifyStoppingTest(StoppingBase):
    def done_dispatch(self):
        d = self.submit(caller=CALLER_A, notify=True)
        self.advance(tmux_runner(), d.id)
        self.transcript(SID_B, [user(d.text), assistant("answer")])
        return d

    def test_the_completion_notice_is_not_pasted_into_a_pane_being_stopped(self):
        d = self.done_dispatch()
        self.mark(target=ID_A)
        run = tmux_runner()
        with mock.patch.object(send, "_utcnow", return_value=NOW):
            d = self.advance(run, d.id, later(5))
        self.assertEqual((d.state, d.notified), ("done", False))
        self.assertEqual(tmux_writes(run), [])
        self.assertIn(d.id, send.pending(self.cfg))  # still owed: it is tried again

    def test_the_notice_goes_once_the_stop_is_over(self):
        d = self.done_dispatch()
        self.mark(target=ID_A)
        with mock.patch.object(send, "_utcnow", return_value=NOW):
            self.advance(tmux_runner(), d.id, later(5))
        run = tmux_runner()
        with mock.patch.object(send, "_utcnow", return_value=later(tree.STOPPING_S + 10)):
            d = self.advance(run, d.id, later(tree.STOPPING_S + 10))
        self.assertTrue(d.notified)
        self.assertTrue(tmux_writes(run))


class RingTest(StoppingBase):
    def test_settle_ring_presses_no_key_while_stopping(self):
        row = self.rows["b"]
        items = SimpleNamespace(conn=object())
        with mock.patch("sampan.send.doorbell.ringing", return_value=object()), \
                mock.patch("sampan.send.doorbell.settle_ring") as settle:
            send._settle_ring(self.cfg, FakeRunner(strict=True), items_of([]), row, NOW, lambda s: None)
            self.assertTrue(settle.call_args.kwargs["keys"])
            self.mark()
            send._settle_ring(self.cfg, FakeRunner(strict=True), items_of([]), row, NOW, lambda s: None)
            self.assertFalse(settle.call_args.kwargs["keys"])
        del items


def items_of(lst):
    class Items(list):
        conn = object()
    return Items(lst)


def dataclass_replace(row, **kw):
    import dataclasses
    return dataclasses.replace(row, **kw)


class RcStoppingTest(StoppingBase):
    def test_rc_skips_a_session_being_stopped(self):
        row = status_row("b", id=ID_B, pane="%2", sid=SID_B)
        self.assertNotEqual(rc.skip_reason(self.cfg, row), "正在被停止")
        self.mark()
        with mock.patch.object(clock, "now_dt", return_value=NOW):
            self.assertEqual(rc.skip_reason(self.cfg, row), "正在被停止")
            plan = rc.plan_rc(self.cfg, [row], ["b"])
        self.assertEqual((plan.todo, [w for _n, w in plan.skip]), ([], ["正在被停止"]))


class ReplyTest(unittest.TestCase):
    def test_a_tree_record_is_no_reply(self):
        from sampan.dispatch import Dispatch
        mk = lambda **extra: Dispatch("d1", "a", "", "claude", "b", "claude", "alice", "t", "done", "2026-12-13T00:00:00+00:00",  # noqa: E731
                                      done_at="2026-12-13T00:01:00+00:00", extra=extra)
        self.assertIn("b", lights.replied_at([mk()]))
        self.assertEqual(lights.replied_at([mk(tree_op="stop")]), {})
        self.assertEqual(lights.replied_at([mk(wake=True)]), {})


class KeyPointsTest(unittest.TestCase):
    """Every place under src/sampan that presses a key into a pane is on this list, each with why it is safe while a stop
    of the target is in progress. A new place fails here until somebody decides."""

    NAMES = {"send_keys", "send_line", "paste_buffer", "to_claude", "to_codex", "load_buffer"}
    KNOWN = {
        ("deliver.py", "to_claude"): "primitive: its callers check (send._deliver, send._notify, doorbell.ring)",
        ("doorbell.py", "ring"): "reached from send._deliver (ring_for) and _settle_ring(keys), both checked",
        ("launch.py", "send_line"): "primitive for the launch line of a pane that has no agent",
        ("prompts.py", "send"): "answers a startup menu of an agent being started, not one being stopped",
        ("send.py", "_deliver"): "checked: stopping → wait",
        ("send.py", "_notify"): "checked: stopping → try later",
        ("session_run.py", "_cmd_new"): "a session that does not exist yet",
        ("session_run.py", "_stay_out"): "answers the exit question of the stop in progress (cmd_stop, cmd_move)",
        ("session_run.py", "_quit"): "the stop itself (cmd_stop, cmd_move, the tree stop helper)",
        ("session_run.py", "cmd_move"): "Escape of a person's own move",
        ("steps.py", "_escape"): "Remote Control reset: sampan rc is checked (rc.skip_reason), after a start it is new",
        ("steps.py", "_rc_reset"): "same",
        ("steps.py", "_rename_session"): "same",
        ("steps.py", "_to_disconnect"): "same",
        ("steps.py", "launch"): "starts an agent in a pane that has none",
        ("steps.py", "send_keys"): "primitive of the rc steps",
    }

    def found(self):
        out = set()
        root = Path(__file__).resolve().parents[1] / "src" / "sampan"
        for p in sorted(root.rglob("*.py")):
            tr = ast.parse(p.read_text())

            def visit(node, holder, rel=str(p.relative_to(root))):
                for ch in ast.iter_child_nodes(node):
                    h = ch.name if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef)) else holder
                    if isinstance(ch, ast.Call):
                        f = ch.func
                        n = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
                        if n in self.NAMES:
                            out.add((rel, holder))
                    visit(ch, h)
            visit(tr, "<module>")
        return out

    def test_every_place_that_presses_a_key_is_on_the_list(self):
        self.assertEqual(sorted(self.found() - set(self.KNOWN)), [],
                         "a place that presses keys into a pane: make it check tree.is_stopping, or say why not, then list it")

    def test_the_list_has_no_stale_entries(self):
        self.assertEqual(sorted(set(self.KNOWN) - self.found()), [])


# ---- clearing the marks -------------------------------------------------------------------------------------------

class ClearOnStopTest(unittest.TestCase):
    def setUp(self):
        self.h = stop_tests.StopTest("test_cmd_stop_fills_stopped_and_left")
        self.h.setUp()
        self.cfg = self.h.cfg

    def marks(self, ids):
        def fn(rt):
            for id_ in ids:
                rt.target(id_).update(stopping={"at": clock.now_iso()}, stopped_by={"by": "agent:p"})
        tree.edit_runtime(self.cfg.state_dir, fn, now=clock.now_dt())

    def ids(self):
        self.h.stop(self.h.runner(), names=("b",))  # busy: nothing is stopped, the registry gets written
        return {r.tmux: r.id for r in load_rows(self.cfg.registry_path)}

    def test_a_person_stopping_it_clears_its_marks_and_only_its(self):
        ids = self.ids()
        self.marks([ids["a"], ids["b"]])
        self.h.stop(self.h.runner(), names=("a",))
        rt = tree.load_runtime(self.cfg.state_dir)
        self.assertNotIn("stopped_by", rt.targets.get(ids["a"], {}))
        self.assertNotIn("stopping", rt.targets.get(ids["a"], {}))
        self.assertIn("stopped_by", rt.targets[ids["b"]])

    def test_no_runtime_file_none_is_created(self):
        self.h.stop(self.h.runner(), names=("a",))
        self.assertFalse((Path(self.cfg.state_dir) / tree.RUNTIME_FILE).exists())

    def test_a_clear_that_fails_does_not_fail_the_stop(self):
        ids = self.ids()
        self.marks([ids["a"]])
        (Path(self.cfg.state_dir) / tree.RUNTIME_FILE).write_text("not json")
        rc_ = self.h.stop(self.h.runner(), names=("a",))
        self.assertEqual(rc_, 0)
        self.assertEqual((Path(self.cfg.state_dir) / tree.RUNTIME_FILE).read_text(), "not json")
        log = Path(self.cfg.state_dir).parent
        del log

    def test_a_failure_is_written_to_the_action_log(self):
        from sampan import actionlog
        ids = self.ids()
        self.marks([ids["a"]])
        (Path(self.cfg.state_dir) / tree.RUNTIME_FILE).write_text("not json")
        self.h.stop(self.h.runner(), names=("a",))
        text = actionlog.log_path(self.cfg).read_text()
        self.assertIn("不影響這次操作", text)


class ClearOnRestoreTest(unittest.TestCase):
    def test_launching_clears_the_marks_of_the_session(self):
        from sampan import restore
        cfg = make_env(Path(tempfile.mkdtemp()))
        row = Row("x", "claude", "alice", "00000000-0000-4000-8000-000000000001", "/c", id="eeeeeeee-0000-4000-8000-000000000005")
        tree.edit_runtime(cfg.state_dir, lambda rt: rt.target(row.id).update(stopped_by={"by": "agent:p"}), now=clock.now_dt())
        tmux = mock.Mock()
        live = SimpleNamespace(panes=[SimpleNamespace(pane_id="%1", session="x", command="zsh")])
        with mock.patch("sampan.restore.steps.launch"):
            restore._launch(cfg, tmux, row, live, lambda _l: None, lambda _s: None, False)
        self.assertNotIn("stopped_by", tree.load_runtime(cfg.state_dir).targets.get(row.id, {}))

    def test_a_dry_run_clears_nothing(self):
        from sampan import restore
        cfg = make_env(Path(tempfile.mkdtemp()))
        row = Row("x", "claude", "alice", "00000000-0000-4000-8000-000000000001", "/c", id="eeeeeeee-0000-4000-8000-000000000005")
        tree.edit_runtime(cfg.state_dir, lambda rt: rt.target(row.id).update(stopped_by={"by": "agent:p"}), now=clock.now_dt())
        live = SimpleNamespace(panes=[SimpleNamespace(pane_id="%1", session="x", command="zsh")])
        with mock.patch("sampan.restore.steps.launch"):
            restore._launch(cfg, mock.Mock(), row, live, lambda _l: None, lambda _s: None, True)
        self.assertIn("stopped_by", tree.load_runtime(cfg.state_dir).targets[row.id])

    def test_clear_never_raises(self):
        cfg = make_env(Path(tempfile.mkdtemp()))
        with mock.patch.object(tree, "clear_target", side_effect=RuntimeError("boom")):
            tree.edit_runtime(cfg.state_dir, lambda rt: rt.target("x").update(stopped_by={}), now=clock.now_dt())
            treemarks.clear(cfg, rows=[SimpleNamespace(id="x")])


# ---- stop records ---------------------------------------------------------------------------------------------------

class StopRecordTest(Base):
    def row(self):
        return Row("b", "claude", "alice", SID_B, "/c", id=ID_B)

    def record(self, **kw):
        rec = treegate.stop_record(self.cfg, self.row(), "agent:" + ID_A, agent=(4242, "Sat Dec 13 12:00:00 2026"))
        rec.update(kw)
        return rec

    def test_a_record_of_an_untouched_conversation_is_valid(self):
        self.transcript(SID_B, [user("hi"), assistant("ok")])
        rec = self.record()
        self.assertEqual(set(rec), {"by", "at", "session_id", "transcript", "agent"})
        self.assertTrue(treegate.stop_record_valid(self.cfg, self.row(), rec))

    def test_the_old_process_never_makes_it_invalid(self):
        self.transcript(SID_B, [user("hi")])
        self.assertTrue(treegate.stop_record_valid(self.cfg, self.row(), self.record()))  # its pid is long gone

    def test_a_different_conversation_id_invalidates(self):
        self.transcript(SID_B, [user("hi")])
        rec = self.record()
        row = Row("b", "claude", "alice", SID_A, "/c", id=ID_B)
        self.assertFalse(treegate.stop_record_valid(self.cfg, row, rec))

    def test_a_conversation_that_grew_or_was_touched_invalidates(self):
        self.transcript(SID_B, [user("hi")])
        rec = self.record()
        self.transcript(SID_B, [user("hi"), assistant("more")])
        self.assertFalse(treegate.stop_record_valid(self.cfg, self.row(), rec))
        self.transcript(SID_B, [user("hi")])
        rec = self.record()
        path = next(self.cfg.home.rglob(f"{SID_B}.jsonl"))
        st = os.stat(path)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
        self.assertFalse(treegate.stop_record_valid(self.cfg, self.row(), rec))

    def test_a_conversation_file_that_appeared_or_vanished_invalidates(self):
        rec = self.record()  # no file yet
        self.assertIsNone(rec["transcript"])
        self.assertFalse(treegate.stop_record_valid(self.cfg, self.row(), rec))  # nothing to compare: not trusted
        self.transcript(SID_B, [user("hi")])
        self.assertFalse(treegate.stop_record_valid(self.cfg, self.row(), rec))
        rec = self.record()
        next(self.cfg.home.rglob(f"{SID_B}.jsonl")).unlink()
        self.assertFalse(treegate.stop_record_valid(self.cfg, self.row(), rec))

    def test_a_running_agent_is_compared_by_pid_and_start_only_then(self):
        self.transcript(SID_B, [user("hi")])
        rec = self.record()
        self.assertTrue(treegate.stop_record_valid(self.cfg, self.row(), rec, live_agent=(4242, "Sat Dec 13 12:00:00 2026")))
        self.assertFalse(treegate.stop_record_valid(self.cfg, self.row(), rec, live_agent=(4243, "x")))

    def test_a_record_that_is_not_an_agents_is_a_persons(self):
        self.transcript(SID_B, [user("hi")])
        for bad in (None, "human", {}, {"by": "human"}, {"by": "agent:x", "session_id": SID_A}):
            self.assertFalse(treegate.stop_record_valid(self.cfg, self.row(), bad), bad)
        self.assertEqual(json.loads(json.dumps(self.record()))["by"], "agent:" + ID_A)

    def test_a_codex_record_uses_the_rollout(self):
        from tests.test_send import TID_C
        row = Row("c", "codex", "codex", TID_C, "/c", id="cccccccc-0000-4000-8000-000000000003")
        self.rollout(TID_C, [{"type": "event_msg", "payload": {"type": "token_count", "info": None}}])
        rec = treegate.stop_record(self.cfg, row, "agent:x")
        self.assertIsNotNone(rec["transcript"])
        self.assertTrue(treegate.stop_record_valid(self.cfg, row, rec))
        self.rollout(TID_C, [{"type": "event_msg", "payload": {"type": "token_count", "info": None}}] * 2)
        self.assertFalse(treegate.stop_record_valid(self.cfg, row, rec))


class PendingTest(unittest.TestCase):
    def d(self, id_, frm, to, state="queued", **kw):
        extra = kw.pop("extra", {})
        return dispatch.Dispatch(id_, "x", "", "claude", "y", "claude", "alice", "t", state, "2026-12-13T00:00:00+00:00",
                                 from_id=frm, to_id=to, from_kind="session", extra=extra, **kw)

    def test_sent_received_queued_and_owed_notices_count(self):
        items = [self.d("a1", "T", "O"), self.d("a2", "O", "T", "sent"), self.d("a3", "O", "T"),
                 self.d("a4", "T", "O", "done", notify=True, notified=False),
                 self.d("a5", "T", "O", "done", notify=True, notified=True), self.d("a6", "T", "O", "done"),
                 self.d("a7", "O", "T", "done", notify=True), self.d("a8", "X", "Y")]
        self.assertEqual([x.id for x in treegate.pending_for(items, "T")], ["a1", "a2", "a3", "a4"])

    def test_tree_records_and_ignored_ids_never_count(self):
        items = [self.d("t1", "P", "T", "sent", extra={"tree_op": "stop"}), self.d("t2", "P", "T", extra={"wake": True}),
                 self.d("n1", "O", "T", "sent")]
        self.assertEqual([x.id for x in treegate.pending_for(items, "T")], ["n1"])
        self.assertEqual(treegate.pending_for(items, "T", ignore=["n1"]), [])

    def test_a_finished_batch_item_owes_through_its_first_item(self):
        a = self.d("b1", "T", "O", "done", notify=True, batch="b0001")
        b = self.d("b2", "T", "P", "sent", batch="b0001")
        self.assertEqual([x.id for x in treegate.pending_for([a, b], "T")], ["b2"])
        b.state = "done"
        self.assertEqual([x.id for x in treegate.pending_for([a, b], "T")], ["b1"])


if __name__ == "__main__":
    unittest.main()
