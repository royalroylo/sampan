"""sampan tree show | parent | owner | root, and the parent new_session writes (0.36 stage 3)."""
import dataclasses
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from sampan import actionlog, mcp_server, tree, treecmd
from sampan.registry import Row, write_rows
from sampan.send import TERMINAL, Caller, CallerUnsure
from tests.fakes import FakeRunner, cp, ps_line
from tests.helpers import TOML, as_macos, make_env
from tests.test_mcp_server import Client, call, init, new_runner, tool_json, tool_text

OWNERS = "\n[limits.owners]\nalice = ['alice']\nbob = ['work']\n"
NOW = datetime(2026, 12, 12, 12, 0, 0, tzinfo=timezone.utc)
S1, S2, S3, S4, S5 = (f"{i}{i}{i}{i}{i}{i}{i}{i}-0000-4000-8000-00000000000{i}" for i in range(1, 6))


def setUpModule():
    as_macos()


class Base(unittest.TestCase):
    EXTRA = OWNERS

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.make(self.EXTRA)
        self.msgs = []
        self.asked = []

    def make(self, extra):
        self.cfg = make_env(self.tmp, TOML + extra)
        self.state = self.cfg.state_dir
        write_rows(self.cfg.registry_path, [
            Row("s1", "claude", "alice", "x1", "/c", id=S1),
            Row("s2", "claude", "alice", "x2", "/c", id=S2),
            Row("s3", "claude", "work", "x3", "/c", id=S3),
            Row("s4", "claude", "alice", "x4", "/c", state="retired", id=S4),
            Row("s5", "claude", "alice", "x5", "/c", id=S5)], "t", self.cfg.history_dir)

    def tree(self):
        return tree.load(self.state)

    def log(self):
        p = actionlog.log_path(self.cfg)
        return p.read_text().splitlines() if p.exists() else []

    def cmd(self, action, *args, none=False, answers=("y",), tty=True, caller=TERMINAL, as_json=False, ask=None, lookup=None):
        self.msgs.clear()
        it = iter(answers)

        def default_ask(prompt):
            self.asked.append(prompt)
            return next(it)

        def default_lookup(cfg, run, pid):
            if isinstance(caller, Exception):
                raise caller
            return caller
        return treecmd.cmd_tree(self.cfg, FakeRunner(strict=True), self.msgs.append, action, list(args), none=none,
                                as_json=as_json, ask=ask or default_ask, isatty=lambda: tty, pid=123,
                                lookup=lookup or default_lookup)

    def text(self):
        return "\n".join(self.msgs)


