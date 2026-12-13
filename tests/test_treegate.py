"""The rules of stop_child / restore_child as functions of a World, the rate limit and the cooldowns (0.37 stage 6)."""
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from sampan import clock, tree, treegate, update
from sampan.dispatch import Dispatch
from sampan.registry import Row
from sampan.status import State
from tests.helpers import TOML, make_env, status_row

S1, S2, S3, S4 = (f"{i}{i}{i}{i}{i}{i}{i}{i}-0000-4000-8000-00000000000{i}" for i in range(1, 5))
NOW = datetime(2026, 12, 13, 12, 0, 0, tzinfo=timezone.utc)
LONG_AGO = NOW - timedelta(hours=3)
SINGLE = f'\n[tree]\nmode = "single"\nowner = "alice"\nnever_stop = ["{S4}"]\ny10_checked = true\nenabled = true\n'
MULTI = (f'\n[limits.owners]\nalice = ["alice"]\nbob = ["work"]\n[tree]\nmode = "multi"\nroot = "{S1}"\nnever_stop = ["{S4}"]\n'
         "y10_checked = true\nenabled = true\n")


def rows():
    return [Row("lead", "claude", "alice", "x1", "/c", id=S1), Row("w1", "claude", "alice", "x2", "/c", id=S2),
            Row("w2", "claude", "work", "x3", "/c", id=S3), Row("keep", "claude", "alice", "x4", "/c", id=S4)]


def dsp(did, frm, to, state="sent", **kw):
    d = Dispatch(did, "a", "alice", "claude", "b", "claude", "alice", "hi", state, NOW.isoformat(), from_id=frm, to_id=to, **kw)
    return d


class Base(unittest.TestCase):
    EXTRA = SINGLE

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        p = mock.patch.object(update, "current_version", lambda: "0.37.0")
        p.start()
        self.addCleanup(p.stop)
        self.make(self.EXTRA)

    def make(self, extra):
        self.cfg = make_env(self.tmp, TOML + extra)
        tree.edit(self.cfg.state_dir, self.setup_tree)
        self.stamp()

    def setup_tree(self, t):
        for child in (S2, S3):
            e = t.ensure(child)
            e.parent, e.set_by, e.set_at, e.confirmed_at = S1, "human", NOW.isoformat(), NOW.isoformat()

    def stamp(self, **over):
        base = {"at": clock.now_iso(), "by": "human", "version": "0.37.0", "y10_checked": True, "root": self.cfg.tree.root, "mode": self.cfg.tree.mode,
                "owner": self.cfg.tree.owner, "never_stop_hash": treegate.never_stop_hash(self.cfg.tree.never_stop)}
        tree.edit(self.cfg.state_dir, lambda t: t.extra.__setitem__(tree.STAMP_KEY, {**base, **over}))

    def world(self, *, st=None, items=(), attach=None, rt=None, seen=None, now=NOW, lead_state=State.RUNNING, rows_=None, **over):
        """Defaults: lead and its children w1 (S2) and w2 (S3) running and idle since long ago, nobody attached."""
        def mk(name, id_, **kw):
            args = dict(agent_status="idle", last=LONG_AGO, id=id_, sid="x", pane="%1")
            args.update(kw)
            return status_row(name, State.RUNNING, **args)
        status = {S1: mk("lead", S1), S2: mk("w1", S2), S3: mk("w2", S3, profile="work"), S4: mk("keep", S4)}
        for id_, kw in (st or {}).items():
            status[id_] = (kw if not isinstance(kw, dict) else mk(status[id_].name, id_, **kw))
        w = treegate.World(self.cfg, tree.load(self.cfg.state_dir), rt or tree.load_runtime(self.cfg.state_dir), rows_ or rows(),
                           list(status.values()), list(items), attach if attach is not None else {},
                           seen if seen is not None else {s.name: now for s in status.values()}, now)
        for k, v in over.items():
            setattr(w, k, v)
        return w

    def stop(self, w=None, target=S2, caller=S1, **kw):
        w = w or self.world(**kw)
        return treegate.gate_common(w, caller, target) if not treegate.gate_common(w, caller, target).ok \
            else treegate.gate_stop(w, caller, target)


