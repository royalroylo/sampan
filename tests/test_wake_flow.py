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