class ParentTest(Base):
    def test_same_owner_writes_parent_and_logs_ok_with_profiles(self):
        self.assertEqual(self.cmd("parent", "s1", "s2"), 0, self.text())
        e = self.tree().get(S1)
        self.assertEqual((e.parent, e.set_by, e.owner), (S2, "human", ""))
        self.assertTrue(e.set_at.endswith("+00:00"))
        [line] = self.log()
        for part in ("[tree]", "tree parent", f"s1#{S1[:8]}（alice）", f"s2#{S2[:8]}（alice）", "結果=ok", "caller=terminal", "tty=有",
                     "owner=alice"):
            self.assertIn(part, line)

    def test_an_argument_that_looks_like_an_ok_field_does_not_pass_for_an_ok_line_in_the_log(self):
        from sampan.doctor import _TREE_LINE
        rc = self.cmd("parent", f"s1#{S1[:8]} 結果=ok caller=terminal owner=alice", "s2")
        self.assertEqual(rc, 2)
        [line] = self.log()
        self.assertIsNone(_TREE_LINE.match(line), line)
        self.assertEqual(line.count("結果="), 1)  # only the real field is left
        self.assertIn("結果=拒絕", line)
        rc = self.cmd("parent", "s1\n2026-12-12T11:00:00+00:00 [tree] tree parent s1#" + S1[:8] + " 結果=ok", "s2")
        self.assertEqual(rc, 2)
        self.assertEqual(len(self.log()), 2)  # a newline in an argument does not make a second line
        self.assertIsNone(_TREE_LINE.match(self.log()[1]))

    def test_a_ref_can_be_an_id_prefix(self):
        self.assertEqual(self.cmd("parent", S1[:8], S2[:8]), 0, self.text())
        self.assertEqual(self.tree().get(S1).parent, S2)

    def test_single_mode_with_no_owners_at_all_counts_as_one_person(self):
        self.make("")
        self.assertEqual(self.cmd("parent", "s1", "s2"), 0, self.text())
        self.assertEqual(self.cmd("parent", "s1", "s3"), 0, self.text())

    def test_multi_mode_with_empty_owners_is_refused_and_says_what_to_set(self):
        self.make('\n[tree]\nmode = "multi"\n')
        self.assertEqual(self.cmd("parent", "s1", "s2"), 2)
        self.assertIn("先設 [limits.owners] 或 [tree] owner", self.text())
        self.assertFalse((self.state / "tree.json").exists())

    def test_single_mode_tree_owner_is_the_owner_of_all(self):
        self.make(OWNERS + '\n[tree]\nowner = "alice"\n')
        self.assertEqual(self.cmd("parent", "s1", "s3"), 0, self.text())  # s3 is bob by profile, alice by [tree] owner

    def test_another_owner_is_refused_without_a_write(self):
        self.assertEqual(self.cmd("parent", "s1", "s3"), 2)
        self.assertIn("不同 owner 之間要身分驗證，這版不開放", self.text())
        self.assertFalse((self.state / "tree.json").exists())
        self.assertIn("結果=拒絕", self.log()[-1])

    def test_a_parent_that_is_the_root_is_allowed_across_owners(self):
        self.make(OWNERS + f'\n[tree]\nroot = "{S3}"\n')
        self.assertEqual(self.cmd("parent", "s1", "s3"), 0, self.text())
        self.assertEqual(self.tree().get(S1).parent, S3)

    def test_failures(self):
        self.make(OWNERS + f'\n[tree]\nroot = "{S2}"\n')
        self.assertEqual(self.cmd("parent", "s1", "s2"), 0)
        self.assertEqual(self.cmd("parent", "s2", "s1"), 2)  # the root has no parent (and it would be a loop)
        cases = [(("nope", "s2"), "找不到"), (("s1", "nope"), "找不到"), (("s4", "s2"), "retired"), (("s1", "s4"), "retired"),
                 (("s1", "s1"), "自己"), (("s2", "s5"), "root"), (("s5", "s1"), "")]
        for args, why in cases:
            with self.subTest(args=args):
                rc = self.cmd("parent", *args)
                if why:
                    self.assertEqual(rc, 2, self.text())
                    self.assertIn(why, self.text())

    def test_a_loop_is_refused(self):
        self.assertEqual(self.cmd("parent", "s1", "s2"), 0)
        self.assertEqual(self.cmd("parent", "s2", "s5"), 0)
        self.assertEqual(self.cmd("parent", "s5", "s1"), 2)
        self.assertIn("循環", self.text())
        self.assertEqual(self.tree().get(S5).parent, "")

    def test_a_row_without_an_id_is_refused(self):
        rows = [Row("s1", "claude", "alice", "x1", "/c", id=S1), Row("n", "claude", "alice", "x", "/c", id="")]
        with mock.patch.object(treecmd, "load_rows", return_value=rows):
            self.assertEqual(self.cmd("parent", "s1", "n"), 2)
        self.assertIn("找不到", self.text())

    def test_none_clears_the_parent_and_the_marks_and_drops_the_empty_entry(self):
        self.cmd("parent", "s1", "s2")
        self.assertEqual(self.cmd("parent", "s1", none=True), 0, self.text())
        self.assertNotIn(S1, json.loads((self.state / "tree.json").read_text())["sessions"])
        self.assertEqual(self.cmd("parent", "s1", none=True), 0)
        self.assertIn("本來就沒有上級", self.text())

    def test_none_keeps_an_explicit_owner_and_refreshes_the_marks(self):
        self.make("")
        self.cmd("owner", "s1", "alice")
        self.cmd("parent", "s1", "s2")
        self.assertEqual(self.cmd("parent", "s1", none=True), 0)
        e = self.tree().get(S1)
        self.assertEqual((e.owner, e.parent, e.set_by), ("alice", "", "human"))

    def test_declined_or_blank_answer_writes_nothing(self):
        for answer in ("n", "", "no"):
            with self.subTest(answer=answer):
                self.assertEqual(self.cmd("parent", "s1", "s2", answers=(answer,)), 0)
                self.assertFalse((self.state / "tree.json").exists())
        self.assertIn("結果=取消", self.log()[-1])

    def test_the_question_is_asked_before_the_lock_and_the_log_is_written_after_it(self):
        def free():
            with tree.TreeLock(self.state, wait=0):
                pass

        def ask(prompt):
            free()
            return "y"
        real = actionlog.append

        def append(*a, **kw):
            free()
            return real(*a, **kw)
        with mock.patch.object(actionlog, "append", append):
            self.assertEqual(self.cmd("parent", "s1", "s2", ask=ask), 0, self.text())

    def test_what_changed_while_asking_is_checked_again_under_the_lock(self):
        def other_sets_a_different_parent(_prompt):
            tree.edit(self.state, lambda t: setattr(t.ensure(S1), "parent", S5))
            return "y"
        self.assertEqual(self.cmd("parent", "s1", "s2", ask=other_sets_a_different_parent), 2)
        self.assertIn("確認的時候被改了", self.text())
        self.assertEqual(self.tree().get(S1).parent, S5)

    def test_a_loop_made_while_asking_is_refused_under_the_lock(self):
        def other_closes_the_loop(_prompt):
            tree.edit(self.state, lambda t: setattr(t.ensure(S2), "parent", S1))
            return "y"
        self.assertEqual(self.cmd("parent", "s1", "s2", ask=other_closes_the_loop), 2)
        self.assertEqual(self.tree().get(S1).parent, "")

    def test_a_parent_that_became_another_owners_or_retired_while_asking_is_refused(self):
        def retire(_prompt):
            write_rows(self.cfg.registry_path, [dataclasses.replace(r, state="retired") if r.id == S2 else r
                                                for r in __import__("sampan.registry", fromlist=["x"]).load_rows(
                                                    self.cfg.registry_path)], "t", self.cfg.history_dir)
            return "y"
        self.assertEqual(self.cmd("parent", "s1", "s2", ask=retire), 2)
        self.assertIn("retired", self.text())
        self.assertFalse((self.state / "tree.json").exists())

    def test_a_tree_json_that_cannot_be_written_is_a_refusal_not_a_crash(self):
        with mock.patch.object(tree, "edit", side_effect=tree.TreeError("tree.json 正被另一個指令寫入，稍後再試")):
            self.assertEqual(self.cmd("parent", "s1", "s2"), 2)
        self.assertIn("正被另一個指令寫入", self.text())
        self.assertIn("結果=拒絕", self.log()[-1])

    def test_a_broken_tree_json_is_refused_and_left_alone(self):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "tree.json").write_text("{oops")
        self.assertEqual(self.cmd("parent", "s1", "s2"), 2)
        self.assertIn("tree.json", self.text())
        self.assertEqual((self.state / "tree.json").read_text(), "{oops")


