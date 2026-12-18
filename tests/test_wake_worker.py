"""sampan connect's wake worker (0.38): the idle stop, the notices, and that it runs beside the loop."""
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from sampan import dispatch, notify, tree, wakeswitch, wakework
from sampan.registry import Row, write_rows
from sampan.status import State
from tests.helpers import TOML, make_env, status_row

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
DESK, PLAIN, BOB = ("00000000-0000-4000-8000-00000000000%d" % n for n in (1, 2, 3))
NOTIFY = '\n[notify.alice]\ncommand = ["/bin/true"]\n'


class Base(unittest.TestCase):
    toml = TOML + NOTIFY

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = make_env(Path(self.tmp.name), self.toml)
        write_rows(self.cfg.registry_path, [Row("desk", "claude", "alice", "s1", "/d", id=DESK),
                                            Row("plain", "claude", "alice", "s2", "/p", id=PLAIN),
                                            Row("bob", "claude", "alice", "s3", "/b", id=BOB)], "t", self.cfg.history_dir)
        self.rows = [status_row("desk", id=DESK, last=NOW - timedelta(minutes=130), pane="%1"),
                     status_row("plain", id=PLAIN, last=NOW - timedelta(days=3), pane="%2"),
                     status_row("bob", id=BOB, last=NOW - timedelta(minutes=10), pane="%3")]
        wakeswitch.set_on(self.cfg.state_dir, DESK, NOW - timedelta(days=1))
        self.stops, self.told = [], []
        self.stop_result = "stopped"
        self.worker = wakework.WakeWorker(self.cfg, None, threading.Event(), sleep=lambda s: None, now_fn=lambda: NOW,
                                          notifier=self.notifier, stop_fn=self.fake_stop,
                                          status_fn=lambda cfg, run: self.rows, own_pane="")

    def tearDown(self):
        self.tmp.cleanup()

    def notifier(self, ncfg, text):
        self.told.append(text)
        return notify.Result(True, 0, len(text), False, "")

    def fake_stop(self, cfg, run, out, *, names, stopped, left, why, timed, **kw):
        self.stops.append(names)
        self.mark_seen = tree.is_stopping(cfg.state_dir, DESK, NOW)
        if self.stop_result == "stopped":
            stopped.extend(names)
        else:
            left.extend(names)
            why[names[0]] = self.stop_result
        return 0

    def set(self, who, **kw):
        import dataclasses
        self.rows = [dataclasses.replace(r, **kw) if r.name == who else r for r in self.rows]

    def log(self):
        from sampan import actionlog
        p = actionlog.log_path(self.cfg)
        return p.read_text() if p.exists() else ""


