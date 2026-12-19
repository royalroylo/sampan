"""0.39 P2 stage 1: [ctx], ctx.json, the limit lookup, the reload and doctor's _ctx lines."""
import tempfile
import unittest
from pathlib import Path

from sampan import config, ctxguard, ctxstore, doctor
from sampan.registry import Row, write_rows
from tests.helpers import TOML, make_env

ID = "11111111-0000-4000-8000-000000000001"
ID2 = "22222222-0000-4000-8000-000000000002"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))

    def make(self, extra=""):
        self.cfg = make_env(self.tmp, TOML + extra)
        write_rows(self.cfg.registry_path, [Row("s1", "claude", "alice", "x1", "/c", id=ID),
                                            Row("s2", "claude", "alice", "x2", "/c", id=ID2)], "t", self.cfg.history_dir)
        return self.cfg


class LoadTest(Base):
    def test_defaults_without_a_section(self):
        c = self.make().ctx
        self.assertEqual((c.mode, c.limit, c.roles, c.explicit, c.problems), ("warn", 250000, (("pm", 400000),), False, ()))

    def test_a_section_without_roles_keeps_the_default_pm(self):
        c = self.make("\n[ctx]\nmode = 'block'\nlimit = 300000\n").ctx
        self.assertEqual((c.mode, c.limit, dict(c.roles), c.explicit), ("block", 300000, {"pm": 400000}, True))

    def test_written_roles_replace_the_default_whole(self):
        c = self.make("\n[ctx]\n[ctx.roles]\ndev = 200000\n").ctx
        self.assertEqual(dict(c.roles), {"dev": 200000})
        self.assertIsInstance(c.roles, tuple)

    def test_a_wrong_value_is_a_problem_not_an_error(self):
        c = self.make("\n[ctx]\nmode = 'stop'\nlimit = 5\nbogus = 1\n[ctx.roles]\npm = 'big'\n").ctx
        self.assertEqual((c.mode, c.limit, dict(c.roles)), ("warn", 250000, {"pm": 400000}))
        self.assertEqual(len(c.problems), 3)
        self.assertEqual(c.unknown, ("bogus",))

    def test_ctx_is_reloaded_by_a_running_daemon(self):
        self.assertIn("ctx", config.RELOADED)


class LimitTest(Base):
    def row(self, i=ID):
        return Row("s", "claude", "alice", "x", "/c", id=i)

    def test_the_three_layers(self):
        cfg = self.make("\n[ctx]\nlimit = 260000\n")
        row = self.row()
        self.assertEqual(ctxguard.limit_for(cfg, {}, row), (260000, "default"))
        self.assertEqual(ctxguard.limit_for(cfg, {ID: {"role": "pm"}}, row), (400000, "role:pm"))
        self.assertEqual(ctxguard.limit_for(cfg, {ID: {"role": "pm", "limit": 300000}}, row), (300000, "session"))
        self.assertEqual(ctxguard.limit_for(cfg, {ID: {"role": "unknown"}}, row), (260000, "default"))

    def test_a_bad_stored_limit_is_ignored(self):
        cfg = self.make()
        self.assertEqual(ctxguard.limit_for(cfg, {ID: {"limit": "x"}}, self.row()), (250000, "default"))
        self.assertEqual(ctxguard.limit_for(cfg, {ID: {"limit": True}}, self.row()), (250000, "default"))


class StoreTest(Base):
    def test_round_trip_and_clear(self):
        cfg = self.make()
        ctxstore.set_field(cfg.state_dir, ID, "role", "pm")
        ctxstore.set_field(cfg.state_dir, ID, "limit", 300000)
        self.assertEqual(ctxstore.entries(cfg.state_dir), {ID: {"role": "pm", "limit": 300000}})
        ctxstore.set_field(cfg.state_dir, ID, "role", None)
        ctxstore.set_field(cfg.state_dir, ID, "limit", None)
        self.assertEqual(ctxstore.entries(cfg.state_dir), {})

    def test_a_broken_file_is_no_override_on_the_send_path_and_an_error_for_an_edit(self):
        cfg = self.make()
        ctxstore.path(cfg.state_dir).write_text("{nope")
        self.assertEqual(ctxstore.entries(cfg.state_dir), {})
        with self.assertRaises(ctxstore.CtxError):
            ctxstore.set_field(cfg.state_dir, ID, "role", "pm")
        self.assertEqual(ctxstore.path(cfg.state_dir).read_text(), "{nope")

    def test_every_check_reads_the_file_again(self):
        cfg = self.make()
        self.assertEqual(ctxguard.limit_for(cfg, ctxstore.entries(cfg.state_dir), Row("s", "claude", "a", "x", "/c", id=ID))[0], 250000)
        ctxstore.set_field(cfg.state_dir, ID, "limit", 300000)
        self.assertEqual(ctxguard.limit_for(cfg, ctxstore.entries(cfg.state_dir), Row("s", "claude", "a", "x", "/c", id=ID))[0], 300000)

    def test_forget_removes_the_entry_and_leaves_a_broken_file(self):
        cfg = self.make()
        ctxstore.set_field(cfg.state_dir, ID, "role", "pm")
        ctxstore.forget(cfg.state_dir, ID)
        self.assertEqual(ctxstore.entries(cfg.state_dir), {})
        ctxstore.path(cfg.state_dir).write_text("x")
        ctxstore.forget(cfg.state_dir, ID)
        self.assertEqual(ctxstore.path(cfg.state_dir).read_text(), "x")


class DoctorTest(Base):
    def lines(self):
        return [(c.level, c.title) for c in doctor._ctx(self.cfg)]

    def test_quiet_without_a_section_and_a_file(self):
        self.make()
        self.assertEqual(self.lines(), [])

    def test_problems_unknown_keys_and_a_broken_file(self):
        self.make("\n[ctx]\nmode = 'x'\nbogus = 1\n")
        ctxstore.path(self.cfg.state_dir).write_text("{")
        lv = self.lines()
        self.assertTrue(any(t.startswith("[ctx] mode") for _, t in lv))
        self.assertIn(("info", "[ctx] 有不認得的設定：bogus"), lv)
        self.assertTrue(any(level == "warn" and "ctx.json" in t for level, t in lv))

    def test_roles_without_pm_while_a_session_is_labelled_pm(self):
        self.make("\n[ctx]\n[ctx.roles]\ndev = 200000\n")
        ctxstore.set_field(self.cfg.state_dir, ID, "role", "pm")
        self.assertTrue(any(level == "warn" and "沒有 pm" in t and "s1" in t for level, t in self.lines()))

    def test_an_unknown_label_is_an_info(self):
        self.make("\n[ctx]\n")
        ctxstore.set_field(self.cfg.state_dir, ID, "role", "zzz")
        self.assertTrue(any(level == "info" and "zzz" in t for level, t in self.lines()))

    def test_run_checks_includes_it_only_when_there_is_something(self):
        self.make("\n[ctx]\nmode = 'block'\n")
        self.assertTrue(any("context 檢查" in c.title for c in doctor._ctx(self.cfg)))


if __name__ == "__main__":
    unittest.main()
