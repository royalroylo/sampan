"""0.38: sampan connect and mcp serve pick up a changed config.toml (a profile added) without a restart."""
import json
import os
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

from sampan import config, doctor, hubcmd, wakeswitch
from sampan.registry import Row, write_rows
from tests.helpers import TOML, make_env

NEW = TOML + '\n[profiles.desk]\nconfig_dir = "~/.claude-profiles/desk"\nlabel = "desk"\n'


class ReloadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = make_env(Path(self.tmp.name))
        self.t = [time.time() + 10]
        self.r = config.Reloader(self.cfg, clock=lambda: self.t[0])

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, text, age=10):
        self.cfg.path.write_text(text)
        when = self.t[0] - age
        os.utime(self.cfg.path, (when, when))

    def test_unchanged_reads_nothing(self):
        self.assertFalse(self.r.maybe())

    def test_a_new_profile_is_seen_in_the_same_object(self):
        self.write(NEW)
        old = self.cfg
        self.assertTrue(self.r.maybe())
        self.assertIs(self.cfg, old)
        self.assertIn("desk", self.cfg.profiles)
        self.assertIn("desk", self.cfg.all_profiles)
        self.assertFalse(self.r.maybe())  # once

    def test_notify_wake_limits_and_tree_come_along(self):
        self.write(TOML + '\n[notify.alice]\ncommand = ["/bin/true"]\n[wake]\nidle_stop_min = 45\n'
                          '[limits]\nmax_sessions = 3\n[tree]\nnever_stop = ["x"]\n')
        self.assertTrue(self.r.maybe())
        self.assertIn("alice", self.cfg.notify)
        self.assertEqual(self.cfg.wake.idle_stop_min, 45)
        self.assertEqual(self.cfg.limits.max_sessions, 3)
        self.assertEqual(self.cfg.tree.never_stop, ("x",))

    def test_a_broken_file_keeps_the_old_values_and_is_tried_again(self):
        self.write("version = 1\n[profiles.alice\n")
        self.assertFalse(self.r.maybe())
        self.assertIn("alice", self.cfg.profiles)
        self.assertTrue(self.r.error)
        self.write(NEW)
        self.assertTrue(self.r.maybe())
        self.assertEqual(self.r.error, "")

    def test_no_profile_at_all_is_refused(self):
        self.write("version = 1\n")
        self.assertFalse(self.r.maybe())
        self.assertIn("alice", self.cfg.profiles)

    def test_a_file_still_being_written_waits(self):
        self.write(NEW, age=0.5)
        self.assertFalse(self.r.maybe())
        self.t[0] += 5
        self.assertTrue(self.r.maybe())

    def test_connect_records_what_it_read(self):
        r = config.Reloader(self.cfg, clock=lambda: self.t[0], record=True)
        state = json.loads((self.cfg.state_dir / config.RELOAD_STATE).read_text())
        self.assertEqual(state["error"], "")
        self.write("version = 1\n[x\n")
        r.maybe()
        state = json.loads((self.cfg.state_dir / config.RELOAD_STATE).read_text())
        self.assertTrue(state["error"])


class LagTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = make_env(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_no_record_says_nothing(self):
        self.assertIsNone(config.reload_lag(self.cfg, time.time()))

    def test_a_change_not_read_for_two_minutes(self):
        now = time.time()
        os.utime(self.cfg.path, (now - 600, now - 600))
        config.Reloader(self.cfg, record=True)
        self.assertIsNone(config.reload_lag(self.cfg, now))
        os.utime(self.cfg.path, (now - 300, now - 300))  # changed after it read it, five minutes ago
        level, text = config.reload_lag(self.cfg, now)
        self.assertEqual(level, "warn")
        self.assertIn("2 分鐘", text)
        os.utime(self.cfg.path, (now - 30, now - 30))
        self.assertIsNone(config.reload_lag(self.cfg, now))

    def test_failing_for_ten_minutes(self):
        (self.cfg.state_dir).mkdir(parents=True, exist_ok=True)
        (self.cfg.state_dir / config.RELOAD_STATE).write_text(json.dumps(
            {"loaded_mtime_ns": None, "loaded_at": 0, "error": "TOMLDecodeError: x", "failing_since": time.time() - 700}))
        level, text = config.reload_lag(self.cfg, time.time())
        self.assertIn("10 分鐘", text)


class LoopTest(unittest.TestCase):
    def test_the_loop_sends_a_hello_right_after_a_reload(self):
        calls = []

        class Conn:
            state = "active"
            HALTED = ()

            class hooks:
                @staticmethod
                def log(line):
                    calls.append(line)

            def hello_now(self):
                calls.append("hello_now")

            def tick(self, wait):
                return {}

            def maintenance(self):
                pass

        class Store:
            def outbox_due(self):
                return False

            def get(self, key, default):
                return default

        stop = threading.Event()
        flags = iter([True, False])
        hubcmd.run_loop(None, None, Conn(), Store(), stop=stop, once=True, reload=lambda: next(flags))
        self.assertIn("hello_now", calls)


class DoctorWakeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = make_env(Path(self.tmp.name))
        write_rows(self.cfg.registry_path, [Row("desk", "claude", "alice", "s", "/d", id="i" * 36)], "t", self.cfg.history_dir)

    def tearDown(self):
        self.tmp.cleanup()

    def test_nothing_without_a_switch(self):
        self.assertEqual(doctor._wake(self.cfg), [])

    def test_a_switch_without_a_notice_command_warns(self):
        wakeswitch.set_on(self.cfg.state_dir, "i" * 36, datetime.now(timezone.utc))
        levels = [(c.level, c.title) for c in doctor._wake(self.cfg)]
        self.assertTrue(any(lv == "warn" and "notify" in t for lv, t in levels), levels)

    def test_a_broken_file_fails(self):
        self.cfg.state_dir.mkdir(parents=True, exist_ok=True)
        wakeswitch.path(self.cfg.state_dir).write_text("{")
        self.assertEqual(doctor._wake(self.cfg)[0].level, "fail")

    def test_a_wrong_value_warns_and_uses_the_default(self):
        cfg = make_env(Path(self.tmp.name), TOML + "\n[wake]\nidle_stop_min = 5\n")
        self.assertEqual(cfg.wake.idle_stop_min, 120)
        self.assertEqual(doctor._wake(cfg)[0].level, "warn")


if __name__ == "__main__":
    unittest.main()
