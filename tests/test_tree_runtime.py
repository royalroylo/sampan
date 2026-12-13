"""0.37 data layer: tree-runtime.json, the effective parent, `tree confirm`, the stopping mark."""
import json
import os
import stat
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from sampan import tree
from sampan.send import Caller
from sampan.tree import Entry, Tree, TreeError
from tests.test_treecmd import S1, S2, S3
from tests.test_treecmd import Base as CmdBase

T0 = datetime(2026, 12, 13, 12, 0, 0, tzinfo=timezone.utc)


class RuntimeBase(unittest.TestCase):
    def setUp(self):
        self.state = Path(tempfile.mkdtemp()) / "state"
        self.path = self.state / tree.RUNTIME_FILE

    def edit(self, fn, now=T0, **kw):
        return tree.edit_runtime(self.state, fn, now=now, **kw)

    def put(self, data):
        self.state.mkdir(parents=True, exist_ok=True)
        self.path.write_text(data if isinstance(data, str) else json.dumps(data))


class EffectiveParentTest(unittest.TestCase):
    def tr(self, **entry):
        return Tree(entries={"a": Entry(parent="p", **entry)})

    def test_a_parent_a_person_set_counts(self):
        self.assertEqual(tree.effective_parent(self.tr(set_by="human", confirmed_at="t"), "a"), "p")

    def test_a_parent_from_0_36_has_no_confirmation_and_grants_nothing(self):
        self.assertEqual(tree.effective_parent(self.tr(set_by="human"), "a"), "")

    def test_a_new_session_parent_counts_only_once_confirmed(self):
        self.assertEqual(tree.effective_parent(self.tr(set_by="new_session:p"), "a"), "")
        self.assertEqual(tree.effective_parent(self.tr(set_by="new_session:p", confirmed_at="2026-12-13T00:00:00+00:00"),
                                               "a"), "p")

    def test_an_unknown_origin_grants_nothing(self):
        self.assertEqual(tree.effective_parent(self.tr(set_by=""), "a"), "")
        self.assertEqual(tree.effective_parent(self.tr(set_by="agent:x", confirmed_at="t"), "a"), "")

    def test_no_parent_or_no_entry(self):
        self.assertEqual(tree.effective_parent(Tree(), "a"), "")
        self.assertEqual(tree.effective_parent(Tree(entries={"a": Entry(set_by="human")}), "a"), "")

    def test_children_lists_the_effective_ones_the_raw_children_stay_as_they_were(self):
        t = Tree(entries={"a": Entry(parent="p", set_by="human", confirmed_at="t"), "b": Entry(parent="p", set_by="new_session:p"),
                          "c": Entry(parent="p", set_by="new_session:p", confirmed_at="t")})
        self.assertEqual(tree.effective_children(t, "p"), ["a", "c"])
        self.assertEqual(t.children("p"), ["a", "b", "c"])  # the cautious side: "is something still running under it"


class TreeFileCompatTest(RuntimeBase):
    def test_the_stamp_and_confirmed_at_survive_a_rewrite_and_the_old_fields_move_to_extra(self):
        self.state.mkdir(parents=True)
        (self.state / "tree.json").write_text(json.dumps({
            "version": 1, "enable": {"at": "t", "version": "0.37"},
            "sessions": {"a": {"parent": "p", "set_by": "human", "stopped_by": {"by": "x"}, "events": [1],
                               "confirmed_at": "c", "stopping": None}}}))
        tree.edit(self.state, lambda t: setattr(t.ensure("b"), "parent", "a"))
        data = json.loads((self.state / "tree.json").read_text())
        self.assertEqual(data["enable"], {"at": "t", "version": "0.37"})
        self.assertEqual(data["version"], 1)  # the version number is not raised
        a = data["sessions"]["a"]
        self.assertEqual((a["confirmed_at"], a["stopped_by"], a["events"]), ("c", {"by": "x"}, [1]))
        self.assertEqual(tree.load(self.state).get("a").extra["events"], [1])

    def test_the_empty_keys_0_36_wrote_do_not_keep_an_entry_alive(self):
        self.state.mkdir(parents=True)
        empty = {"stopped_by": None, "stopped_by_root_at": None, "stopping": None, "events": []}
        (self.state / "tree.json").write_text(json.dumps({"version": 1, "sessions": {
            "a": {"parent": "p", "set_by": "human", **empty}, "b": {"parent": "", **empty}}}))
        self.assertTrue(tree.load(self.state).get("b").is_empty())
        tree.edit(self.state, lambda t: (setattr(t.ensure("a"), "parent", ""), setattr(t.ensure("a"), "set_by", "")))
        data = json.loads((self.state / "tree.json").read_text())
        self.assertEqual(data["sessions"], {})

    def test_confirmed_at_must_be_text(self):
        self.state.mkdir(parents=True)
        (self.state / "tree.json").write_text(json.dumps({"version": 1, "sessions": {"a": {"confirmed_at": 5}}}))
        with self.assertRaises(TreeError):
            tree.load(self.state)


