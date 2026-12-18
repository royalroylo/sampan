"""sampan wake on | off | list (0.38): only a person at a terminal switches it; anyone may list."""
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sampan import actionlog, person, wakecmd, wakeswitch
from sampan.registry import Row, write_rows
from sampan.send import TERMINAL, Caller, CallerUnsure
from sampan.status import State
from tests.helpers import TOML, make_env, status_row

NOW = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)
DESK = "00000000-0000-4000-8000-000000000001"
CODEX = "00000000-0000-4000-8000-000000000002"
OLD = "00000000-0000-4000-8000-000000000003"
BOB = "00000000-0000-4000-8000-000000000004"
OWNERS = "\n[limits]\nowners = { alice = [\"alice\"], bob = [\"work\"] }\n"


class WakeCmdTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = make_env(Path(self.tmp.name), TOML + OWNERS)
        write_rows(self.cfg.registry_path, [
            Row("desk", "claude", "alice", "s1", "/d", id=DESK),
            Row("cx", "codex", "", "s2", "/c", id=CODEX),
            Row("old", "claude", "alice", "s3", "/o", id=OLD, state="retired"),
            Row("bobs", "claude", "work", "s4", "/b", id=BOB),
        ], "t", self.cfg.history_dir)
        self.out = []
        self.rows = {
            "desk": status_row("desk", State.STOPPED, id=DESK),
            "cx": status_row("cx", State.STOPPED, id=CODEX, agent="codex"),
            "old": status_row("old", State.RETIRED, id=OLD),
            "bobs": status_row("bobs", State.STOPPED, id=BOB, profile="work"),
        }
        self.perm = None

    def tearDown(self):
        self.tmp.cleanup()

    def run_cmd(self, action, names=(), *, tty=True, lookup=lambda *a: TERMINAL):
        return wakecmd.cmd_wake(self.cfg, None, self.out.append, action, list(names), isatty=lambda: tty, pid=1,
                                lookup=lookup, now_fn=lambda: NOW, status_fn=lambda cfg, run: list(self.rows.values()),
                                permission=lambda cfg, run, row: self.perm)

    def text(self):
        return "\n".join(self.out)

    def test_on_at_a_terminal(self):
        self.assertEqual(self.run_cmd("on", ["desk"]), 0)
        self.assertEqual(wakeswitch.mark(wakeswitch.entries(self.cfg.state_dir).get(DESK)), "on")
        self.assertIn("閒置", self.text())  # the idle stop comes with it
        self.assertIn("wake on desk", actionlog.log_path(self.cfg).read_text())

    def test_on_refused_without_a_tty(self):
        self.assertEqual(self.run_cmd("on", ["desk"], tty=False), 2)
        self.assertEqual(wakeswitch.entries(self.cfg.state_dir), {})

    def test_on_refused_for_an_agent(self):
        agent = Caller("pm", "alice", "claude", "%1", id="x")
        self.assertEqual(self.run_cmd("on", ["desk"], lookup=lambda *a: agent), 2)
        self.assertEqual(wakeswitch.entries(self.cfg.state_dir), {})

    def test_on_refused_when_the_caller_is_unsure(self):
        def unsure(*a):
            raise CallerUnsure("讀不到行程表", "")
        self.assertEqual(self.run_cmd("on", ["desk"], lookup=unsure), 2)

    def test_off_also_needs_a_person(self):
        self.run_cmd("on", ["desk"])
        self.assertEqual(self.run_cmd("off", ["desk"], tty=False), 2)
        self.assertEqual(wakeswitch.mark(wakeswitch.entries(self.cfg.state_dir).get(DESK)), "on")
        self.assertEqual(self.run_cmd("off", ["desk"]), 0)
        self.assertEqual(wakeswitch.entries(self.cfg.state_dir), {})

    def test_codex_and_retired_refused(self):
        self.assertEqual(self.run_cmd("on", ["cx"]), 2)
        self.assertIn("Claude", self.text())
        self.assertEqual(self.run_cmd("on", ["old"]), 2)
        self.assertIn("retired", self.text())
        self.assertEqual(wakeswitch.entries(self.cfg.state_dir), {})

    def test_unknown_session(self):
        self.assertEqual(self.run_cmd("on", ["nope"]), 2)

    def test_running_session_must_pass_the_permission_check(self):
        self.rows["desk"] = status_row("desk", State.RUNNING, id=DESK, pane="%1")
        self.perm = "這個 session 用略過權限的模式在跑"
        self.assertEqual(self.run_cmd("on", ["desk"]), 2)
        self.assertIn("略過權限", self.text())
        self.perm = None
        self.assertEqual(self.run_cmd("on", ["desk"]), 0)

    def test_another_owners_session_gets_a_reminder(self):
        self.assertEqual(self.run_cmd("on", ["bobs"]), 0)
        self.assertIn("bob 的 session", self.text())

    def test_list_needs_no_terminal(self):
        self.run_cmd("on", ["desk"])
        wakeswitch.record_fail(self.cfg.state_dir, DESK, NOW)
        self.out.clear()
        self.assertEqual(self.run_cmd("list", tty=False, lookup=lambda *a: Caller("pm", "alice", "claude", "%1")), 0)
        self.assertIn("desk", self.text())
        self.assertIn("alice", self.text())

    def test_list_shows_suspension(self):
        self.run_cmd("on", ["desk"])
        for _ in range(3):
            wakeswitch.record_fail(self.cfg.state_dir, DESK, NOW)
        self.out.clear()
        self.run_cmd("list")
        self.assertIn("暫停", self.text())

    def test_on_again_lifts_a_suspension(self):
        self.run_cmd("on", ["desk"])
        for _ in range(3):
            wakeswitch.record_fail(self.cfg.state_dir, DESK, NOW)
        self.run_cmd("on", ["desk"])
        self.assertEqual(wakeswitch.mark(wakeswitch.entries(self.cfg.state_dir).get(DESK)), "on")

    def test_on_says_the_idle_clock_starts_now(self):
        self.assertEqual(self.run_cmd("on", ["desk"]), 0)
        self.assertIn("從現在起閒置超過", self.text())
        self.assertEqual(wakeswitch.quiet_since(NOW - timedelta(hours=9), wakeswitch.entries(self.cfg.state_dir)[DESK]), NOW)

    def test_person_table(self):
        from argparse import Namespace
        self.assertEqual(person.needs_person("wake", Namespace(action="on")), "sampan wake on")
        self.assertEqual(person.needs_person("wake", Namespace(action="off")), "sampan wake off")
        self.assertIsNone(person.needs_person("wake", Namespace(action="list")))



class BindingsChangedTest(unittest.TestCase):
    def test_wake_on_tells_the_hub_at_the_next_pass(self):
        from sampan import remote, wakecmd
        from sampan.connect import BINDINGS_CHANGED
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_env(Path(tmp))
            cfg.state_dir.mkdir(parents=True, exist_ok=True)
            remote.open_store(cfg).close()
            wakecmd._bindings_changed(cfg)
            store = remote.open_store(cfg)
            try:
                self.assertTrue(store.get(BINDINGS_CHANGED, None))
            finally:
                store.close()

    def test_never_connected_creates_nothing(self):
        from sampan import wakecmd
        from sampan.remote_store import DB_FILE
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_env(Path(tmp))
            wakecmd._bindings_changed(cfg)
            self.assertFalse((cfg.state_dir / DB_FILE).exists())

if __name__ == "__main__":
    unittest.main()
