import ast
import json
import multiprocessing
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from sampan import tree
from sampan.registry import Row
from sampan.tree import Entry, Tree, TreeError, TreeLock
from tests.helpers import TOML, make_env

SRC = Path(__file__).resolve().parent.parent / "src" / "sampan"


def _hammer(state, key, n):
    for _ in range(n):
        def bump(t):
            e = t.ensure(key)
            e.events.append(len(e.events))
        tree.edit(state, bump)


def _link(state, child, parent, out):
    def fn(t):
        if t.would_cycle(child, parent):
            raise TreeError("cycle")
        t.ensure(child).parent = parent
    try:
        tree.edit(state, fn)
        out.put("ok")
    except TreeError:
        out.put("refused")


def row(id_, profile="alice"):
    return Row(f"s-{id_}", "claude", profile, "sid", "/c", id=id_)


class TreeBase(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.state = self.dir / "state"
        self.path = self.state / "tree.json"

    def cfg(self, extra=""):
        return make_env(self.dir, TOML + extra)


class LoadTest(TreeBase):
    def test_missing_file_is_empty_and_not_created(self):
        t = tree.load(self.state)
        self.assertEqual(t.entries, {})
        self.assertFalse(self.path.exists())
        self.assertFalse(self.state.exists())

    def test_roundtrip_and_defaults(self):
        self.state.mkdir()
        self.path.write_text(json.dumps({"version": 1, "sessions": {"a": {"parent": "b"}}}))
        t = tree.load(self.state)
        self.assertEqual(t.entries["a"], Entry(parent="b"))
        self.assertEqual(t.entries["a"].owner, "")
        self.assertIsNone(t.entries["a"].stopped_by)

    def test_unknown_fields_survive_a_rewrite(self):
        self.state.mkdir()
        self.path.write_text(json.dumps({"version": 1, "future": {"x": 1}, "sessions": {
            "a": {"parent": "b", "newer_field": [1, 2], "stopped_by": "human"}}}))
        tree.edit(self.state, lambda t: setattr(t.ensure("c"), "parent", "a"))
        data = json.loads(self.path.read_text())
        self.assertEqual(data["future"], {"x": 1})
        self.assertEqual(data["sessions"]["a"]["newer_field"], [1, 2])
        self.assertEqual(data["sessions"]["a"]["stopped_by"], "human")
        self.assertEqual(data["sessions"]["c"]["parent"], "a")

    def test_newer_version_reads_but_refuses_to_write(self):
        self.state.mkdir()
        self.path.write_text(json.dumps({"version": 2, "sessions": {"a": {"parent": "b"}}}))
        self.assertEqual(tree.load(self.state).entries["a"].parent, "b")
        self.assertTrue(tree.load(self.state).newer)
        with self.assertRaises(TreeError) as cm:
            tree.edit(self.state, lambda t: t.ensure("x"))
        self.assertIn("升級", str(cm.exception))
        self.assertEqual(json.loads(self.path.read_text())["version"], 2)

    def test_corrupt_files_raise(self):
        self.state.mkdir()
        bad = ["{not json", "[]", '"x"', '{"version": 1, "sessions": []}', '{"version": 1, "sessions": {"a": 3}}',
               '{"version": 1, "sessions": {"a": {"parent": 3}}}', '{"version": 1, "sessions": {"a": {"owner": ["x"]}}}',
               '{"version": "1", "sessions": {}}', "\xff\xfe"]
        for text in bad:
            with self.subTest(text=text):
                self.path.write_text(text, encoding="utf-8", errors="surrogateescape") if text != "\xff\xfe" else self.path.write_bytes(b"\xff\xfe")
                with self.assertRaises(TreeError) as cm:
                    tree.load(self.state)
                self.assertIn("tree.json", str(cm.exception))

    def test_corrupt_file_blocks_edit_and_stays_untouched(self):
        self.state.mkdir()
        self.path.write_text("{oops")
        with self.assertRaises(TreeError) as cm:
            tree.edit(self.state, lambda t: t.ensure("a"))
        self.assertIn("不要手改", str(cm.exception))
        self.assertEqual(self.path.read_text(), "{oops")

    def test_reads_never_create_files(self):
        tree.load(self.state)
        self.assertFalse(self.state.exists())


class NewerFileTest(TreeBase):
    def put(self, data):
        self.state.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data))

    def test_a_later_version_with_other_types_is_read_not_called_broken(self):
        self.put({"version": 2, "sessions": {"a": {"owner": 5, "parent": "b", "events": "x", "set_at": ["t"]}, "b": "odd", "c": {"owner": "bob"}}})
        t = tree.load(self.state)
        self.assertTrue(t.newer)
        self.assertEqual((t.get("a").owner, t.get("a").parent, t.get("a").events), ("", "b", []))
        self.assertEqual(t.get("c").owner, "bob")
        self.put({"version": 2, "sessions": ["list now"]})
        self.assertEqual(tree.load(self.state).entries, {})
        with self.assertRaises(TreeError):
            tree.edit(self.state, lambda t: setattr(t.ensure("a"), "parent", "b"))  # still never written
        self.assertEqual(json.loads(self.path.read_text())["version"], 2)

    def test_version_one_stays_strict(self):
        for data in ({"version": 1, "sessions": {"a": {"owner": 5}}}, {"version": 1, "sessions": {"a": "x"}}, {"version": 1, "sessions": []},
                     {"version": 1, "sessions": {"a": {"events": "x"}}}):
            with self.subTest(data=data):
                self.put(data)
                with self.assertRaises(TreeError):
                    tree.load(self.state)