class CommonTest(Base):
    def test_a_registered_agent_with_a_direct_child_of_its_owner_passes(self):
        self.assertTrue(treegate.gate_common(self.world(), S1, S2).ok)

    def test_the_switch_must_be_on(self):
        self.make(SINGLE.replace("enabled = true", "enabled = false"))
        v = treegate.gate_common(self.world(), S1, S2)
        self.assertFalse(v.ok)
        self.assertIn("總開關", v.reason)
        self.make(SINGLE)
        tree.edit(self.cfg.state_dir, lambda t: t.extra.pop(tree.STAMP_KEY))
        self.assertIn("戳記", treegate.gate_common(self.world(), S1, S2).reason)

    def test_who_calls_matters(self):
        for caller, word in (("", "登記"), (None, "登記"), (S4 + "x", "登記")):
            self.assertIn(word, treegate.gate_common(self.world(), caller, S2).reason)
        rs = rows()
        rs[0] = replace(rs[0], state="retired")
        self.assertIn("retired", treegate.gate_common(self.world(rows_=rs), S1, S2).reason)
        rs = rows()
        rs[0] = replace(rs[0], agent="codex")
        self.assertIn("Codex", treegate.gate_common(self.world(rows_=rs), S1, S2).reason)

    def test_the_target_must_exist_and_not_be_retired(self):
        self.assertIn("登記表", treegate.gate_common(self.world(), S1, "ffffffff-0000-4000-8000-000000000000").reason)
        self.assertIn("登記表", treegate.gate_common(self.world(), S1, "").reason)
        rs = rows()
        rs[1] = replace(rs[1], state="retired")
        self.assertIn("retired", treegate.gate_common(self.world(rows_=rs), S1, S2).reason)

    def test_only_a_direct_child_counts_and_only_a_confirmed_one(self):
        self.assertIn("直屬下級", treegate.gate_common(self.world(), S1, S4).reason)  # no parent
        self.assertIn("直屬下級", treegate.gate_common(self.world(), S2, S1).reason)  # upwards
        self.assertIn("直屬下級", treegate.gate_common(self.world(), S1, S1).reason)  # itself

        def fn(t):
            e = t.ensure(S4)
            e.parent, e.set_by = S1, f"new_session:{S1}"
        tree.edit(self.cfg.state_dir, fn)
        self.assertIn("直屬下級", treegate.gate_common(self.world(), S1, S4).reason)  # not confirmed

    def test_a_grandchild_is_not_a_direct_child(self):
        def fn(t):
            e = t.ensure(S4)
            e.parent, e.set_by, e.confirmed_at = S2, "human", "t"
        tree.edit(self.cfg.state_dir, fn)
        self.assertIn("直屬下級", treegate.gate_common(self.world(), S1, S4).reason)

    def test_never_stop_is_checked_by_id_not_by_name(self):
        def fn(t):
            e = t.ensure(S4)
            e.parent, e.set_by, e.confirmed_at = S1, "human", "t"
        tree.edit(self.cfg.state_dir, fn)
        self.assertIn("never_stop", treegate.gate_common(self.world(), S1, S4).reason)
        rs = rows()
        rs[3] = replace(rs[3], tmux="renamed")  # a rename does not get it out
        self.assertIn("never_stop", treegate.gate_common(self.world(rows_=rs), S1, S4).reason)

    def test_another_owner_is_refused_and_an_empty_owner_is_nobody_in_multi(self):
        self.make(MULTI)
        self.assertTrue(treegate.gate_common(self.world(), S1, S2).ok)
        self.assertIn("同一個 owner", treegate.gate_common(self.world(), S1, S3).reason)
        rs = rows()
        rs[0] = replace(rs[0], profile="nobody")  # no owner at all: two empty owners are not the same person here
        rs[1] = replace(rs[1], profile="nobody")
        self.assertIn("同一個 owner", treegate.gate_common(self.world(rows_=rs), S1, S2).reason)

    def test_multi_same_owner_passes_and_root_has_no_extra_reach(self):
        self.make(MULTI)
        tree.edit(self.cfg.state_dir, lambda t: setattr(t.ensure(S3), "parent", S2))  # w2 (bob) under w1 (alice)
        self.assertIn("直屬下級", treegate.gate_common(self.world(), S1, S3).reason)  # root does not reach a grandchild
        self.assertIn("owner", treegate.gate_common(self.world(), S2, S3).reason)  # and nobody crosses owners