class RuntimeFileTest(RuntimeBase):
    def test_reading_never_creates_the_file(self):
        self.assertEqual(tree.read_runtime(self.state), (tree.Runtime(), ""))
        self.assertFalse(tree.is_stopping(self.state, "a", T0))
        self.assertFalse(self.state.exists())

    def test_an_edit_that_changes_nothing_creates_nothing(self):
        self.edit(lambda rt: None)
        self.assertFalse(self.path.exists())

    def test_it_is_written_private_and_not_backed_up(self):
        self.edit(lambda rt: rt.add_event("caller", "p", "stop", T0))
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        self.edit(lambda rt: rt.add_event("caller", "p", "stop", T0 + timedelta(seconds=1)))
        self.assertFalse((self.state / "history").exists() and list((self.state / "history").glob("tree-*")))
        self.assertEqual(len(tree.load_runtime(self.state).events_of("caller", "p")), 2)

    def test_events_older_than_a_day_are_dropped_and_empty_holders_go(self):
        old = T0 - timedelta(hours=25)
        self.edit(lambda rt: (rt.add_event("caller", "p", "stop", old), rt.add_event("target", "t", "stop", old)), now=old)
        self.edit(lambda rt: rt.add_event("caller", "q", "restore", T0))
        rt = tree.load_runtime(self.state)
        self.assertEqual(sorted(rt.callers), ["q"])
        self.assertEqual(rt.targets, {})
        fresh = T0 - timedelta(hours=23)
        self.edit(lambda rt: rt.add_event("target", "t", "stop", fresh), now=fresh)
        self.edit(lambda rt: None)
        self.assertEqual(len(tree.load_runtime(self.state).events_of("target", "t")), 1)

    def test_a_broken_file_refuses_writes_and_reads_as_empty_with_the_reason(self):
        for bad in ("not json", "[1]", json.dumps({"targets": []}), json.dumps({"targets": {"a": 5}}),
                    json.dumps({"callers": {"a": {"events": "x"}}}), json.dumps({"version": 0})):
            with self.subTest(bad=bad):
                self.put(bad)
                with self.assertRaises(TreeError):
                    self.edit(lambda rt: rt.add_event("caller", "p", "stop", T0))
                rt, err = tree.read_runtime(self.state)
                self.assertEqual((rt.targets, rt.callers), ({}, {}))
                self.assertIn("tree prune --runtime", err)
                self.assertFalse(tree.is_stopping(self.state, "a", T0))
                self.assertEqual(self.path.read_text(), bad)  # never rewritten

    def test_a_later_version_is_read_not_written(self):
        self.put({"version": 2, "targets": {"a": {"stopping": {"at": T0.isoformat()}}}})
        self.assertTrue(tree.is_stopping(self.state, "a", T0))
        with self.assertRaises(TreeError):
            self.edit(lambda rt: rt.add_event("caller", "p", "stop", T0))

    def test_unknown_keys_survive(self):
        self.put({"version": 1, "future": 1, "targets": {}, "stopped_by_root_at": {"x": 1}})
        self.edit(lambda rt: rt.add_event("caller", "p", "stop", T0))
        self.assertEqual(json.loads(self.path.read_text())["future"], 1)

    def test_an_exception_in_fn_writes_nothing(self):
        def boom(rt):
            rt.add_event("caller", "p", "stop", T0)
            raise ValueError("no")
        with self.assertRaises(ValueError):
            self.edit(boom)
        self.assertFalse(self.path.exists())

    def test_it_shares_tree_lock_with_tree_json(self):
        with tree.TreeLock(self.state):
            with self.assertRaises(TreeError):
                self.edit(lambda rt: rt.add_event("caller", "p", "stop", T0), wait=0)
            with self.assertRaises(TreeError):
                tree.edit(self.state, lambda t: None, wait=0)