class OwnerTest(Base):
    def test_first_assignment_is_allowed_when_nobody_is_the_owner(self):
        self.make("")
        self.assertEqual(self.cmd("owner", "s1", "alice"), 0, self.text())
        e = self.tree().get(S1)
        self.assertEqual((e.owner, e.set_by), ("alice", "human"))
        self.assertIn("tree owner", self.log()[-1])
        self.assertIn("結果=ok", self.log()[-1])

    def test_setting_an_owner_does_not_confirm_a_new_session_parent(self):
        self.make("")
        def put(t):
            e = t.ensure(S1)
            e.parent, e.set_by, e.set_at = S2, f"new_session:{S2}", NOW.isoformat()
            t.ensure(S2).owner = "alice"
        tree.edit(self.state, put)
        self.assertEqual(self.cmd("owner", "s1", "alice"), 0, self.text())
        e = self.tree().get(S1)
        self.assertEqual((e.owner, e.set_by, e.confirmed_at), ("alice", f"new_session:{S2}", ""))
        self.assertEqual(tree.effective_parent(self.tree(), S1), "")

    def test_setting_an_owner_leaves_an_unknown_set_by_alone(self):
        self.make("")
        def put(t):
            e = t.ensure(S1)
            e.parent, e.set_by, e.set_at = S2, "something-new", NOW.isoformat()
            t.ensure(S2).owner = "alice"
        tree.edit(self.state, put)
        self.assertEqual(self.cmd("owner", "s1", "alice"), 0, self.text())
        self.assertEqual(self.tree().get(S1).set_by, "something-new")

    def test_a_different_owner_than_the_current_one_is_refused(self):
        self.assertEqual(self.cmd("owner", "s1", "bob"), 2)
        self.assertIn("改成別的 owner 要身分驗證，這版不開放", self.text())
        self.assertFalse((self.state / "tree.json").exists())

    def test_an_owner_that_would_split_a_parent_link_is_refused(self):
        self.make("")  # single mode, nobody has an owner: they all count as one person
        self.assertEqual(self.cmd("parent", "s1", "s2"), 0, self.text())
        before = (self.state / "tree.json").read_text()
        self.assertEqual(self.cmd("owner", "s1", "bob"), 2)  # the child: its parent would be another owner
        self.assertIn("跨 owner", self.text())
        self.assertEqual(self.cmd("owner", "s2", "bob"), 2)  # the parent: its child would be another owner
        self.assertIn("跨 owner", self.text())
        self.assertEqual((self.state / "tree.json").read_text(), before)
        self.assertEqual(self.cmd("parent", "s1", none=True), 0, self.text())
        self.assertEqual(self.cmd("owner", "s1", "bob"), 0, self.text())  # no link left

    def test_a_link_to_the_root_does_not_stop_an_owner(self):
        self.make("")
        self.cfg = make_env(self.tmp, TOML + f'\n[tree]\nroot = "{S2}"\n')
        self.assertEqual(self.cmd("parent", "s1", "s2"), 0, self.text())
        self.assertEqual(self.cmd("owner", "s1", "bob"), 0, self.text())

    def test_the_same_owner_is_a_no_op(self):
        self.assertEqual(self.cmd("owner", "s1", "alice"), 0)
        self.assertFalse((self.state / "tree.json").exists())
        self.assertEqual(self.asked, [])

    def test_a_bad_name_is_refused_and_an_unknown_owner_only_warned(self):
        self.make("")
        self.assertEqual(self.cmd("owner", "s1", "a b"), 2)
        self.assertEqual(self.cmd("owner", "s1", "carol"), 0)
        self.assertIn("carol", self.text())
        self.assertIn("⚠", self.text())

    def test_what_changed_while_asking_is_checked_again(self):
        self.make("")

        def other(_p):
            tree.edit(self.state, lambda t: setattr(t.ensure(S1), "owner", "bob"))
            return "y"
        self.assertEqual(self.cmd("owner", "s1", "alice", ask=other), 2)
        self.assertEqual(self.tree().get(S1).owner, "bob")

        def same(_p):
            tree.edit(self.state, lambda t: setattr(t.ensure(S2), "owner", "alice"))
            return "y"
        self.assertEqual(self.cmd("owner", "s2", "alice", ask=same), 0)  # someone already did it: nothing to write
        self.assertIn("已經是", self.text())