class IdleStopTest(Base):
    def test_only_the_switched_on_idle_session_is_stopped(self):
        self.assertEqual(self.worker.idle_stop(NOW), "stopped")
        self.assertEqual(self.stops, [("desk",)])  # never plain, idle for days but not switched on
        self.assertTrue(self.mark_seen)  # a message meanwhile waits for the stop (send._stopping)
        self.assertFalse(tree.is_stopping(self.cfg.state_dir, DESK, NOW))
        self.assertIn("閒置停 desk", self.log())
        self.assertIn("閒置 130 分鐘", self.log())

    def test_the_two_hour_edge(self):
        for minutes, stops in ((119, 0), (120, 1)):
            self.stops.clear()
            self.set("desk", last=NOW - timedelta(minutes=minutes))
            self.worker.idle_stop(NOW)
            self.assertEqual(len(self.stops), stops, minutes)

    def test_idle_stop_min_is_read(self):
        self.cfg = make_env(Path(self.tmp.name), self.toml + "\n[wake]\nidle_stop_min = 180\n")
        self.worker.cfg = self.cfg
        self.worker.idle_stop(NOW)
        self.assertEqual(self.stops, [])

    def test_busy_waiting_or_not_running_is_not_stopped(self):
        for kw in ({"agent_status": "busy"}, {"agent_status": "waiting"}, {"agent_status": "working"},
                   {"state": State.STOPPED, "agent_status": "-"}):
            self.set("desk", **kw)
            self.worker.idle_stop(NOW)
            self.set("desk", agent_status="idle", state=State.RUNNING)
        self.assertEqual(self.stops, [])

    def test_just_woken_is_not_stopped(self):
        wakeswitch.record_ok(self.cfg.state_dir, DESK, NOW - timedelta(minutes=5))
        self.worker.idle_stop(NOW)
        self.assertEqual(self.stops, [])

    def test_turning_it_on_starts_the_idle_clock(self):
        # desk was last active 338 minutes ago; `wake on` just now: not stopped until it has been quiet for the limit again
        self.set("desk", last=NOW - timedelta(minutes=338))
        wakeswitch.set_on(self.cfg.state_dir, DESK, NOW)
        self.assertIsNone(self.worker.idle_stop(NOW))
        self.assertEqual(self.stops, [])
        for minutes, stops in ((119, 0), (120, 1)):
            self.stops.clear()
            later = NOW + timedelta(minutes=minutes)
            self.worker.now_fn = lambda later=later: later
            self.worker.idle_stop(later)
            self.assertEqual(len(self.stops), stops, minutes)

    def test_on_again_starts_the_clock_again(self):
        self.set("desk", last=NOW - timedelta(minutes=338))
        wakeswitch.set_on(self.cfg.state_dir, DESK, NOW - timedelta(minutes=200))  # armed long ago
        self.assertEqual(len(self.worker.candidates(NOW, self.rows, wakeswitch.entries(self.cfg.state_dir), [])), 1)
        wakeswitch.set_on(self.cfg.state_dir, DESK, NOW)
        self.assertEqual(self.worker.candidates(NOW, self.rows, wakeswitch.entries(self.cfg.state_dir), []), [])

    def test_the_switch_time_alone_never_makes_it_judgeable(self):
        self.set("desk", last=None)
        wakeswitch.set_on(self.cfg.state_dir, DESK, NOW - timedelta(days=1))
        self.assertEqual(self.worker.candidates(NOW, self.rows, wakeswitch.entries(self.cfg.state_dir), []), [])
        self.assertIsNone(wakeswitch.quiet_since(None, {"set_at": "2026-12-13T12:00:00Z"}))

    def test_a_wake_on_between_the_round_and_the_stop_cancels_it(self):
        # idle_stop read the switches once; a person turns it on again before this session's turn (each may wait ~90 s)
        row = self.worker.candidates(NOW, self.rows, wakeswitch.entries(self.cfg.state_dir), [])[0]
        wakeswitch.set_on(self.cfg.state_dir, DESK, NOW)
        self.assertEqual(self.worker.stop_one(row, NOW), "skipped")
        self.assertEqual(self.stops, [])
        self.assertFalse(tree.is_stopping(self.cfg.state_dir, DESK, NOW))

    def test_a_set_at_in_the_future_only_delays_the_stop(self):
        wakeswitch.set_on(self.cfg.state_dir, DESK, NOW + timedelta(hours=3))
        self.assertEqual(self.worker.candidates(NOW, self.rows, wakeswitch.entries(self.cfg.state_dir), []), [])

    def test_a_message_on_its_way_keeps_it(self):
        with dispatch.transaction(self.cfg.state_dir) as items:
            items.append(dispatch.Dispatch("q1", "x", "", "", "desk", "claude", "alice", "hi", "queued", NOW.isoformat(),
                                           notify=False, to_id=DESK, status="queued"))
        self.worker.idle_stop(NOW)
        self.assertEqual(self.stops, [])

    def test_a_message_sent_by_it_keeps_it(self):
        with dispatch.transaction(self.cfg.state_dir) as items:
            items.append(dispatch.Dispatch("q2", "desk", "alice", "%1", "bob", "claude", "alice", "hi", "sent",
                                           NOW.isoformat(), notify=False, from_kind="session", from_id=DESK, to_id=BOB))
        self.worker.idle_stop(NOW)
        self.assertEqual(self.stops, [])

    def test_never_stop_list(self):
        self.cfg = make_env(Path(self.tmp.name), self.toml + '\n[tree]\nnever_stop = ["desk"]\n')
        self.worker.cfg = self.cfg
        self.worker.idle_stop(NOW)
        self.assertEqual(self.stops, [])

    def test_its_own_pane(self):
        self.worker.own_pane = "%1"
        self.worker.idle_stop(NOW)
        self.assertEqual(self.stops, [])

    def test_suspended_or_off_is_not_stopped(self):
        for _ in range(3):
            wakeswitch.record_fail(self.cfg.state_dir, DESK, NOW)
        self.worker.idle_stop(NOW)
        wakeswitch.set_off(self.cfg.state_dir, DESK)
        self.worker.idle_stop(NOW)
        self.assertEqual(self.stops, [])

    def test_renamed_meanwhile_is_not_stopped_by_another_name(self):
        self.set("desk", name="desk-old")
        self.worker.idle_stop(NOW)
        self.assertEqual(self.stops, [])

    def test_held_back_is_never_forced_and_told_after_three(self):
        self.stop_result = "背景有工作（預約問題已選 Stay）"
        for _ in range(3):
            self.assertEqual(self.worker.idle_stop(NOW), "held")
        self.assertEqual(len(self.stops), 3)
        self.assertEqual(len(self.told), 1)
        self.assertIn("不會強制", self.told[0])
        self.stop_result = "stopped"
        self.worker.idle_stop(NOW)
        self.assertEqual(wakeswitch.entries(self.cfg.state_dir)[DESK]["stop_blocked"], 0)

    def test_one_held_back_does_not_starve_the_others(self):
        wakeswitch.set_on(self.cfg.state_dir, BOB, NOW - timedelta(days=1))
        self.set("bob", last=NOW - timedelta(minutes=125))
        held = []

        def stop(cfg, run, out, *, names, stopped, left, why, timed, **kw):
            held.append(names[0])
            if names[0] == "desk":
                left.append("desk")
                why["desk"] = "輸入框有字"
            else:
                stopped.append(names[0])
        self.worker.stop_fn = stop
        self.assertEqual(self.worker.idle_stop(NOW), "stopped")
        self.assertEqual(held, ["desk", "bob"])
        held.clear()
        self.worker.idle_stop(NOW)
        self.assertEqual(held[0], "bob")  # the one held back last time goes last

    def test_held_back_notices_are_at_most_every_half_hour(self):
        self.stop_result = "輸入框有字"
        for _ in range(6):
            self.worker.idle_stop(NOW)
        self.assertEqual(len(self.told), 1)

    def test_a_stop_that_raises_clears_the_mark(self):
        def boom(*a, **kw):
            raise RuntimeError("tmux 不見了")
        self.worker.stop_fn = boom
        self.assertEqual(self.worker.idle_stop(NOW), "held")
        self.assertFalse(tree.is_stopping(self.cfg.state_dir, DESK, NOW))

    def test_the_real_stop_is_asked_for_one_name_and_never_forced(self):
        from sampan import session_run
        with mock.patch.object(session_run, "cmd_stop", return_value=0) as real:
            self.worker.stop_fn = None
            self.worker.idle_stop(NOW)
        kw = real.call_args.kwargs
        self.assertEqual(kw["names"], ("desk",))
        self.assertNotIn("force", kw)


