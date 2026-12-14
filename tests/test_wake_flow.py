"""0.38 wake: what the hub is told about a stopped session with the switch on, and what happens to a channel message for it."""
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from sampan import remote, wakeswitch
from sampan.status import State
from tests.helpers import make_env, status_row

NOW = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)
DESK = "00000000-0000-4000-8000-000000000001"


class Bound:
    def __init__(self, *ids):
        self.ids = ids

    def bindings(self):
        return [{"channel": "desk", "session_id": i, "public": f"p{i[-1]}", "primary_at": "", "seat": "s"} for i in self.ids]


class BindingStatusTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = make_env(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def status(self, row):
        [b] = remote.bindings_status(self.cfg, None, Bound(DESK), lambda cfg, run, **kw: [row])
        return b["status"]

    def test_stopped_without_the_switch_is_offline(self):
        self.assertEqual(self.status(status_row("desk", State.STOPPED, id=DESK)), "offline")

    def test_stopped_with_the_switch_is_idle(self):
        wakeswitch.set_on(self.cfg.state_dir, DESK, NOW)
        self.assertEqual(self.status(status_row("desk", State.STOPPED, id=DESK)), "idle")

    def test_suspended_or_retired_is_offline(self):
        wakeswitch.set_on(self.cfg.state_dir, DESK, NOW)
        self.assertEqual(self.status(status_row("desk", State.RETIRED, id=DESK)), "offline")
        for _ in range(3):
            wakeswitch.record_fail(self.cfg.state_dir, DESK, NOW)
        self.assertEqual(self.status(status_row("desk", State.STOPPED, id=DESK)), "offline")

    def test_running_unchanged(self):
        wakeswitch.set_on(self.cfg.state_dir, DESK, NOW)
        self.assertEqual(self.status(status_row("desk", State.RUNNING, id=DESK, agent_status="busy")), "busy")
        self.assertEqual(self.status(status_row("desk", State.RUNNING, id=DESK)), "idle")

    def test_published_status_is_not_changed(self):  # a same-person send never wakes (spec: W is for hub channels)
        wakeswitch.set_on(self.cfg.state_dir, DESK, NOW)

        class Pub:
            def published(self):
                return [{"session": "desk", "alias": ""}]
        [p] = remote.published_status(self.cfg, None, Pub(), lambda cfg, run, **kw: [status_row("desk", State.STOPPED, id=DESK)])
        self.assertEqual(p["status"], "offline")


if __name__ == "__main__":
    unittest.main()


# ---------- a channel message for a stopped session with the switch on (W3, W4, W5) ----------

from unittest import mock  # noqa: E402

from sampan import channel, send, send_restore  # noqa: E402
from tests.channel_box import Pair  # noqa: E402


class WakeFlowCase(unittest.TestCase):
    def setUp(self):
        self.p = Pair(self)
        self.a, self.b, self.clock = self.p.alice, self.p.bob, self.p.clock
        self.start = self.patch("sampan.send.restore_mod.start_one", return_value=None)
        self.patch("sampan.send.steps.rc_wanted", return_value=False)
        self.room = self.patch("sampan.send.limits.room_hint", return_value="")
        self.launch_gate = self.patch("sampan.send._launch_gate", return_value=None)
        self.patch("sampan.send.Tmux.server_running", return_value=True)
        wakeswitch.set_on(self.b.cfg.state_dir, self.b.id, self.clock())

    def patch(self, target, **kw):
        p = mock.patch(target, **kw)
        self.addCleanup(p.stop)
        return p.start()

    def sleep(self):
        self.b.set_row(state=State.STOPPED, agent_status="-", pane=None, tmux_alive=False)

    def up(self):
        self.b.set_row(state=State.RUNNING, agent_status="idle", pane="%2", tmux_alive=True)

    def work(self, did, seconds=0):
        """What sampan connect's wake worker does: one advance that may reattach."""
        self.clock.advance(seconds=seconds)
        if seconds:
            self.b.refresh()  # sampan connect keeps the channel list fresh meanwhile
            self.b.beat()
        return send.advance(self.b.cfg, self.b.run, did, sleep=lambda s: None, status_fn=self.b.status_fn, now=self.clock(),
                            restore=True)

    def incoming(self):
        (d,) = self.b.inbound()
        return d

    def entry(self):
        return wakeswitch.entries(self.b.cfg.state_dir).get(self.b.id)


class WakeFlowTest(WakeFlowCase):
    def test_taken_reattached_then_rung(self):
        self.sleep()
        sent = self.p.message()
        d = self.incoming()
        self.assertEqual(d.state, "queued")
        self.assertTrue(d.extra[send_restore.RESTORE] and d.extra[wakeswitch.CHANNEL_MARK])
        self.assertNotIn("wake", d.extra)  # restore_child's key: a channel message must never carry it
        self.start.assert_not_called()  # the connect loop's own pump never launches
        self.assertNotEqual(self.a.get(sent.id).state, "failed")
        d = self.work(d.id)
        self.start.assert_called_once()
        self.assertIs(self.launch_gate.call_args.kwargs["block"], True)  # a full count is no room, whatever count_mode says
        self.assertEqual(d.extra[send_restore.PHASE], send_restore.STARTING)
        self.up()
        self.b.beat()
        d = self.work(d.id, 5)
        self.assertEqual(d.extra[send_restore.PHASE], send_restore.READY_PHASE)
        self.assertEqual(d.status, "rung")  # the doorbell, never the text
        self.assertFalse(any("please check the build" in t for t in self.b.pasted()))
        self.assertIsNotNone(self.entry()["last_wake_at"])
        log = __import__("sampan.actionlog", fromlist=["x"]).log_path(self.b.cfg).read_text()
        self.assertIn("叫醒 api", log)
        self.assertIn("頻道 team", log)

    def test_without_the_switch_it_is_refused_as_before(self):
        wakeswitch.set_off(self.b.cfg.state_dir, self.b.id)
        self.sleep()
        sent = self.p.message()
        self.p.settle()
        self.assertEqual(self.a.get(sent.id).reason, "not-running")
        self.start.assert_not_called()

    def test_taken_while_up_and_stopped_before_delivery_is_reattached(self):
        self.b.set_row(agent_status="busy")
        self.p.message()
        d = self.incoming()
        self.assertTrue(d.extra[wakeswitch.CHANNEL_MARK])
        self.sleep()  # the idle stop (or a person) stopped it meanwhile
        self.work(d.id)
        self.start.assert_called_once()

    def test_a_take_does_not_pass_a_stopped_row(self):
        self.sleep()
        self.p.message()
        d = self.incoming()
        v = channel.gate(self.b.cfg, self.b.run, d, self.b.row, self.clock())
        self.assertEqual((v.kind, v.code), ("wait", "not-running"))
        self.assertIsNone(channel.gate(self.b.cfg, self.b.run, d, self.b.row, self.clock(), wake_pass=True))

    def test_bypass_after_the_wake_fails_it(self):
        self.sleep()
        sent = self.p.message()
        d = self.incoming()
        self.work(d.id)
        self.up()
        self.b.beat()
        self.b.mode("bypassPermissions")
        d = self.work(d.id, 5)
        self.assertEqual((d.state, d.extra["remote"]["code"]), ("failed", "permission-mode"))
        self.p.settle()
        self.assertEqual(self.a.get(sent.id).reason, "permission-mode")

    def test_a_start_that_fails_is_tried_once_more_then_not_running(self):
        self.start.return_value = "tmux 開不起來"
        self.sleep()
        sent = self.p.message()
        d = self.incoming()
        d = self.work(d.id)
        self.assertEqual(d.state, "queued")
        self.assertEqual(self.entry()["fails"], 1)
        d = self.work(d.id, 5)
        self.assertEqual(self.start.call_count, 2)
        self.assertEqual((d.state, d.extra["remote"]["code"]), ("failed", "not-running"))
        self.assertNotIn("resend", d.reason)
        self.assertIn("叫醒失敗", d.reason)
        self.assertEqual(self.entry()["fails"], 2)
        self.p.settle()
        self.assertEqual(self.a.get(sent.id).reason, "not-running")

    def test_three_failed_wakes_suspend_the_switch(self):
        self.start.return_value = "tmux 開不起來"
        self.sleep()
        self.p.message("one")
        d = self.incoming()
        self.work(d.id)
        self.work(d.id, 5)  # 2 failures, it failed
        self.p.message("two")
        d2 = next(x for x in self.b.inbound() if x.id != d.id)
        d2 = self.work(d2.id, 5)  # the third: suspended, so it fails at once
        self.assertEqual(d2.state, "failed")
        self.assertEqual(wakeswitch.mark(self.entry()), "suspended")
        self.assertEqual(self.start.call_count, 3)
        sent = self.p.message("three")  # now refused like a session without the switch
        self.p.settle()
        self.assertEqual(self.a.get(sent.id).reason, "not-running")

    def test_no_room_waits_and_looks_again_after_five_minutes(self):
        self.room.return_value = "全機已滿（8／8）"
        self.sleep()
        self.p.message()
        d = self.incoming()
        d = self.work(d.id)
        self.assertEqual(d.state, "queued")
        self.assertIn("叫不醒", d.reason)
        self.assertIn("全機已滿（8／8）", d.reason)
        self.assertEqual(self.room.call_count, 1)
        self.assertEqual(self.room.call_args.kwargs.get("block"), True)
        self.work(d.id, 60)
        self.assertEqual(self.room.call_count, 1)  # not looked at again within five minutes
        self.room.return_value = ""
        self.work(d.id, 300)
        self.start.assert_called_once()

    def test_the_no_room_mark_goes_once_it_launches(self):
        self.room.return_value = "全機已滿"
        self.sleep()
        self.p.message()
        d = self.incoming()
        d = self.work(d.id)
        self.assertIn(wakeswitch.ROOM_AT, d.extra)
        self.room.return_value = ""
        d = self.work(d.id, 301)
        self.assertNotIn(wakeswitch.ROOM_AT, d.extra)
        self.assertNotIn(wakeswitch.ROOM_WHY, d.extra)

    def test_a_trust_prompt_after_the_wake_fails_it(self):
        self.sleep()
        sent = self.p.message()
        d = self.incoming()
        self.work(d.id)
        self.b.set_row(state=State.AWAIT_TRUST, tmux_alive=True)
        d = self.work(d.id, 5)
        self.assertEqual((d.state, d.extra["remote"]["code"]), ("failed", "not-running"))
        self.assertIn("信任提示", d.reason)
        self.assertEqual(self.entry()["fails"], 1)
        self.p.settle()
        self.assertEqual(self.a.get(sent.id).reason, "not-running")

    def test_switched_off_while_starting_still_finishes_the_wake(self):
        self.sleep()
        self.p.message()
        d = self.incoming()
        self.work(d.id)
        wakeswitch.set_off(self.b.cfg.state_dir, self.b.id)
        self.b.set_row(state=State.STOPPED, agent_status="-", pane=None, tmux_alive=True)  # still coming up
        d = self.work(d.id, 5)
        self.assertEqual(d.reason, send_restore.REASON_STARTING)

    def test_no_tmux_server_is_no_room(self):
        self.patch("sampan.send.Tmux.server_running", return_value=False)
        self.sleep()
        self.p.message()
        d = self.work(self.incoming().id)
        self.start.assert_not_called()
        self.assertIn(wakeswitch.NO_TMUX, d.reason)
        self.assertEqual(d.state, "queued")

    def test_bypass_after_a_wake_counts_as_a_failed_wake(self):
        self.sleep()
        self.p.message()
        d = self.incoming()
        self.work(d.id)
        self.up()
        self.b.beat()
        self.b.mode("bypassPermissions")
        self.work(d.id, 5)
        self.assertEqual(self.entry()["fails"], 1)

    def test_no_room_never_runs_into_the_thirty_minute_queue_limit(self):
        self.room.return_value = "記憶體紅燈"
        self.sleep()
        self.p.message()
        d = self.incoming()
        for _ in range(10):
            d = self.work(d.id, 600)
        self.assertEqual(d.state, "queued")

    def test_no_room_stops_nobody(self):
        self.room.return_value = "全機已滿（8／8）"
        stop = self.patch("sampan.session_run.cmd_stop")
        self.sleep()
        self.p.message()
        self.work(self.incoming().id)
        stop.assert_not_called()

    def test_expired_fails_as_before(self):
        self.room.return_value = "全機已滿"
        self.sleep()
        self.p.message()
        d = self.incoming()
        d = self.work(d.id, 49 * 3600)
        self.assertEqual((d.state, d.extra["remote"]["code"]), ("failed", "expired"))

    def test_a_stop_in_progress_holds_the_wake(self):
        self.sleep()
        self.p.message()
        d = self.incoming()
        with mock.patch("sampan.send._stopping", return_value=True):
            d = self.work(d.id)
        self.assertEqual(d.reason, send.REASON_STOPPING)
        self.start.assert_not_called()