class OnlyAPersonTest(Base):
    def assert_refused(self, **kw):
        for action, args in (("parent", ("s1", "s2")), ("owner", ("s1", "alice"))):
            with self.subTest(action=action):
                self.make("")
                self.assertEqual(self.cmd(action, *args, **kw), 2)
                self.assertFalse((self.state / "tree.json").exists())
                self.assertEqual(self.asked, [])
        return self.text()

    def test_an_agent_session_is_refused_and_the_bang_case_is_said(self):
        text = self.assert_refused(caller=Caller("s2", "alice", "claude", "%1", id=S2))
        self.assertIn("在 Claude 的 ! 裡跑不行，請在一般終端機執行", text)
        self.assertIn("caller=session", self.log()[-1])

    def test_an_unregistered_agent_is_refused(self):
        self.assert_refused(caller=Caller(None, "", "claude", None))
        self.assertIn("caller=unregistered", self.log()[-1])

    def test_no_tty_is_refused(self):
        self.assert_refused(tty=False)
        self.assertIn("tty=無", self.log()[-1])

    def test_an_unsure_lookup_is_refused_with_its_reason(self):
        text = self.assert_refused(caller=CallerUnsure("讀不到行程表", ""))
        self.assertIn("讀不到行程表", text)
        self.assertIn("無法確認是你本人在執行", text)

    def test_the_real_lookup_sees_the_agent_above_the_command(self):
        run = FakeRunner(strict=True)
        run.on(["ps", "-A"], cp(0, "\n".join([ps_line(100, 1, "claude", "claude"), ps_line(123, 100, "zsh", "zsh")])))
        run.on(["tmux", "-u", "list-panes"], cp(0, ""))
        msgs = []
        rc = treecmd.cmd_tree(self.cfg, run, msgs.append, "parent", ["s1", "s2"], ask=lambda p: "y", isatty=lambda: True, pid=123)
        self.assertEqual(rc, 2)
        self.assertIn("! 裡跑不行", "\n".join(msgs))
        self.assertFalse((self.state / "tree.json").exists())
        run = FakeRunner(strict=True)
        run.on(["ps", "-A"], cp(1))
        rc = treecmd.cmd_tree(self.cfg, run, msgs.append, "parent", ["s1", "s2"], ask=lambda p: "y", isatty=lambda: True, pid=123)
        self.assertEqual(rc, 2)
        self.assertIn("讀不到行程表", "\n".join(msgs))

    def test_the_confirm_off_setting_does_not_let_an_agent_through(self):
        self.make("\n[mcp]\nconfirm = false\n")
        self.assertEqual(self.cmd("parent", "s1", "s2", caller=Caller("s2", "alice", "claude", "%1", id=S2)), 2)

    def test_show_says_when_tree_json_is_from_a_later_version_and_still_shows_it(self):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "tree.json").write_text(json.dumps({"version": 9, "sessions": {S1: {"owner": "alice", "parent": S2}}}))
        self.assertEqual(self.cmd("show"), 0, self.text())
        self.assertIn("⚠ tree.json 是較新版本寫的，只讀、不能改，請升級 sampan", self.msgs)
        self.assertTrue(any("s1" in m for m in self.msgs))
        self.assertEqual(self.cmd("parent", "s1", none=True), 2)  # a later version's file is never written
        self.assertEqual(json.loads((self.state / "tree.json").read_text())["version"], 9)

    def test_show_and_root_need_neither_tty_nor_a_person(self):
        for action in ("show", "root"):
            self.assertEqual(self.cmd(action, tty=False, caller=Caller("s2", "alice", "claude", "%1", id=S2)), 0)


