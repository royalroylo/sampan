"""0.39 P2 stage 2: sampan ctx role | limit | show."""
import tempfile
import unittest
from pathlib import Path

from sampan import cli, ctxcmd, ctxstore
from sampan.registry import Row, write_rows
from tests.helpers import TOML, make_env

ID = "11111111-0000-4000-8000-000000000001"
ID2 = "22222222-0000-4000-8000-000000000002"


class CtxCmdTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.cfg = make_env(self.tmp, TOML)
        write_rows(self.cfg.registry_path, [Row("s1", "claude", "alice", "x1", "/c", id=ID),
                                            Row("s2", "codex", "codex", "x2", "/c", id=ID2)], "t", self.cfg.history_dir)
        self.lines = []

    def run_(self, action, args, **kw):
        self.lines.clear()
        rc = ctxcmd.cmd_ctx(self.cfg, None, self.lines.append, action, args, **kw)
        return rc, "\n".join(self.lines)

    def test_parse_limit(self):
        for text, want in (("300000", 300000), ("300k", 300000), ("300K", 300000), ("9999", None), ("2000001", None),
                           ("10k", 10000), ("2000k", 2000000), ("abc", None), ("-5", None), ("1.5k", None)):
            self.assertEqual(ctxcmd.parse_limit(text), want, text)

    def test_role_then_limit_then_clear(self):
        self.assertEqual(self.run_("role", ["s1", "pm"])[0], 0)
        self.assertEqual(self.run_("limit", ["s1", "300k"])[0], 0)
        self.assertEqual(ctxstore.entries(self.cfg.state_dir), {ID: {"role": "pm", "limit": 300000}})
        self.assertEqual(self.run_("role", ["s1"], clear=True)[0], 0)
        self.assertEqual(self.run_("limit", ["s1"], clear=True)[0], 0)
        self.assertEqual(ctxstore.entries(self.cfg.state_dir), {})

    def test_wrong_input_changes_nothing(self):
        for action, args, kw in (("role", ["s1", "Bad Label"], {}), ("role", ["s1", "x" * 21], {}), ("limit", ["s1", "5"], {}),
                                 ("limit", ["s1", "9999999"], {}), ("limit", ["s1"], {}), ("role", ["nobody", "pm"], {}),
                                 ("role", [], {}), ("limit", ["s1", "300k", "extra"], {}), ("role", ["s1", "pm"], {"clear": True})):
            rc, text = self.run_(action, args, **kw)
            self.assertEqual(rc, 2, (action, args))
        self.assertEqual(ctxstore.entries(self.cfg.state_dir), {})
        self.assertFalse(ctxstore.path(self.cfg.state_dir).exists())

    def test_a_broken_ctx_json_is_not_written_over(self):
        ctxstore.path(self.cfg.state_dir).write_text("{nope")
        rc, text = self.run_("limit", ["s1", "300k"])
        self.assertEqual(rc, 2)
        self.assertIn("什麼都沒改", text)
        self.assertEqual(ctxstore.path(self.cfg.state_dir).read_text(), "{nope")

    def test_a_label_that_roles_does_not_know_is_said(self):
        rc, text = self.run_("role", ["s1", "zzz"])
        self.assertEqual(rc, 0)
        self.assertIn("[ctx.roles] 沒有 zzz", text)

    def test_show_reads_only_and_works_without_a_file(self):
        rc, text = self.run_("show", [])
        self.assertEqual(rc, 0)
        self.assertIn("250000", text)
        self.assertIn("s1  250000（[ctx] limit）", text)
        self.assertIn("Codex 不檢查", text)
        self.assertFalse(ctxstore.path(self.cfg.state_dir).exists())
        self.run_("role", ["s1", "pm"])
        self.assertIn("s1  400000（標籤 pm）", self.run_("show", ["s1"])[1])
        self.assertNotIn("s2", self.run_("show", ["s1"])[1])

    def test_show_takes_no_clear_and_at_most_one_name(self):
        self.assertEqual(self.run_("show", [], clear=True)[0], 2)
        self.assertEqual(self.run_("show", ["a", "b"])[0], 2)

    def test_every_sub_action_has_a_row_in_the_action_table(self):
        from sampan import person
        sub = next(a for a in cli.build_parser()._subparsers._group_actions[0].choices["ctx"]._actions if a.dest == "action")
        for action in sub.choices:
            self.assertIn(("ctx", action), person.ACTION_TABLE)
        self.assertIn(("ctx", None), person.ACTION_TABLE)
        self.assertEqual(person.ACTION_TABLE[("ctx", "role")], person.PERSON)
        self.assertEqual(person.ACTION_TABLE[("ctx", "limit")], person.PERSON)
        self.assertEqual(person.ACTION_TABLE[("ctx", "show")], person.ALLOWED)


if __name__ == "__main__":
    unittest.main()