class EditTest(TreeBase):
    def test_first_write_creates_private_file_without_history(self):
        tree.edit(self.state, lambda t: setattr(t.ensure("a"), "parent", "b"))
        self.assertEqual(oct(self.path.stat().st_mode & 0o777), "0o600")
        self.assertEqual(json.loads(self.path.read_text())["version"], 1)
        self.assertEqual(list((self.state / "history").glob("tree-*.json")) if (self.state / "history").exists() else [], [])

    def test_second_write_backs_up_and_keeps_twenty(self):
        for i in range(25):
            tree.edit(self.state, lambda t, i=i: setattr(t.ensure("a"), "parent", f"p{i}"))
        snaps = sorted((self.state / "history").glob("tree-*.json"))
        self.assertEqual(len(snaps), 20)
        self.assertEqual(oct(snaps[0].stat().st_mode & 0o777), "0o600")
        self.assertEqual(json.loads(self.path.read_text())["sessions"]["a"]["parent"], "p24")

    def test_two_writes_in_the_same_second_keep_both_backups_and_the_pruning_still_holds(self):
        with mock.patch.object(tree.clock, "now_stamp", return_value="20261212T120000Z"):
            for i in range(25):
                tree.edit(self.state, lambda t, i=i: setattr(t.ensure("a"), "parent", f"p{i}"))
            snaps = list((self.state / "history").glob("tree-*.json"))
            self.assertEqual(len(snaps), 20)
            parents = sorted(json.loads(p.read_text())["sessions"]["a"]["parent"] for p in snaps)
            self.assertEqual(parents, sorted(f"p{i}" for i in range(4, 24)))  # the newest twenty backups (p4 … p23), none overwritten
            self.assertEqual(json.loads(self.path.read_text())["sessions"]["a"]["parent"], "p24")

    def test_noop_edit_writes_nothing(self):
        tree.edit(self.state, lambda t: None)
        self.assertFalse(self.path.exists())
        tree.edit(self.state, lambda t: setattr(t.ensure("a"), "parent", "b"))
        before = self.path.stat().st_mtime_ns
        tree.edit(self.state, lambda t: None)
        self.assertEqual(self.path.stat().st_mtime_ns, before)
        self.assertFalse((self.state / "history").exists())

    def test_empty_entries_are_removed(self):
        tree.edit(self.state, lambda t: setattr(t.ensure("a"), "parent", "b"))
        tree.edit(self.state, lambda t: setattr(t.entries["a"], "parent", ""))
        self.assertEqual(json.loads(self.path.read_text())["sessions"], {})

    def test_entry_with_other_data_is_kept(self):
        def fn(t):
            e = t.ensure("a")
            e.stopped_by = "human"
        tree.edit(self.state, fn)
        self.assertIn("a", json.loads(self.path.read_text())["sessions"])

    def test_exception_in_fn_writes_nothing(self):
        tree.edit(self.state, lambda t: setattr(t.ensure("a"), "parent", "b"))
        text = self.path.read_text()

        def boom(t):
            t.ensure("z").parent = "q"
            raise TreeError("no")
        with self.assertRaises(TreeError):
            tree.edit(self.state, boom)
        self.assertEqual(self.path.read_text(), text)

    def test_fn_sees_what_an_earlier_writer_wrote(self):
        tree.edit(self.state, lambda t: setattr(t.ensure("a"), "parent", "b"))
        seen = []
        tree.edit(self.state, lambda t: seen.append(t.entries["a"].parent))
        self.assertEqual(seen, ["b"])

    def test_actionlog_not_called_inside_edit(self):
        with mock.patch("sampan.actionlog.append") as app:
            tree.edit(self.state, lambda t: setattr(t.ensure("a"), "parent", "b"))
        app.assert_not_called()

    def test_orphans_are_tolerated(self):
        tree.edit(self.state, lambda t: setattr(t.ensure("gone"), "parent", "alsogone"))
        t = tree.load(self.state)
        self.assertEqual(t.parent_chain("gone"), ["alsogone"])
        self.assertEqual(t.children("alsogone"), ["gone"])