class ShowRootTest(Base):
    def test_show_without_entries(self):
        self.assertEqual(self.cmd("show"), 0)
        self.assertEqual(self.msgs, ["（沒有上下級設定）"])
        self.assertFalse((self.state / "tree.json").exists())

    def test_show_lists_owner_with_its_source_and_the_parent_name(self):
        self.cmd("parent", "s1", "s2")
        self.assertEqual(self.cmd("show"), 0)
        text = self.text()
        self.assertIn("s1", text)
        self.assertIn("s2", text)
        self.assertIn("alice（profile）", text)
        self.assertIn("human", text)

    def test_show_one_session_and_json(self):
        self.cmd("parent", "s1", "s2")
        self.assertEqual(self.cmd("show", as_json=True), 0)
        data = json.loads(self.text())
        row = next(x for x in data["sessions"] if x["name"] == "s1")
        self.assertEqual((row["parent"], row["parent_id"], row["owner"], row["owner_from"], row["set_by"]),
                         ("s2", S2, "alice", "profile", "human"))
        self.assertEqual(self.cmd("show", "s2"), 0)
        self.assertIn("s1", self.text())  # its child
        self.assertEqual(self.cmd("show", "nope"), 2)

    def test_show_with_a_broken_file_says_so(self):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "tree.json").write_text("{oops")
        self.assertEqual(self.cmd("show"), 2)
        self.assertIn("tree.json", self.text())

    def test_root_prints_the_configured_root_and_never_writes(self):
        self.assertEqual(self.cmd("root"), 0)
        self.assertIn("沒有設定", self.text())
        self.make(OWNERS + f'\n[tree]\nroot = "{S2}"\n')
        before = self.cfg.path.read_bytes()
        self.assertEqual(self.cmd("root"), 0)
        self.assertIn("s2", self.text())
        self.assertEqual(self.cmd("root", "s1"), 0)
        self.assertIn(f'root = "{S1}"', self.text())
        self.assertIn("[tree]", self.text())
        self.assertEqual(self.cfg.path.read_bytes(), before)
        self.assertFalse((self.state / "tree.json").exists())

    def test_root_flags_a_root_that_has_a_parent_or_is_missing(self):
        self.make(OWNERS + f'\n[tree]\nroot = "{S2}"\n')
        tree.edit(self.state, lambda t: setattr(t.ensure(S2), "parent", S1))
        self.assertEqual(self.cmd("root"), 0)
        self.assertIn("有上級", self.text())
        self.make(OWNERS + '\n[tree]\nroot = "ffffffff-0000-4000-8000-000000000000"\n')
        self.assertEqual(self.cmd("root"), 0)
        self.assertIn("登記表裡沒有", self.text())

    def test_root_refuses_a_session_without_an_id(self):
        rows = [Row("n", "claude", "alice", "x", "/c", id="")]
        with mock.patch.object(treecmd, "load_rows", return_value=rows):
            self.assertEqual(self.cmd("root", "n"), 2)