class StopTest(Base):
    def test_an_idle_old_unwatched_child_can_be_stopped(self):
        self.assertTrue(self.stop().ok)

    def test_busy_is_transient_and_other_states_are_hard(self):
        for status in ("busy", "working", "shell"):
            v = self.stop(st={S2: {"agent_status": status}})
            self.assertEqual((v.ok, v.kind), (False, treegate.TRANSIENT), status)
        for status in ("waiting", "-", "unknown"):
            v = self.stop(st={S2: {"agent_status": status}})
            self.assertEqual((v.ok, v.kind), (False, treegate.HARD), status)

    def test_a_session_that_is_not_running_is_not_stopped(self):
        v = self.stop(st={S2: status_row("w1", State.STOPPED, id=S2)})
        self.assertIn("沒有在跑", v.reason)

    def test_a_worktree_session_is_not_stopped(self):
        rs = rows()
        rs[1] = replace(rs[1], cwd="/w/.claude/worktrees/x")
        self.assertIn("worktree", self.stop(rows_=rs).reason)

    def test_pending_dispatches_block_it_and_the_calls_own_record_does_not(self):
        self.assertIn("未完成", self.stop(items=[dsp("aaaa", S3, S2, "queued")]).reason)
        self.assertIn("未完成", self.stop(items=[dsp("aaaa", S2, S3, "sent")]).reason)
        self.assertTrue(self.stop(items=[dsp("aaab", S3, S2, "done", notify=False)]).ok)
        op = dsp("bbbb", S1, S2, "sent")
        op.extra["tree_op"] = "stop"
        self.assertIn("已經有一個", self.stop(items=[op]).reason)  # somebody else's open stop
        self.assertTrue(treegate.gate_stop(self.world(items=[op]), S1, S2, ignore=("bbbb",)).ok)  # the call's own
        plain = dsp("cccc", S1, S2, "sent")
        self.assertFalse(self.stop(items=[plain]).ok)
        w = self.world(items=[plain])
        self.assertTrue(treegate.gate_stop(w, S1, S2, ignore=("cccc",)).ok)

    def test_a_finished_dispatch_whose_notice_is_owed_blocks_it(self):
        d = dsp("dddd", S2, S3, "done", notify=True)
        d.from_kind = "session"
        d.done_at = LONG_AGO.isoformat()
        self.assertIn("未完成", self.stop(items=[d]).reason)

    def test_a_running_child_under_it_blocks_even_an_unconfirmed_one(self):
        def fn(t):
            e = t.ensure(S4)
            e.parent, e.set_by = S2, f"new_session:{S2}"  # claims to be under w1, not confirmed
        tree.edit(self.cfg.state_dir, fn)
        self.assertIn("底下還有在跑", self.stop().reason)
        self.assertTrue(self.stop(st={S4: status_row("keep", State.STOPPED, id=S4)}).ok)

    def test_somebody_attached_blocks_it(self):
        self.assertIn("接在", self.stop(attach={"w1": (1, None)}).reason)
        self.assertTrue(self.stop(attach={"w1": (0, LONG_AGO)}).ok)

    def test_an_unseen_session_is_not_stopped_unless_it_reported_to_the_parent(self):
        recent = NOW - timedelta(hours=1)
        unseen = dict(st={S2: {"last": recent}}, attach={"w1": (0, LONG_AGO)}, seen={"w1": LONG_AGO})
        self.assertIn("待看", self.stop(**unseen).reason)
        reported = dsp("eeee", S2, S1, "done")
        reported.done_at = (NOW - timedelta(minutes=50)).isoformat()
        self.assertTrue(self.stop(items=[reported], **unseen).ok)
        mixed = dsp("ffff", S3, S2, "done")  # a report to somebody else does not count as the parent looking
        mixed.done_at = (NOW - timedelta(minutes=50)).isoformat()
        self.assertIn("待看", self.stop(items=[mixed], **unseen).reason)

    def test_recent_activity_blocks_it_until_idle_min(self):
        v = self.stop(st={S2: {"last": NOW - timedelta(minutes=10)}}, attach={"w1": (0, NOW)}, seen={"w1": NOW})
        self.assertFalse(v.ok)
        self.assertEqual(v.retry_at, NOW - timedelta(minutes=10) + timedelta(minutes=30))
        self.assertIn("之後再試", v.text())
        self.assertIn("讀不到", self.stop(st={S2: {"last": None}}).reason)

    def test_idle_min_zero_turns_the_rule_off(self):
        self.make(SINGLE + "idle_min = 0\n")
        self.assertTrue(self.stop(st={S2: {"last": NOW}}, attach={"w1": (0, NOW)}, seen={"w1": NOW}).ok)

    def test_regrace_after_a_restore(self):
        def fn(rt):
            rt.add_event("target", S2, "restore", NOW - timedelta(minutes=10))
        tree.edit_runtime(self.cfg.state_dir, fn, now=NOW)
        v = self.stop()
        self.assertIn("剛被接回", v.reason)
        self.assertEqual(v.retry_at, NOW - timedelta(minutes=10) + timedelta(minutes=30))
        tree.edit_runtime(self.cfg.state_dir, lambda rt: rt.targets.clear(), now=NOW)
        self.assertTrue(self.stop().ok)