class LockTest(TreeBase):
    def test_unwritable_state_dir_raises_tree_error_and_writes_nothing(self):
        if os.geteuid() == 0:
            self.skipTest("root ignores directory modes")
        self.dir.chmod(0o500)  # the state dir cannot be created (private_dir would put a state dir's own mode back)
        try:
            with self.assertRaises(TreeError):
                tree.edit(self.state, lambda t: setattr(t.ensure("a"), "parent", "b"))
        finally:
            self.dir.chmod(0o700)
        self.assertFalse(self.path.exists())

    def test_lock_file_cannot_be_opened_raises_not_proceeds(self):
        with mock.patch("sampan.tree.os.open", side_effect=PermissionError("no")):
            with self.assertRaises(TreeError):
                with TreeLock(self.state):
                    self.fail("must not run without the lock")

    def test_held_lock_times_out(self):
        with TreeLock(self.state):
            start = time.monotonic()
            with self.assertRaises(TreeError) as cm:
                tree.edit(self.state, lambda t: t.ensure("a"), wait=0.3)
            self.assertGreaterEqual(time.monotonic() - start, 0.25)
        self.assertIn("稍後再試", str(cm.exception))
        self.assertFalse(self.path.exists())

    def test_default_wait_is_ten_seconds(self):
        self.assertEqual(tree.TREE_LOCK_WAIT_S, 10)

    def test_lock_released_after_use_and_after_error(self):
        with self.assertRaises(RuntimeError):
            with TreeLock(self.state):
                raise RuntimeError
        with TreeLock(self.state, wait=0.2):
            pass

    def test_waits_for_a_lock_that_is_released(self):
        lock = TreeLock(self.state)
        lock.__enter__()
        threading.Timer(0.2, lambda: lock.__exit__(None, None, None)).start()
        tree.edit(self.state, lambda t: setattr(t.ensure("a"), "parent", "b"), wait=3)
        self.assertEqual(tree.load(self.state).entries["a"].parent, "b")


