"""wake.json: the per-session wake switch (0.38), kept beside the registry, never in it."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sampan import wakeswitch as wake
from sampan.status import State

from .helpers import make_env, status_row

NOW = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)
SID = "00000000-0000-4000-8000-000000000001"


class WakeFileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = make_env(Path(self.tmp.name))
        self.sd = self.cfg.state_dir

    def tearDown(self):
        self.tmp.cleanup()

    def test_missing_file_is_all_off(self):
        self.assertEqual(wake.entries(self.sd), {})
        self.assertEqual(wake.mark(wake.entries(self.sd).get(SID)), "")

    def test_on_then_off(self):
        wake.set_on(self.sd, SID, NOW, tty="/dev/ttys001")
        e = wake.entries(self.sd)[SID]
        self.assertTrue(e["on"])
        self.assertEqual(e["set_at"], "2026-12-14T09:00:00Z")
        self.assertEqual(wake.mark(e), "on")
        self.assertTrue(wake.set_off(self.sd, SID))
        self.assertEqual(wake.entries(self.sd), {})
        self.assertFalse(wake.set_off(self.sd, SID))

    def test_file_is_private_and_versioned(self):
        wake.set_on(self.sd, SID, NOW)
        p = wake.path(self.sd)
        self.assertEqual(p.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(p.read_text())["version"], 1)

    def test_broken_file_reads_as_all_off(self):
        wake.path(self.sd).parent.mkdir(parents=True, exist_ok=True)
        wake.path(self.sd).write_text("{not json")
        self.assertEqual(wake.entries(self.sd), {})
        with self.assertRaises(wake.WakeError):
            wake.load(self.sd)

    def test_broken_file_is_not_overwritten_by_an_edit(self):
        wake.path(self.sd).parent.mkdir(parents=True, exist_ok=True)
        wake.path(self.sd).write_text("{not json")
        with self.assertRaises(wake.WakeError):
            wake.set_on(self.sd, SID, NOW)
        self.assertEqual(wake.path(self.sd).read_text(), "{not json")

    def test_three_fails_suspend_and_on_again_clears(self):
        wake.set_on(self.sd, SID, NOW)
        self.assertEqual(wake.record_fail(self.sd, SID, NOW), (1, False))
        self.assertEqual(wake.record_fail(self.sd, SID, NOW), (2, False))
        self.assertEqual(wake.record_fail(self.sd, SID, NOW), (3, True))
        e = wake.entries(self.sd)[SID]
        self.assertEqual(wake.mark(e), "suspended")
        self.assertEqual(wake.record_fail(self.sd, SID, NOW), (4, False))  # suspended once, not again
        wake.set_on(self.sd, SID, NOW)
        e = wake.entries(self.sd)[SID]
        self.assertEqual((e["fails"], e["suspended"]), (0, None))

    def test_ok_resets_fails_and_records_the_wake(self):
        wake.set_on(self.sd, SID, NOW)
        wake.record_fail(self.sd, SID, NOW)
        wake.record_ok(self.sd, SID, NOW + timedelta(minutes=3))
        e = wake.entries(self.sd)[SID]
        self.assertEqual(e["fails"], 0)
        self.assertEqual(e["last_wake_at"], "2026-12-14T09:03:00Z")

    def test_record_on_a_session_without_wake_does_nothing(self):
        self.assertEqual(wake.record_fail(self.sd, SID, NOW), (0, False))
        wake.record_ok(self.sd, SID, NOW)
        self.assertEqual(wake.entries(self.sd), {})

    def test_forget(self):
        wake.set_on(self.sd, SID, NOW)
        wake.forget(self.sd, SID)
        self.assertEqual(wake.entries(self.sd), {})

    def test_notify_due_once_per_period_and_kind(self):
        wake.set_on(self.sd, SID, NOW)
        self.assertTrue(wake.notify_due(self.sd, SID, "room", NOW, 1800))
        self.assertFalse(wake.notify_due(self.sd, SID, "room", NOW + timedelta(minutes=29), 1800))
        self.assertTrue(wake.notify_due(self.sd, SID, "suspend", NOW, 1800))
        self.assertTrue(wake.notify_due(self.sd, SID, "room", NOW + timedelta(minutes=31), 1800))

    def test_stop_blocked_counter(self):
        wake.set_on(self.sd, SID, NOW)
        self.assertEqual(wake.stop_blocked(self.sd, SID), 1)
        self.assertEqual(wake.stop_blocked(self.sd, SID), 2)
        wake.stop_blocked(self.sd, SID, reset=True)
        self.assertEqual(wake.entries(self.sd)[SID]["stop_blocked"], 0)


class WakeOkTest(unittest.TestCase):
    def ents(self, **kw):
        return {SID: {"on": True, "set_at": "x", "suspended": None, "fails": 0, **kw}}

    def test_claude_stopped_on(self):
        row = status_row("desk", State.STOPPED, id=SID)
        self.assertTrue(wake.wake_ok(row, self.ents()))

    def test_not_on_suspended_codex_retired_or_no_id(self):
        self.assertFalse(wake.wake_ok(status_row("desk", State.STOPPED, id=SID), {}))
        self.assertFalse(wake.wake_ok(status_row("desk", State.STOPPED, id=SID),
                                      self.ents(suspended={"at": "x", "why": "y"})))
        self.assertFalse(wake.wake_ok(status_row("desk", State.STOPPED, id=SID, agent="codex"), self.ents()))
        self.assertFalse(wake.wake_ok(status_row("desk", State.RETIRED, id=SID), self.ents()))
        self.assertFalse(wake.wake_ok(status_row("desk", State.STOPPED, id=""), self.ents()))

    def test_retired_registry_running_row(self):
        row = status_row("desk", State.RUNNING, id=SID, registry="retired")
        self.assertFalse(wake.wake_ok(row, self.ents()))

    def test_asleep_only_when_stopped(self):
        self.assertTrue(wake.asleep(status_row("desk", State.STOPPED, id=SID), self.ents()))
        self.assertFalse(wake.asleep(status_row("desk", State.RUNNING, id=SID), self.ents()))


if __name__ == "__main__":
    unittest.main()