class RoundTest(Base):
    def test_nothing_switched_on_still_moves_wakes_under_way_but_stops_nobody(self):
        wakeswitch.set_off(self.cfg.state_dir, DESK)
        with mock.patch.object(self.worker, "wakes", return_value=0) as wakes, \
                mock.patch.object(self.worker, "idle_stop") as idle, mock.patch.object(self.worker, "notices") as notices:
            self.worker.round()
        wakes.assert_called_once()
        idle.assert_not_called()
        notices.assert_not_called()

    def test_a_message_waiting_for_room_does_not_hold_the_idle_stops(self):
        with dispatch.transaction(self.cfg.state_dir) as items:
            items.append(dispatch.Dispatch("w1", "x", "", "", "plain", "claude", "alice", "hi", "queued", NOW.isoformat(),
                                           notify=False, to_id=PLAIN, status="queued",
                                           extra={wakeswitch.CHANNEL_MARK: True, "restore": True, wakeswitch.ROOM_AT: "x"}))
        with mock.patch("sampan.wakework.send.advance", side_effect=lambda cfg, run, did, **kw: next(
                d for d in dispatch.load(cfg.state_dir, ids=[did]) if d.id == did)):
            self.assertEqual(self.worker.wakes(), 0)

    def test_idle_stop_at_most_every_five_minutes_and_not_while_a_wake_waits(self):
        t = [1000.0]
        self.worker.monotonic = lambda: t[0]
        with mock.patch.object(self.worker, "wakes", return_value=1), mock.patch.object(self.worker, "idle_stop") as idle:
            self.worker.round()
            idle.assert_not_called()
        with mock.patch.object(self.worker, "wakes", return_value=0), mock.patch.object(self.worker, "idle_stop") as idle:
            self.worker.round()
            t[0] += 60
            self.worker.round()
            self.assertEqual(idle.call_count, 1)
            t[0] += 300
            self.worker.round()
            self.assertEqual(idle.call_count, 2)

    def test_the_thread_ends_with_the_stop_event(self):
        stop = threading.Event()
        w = wakework.WakeWorker(self.cfg, None, stop, round_s=0.01, status_fn=lambda cfg, run: [], notifier=self.notifier)
        w.start()
        stop.set()
        w.join(2)
        self.assertFalse(w._thread.is_alive())