class ConcurrencyTest(TreeBase):
    def test_two_processes_do_not_overwrite_each_other(self):
        ctx = multiprocessing.get_context("spawn")
        procs = [ctx.Process(target=_hammer, args=(self.state, k, 100)) for k in ("a", "b")]
        for p in procs:
            p.start()
        for p in procs:
            p.join(120)
            self.assertEqual(p.exitcode, 0)
        t = tree.load(self.state)
        self.assertEqual((len(t.entries["a"].events), len(t.entries["b"].events)), (100, 100))

    def test_opposite_links_cannot_both_win(self):
        ctx = multiprocessing.get_context("spawn")
        for _ in range(3):
            state = Path(tempfile.mkdtemp()) / "state"
            out = ctx.Queue()
            procs = [ctx.Process(target=_link, args=(state, "a", "b", out)), ctx.Process(target=_link, args=(state, "b", "a", out))]
            for p in procs:
                p.start()
            for p in procs:
                p.join(60)
            results = sorted(out.get(timeout=5) for _ in procs)
            self.assertEqual(results, ["ok", "refused"])
            t = tree.load(state)
            self.assertEqual(sum(1 for e in t.entries.values() if e.parent), 1)

    def test_target_changed_between_confirm_and_lock_is_refused(self):
        tree.edit(self.state, lambda t: setattr(t.ensure("a"), "parent", "b"))
        confirmed = tree.load(self.state).entries["a"].parent
        tree.edit(self.state, lambda t: setattr(t.ensure("a"), "parent", "c"))  # another process wrote in between

        def fn(t):
            if t.ensure("a").parent != confirmed:
                raise TreeError("設定在你確認的時候被改了，請重新執行")
        with self.assertRaises(TreeError):
            tree.edit(self.state, fn)
        self.assertEqual(tree.load(self.state).entries["a"].parent, "c")


class PureTest(TreeBase):
    def make(self, links):
        t = Tree()
        for child, parent in links.items():
            t.ensure(child).parent = parent
        return t

    def test_children_sorted(self):
        t = self.make({"b": "a", "c": "a", "d": "b"})
        self.assertEqual(t.children("a"), ["b", "c"])
        self.assertEqual(t.children("z"), [])

    def test_parent_chain_and_descends(self):
        t = self.make({"c": "b", "b": "a"})
        self.assertEqual(t.parent_chain("c"), ["b", "a"])
        self.assertTrue(t.descends_from("c", "a"))
        self.assertFalse(t.descends_from("a", "c"))
        self.assertFalse(t.descends_from("a", "a"))

    def test_would_cycle(self):
        t = self.make({"c": "b", "b": "a"})
        self.assertTrue(t.would_cycle("a", "c"))
        self.assertTrue(t.would_cycle("a", "a"))
        self.assertFalse(t.would_cycle("c", "a"))
        self.assertFalse(t.would_cycle("x", "a"))

    def test_existing_cycle_does_not_hang(self):
        t = self.make({"a": "b", "b": "a"})
        self.assertEqual(sorted(t.parent_chain("a")), ["a", "b"])
        self.assertTrue(t.descends_from("a", "b"))

    def test_same_owner(self):
        self.assertTrue(tree.same_owner("alice", "alice", "multi"))
        self.assertFalse(tree.same_owner("alice", "bob", "single"))
        self.assertTrue(tree.same_owner("", "", "single"))
        self.assertFalse(tree.same_owner("", "", "multi"))
        self.assertFalse(tree.same_owner("", "alice", "single"))

    def test_effective_owner_order(self):
        cfg = self.cfg('\n[limits.owners]\nalice = ["alice"]\nbob = ["work"]\n')
        t = Tree()
        self.assertEqual(tree.effective_owner(cfg, t, row("1", "work")), ("bob", "profile"))
        self.assertEqual(tree.effective_owner(cfg, t, row("1", "other")), ("", ""))
        t.ensure("1").owner = "carol"
        self.assertEqual(tree.effective_owner(cfg, t, row("1", "work")), ("carol", "set"))

    def test_effective_owner_single_mode_name_beats_profile(self):
        cfg = self.cfg('\n[limits.owners]\nbob = ["alice"]\n[tree]\nowner = "alice"\n')
        self.assertEqual(tree.effective_owner(cfg, Tree(), row("1")), ("alice", "single"))

    def test_effective_owner_multi_mode_ignores_tree_owner(self):
        cfg = self.cfg('\n[limits.owners]\nbob = ["alice"]\n[tree]\nmode = "multi"\nowner = "carol"\n')
        self.assertEqual(tree.effective_owner(cfg, Tree(), row("1")), ("bob", "profile"))

    def test_effective_owner_does_not_write(self):
        cfg = self.cfg()
        tree.effective_owner(cfg, tree.load(cfg.state_dir), row("1"))
        self.assertFalse((cfg.state_dir / "tree.json").exists())


