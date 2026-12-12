import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from sampan.config import ConfigError, NotifyCfg, TreeCfg
from tests.helpers import TOML, make_env


class ConfigTreeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def load(self, extra=""):
        with mock.patch.dict("os.environ"):
            os.environ.pop("CODEX_HOME", None)
            return make_env(self.tmp, TOML + extra)

    def load_top(self, line):
        """A top-level key must come before the first table."""
        with mock.patch.dict("os.environ"):
            os.environ.pop("CODEX_HOME", None)
            return make_env(self.tmp, TOML.replace("version = 1", f"version = 1\n{line}", 1))

    def test_no_sections_means_defaults_and_not_explicit(self):
        cfg = self.load()
        self.assertEqual(cfg.tree, TreeCfg())
        self.assertFalse(cfg.tree.explicit)
        self.assertEqual(cfg.tree.problems, ())
        self.assertEqual(cfg.notify, {})

    def test_defaults(self):
        t = TreeCfg()
        self.assertEqual((t.enabled, t.mode, t.owner, t.root), (False, "single", "", ""))
        self.assertEqual((t.soft_ctx, t.hard_ctx, t.idle_min, t.regrace_min, t.cooldown_min), (250000, 400000, 30, 30, 30))
        self.assertEqual((t.root_rate, t.parent_rate, t.floor_per_owner), (12, 6, 3))
        self.assertEqual((t.owner_priority, t.never_stop), ((), ()))
        self.assertEqual((t.y10_checked, t.rc_checked, t.codex_restore, t.cross_owner_stop), (False,) * 4)

    def test_section_marks_explicit_and_reads_values(self):
        cfg = self.load('\n[tree]\nmode = "multi"\nowner = "alice"\nroot = "abc"\nowner_priority = ["alice", "bob"]\n'
                        'soft_ctx = 100\nhard_ctx = 200\nnever_stop = ["*-pm"]\n')
        t = cfg.tree
        self.assertTrue(t.explicit)
        self.assertEqual((t.mode, t.owner, t.root), ("multi", "alice", "abc"))
        self.assertEqual(t.owner_priority, ("alice", "bob"))
        self.assertEqual((t.soft_ctx, t.hard_ctx, t.never_stop), (100, 200, ("*-pm",)))
        self.assertEqual(t.problems, ())

    def test_empty_section_is_explicit(self):
        self.assertTrue(self.load("\n[tree]\n").tree.explicit)

    def test_strict_keys_raise_with_key_name(self):
        for body, key in (('mode = "both"', "mode"), ("mode = 1", "mode"), ("owner = 3", "owner"),
                          ('owner = "a b"', "owner"), ('owner = "%s"' % ("x" * 33), "owner"), ("root = 5", "root")):
            with self.subTest(body=body), self.assertRaises(ConfigError) as cm:
                self.load(f"\n[tree]\n{body}\n")
            self.assertIn(f"[tree] {key}", str(cm.exception))

    def test_tree_not_a_table_raises(self):
        with self.assertRaises(ConfigError):
            self.load_top('tree = "x"')

    def test_loose_keys_fall_back_and_record_problems(self):
        cfg = self.load('\n[tree]\nenabled = "yes"\nsoft_ctx = "x"\nidle_min = -1\nroot_rate = 0\n'
                        'floor_per_owner = true\nowner_priority = ["a", "a"]\nnever_stop = "x"\n')
        t = cfg.tree
        self.assertEqual((t.enabled, t.soft_ctx, t.idle_min, t.root_rate, t.floor_per_owner), (False, 250000, 30, 12, 3))
        self.assertEqual((t.owner_priority, t.never_stop), ((), ()))
        self.assertEqual(len(t.problems), 7)
        self.assertTrue(any("soft_ctx" in p and "'x'" in p for p in t.problems))

    def test_soft_above_hard_does_not_raise(self):
        t = self.load("\n[tree]\nsoft_ctx = 500\nhard_ctx = 100\n").tree
        self.assertEqual((t.soft_ctx, t.hard_ctx), (250000, 400000))
        self.assertEqual(len(t.problems), 1)
        self.assertIn("soft_ctx", t.problems[0])

    def test_unknown_keys_kept(self):
        t = self.load('\n[tree]\nfuture_key = 1\nmode = "single"\n').tree
        self.assertEqual(t.unknown, ("future_key",))
        self.assertEqual(t.problems, ())

    def test_zero_allowed_where_non_negative(self):
        t = self.load("\n[tree]\nidle_min = 0\nfloor_per_owner = 0\n").tree
        self.assertEqual((t.idle_min, t.floor_per_owner, t.problems), (0, 0, ()))


class ConfigNotifyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def load(self, extra):
        with mock.patch.dict("os.environ"):
            os.environ.pop("CODEX_HOME", None)
            return make_env(self.tmp, TOML + extra)

    def load_top(self, line):
        """A top-level key must come before the first table."""
        with mock.patch.dict("os.environ"):
            os.environ.pop("CODEX_HOME", None)
            return make_env(self.tmp, TOML.replace("version = 1", f"version = 1\n{line}", 1))

    def test_valid(self):
        n = self.load('\n[notify.alice]\ncommand = ["/path/to/notify-script", "--to", "alice"]\ntimeout_s = 30\n').notify
        self.assertEqual(list(n), ["alice"])
        self.assertEqual(n["alice"], NotifyCfg("alice", ("/path/to/notify-script", "--to", "alice"), 30))
        self.assertEqual(n["alice"].problems, ())

    def test_default_timeout(self):
        self.assertEqual(self.load('\n[notify.bob]\ncommand = ["/path/to/notify-script"]\n').notify["bob"].timeout_s, 20)

    def test_shape_errors_are_problems_not_errors(self):
        cases = {
            "missing command": ("", "command"),
            "not a list": ('command = "/path/to/notify-script"', "command"),
            "empty list": ("command = []", "command"),
            "non-string": ("command = [1]", "command"),
            "relative": ('command = ["notify-script"]', "絕對路徑"),
            "timeout low": ('command = ["/path/to/notify-script"]\ntimeout_s = 0', "timeout_s"),
            "timeout high": ('command = ["/path/to/notify-script"]\ntimeout_s = 121', "timeout_s"),
            "timeout type": ('command = ["/path/to/notify-script"]\ntimeout_s = "x"', "timeout_s"),
        }
        for label, (body, word) in cases.items():
            with self.subTest(label):
                n = self.load(f"\n[notify.alice]\n{body}\n").notify["alice"]
                self.assertTrue(any(word in p for p in n.problems), n.problems)

    def test_bad_command_is_emptied(self):
        self.assertEqual(self.load('\n[notify.alice]\ncommand = ["rel"]\n').notify["alice"].command, ())

    def test_bad_owner_name_and_non_tables(self):
        n = self.load('\n[notify]\n"bad name" = {command = ["/path/to/notify-script"]}\nbob = "x"\n').notify
        self.assertTrue(n["bad name"].problems)
        self.assertTrue(n["bob"].problems)

    def test_notify_not_a_table(self):
        n = self.load_top("notify = 3").notify
        self.assertEqual(list(n), [""])
        self.assertTrue(n[""].problems)

    def test_unknown_keys_kept(self):
        n = self.load('\n[notify.alice]\ncommand = ["/path/to/notify-script"]\nfuture = 1\n').notify["alice"]
        self.assertEqual((n.unknown, n.problems), (("future",), ()))


if __name__ == "__main__":
    unittest.main()