class RestoreTest(Base):
    def setUp(self):
        super().setUp()
        self.record = {"by": f"agent:{S1}", "at": NOW.isoformat(), "session_id": "x2", "transcript": {"size": 5, "mtime_ns": 7}}
        tree.edit_runtime(self.cfg.state_dir, lambda rt: rt.target(S2).__setitem__("stopped_by", self.record), now=NOW)
        self.valid = lambda cfg, row, record, live_agent=None: True
        self._orig = treegate.stop_record_valid
        treegate.stop_record_valid = lambda *a, **k: self.valid(*a, **k)
        self.addCleanup(lambda: setattr(treegate, "stop_record_valid", self._orig))

    def restore(self, tokens=100_000, hot=(), st=None, **kw):
        stopped = {S2: status_row("w1", State.STOPPED, id=S2)} if st is None else st
        w = self.world(st=stopped, **kw)
        return treegate.gate_restore(w, S1, S2, tokens_fn=lambda *a: tokens, hot_fn=lambda *a: list(hot))

    def test_a_valid_record_a_small_conversation_and_quota_pass(self):
        self.assertTrue(self.restore().ok)

    def test_a_running_target_needs_no_restore(self):
        self.assertIn("已經在跑", self.restore(st={}).reason)

    def test_only_what_this_caller_stopped_is_restored(self):
        for rec in (None, {"by": "human"}, {**self.record, "by": f"agent:{S3}"}):
            tree.edit_runtime(self.cfg.state_dir, lambda rt: rt.target(S2).__setitem__("stopped_by", rec) if rec
                              else rt.target(S2).pop("stopped_by", None), now=NOW)
            self.assertIn("不是你用 stop_child 停的", self.restore().reason, rec)

    def test_a_record_that_no_longer_describes_it_counts_as_a_person(self):
        self.valid = lambda *a, **k: False
        self.assertIn("當作人停的", self.restore().reason)

    def test_the_cooldown_after_a_stop(self):
        tree.edit_runtime(self.cfg.state_dir, lambda rt: rt.add_event("target", S2, "stop", NOW - timedelta(minutes=5)), now=NOW)
        v = self.restore()
        self.assertIn("剛被停", v.reason)
        self.assertEqual(v.retry_at, NOW + timedelta(minutes=25))

    def test_a_hot_profile_is_not_reattached(self):
        self.assertIn("八成", self.restore(hot=["5h"]).reason)

    def test_context_unknown_or_over_soft_is_refused_with_no_number_to_pass(self):
        self.assertIn("量不到", self.restore(tokens=None).reason)
        v = self.restore(tokens=250_001)
        self.assertIn("負責人", v.reason)
        self.assertTrue(self.restore(tokens=250_000).ok)

    def test_an_agent_never_reattaches_codex_even_with_codex_restore(self):
        rs = rows()
        rs[1] = replace(rs[1], agent="codex")
        self.assertIn("Codex", self.restore(rows_=rs).reason)
        self.make(SINGLE.replace("y10_checked = true", "y10_checked = true\ncodex_restore = true"))
        tree.edit_runtime(self.cfg.state_dir, lambda rt: rt.target(S2).__setitem__("stopped_by", self.record), now=NOW)
        self.assertIn("Codex", self.restore(rows_=rs).reason)

    def test_a_target_whose_status_cannot_be_read_is_not_reattached(self):
        w = self.world(st={})
        w.status.pop(S2, None)
        self.assertIn("讀不到", treegate.gate_restore(w, S1, S2).reason)

    def test_the_usage_helper_reads_the_saved_windows(self):
        from sampan import usage
        self.assertEqual(usage.near_limit(None, NOW), [])
        u = usage.Usage(usage.Window(85, NOW + timedelta(hours=1)), usage.Window(10, NOW + timedelta(days=1)), NOW, False)
        self.assertEqual(usage.near_limit(u, NOW), ["5h"])
        gone = usage.Usage(usage.Window(95, NOW - timedelta(hours=1)), None, NOW, False)
        self.assertEqual(usage.near_limit(gone, NOW), [])  # past its reset
        self.assertEqual(usage.near_limit(usage.Usage(None, None, NOW, True), NOW), ["已達上限"])


class StoppableTest(Base):
    def test_lists_the_children_that_could_be_stopped_now(self):
        w = self.world(st={S3: {"agent_status": "busy"}})
        self.assertEqual(treegate.stoppable(w, S1), ["w1"])
        self.assertEqual(sorted(treegate.stoppable(self.world(), S1)), ["w1", "w2"])
        self.assertEqual(treegate.stoppable(self.world(), S2), [])


