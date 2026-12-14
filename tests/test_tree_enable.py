"""sampan tree enable | disable | prune, the enable stamp and the version check (0.37)."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from sampan import actionlog, notify, tree, treecmd, treegate, update
from sampan.registry import Row, write_rows
from sampan.send import TERMINAL, Caller, CallerUnsure
from tests.fakes import FakeRunner, cp, pane_line, ps_line
from tests.helpers import TOML, as_macos, make_env

S1, S2, S3, S4, S5 = (f"{i}{i}{i}{i}{i}{i}{i}{i}-0000-4000-8000-00000000000{i}" for i in range(1, 6))
NOW = datetime(2026, 12, 13, 12, 0, 0, tzinfo=timezone.utc)
NOW_ISO = NOW.isoformat(timespec="seconds")
GOOD = f'\n[tree]\nmode = "single"\nowner = "alice"\nnever_stop = ["{S1}"]\ny10_checked = true\nenabled = true\n[notify.alice]\ncommand = ["/bin/true"]\n'
MULTI = (f'\n[limits.owners]\nalice = ["alice"]\nbob = ["work"]\n[tree]\nmode = "multi"\nroot = "{S1}"\nnever_stop = ["{S1}"]\n'
         'y10_checked = true\n[notify.alice]\ncommand = ["/bin/true"]\n[notify.bob]\ncommand = ["/bin/true"]\n')
INSTALLED = NOW.timestamp() - 3600


def setUpModule():
    as_macos()


def no_procs(run, installed_at=None):
    return []


class Base(unittest.TestCase):
    EXTRA = GOOD

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.make(self.EXTRA)
        self.msgs, self.asked = [], []
        p = mock.patch.object(update, "current_version", lambda: "0.37.0")  # the stamp records the running version
        p.start()
        self.addCleanup(p.stop)

    def make(self, extra, notify_pass=True):
        self.cfg = make_env(self.tmp, TOML + extra)
        self.state = self.cfg.state_dir
        write_rows(self.cfg.registry_path, [
            Row("s1", "claude", "alice", "x1", "/c", id=S1), Row("s2", "claude", "alice", "x2", "/c", id=S2),
            Row("s3", "claude", "work", "x3", "/c", id=S3), Row("s4", "claude", "alice", "x4", "/c", state="retired", id=S4)],
            "t", self.cfg.history_dir)
        (self.state / "notify.json").unlink(missing_ok=True)
        if notify_pass:
            for owner, n in self.cfg.notify.items():
                notify.record_pass(self.state, owner, n.command, (NOW - timedelta(days=1)).isoformat(timespec="seconds"))

    def tree(self):
        return tree.load(self.state)

    def log(self):
        p = actionlog.log_path(self.cfg)
        return p.read_text().splitlines() if p.exists() else []

    def text(self):
        return "\n".join(self.msgs)

    def run_cmd(self, action, *, answers=("yes",), tty=True, caller=TERMINAL, ps=no_procs, installed_at=INSTALLED, **kw):
        self.msgs.clear()
        it = iter(answers)

        def ask(prompt):
            self.asked.append(prompt)
            return next(it)

        def lookup(cfg, run, pid):
            if isinstance(caller, Exception):
                raise caller
            return caller
        return treecmd.cmd_tree(self.cfg, FakeRunner(strict=True), self.msgs.append, action, [], ask=ask, isatty=lambda: tty, pid=1,
                                lookup=lookup, now=lambda: NOW_ISO, ps=ps, installed_at=installed_at, **kw)

    def enable(self, **kw):
        return self.run_cmd("enable", **kw)


class EnableTest(Base):
    def test_all_checks_pass_writes_the_stamp_and_says_what_is_left(self):
        self.assertEqual(self.enable(), 0, self.text())
        st = tree.stamp_of(self.tree())
        self.assertEqual((st["by"], st["at"], st["mode"], st["owner"], st["root"]), ("human", NOW_ISO, "single", "alice", ""))
        self.assertEqual(st["never_stop_hash"], treegate.never_stop_hash([S1]))
        self.assertIn("notify", st["checks"])
        self.assertIn("戳記已寫", self.text())
        [line] = self.log()
        self.assertIn("tree enable", line)
        self.assertIn("結果=ok", line)

    def test_without_enabled_true_in_config_it_says_the_step_left(self):
        self.make(GOOD.replace("enabled = true\n", ""))
        self.assertEqual(self.enable(), 0)
        self.assertIn("還差一步", self.text())

    def test_the_stamp_alone_does_not_switch_on(self):
        self.make(GOOD.replace("enabled = true\n", ""))
        self.enable()
        self.assertFalse(treegate.switch_on(self.cfg, self.tree(), installed_at=INSTALLED)[0])
        self.assertEqual(treegate.switch_on(self.cfg, self.tree(), installed_at=INSTALLED)[1][:4], "總開關未")

    def test_config_alone_does_not_switch_on(self):
        ok, why = treegate.switch_on(self.cfg, self.tree(), installed_at=INSTALLED)
        self.assertFalse(ok)
        self.assertIn("沒有 enable 戳記", why)

    def test_stamp_and_config_together_switch_on(self):
        self.enable()
        self.assertEqual(treegate.switch_on(self.cfg, self.tree(), installed_at=INSTALLED), (True, ""))

    def test_declining_writes_nothing(self):
        self.assertEqual(self.enable(answers=("no",)), 0)
        self.assertIsNone(tree.stamp_of(self.tree()))
        self.assertFalse((self.state / "tree.json").exists())

    def test_only_the_whole_word_yes_counts(self):
        for word in ("y", "Y", "ok", ""):
            with self.subTest(word):
                self.assertEqual(self.enable(answers=(word,)), 0)
                self.assertIsNone(tree.stamp_of(self.tree()))

    def test_the_stamp_creates_tree_json_when_it_is_the_only_content(self):
        self.enable()
        self.assertTrue((self.state / "tree.json").exists())
        self.assertEqual(json.loads((self.state / "tree.json").read_text())["enable"]["by"], "human")

    # who may
    def test_an_agent_is_refused(self):
        self.assertEqual(self.enable(caller=Caller("a", "alice", "claude", "%1", id=S2)), 2)
        self.assertIsNone(tree.stamp_of(self.tree()))

    def test_no_tty_and_unsure_are_refused(self):
        self.assertEqual(self.enable(tty=False), 2)
        self.assertEqual(self.enable(caller=CallerUnsure("ps", "")), 2)
        self.assertIsNone(tree.stamp_of(self.tree()))

    def test_arguments_are_a_usage_error(self):
        self.assertEqual(treecmd.cmd_tree(self.cfg, FakeRunner(strict=True), self.msgs.append, "enable", ["x"]), 2)


class RefusedTest(Base):
    def refused(self, *words):
        self.assertEqual(self.enable(), 2, self.text())
        for w in words:
            self.assertIn(w, self.text())
        self.assertIsNone(tree.stamp_of(self.tree()))
        self.assertIn("結果=拒絕", self.log()[-1])

    def test_confirm_false(self):
        self.make(GOOD + "\n[mcp]\nconfirm = false\n")
        self.refused("[mcp] confirm")

    def test_never_stop_empty_or_unknown_or_a_name(self):
        self.make(GOOD.replace(f'never_stop = ["{S1}"]', "never_stop = []"))
        self.refused("never_stop 是空的")
        self.make(GOOD.replace(S1, S5))
        self.refused("never_stop 裡的 id 不在登記表")
        self.make(GOOD.replace(f'never_stop = ["{S1}"]', 'never_stop = ["s1"]'))
        self.refused("never_stop 裡的 id 不在登記表")

    def test_single_needs_an_owner_and_the_same_one_everywhere(self):
        self.make(GOOD.replace('owner = "alice"\n', ""))
        self.refused("要在 [tree] 寫 owner")
        self.make(GOOD)
        tree.edit(self.state, lambda t: setattr(t.ensure(S2), "owner", "bob"))
        self.refused("s2（bob）")

    def test_single_ignores_a_retired_session_of_another_owner(self):
        tree.edit(self.state, lambda t: setattr(t.ensure(S4), "owner", "bob"))
        self.assertEqual(self.enable(), 0, self.text())

    def test_y10_cross_owner_and_codex(self):
        self.make(GOOD.replace("y10_checked = true", "y10_checked = false"))
        self.refused("y10_checked")
        self.make(GOOD.replace("enabled = true\n", "enabled = true\ncross_owner_stop = true\n"))
        self.refused("cross_owner_stop")

    def test_notify_missing_stale_changed_or_never_tested(self):
        self.make(GOOD, notify_pass=False)
        self.refused("還沒用現在的設定測過")
        self.make(GOOD)
        notify.record_pass(self.state, "alice", ("/bin/true",), (NOW - timedelta(days=8)).isoformat(timespec="seconds"))
        self.refused("超過 7 天")
        self.make(GOOD)
        self.make(GOOD.replace('"/bin/true"', '"/bin/false"'), notify_pass=False)
        notify.record_pass(self.state, "alice", ("/bin/true",), NOW_ISO)
        self.refused("還沒用現在的設定測過")
        self.make(GOOD.replace('[notify.alice]\ncommand = ["/bin/true"]\n', ""))
        self.refused("沒有可用的 [notify.alice]")

    def test_a_newer_notify_file_refuses(self):
        (self.state / "notify.json").write_text(json.dumps({"version": 99, "owners": {}}))
        self.refused("notify.json")

    def test_a_stale_process_names_where_and_what_to_restart(self):
        procs = [{"pid": 11, "command": "mcp serve", "where": "alpha-a"}, {"pid": 12, "command": "ui", "where": ""},
                 {"pid": 13, "command": "mcp serve", "where": "codex"}]
        self.assertEqual(self.enable(ps=lambda run, installed_at=None: procs), 2)
        self.assertIn("alpha-a", self.text())
        self.assertIn("不在 tmux（pid 12）", self.text())
        self.assertIn("重開 Codex daemon", self.text())

    def test_an_unknown_install_time_or_unreadable_process_table_refuses(self):
        self.assertEqual(self.enable(ps=lambda run, installed_at=None: None), 2)
        self.assertIn("安裝時間", self.text())

        def boom(run, installed_at=None):
            raise OSError("ps")
        self.assertEqual(self.enable(ps=boom), 2)
        self.assertIn("讀不到行程表", self.text())

    def test_a_newer_tree_json_refuses(self):
        (self.state / "tree.json").write_text(json.dumps({"version": 99, "sessions": {}}))
        self.assertEqual(self.enable(), 2)


class MultiTest(Base):
    EXTRA = MULTI

    def setUp(self):
        super().setUp()
        tree.edit(self.state, lambda t: (setattr(t.ensure(S2), "owner", "alice"), setattr(t.ensure(S3), "owner", "bob")))

    def test_multi_passes_with_a_root_and_owners(self):
        self.assertEqual(self.enable(), 0, self.text())
        self.assertEqual(tree.stamp_of(self.tree())["root"], S1)

    def test_root_must_exist_and_have_no_parent_and_not_be_retired(self):
        self.make(MULTI.replace(S1, S5))
        self.assertEqual(self.enable(), 2)
        self.assertIn("[tree] root", self.text())
        self.make(MULTI)
        tree.edit(self.state, lambda t: setattr(t.ensure(S1), "parent", S2))
        self.assertEqual(self.enable(), 2)
        self.assertIn("root 不能有上級", self.text())
        self.make(MULTI.replace(f'root = "{S1}"', f'root = "{S4}"'))
        self.assertEqual(self.enable(), 2)
        self.assertIn("retired", self.text())

    def test_a_session_without_an_owner_refuses(self):
        write_rows(self.cfg.registry_path, [Row("s1", "claude", "alice", "x1", "/c", id=S1), Row("n", "claude", "nobody", "x9", "/c", id=S5)],
                   "t", self.cfg.history_dir)
        self.assertEqual(self.enable(), 2)
        self.assertIn("沒有 owner", self.text())

    def test_a_chain_that_misses_the_root_needs_a_yes_and_is_kept_in_the_stamp(self):
        tree.edit(self.state, lambda t: (setattr(t.ensure(S3), "parent", S2), setattr(t.ensure(S3), "set_by", "human"), setattr(t.ensure(S3), "confirmed_at", "t")))
        self.assertEqual(self.enable(answers=("n",)), 0)
        self.assertIn("走不到 root", self.text())
        self.assertIsNone(tree.stamp_of(self.tree()))
        self.assertEqual(self.enable(answers=("y", "yes")), 0)
        self.assertEqual(tree.stamp_of(self.tree())["skipped"], ["s3"])


class Legacy036Test(Base):
    """What 0.36 left behind: `tree owner` had written set_by="human" over a parent an agent recorded, with no confirmed_at."""

    def setUp(self):
        super().setUp()

        def fn(t):
            e = t.ensure(S2)
            e.parent, e.set_by, e.set_at, e.owner = S1, "human", NOW_ISO, "alice"
        tree.edit(self.state, fn)

    def test_it_grants_nothing_and_enable_asks_about_it(self):
        self.assertEqual(tree.effective_parent(self.tree(), S2), "")
        self.assertEqual(self.enable(answers=("n", "yes")), 0)
        self.assertIn("沒有確認紀錄", "\n".join(self.asked))
        self.assertEqual(self.tree().get(S2).confirmed_at, "")
        self.assertEqual(self.enable(answers=("y", "yes")), 0)
        self.assertNotEqual(self.tree().get(S2).confirmed_at, "")
        self.assertEqual(tree.effective_parent(self.tree(), S2), S1)


class UnconfirmedTest(Base):
    def setUp(self):
        super().setUp()

        def fn(t):
            e = t.ensure(S2)
            e.parent, e.set_by, e.set_at = S1, f"new_session:{S1}", NOW_ISO
        tree.edit(self.state, fn)

    def test_yes_confirms_and_no_leaves_it_unconfirmed(self):
        self.assertEqual(self.enable(answers=("n", "yes")), 0)
        self.assertEqual(self.tree().get(S2).confirmed_at, "")
        self.assertIsNotNone(tree.stamp_of(self.tree()))
        self.assertEqual(self.enable(answers=("y", "yes")), 0)
        self.assertEqual(self.tree().get(S2).confirmed_at, NOW_ISO)

    def test_the_question_names_who_opened_it(self):
        self.enable(answers=("n", "yes"))
        self.assertTrue(any("s1" in a and "開 session 時記下的" in a for a in self.asked), self.asked)

    def test_not_saying_yes_at_the_end_confirms_nothing(self):
        self.assertEqual(self.enable(answers=("y", "no")), 0)
        self.assertEqual(self.tree().get(S2).confirmed_at, "")
        self.assertIsNone(tree.stamp_of(self.tree()))

    def test_a_change_while_asking_is_caught_under_the_lock(self):
        def ask_and_change(prompt):
            self.asked.append(prompt)
            if "yes" in prompt:
                tree.edit(self.state, lambda t: setattr(t.ensure(S2), "parent", S3))
                return "yes"
            return "y"
        rc = treecmd.cmd_tree(self.cfg, FakeRunner(strict=True), self.msgs.append, "enable", [], ask=ask_and_change, isatty=lambda: True,
                              pid=1, lookup=lambda c, r, p: TERMINAL, now=lambda: NOW_ISO, ps=no_procs, installed_at=INSTALLED)
        self.assertEqual(rc, 2)
        self.assertIsNone(tree.stamp_of(self.tree()))
        self.assertEqual(self.tree().get(S2).confirmed_at, "")


class StampTest(Base):
    def setUp(self):
        super().setUp()
        self.enable()

    def problem(self, cfg=None, installed_at=INSTALLED):
        return treegate.stamp_problem(cfg or self.cfg, self.tree(), installed_at)

    def test_it_holds_after_enable(self):
        self.assertEqual(self.problem(), "")

    def test_each_binding_breaks_it(self):
        for what, extra, word in (("owner", GOOD.replace('owner = "alice"', 'owner = "bob"'), "owner"),
                                  ("mode", GOOD.replace('mode = "single"', 'mode = "multi"'), "mode"),
                                  ("confirm", GOOD + "\n[mcp]\nconfirm = false\n", "confirm"),
                                  ("cross", GOOD.replace("enabled = true\n", "enabled = true\ncross_owner_stop = true\n"), "cross_owner_stop"),
                                  ("y10", GOOD.replace("y10_checked = true", "y10_checked = false"), "y10_checked"),
                                  ("never_stop", GOOD.replace(S1, S2), "never_stop"),
                                  ("never_stop empty", GOOD.replace(f'never_stop = ["{S1}"]', "never_stop = []"), "never_stop")):
            with self.subTest(what):
                cfg = make_env(Path(tempfile.mkdtemp()), TOML + extra)
                self.assertIn(word, self.problem(cfg))

    def test_the_never_stop_digest_ignores_order(self):
        self.assertEqual(treegate.never_stop_hash(["a", "b"]), treegate.never_stop_hash(["b", "a"]))
        self.assertNotEqual(treegate.never_stop_hash(["a"]), treegate.never_stop_hash(["a", "b"]))

    def test_codex_restore_needs_y10(self):
        cfg = make_env(Path(tempfile.mkdtemp()), TOML + GOOD.replace("y10_checked = true", "y10_checked = false\ncodex_restore = true"))
        self.assertIn("y10_checked", self.problem(cfg))

    def test_an_install_after_the_stamp_breaks_it(self):
        self.assertIn("升過版", self.problem(installed_at=NOW.timestamp() + 60))
        self.assertEqual(self.problem(installed_at=NOW.timestamp() + 1), "")  # within the slack of whole seconds
        self.assertIn("安裝時間", self.problem(installed_at=None))

    def test_an_old_version_or_a_foreign_writer_is_no_stamp(self):
        def put(**kw):
            tree.edit(self.state, lambda t: t.extra[tree.STAMP_KEY].update(kw))
        put(version="0.36.0")
        self.assertIn("舊版", self.problem())
        put(version="unknown")
        self.assertIn("舊版", self.problem())
        put(version="0.37.0", by="agent:x")
        self.assertIn("不是人寫的", self.problem())

    def test_a_stamp_that_is_not_a_dict_is_none(self):
        tree.edit(self.state, lambda t: t.extra.__setitem__(tree.STAMP_KEY, "yes"))
        self.assertIn("沒有 enable 戳記", self.problem())

    def test_a_0_36_style_rewrite_keeps_the_stamp_and_the_new_fields(self):
        def fn(t):
            t.ensure(S2).confirmed_at = NOW_ISO
            t.ensure(S2).parent = S1
            t.ensure(S2).set_by = "human"
        tree.edit(self.state, fn)
        raw = json.loads((self.state / "tree.json").read_text())
        raw["sessions"][S2]["stopped_by"] = None  # what 0.36 wrote into every entry
        (self.state / "tree.json").write_text(json.dumps(raw))
        tree.edit(self.state, lambda t: setattr(t.ensure(S3), "owner", "bob"))
        again = json.loads((self.state / "tree.json").read_text())
        self.assertEqual(again["enable"], raw["enable"])
        self.assertEqual(again["sessions"][S2]["confirmed_at"], NOW_ISO)


class DisableTest(Base):
    def test_disable_clears_the_stamp_and_asks_for_config(self):
        self.enable()
        self.assertEqual(self.run_cmd("disable"), 0)
        self.assertIsNone(tree.stamp_of(self.tree()))
        self.assertIn("enabled 也請改回 false", self.text())
        self.assertFalse(treegate.switch_on(self.cfg, self.tree(), installed_at=INSTALLED)[0])
        self.assertIn("tree disable", self.log()[-1])

    def test_disable_without_a_stamp_is_a_no_op_and_a_person_only_thing(self):
        self.assertEqual(self.run_cmd("disable"), 0)
        self.assertIn("本來就沒有", self.text())
        self.assertEqual(self.run_cmd("disable", caller=Caller("a", "alice", "claude", "%1", id=S2)), 2)

    def test_disable_fails_the_open_tree_records_and_leaves_ordinary_mail(self):
        from sampan import dispatch

        def put(items):
            for did, extra, state in (("aaaa", {"tree_op": "stop"}, "sent"), ("bbbb", {"wake": True, "tree": True, "restore": True}, "queued"),
                                      ("cccc", {}, "queued"), ("dddd", {"tree_op": "stop"}, "done")):
                dispatch.write_outbox(self.state, did, "x")
                items.append(dispatch.Dispatch(did, "a", "", "claude", "b", "claude", "", "x", state, "2026-12-13T00:00:00", extra=extra))
        with dispatch.transaction(self.state) as items:
            put(items)
        self.enable()
        self.assertEqual(self.run_cmd("disable"), 0)
        got = {d.id: d for d in dispatch.load(self.state)}
        self.assertEqual((got["aaaa"].state, got["bbbb"].state, got["cccc"].state, got["dddd"].state), ("failed", "failed", "queued", "done"))
        self.assertIn("tree disable", got["aaaa"].reason)
        self.assertIn("2 筆", self.text())

    def test_disable_keeps_the_other_data(self):
        tree.edit(self.state, lambda t: setattr(t.ensure(S2), "owner", "alice"))
        self.enable()
        self.run_cmd("disable")
        self.assertEqual(self.tree().get(S2).owner, "alice")


class PruneTest(Base):
    def setUp(self):
        super().setUp()

        def fn(t):
            t.ensure(S5).owner = "alice"  # not in the registry
            e = t.ensure(S2)
            e.parent, e.set_by, e.set_at = S5, "human", NOW_ISO  # parent not in the registry
            t.ensure(S3).owner = "alice"
        tree.edit(self.state, fn)

    def test_dry_run_lists_and_writes_nothing_and_needs_no_person(self):
        before = (self.state / "tree.json").read_text()
        self.assertEqual(self.run_cmd("prune", dry_run=True, caller=Caller("a", "alice", "claude", "%1", id=S2)), 0)
        self.assertIn("整筆移除", self.text())
        self.assertIn("清掉上級", self.text())
        self.assertEqual((self.state / "tree.json").read_text(), before)

    def test_prune_removes_orphans_and_clears_dangling_parents_only(self):
        self.assertEqual(self.run_cmd("prune", answers=("y",)), 0, self.text())
        t = self.tree()
        self.assertNotIn(S5, t.entries)
        self.assertEqual(t.get(S2).parent, "")
        self.assertEqual(t.get(S3).owner, "alice")  # valid data is not touched

    def test_declining_changes_nothing(self):
        before = (self.state / "tree.json").read_text()
        self.assertEqual(self.run_cmd("prune", answers=("n",)), 0)
        self.assertEqual((self.state / "tree.json").read_text(), before)

    def test_an_agent_cannot_prune_for_real(self):
        self.assertEqual(self.run_cmd("prune", caller=Caller("a", "alice", "claude", "%1", id=S2)), 2)
        self.assertIn(S5[:8], (self.state / "tree.json").read_text())

    def test_the_stamp_survives_a_prune(self):
        self.enable()
        self.run_cmd("prune", answers=("y",))
        self.assertIsNotNone(tree.stamp_of(self.tree()))

    def test_an_empty_registry_is_not_pruned(self):
        write_rows(self.cfg.registry_path, [], "t", self.cfg.history_dir)
        self.assertEqual(self.run_cmd("prune", answers=("y",)), 2)
        self.assertIn(S5[:8], (self.state / "tree.json").read_text())

    def test_nothing_to_do(self):
        self.run_cmd("prune", answers=("y",))
        self.assertEqual(self.run_cmd("prune"), 0)
        self.assertIn("沒有要清的", self.text())

    def test_runtime_orphans_and_a_broken_file(self):
        now = datetime.now(timezone.utc)  # prune uses the real clock: events at a fixed date age out after 24 h

        def fn(rt):
            rt.add_event("caller", S5, "stop", now)
            rt.add_event("target", S2, "stop", now)
        tree.edit_runtime(self.state, fn, now=now)
        self.run_cmd("prune", answers=("y",))  # without --runtime the runtime file is left alone
        self.assertIn(S5, tree.load_runtime(self.state).callers)
        self.assertEqual(self.run_cmd("prune", runtime=True, answers=("y",)), 0)
        rt = tree.load_runtime(self.state)
        self.assertNotIn(S5, rt.callers)
        self.assertIn(S2, rt.targets)
        (self.state / "tree-runtime.json").write_text("{not json")
        self.assertEqual(self.run_cmd("prune", runtime=True, answers=("y",)), 0, self.text())
        self.assertFalse((self.state / "tree-runtime.json").exists())


class StaleProcessesTest(unittest.TestCase):
    INSTALLED_AT = datetime(2026, 11, 13, 9, 0, 0).timestamp()
    OLD, NEW = "Thu Nov 13 08:00:00 2026", "Thu Nov 13 09:30:00 2026"

    def runner(self, starts):
        procs = "\n".join([
            ps_line(100, 1, "tmux", "tmux"),
            ps_line(200, 100, "zsh", "-zsh"), ps_line(201, 200, "claude", "claude"),
            ps_line(202, 201, "python3", "/u/.local/share/uv/tools/sampan/bin/python /u/.local/bin/sampan mcp serve"),
            ps_line(300, 100, "zsh", "-zsh"), ps_line(301, 300, "claude", "claude"),
            ps_line(302, 301, "sampan", "/u/.local/bin/sampan mcp serve"),
            ps_line(400, 1, "node", "codex app-server"), ps_line(401, 400, "sampan", "sampan mcp serve"),
            ps_line(500, 1, "sampan", "sampan ui"),
            ps_line(600, 100, "less", "less sampan.txt"), ps_line(601, 100, "vim", "vim /w/sampan"),
            ps_line(602, 100, "python3", "python3 -m sampan tree-op run abc"),
            ps_line(700, 100, "zsh", "-zsh"), ps_line(701, 700, "sampan", "sampan tree enable"),  # me
            ps_line(800, 100, "sampan", "sampan status", stat="Z"),
        ])
        r = FakeRunner(strict=True).on(["ps", "-A"], cp(out=procs + "\n"))
        r.on(["ps", "-o", "lstart="], lambda a: cp(out=starts.get(int(a[-1]), "")))
        r.on(["tmux", "-u", "list-panes"], cp(out=pane_line("alpha-a", "%1", 200, "claude", "/w") + "\n"
                                                  + pane_line("beta-dev", "%2", 300, "claude", "/w") + "\n"))
        return r

    def test_old_processes_are_listed_with_where_they_run(self):
        starts = {202: self.OLD, 302: self.NEW, 401: self.OLD, 500: self.OLD, 602: self.OLD}
        got = update.stale_sampan_processes(self.runner(starts), installed_at=self.INSTALLED_AT, me=701)
        self.assertEqual(sorted((p["pid"], p["command"], p["where"]) for p in got),
                         [(202, "mcp serve", "alpha-a"), (401, "mcp serve", "codex"), (500, "ui", ""), (602, "tree-op run", "")])

    def test_a_start_time_that_cannot_be_read_counts_as_old(self):
        got = update.stale_sampan_processes(self.runner({}), installed_at=self.INSTALLED_AT, me=701)
        self.assertIn(302, [p["pid"] for p in got])

    def test_me_and_my_ancestors_zombies_and_look_alikes_are_left_out(self):
        got = {p["pid"] for p in update.stale_sampan_processes(self.runner({}), installed_at=self.INSTALLED_AT, me=701)}
        self.assertFalse(got & {701, 700, 800, 600, 601})

    def test_no_install_time_cannot_answer(self):
        self.assertIsNone(update.stale_sampan_processes(self.runner({}), installed_at=None, me=701))

    def test_sampan_command_reads_argv_not_substrings(self):
        for args, want in (("sampan mcp serve", ["mcp", "serve"]), ("/u/bin/sampan", []),
                           ("/u/uv/tools/sampan/bin/python /u/bin/sampan ui", ["ui"]), ("python3 -m sampan status", ["status"]),
                           ("less sampan.txt", None), ("vim /w/sampan", None), ("python3 script.py sampan", None), ("", None)):
            with self.subTest(args):
                self.assertEqual(update.sampan_command(args), want)


if __name__ == "__main__":
    unittest.main()