class OwnerTest(Base):
    def test_the_owner_who_is_told(self):
        self.assertEqual(wakeswitch.notice_owner(self.cfg, "alice"), "alice")  # the only [notify.*]
        cfg = make_env(Path(self.tmp.name), self.toml + '\n[notify.bob]\ncommand = ["/bin/true"]\n')
        self.assertEqual(wakeswitch.notice_owner(cfg, "alice"), "")  # two and no owner: nobody is guessed
        cfg = make_env(Path(self.tmp.name), self.toml + '\n[limits]\nowners = { bob = ["alice"] }\n')
        self.assertEqual(wakeswitch.notice_owner(cfg, "alice"), "bob")


class NoticeTest(Base):
    def queued_without_room(self, did="w1"):
        with dispatch.transaction(self.cfg.state_dir) as items:
            items.append(dispatch.Dispatch(did, "x", "", "", "desk", "claude", "alice", "hi", "queued", NOW.isoformat(),
                                           notify=False, to_id=DESK, status="queued",
                                           extra={wakeswitch.CHANNEL_MARK: True, "restore": True,
                                                  wakeswitch.ROOM_AT: "2026-12-14T12:00:00Z", wakeswitch.ROOM_WHY: "記憶體紅燈"}))

    def test_no_room_is_told_once_per_half_hour(self):
        self.queued_without_room()
        self.worker.notices(NOW)
        self.worker.notices(NOW + timedelta(minutes=10))
        self.assertEqual(len(self.told), 1)
        self.assertIn("叫不醒（記憶體紅燈）", self.told[0])
        self.assertIn("1 則", self.told[0])
        self.worker.notices(NOW + timedelta(minutes=31))
        self.assertEqual(len(self.told), 2)

    def test_suspension_is_told_once(self):
        for _ in range(3):
            wakeswitch.record_fail(self.cfg.state_dir, DESK, NOW)
        self.worker.notices(NOW)
        self.worker.notices(NOW + timedelta(days=1))
        self.assertEqual(len(self.told), 1)
        self.assertIn("sampan wake on desk", self.told[0])

    def test_without_a_notify_command_only_the_log(self):
        self.cfg = make_env(Path(self.tmp.name), TOML)
        self.worker.cfg = self.cfg
        self.queued_without_room()
        self.worker.notices(NOW)
        self.assertEqual(self.told, [])
        self.assertIn("叫不醒", self.log())


if __name__ == "__main__":
    unittest.main()