def calls_tree_edit(source):
    """True when the module source calls tree.edit by any spelling: `tree.edit(`, an alias of the module (`import … tree as t`,
    `from . import tree as t`), a dotted `sampan.tree.edit(`, or the function imported (`from .tree import edit [as e]`)."""
    parsed = ast.parse(source)
    modules, funcs = set(), set()
    for node in ast.walk(parsed):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[-1] == "tree":
                    modules.add(a.asname or a.name)
        elif isinstance(node, ast.ImportFrom):
            for a in node.names:
                if a.name == "tree":
                    modules.add(a.asname or a.name)
                elif a.name == "edit" and (node.module or "").split(".")[-1] == "tree":
                    funcs.add(a.asname or a.name)
    for node in ast.walk(parsed):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if isinstance(f, ast.Name) and f.id in funcs:
            return True
        if isinstance(f, ast.Attribute) and f.attr == "edit":
            dotted = []
            v = f.value
            while isinstance(v, ast.Attribute):
                dotted.append(v.attr)
                v = v.value
            if isinstance(v, ast.Name):
                dotted.append(v.id)
            dotted = ".".join(reversed(dotted))
            if dotted in modules or dotted.endswith(".tree") or dotted == "tree":
                return True
    return False


class CallSiteTest(unittest.TestCase):
    # The writers of tree.json (plan 0.36, spec 3.1). Update this set, and the spec's list of writers, when one is added.
    EXPECTED = {"treecmd.py"}  # `tree parent|owner` and the parent new_session records are both written by treecmd (new_session calls treecmd.record_new_session)

    def test_the_scan_sees_every_spelling(self):
        for src in ("from . import tree\ntree.edit(a, b)", "from . import tree as t\nt.edit(a, b)", "import sampan.tree as tree_mod\ntree_mod.edit(a)",
                    "from .tree import edit\nedit(a)", "from .tree import edit as e\ne(a)", "from sampan.tree import edit\nedit(a)",
                    "import sampan.tree\nsampan.tree.edit(a)", "from sampan import tree as T\nT.edit(a)"):
            with self.subTest(src=src):
                self.assertTrue(calls_tree_edit(src))
        for src in ("from . import tree\ntree.load(a)", "x.edit(a)", "from .tree import load\nload(a)", "def edit(a):\n    pass\nedit(1)"):
            with self.subTest(src=src):
                self.assertFalse(calls_tree_edit(src))

    def test_only_the_known_writers_call_edit(self):
        found = set()
        for path in SRC.rglob("*.py"):
            if path.relative_to(SRC) == Path("tree.py"):
                continue
            if calls_tree_edit(path.read_text()):
                found.add(str(path.relative_to(SRC)))
        self.assertEqual(found, self.EXPECTED)


if __name__ == "__main__":
    unittest.main()