class StoppingTest(RuntimeBase):
    def mark(self, at):
        self.edit(lambda rt: rt.target("a").update(stopping={"pid": 1, "at": at.isoformat(), "op": "d1"}))

    def test_a_mark_counts_for_two_minutes(self):
        self.mark(T0)
        self.assertTrue(tree.is_stopping(self.state, "a", T0))
        self.assertTrue(tree.is_stopping(self.state, "a", T0 + timedelta(seconds=tree.STOPPING_S)))
        self.assertFalse(tree.is_stopping(self.state, "a", T0 + timedelta(seconds=tree.STOPPING_S + 1)))
        self.assertFalse(tree.is_stopping(self.state, "b", T0))

    def test_a_mark_from_the_future_or_without_a_time_is_none(self):
        self.mark(T0 + timedelta(minutes=5))
        self.assertFalse(tree.is_stopping(self.state, "a", T0))
        self.edit(lambda rt: rt.target("a").update(stopping={"pid": 1}))
        self.assertFalse(tree.is_stopping(self.state, "a", T0))
        self.edit(lambda rt: rt.target("a").update(stopping="yes"))
        self.assertFalse(tree.is_stopping(self.state, "a", T0))

    def test_it_does_not_look_at_the_config_switch(self):
        self.mark(T0)
        self.assertTrue(tree.is_stopping(self.state, "a", T0))  # nothing here knows [tree] enabled

    def test_the_file_missing_is_answered_without_parsing(self):
        with mock.patch("sampan.tree._parse_runtime") as parse, mock.patch("sampan.tree.read_runtime") as read:
            self.assertFalse(tree.is_stopping(self.state, "a", T0))
        parse.assert_not_called()
        read.assert_not_called()


class ClearTest(RuntimeBase):
    def test_no_file_nothing_is_created(self):
        self.assertEqual(tree.clear_target(self.state, "a", now=T0), "")
        self.assertFalse(self.path.exists())

    def test_the_marks_go_the_events_stay(self):
        def fn(rt):
            rt.target("a").update(stopping={"at": T0.isoformat()}, stopped_by={"by": "agent:p"})
            rt.add_event("target", "a", "stop", datetime.now(timezone.utc))
            rt.target("b").update(stopped_by={"by": "agent:p"})
        self.edit(fn, now=datetime.now(timezone.utc))
        self.assertEqual(tree.clear_target(self.state, "a", now=T0), "")
        rt = tree.load_runtime(self.state)
        self.assertNotIn("stopping", rt.targets["a"])
        self.assertNotIn("stopped_by", rt.targets["a"])
        self.assertEqual(len(rt.events_of("target", "a")), 1)
        self.assertIn("stopped_by", rt.targets["b"])

    def test_a_failure_is_a_reason_not_an_exception(self):
        self.put("not json")
        self.assertIn("tree prune --runtime", tree.clear_target(self.state, "a", now=T0))
        with tree.TreeLock(self.state):
            self.put({"version": 1, "targets": {"a": {"stopped_by": {}}}})
            with mock.patch("sampan.tree.TREE_LOCK_WAIT_S", 0), mock.patch.object(
                    tree, "edit_runtime", side_effect=TreeError("busy")):
                self.assertEqual(tree.clear_target(self.state, "a", now=T0), "busy")