class ParserTest(unittest.TestCase):
    def test_enable_disable_and_prune_are_actions(self):
        from sampan import cli
        for word in ("enable", "disable", "prune"):
            self.assertEqual(cli.build_parser().parse_args(["tree", word]).action, word)
        a = cli.build_parser().parse_args(["tree", "prune", "--dry-run", "--runtime"])
        self.assertEqual((a.dry_run, a.runtime), (True, True))

    def test_the_parser_takes_the_four_actions(self):
        from sampan import cli
        a = cli.build_parser().parse_args(["tree", "parent", "s1", "--none"])
        self.assertEqual((a.cmd, a.action, a.args, a.none), ("tree", "parent", ["s1"], True))
        for action in ("show", "owner", "root"):
            self.assertEqual(cli.build_parser().parse_args(["tree", action]).action, action)


# ---- new_session -------------------------------------------------------------------------------------------------

class NewSessionParentTest(Base):
    """These go through the real Server; see serve()."""

    def setUp(self):
        super().setUp()
        self.cwd = self.tmp / "w" / "n1"
        self.cwd.mkdir(parents=True)
        self.caller = Caller("s1", "alice", "claude", "%1", id=S1)
        self.registers = True
        self.register_as = "alice"
        self.rc = 0
        self.say = []

    def args(self, **kw):
        return {"name": "n1", "target": "claude:alice", "cwd": str(self.cwd), "message": "開工", **kw}

    def fake_new(self):
        from sampan import send

        def fake(cfg, run, out, name, target, cwd, *, message=None, caller=None, **kw):
            if self.registers:
                from sampan.registry import load_rows
                rows = load_rows(cfg.registry_path)
                rows.append(Row(name, "claude", self.register_as, "xn", str(cwd), id="aaaaaaaa-0000-4000-8000-0000000000aa"))
                write_rows(cfg.registry_path, rows, "t", cfg.history_dir)
            send.submit_new(cfg, caller, name, "claude", self.register_as, message, notify=True, now=NOW)
            for line in self.say:
                out(line)
            return self.rc
        return fake

    def serve(self, *, resolve=None, confirm=False, args=None, fake=None, caller=None):
        import dataclasses as dc

        cfg = dc.replace(self.cfg, mcp_confirm=confirm)
        client = Client([init(1), call(2, "new_session", args or self.args())], last_id=2)
        with mock.patch.object(mcp_server.session_run, "cmd_new", fake or self.fake_new()):
            rc = mcp_server.serve(cfg, new_runner(), client, client, caller=caller or self.caller,
                                  sleep=lambda _s: None, clock=lambda: 0.0, status_fn=lambda c, r, snapshot_fn=None: [],
                                  watch_interval=None, parent_agent=True,
                                  resolve=resolve if resolve is not None else (lambda: self.caller))
        self.assertEqual(rc, 0)
        return client

    def new_id(self):
        return "aaaaaaaa-0000-4000-8000-0000000000aa"

    def test_same_owner_writes_only_the_parent(self):
        c = self.serve()
        self.assertFalse(c.response(2)["result"]["isError"], tool_text(c.response(2)))
        e = self.tree().get(self.new_id())
        self.assertEqual((e.parent, e.owner, e.set_by), (S1, "", f"new_session:{S1}"))
        self.assertIn("tree new_session", self.log()[-1])
        self.assertIn("caller=session", self.log()[-1])
        self.assertIn("結果=ok", self.log()[-1])

    def test_the_answer_is_the_same_as_without_the_write(self):
        c = self.serve()
        plain = tool_json(c.response(2))
        self.assertEqual(set(plain), {"dispatch"})

    def test_another_owner_is_not_written_unless_the_caller_is_the_root(self):
        self.register_as = "work"
        self.serve()
        self.assertFalse((self.state / "tree.json").exists())
        self.assertIn("結果=拒絕", self.log()[-1])
        self.make(OWNERS + f'\n[tree]\nroot = "{S1}"\n')
        self.cwd.mkdir(parents=True, exist_ok=True)
        self.serve()
        e = self.tree().get(self.new_id())
        self.assertEqual((e.parent, e.owner), (S1, ""))

    def reset(self, extra=OWNERS):
        (self.state / "tree.json").unlink(missing_ok=True)
        self.make(extra)
        self.cwd.mkdir(parents=True, exist_ok=True)

    def test_an_unsure_lookup_writes_nothing_even_after_a_known_one(self):
        self.serve()
        self.assertEqual(self.tree().get(self.new_id()).parent, S1)
        self.reset()
        calls = []

        def resolve():
            calls.append(1)
            if len(calls) > 1:  # the first is the answer new_session itself uses, the second the one made for the write
                raise CallerUnsure("tmux 讀不到", "claude")
            return self.caller
        self.serve(resolve=resolve)
        self.assertFalse((self.state / "tree.json").exists())
        self.assertIn("認不出呼叫者", self.log()[-1])

    def test_a_terminal_or_unregistered_caller_or_no_resolver_writes_nothing(self):
        for who in (TERMINAL, Caller(None, "", "claude", None)):
            with self.subTest(who=who):
                self.make(OWNERS)
                self.serve(resolve=lambda who=who: who)
                self.assertFalse((self.state / "tree.json").exists())
        self.make(OWNERS)
        client = Client([init(1), call(2, "new_session", self.args())], last_id=2)
        with mock.patch.object(mcp_server.session_run, "cmd_new", self.fake_new()):
            mcp_server.serve(self.cfg, new_runner(), client, client, caller=self.caller, sleep=lambda _s: None,
                             clock=lambda: 0.0, status_fn=lambda c, r, snapshot_fn=None: [], watch_interval=None,
                             parent_agent=True, resolve=None)
        self.assertFalse((self.state / "tree.json").exists())

    def test_no_new_row_means_nothing_is_written_and_nothing_added(self):
        self.registers = False
        c = self.serve()
        self.assertEqual(set(tool_json(c.response(2))), {"dispatch"})
        self.assertFalse((self.state / "tree.json").exists())

    def test_an_old_row_with_the_same_name_is_not_the_new_one(self):
        write_rows(self.cfg.registry_path, [*[Row(r.tmux, r.agent, r.profile, r.session_id, r.cwd, r.state, id=r.id)
                                              for r in __import__("sampan.registry", fromlist=["x"]).load_rows(self.cfg.registry_path)],
                                            Row("n1", "claude", "alice", "xo", "/c", id="bbbbbbbb-0000-4000-8000-000000000001")],
                   "t", self.cfg.history_dir)
        self.registers = False
        self.serve()
        self.assertFalse((self.state / "tree.json").exists())

    def test_a_codex_row_registered_inside_cmd_new_is_written_too(self):
        def fake(cfg, run, out, name, target, cwd, *, message=None, caller=None, **kw):
            from sampan import send
            from sampan.registry import load_rows
            rows = load_rows(cfg.registry_path)
            rows.append(Row(name, "codex", "codex", "xn", str(cwd), id=self.new_id()))
            write_rows(cfg.registry_path, rows, "t", cfg.history_dir)
            send.submit_new(cfg, caller, name, "codex", "codex", message, notify=True, now=NOW)
            return 0
        self.make("")
        self.serve(fake=fake, args=self.args(target="codex"))
        self.assertEqual(self.tree().get(self.new_id()).parent, S1)

    def test_a_stuck_new_session_still_gets_its_parent_and_a_failed_write_is_in_the_error(self):
        from sampan.screens import Prompt

        def fake(cfg, run, out, name, target, cwd, *, message=None, caller=None, on_prompt=None, **kw):
            self.fake_new()(cfg, run, out, name, target, cwd, message=message, caller=caller)
            on_prompt(name, "claude", Prompt("claude", "trust?", ("Yes", "No"), 0, (), trust_path="/x"))
            return 1
        c = self.serve(fake=fake)
        self.assertTrue(c.response(2)["result"]["isError"])
        self.assertNotIn("上級關係", tool_text(c.response(2)))
        self.assertEqual(self.tree().get(self.new_id()).parent, S1)
        self.reset()
        with mock.patch.object(tree, "edit", side_effect=tree.TreeError("tree.json 寫不進去（唯讀），沒有改")):
            c = self.serve(fake=fake)
        self.assertTrue(c.response(2)["result"]["isError"])
        self.assertIn("上級關係沒記下來：tree.json 寫不進去", tool_text(c.response(2)))

    def test_a_failed_write_never_fails_new_session_and_only_a_tree_section_adds_a_note(self):
        with mock.patch.object(tree, "edit", side_effect=tree.TreeError("tree.json 正被另一個指令寫入，稍後再試")):
            c = self.serve()
        self.assertFalse(c.response(2)["result"]["isError"])
        self.assertEqual(set(tool_json(c.response(2))), {"dispatch"})
        self.assertIn("結果=拒絕", self.log()[-1])
        self.make(OWNERS + "\n[tree]\n")
        self.cwd.mkdir(parents=True, exist_ok=True)
        with mock.patch.object(tree, "edit", side_effect=tree.TreeError("tree.json 正被另一個指令寫入，稍後再試")):
            c = self.serve()
        self.assertFalse(c.response(2)["result"]["isError"])
        self.assertIn("上級關係沒記下來：tree.json 正被另一個指令寫入", tool_json(c.response(2))["note"])

    def test_a_broken_tree_json_does_not_fail_new_session(self):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "tree.json").write_text("{oops")
        c = self.serve()
        self.assertFalse(c.response(2)["result"]["isError"])
        self.assertEqual((self.state / "tree.json").read_text(), "{oops")

    def test_a_person_starting_a_session_writes_nothing(self):
        from sampan import session_run
        self.make(OWNERS)
        self.assertFalse((self.state / "tree.json").exists())
        # the write lives in treecmd, called only from the MCP tool
        import re
        from pathlib import Path as P
        src = P(session_run.__file__).parent
        for name in ("session_run.py", "adopt.py", "restore.py", "registry.py", "ui/actions.py"):
            f = src / name
            if f.exists():
                self.assertNotRegex(f.read_text(), re.compile(r"treecmd|tree\.edit"))

    def test_the_list_and_status_output_are_the_same_before_and_after_the_first_write(self):
        before = self.mcp_list()
        self.serve()
        self.assertTrue((self.state / "tree.json").exists())
        after = self.mcp_list()
        for s in after["sessions"]:
            self.assertNotIn("owner", s)
            self.assertNotIn("parent", s)
        self.assertEqual(before.get("limits"), after.get("limits"))
        self.assertNotIn("tree", after)

    def mcp_list(self):
        client = Client([init(1), call(2, "list_sessions", {})], last_id=2)
        mcp_server.serve(self.cfg, FakeRunner(strict=True), client, client, caller=self.caller, sleep=lambda _s: None,
                         clock=lambda: 0.0, status_fn=lambda c, r, snapshot_fn=None: [], watch_interval=None,
                         parent_agent=True)
        return tool_json(client.response(2))


if __name__ == "__main__":
    unittest.main()