class RateTest(Base):
    def charge(self, caller=S2, now=NOW):
        return treegate.charge_call(self.cfg, caller, now)

    def test_a_parent_gets_six_calls_an_hour_and_the_seventh_waits(self):
        for i in range(6):
            self.assertTrue(self.charge(now=NOW + timedelta(minutes=i)).ok, i)
        v = self.charge(now=NOW + timedelta(minutes=10))
        self.assertFalse(v.ok)
        self.assertEqual(v.retry_at, NOW + timedelta(hours=1))
        self.assertIn("之後再試", v.text())
        self.assertTrue(self.charge(now=NOW + timedelta(hours=1, seconds=1)).ok)

    def test_the_root_gets_twelve(self):
        self.make(MULTI)
        for i in range(12):
            self.assertTrue(self.charge(caller=S1, now=NOW + timedelta(seconds=i)).ok, i)
        self.assertFalse(self.charge(caller=S1, now=NOW + timedelta(minutes=1)).ok)
        self.assertEqual(treegate.rate_of(self.cfg, S2), 6)
        self.make(SINGLE)
        self.assertEqual(treegate.rate_of(self.cfg, S1), 6)  # no root set: nobody gets the root's quota

    def test_the_limit_is_per_caller(self):
        for _ in range(6):
            self.charge(caller=S2)
        self.assertTrue(self.charge(caller=S3).ok)

    def test_a_refusal_by_the_limit_is_not_recorded_so_it_lifts(self):
        for i in range(6):
            self.charge(now=NOW + timedelta(minutes=i))
        for _ in range(5):
            self.assertFalse(self.charge(now=NOW + timedelta(minutes=20)).ok)
        events = tree.load_runtime(self.cfg.state_dir).events_of("caller", S2, "call")
        self.assertEqual(len(events), 6)

    def test_a_transient_refusal_is_refunded(self):
        first = self.charge(now=NOW)
        self.assertTrue(treegate.refund_call(self.cfg, S2, first.charged, NOW))
        for i in range(6):
            self.assertTrue(self.charge(now=NOW + timedelta(minutes=1 + i)).ok)
        self.assertEqual(len(tree.load_runtime(self.cfg.state_dir).events_of("caller", S2, "transient")), 1)

    def test_a_broken_runtime_file_refuses_the_call(self):
        (self.cfg.state_dir / "tree-runtime.json").write_text("{nope")
        v = self.charge()
        self.assertFalse(v.ok)
        self.assertIn("不執行", v.reason)

    def test_two_callers_at_once_do_not_both_see_room(self):
        import threading
        results = []
        for i in range(5):
            self.charge(now=NOW + timedelta(seconds=i))
        threads = [threading.Thread(target=lambda: results.append(self.charge(now=NOW + timedelta(seconds=10)).ok)) for _ in range(4)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(results.count(True), 1)

    def test_a_charge_with_nothing_else_creates_the_runtime_file(self):
        self.assertFalse((self.cfg.state_dir / "tree-runtime.json").exists())
        self.charge()
        self.assertTrue((self.cfg.state_dir / "tree-runtime.json").exists())

    def test_target_events_are_recorded(self):
        treegate.record_target_event(self.cfg, S2, "stop", NOW)
        self.assertEqual(len(tree.load_runtime(self.cfg.state_dir).events_of("target", S2, "stop")), 1)


class WorldTest(Base):
    def test_build_world_reads_the_machine_and_refuses_an_unreadable_tmux(self):
        from sampan.registry import write_rows
        from tests.fakes import FakeRunner, cp
        write_rows(self.cfg.registry_path, rows(), "t", self.cfg.history_dir)
        r = FakeRunner().on(["tmux", "-u", "list-sessions"], cp(rc=1, err="error connecting to /tmp/x (Permission denied)"))
        with self.assertRaises(OSError):
            treegate.build_world(self.cfg, r, NOW, status_fn=lambda cfg, run: [])
        r = FakeRunner().on(["tmux", "-u", "list-sessions"], cp(out="w1\t0\t100\n"))
        w = treegate.build_world(self.cfg, r, NOW, status_fn=lambda cfg, run: [status_row("w1", id=S2)])
        self.assertEqual((w.attach["w1"][0], sorted(w.by_id)[:1]), (0, [S1]))
        self.assertIn(S2, w.status)


if __name__ == "__main__":
    unittest.main()