class ConfirmTest(CmdBase):
    def new_session_parent(self, child=S1, parent=S2, confirmed=""):
        def fn(t):
            e = t.ensure(child)
            e.parent, e.set_by, e.set_at, e.confirmed_at = parent, f"new_session:{parent}", "2026-12-12T00:00:00+00:00", confirmed
        tree.edit(self.state, fn)

    def test_a_person_confirms_and_the_parent_starts_to_count(self):
        self.new_session_parent()
        self.assertEqual(tree.effective_parent(self.tree(), S1), "")
        self.assertEqual(self.cmd("confirm", "s1"), 0, self.text())
        e = self.tree().get(S1)
        self.assertTrue(e.confirmed_at.endswith("+00:00"))
        self.assertEqual((e.parent, e.set_by), (S2, f"new_session:{S2}"))
        self.assertEqual(tree.effective_parent(self.tree(), S1), S2)
        self.assertIn("tree confirm", self.log()[-1])
        self.assertIn("結果=ok", self.log()[-1])
        self.assertIn("s2", self.asked[0])

    def test_no_answer_confirms_nothing(self):
        self.new_session_parent()
        self.assertEqual(self.cmd("confirm", "s1", answers=("n",)), 0)
        self.assertEqual(self.tree().get(S1).confirmed_at, "")
        self.assertIn("結果=取消", self.log()[-1])

    def test_an_agent_or_no_terminal_cannot_confirm(self):
        self.new_session_parent()
        self.assertEqual(self.cmd("confirm", "s1", caller=Caller("a", "alice", "claude", "%1")), 2)
        self.assertEqual(self.cmd("confirm", "s1", tty=False), 2)
        self.assertEqual(self.tree().get(S1).confirmed_at, "")

    def test_what_a_person_sets_now_is_confirmed_by_that(self):
        self.assertEqual(self.cmd("parent", "s1", "s2"), 0)
        self.assertNotEqual(self.tree().get(S1).confirmed_at, "")
        self.assertEqual(tree.effective_parent(self.tree(), S1), S2)
        self.assertEqual(self.cmd("confirm", "s1"), 0)
        self.assertIn("已經確認過", self.text())

    def test_tree_parent_with_the_same_parent_confirms_an_unconfirmed_one(self):
        def fn(t):
            e = t.ensure(S1)
            e.parent, e.set_by, e.set_at = S2, "human", "2026-12-01T00:00:00+00:00"
        tree.edit(self.state, fn)
        self.assertEqual(self.cmd("parent", "s1", "s2"), 0, self.text())
        self.assertEqual(tree.effective_parent(self.tree(), S1), S2)
        self.assertEqual(self.cmd("parent", "s1", "s2"), 0)
        self.assertIn("本來就是", self.text())

    def test_a_0_36_human_parent_without_confirmation_can_be_confirmed(self):
        def fn(t):
            e = t.ensure(S1)
            e.parent, e.set_by, e.set_at = S2, "human", "2026-12-01T00:00:00+00:00"
        tree.edit(self.state, fn)
        self.assertEqual(tree.effective_parent(self.tree(), S1), "")
        self.assertEqual(self.cmd("confirm", "s1"), 0, self.text())
        self.assertEqual(tree.effective_parent(self.tree(), S1), S2)

    def test_already_confirmed_and_no_parent(self):
        self.new_session_parent(confirmed="2026-12-13T00:00:00+00:00")
        self.assertEqual(self.cmd("confirm", "s1"), 0)
        self.assertIn("已經確認過", self.text())
        self.assertEqual(self.cmd("confirm", "s3"), 2)
        self.assertIn("沒有上級", self.text())

    def test_a_parent_that_is_gone_or_in_another_owner_is_not_confirmed(self):
        self.new_session_parent(child=S1, parent=S3)  # s3 is bob's
        self.assertEqual(self.cmd("confirm", "s1"), 2)
        self.assertIn("不是同一個 owner", self.text())
        self.new_session_parent(child=S1, parent="ffffffff-0000-4000-8000-00000000000f")
        self.assertEqual(self.cmd("confirm", "s1"), 2)

    def test_the_link_changing_while_asked_is_caught(self):
        self.new_session_parent()

        def ask(prompt):
            tree.edit(self.state, lambda t: setattr(t.ensure(S1), "parent", S3))
            return "y"
        self.assertEqual(self.cmd("confirm", "s1", ask=ask), 2)
        self.assertEqual(self.tree().get(S1).confirmed_at, "")

    def test_a_person_setting_the_parent_again_replaces_the_confirmation(self):
        self.new_session_parent(confirmed="2026-12-13T00:00:00+00:00")
        self.assertEqual(self.cmd("parent", "s1", "s5"), 0, self.text())
        self.assertNotIn(self.tree().get(S1).confirmed_at, ("", "2026-12-13T00:00:00+00:00"))

    def test_show_marks_a_parent_that_waits_for_confirmation(self):
        self.new_session_parent()
        self.cmd("show")
        self.assertIn("上級 s2（待確認）", self.text())
        self.cmd("show", as_json=True)
        item = next(x for x in json.loads(self.text())["sessions"] if x["name"] == "s1")
        self.assertTrue(item["pending"])
        self.cmd("confirm", "s1")
        self.cmd("show")
        self.assertNotIn("待確認", self.text())

    def test_new_session_records_an_unconfirmed_parent(self):
        from sampan import treecmd
        treecmd.record_new_session(self.cfg, S1, S2, now=lambda: "2026-12-13T00:00:00+00:00")
        e = self.tree().get(S1)
        self.assertEqual((e.parent, e.confirmed_at), (S2, ""))
        self.assertEqual(tree.effective_parent(self.tree(), S1), "")

    def test_no_tree_section_and_a_read_only_command_create_no_files(self):
        self.cmd("show")
        self.assertFalse((self.state / "tree.json").exists())
        self.assertFalse((self.state / tree.RUNTIME_FILE).exists())


if __name__ == "__main__":
    unittest.main()
