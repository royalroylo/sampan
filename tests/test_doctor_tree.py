"""doctor._tree: the checks on [tree], tree.json and its trail in actions.log (0.36 stage 4)."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from sampan import actionlog, doctor, tree, update
from sampan.registry import Row, write_rows
from tests.fakes import FakeRunner
from tests.helpers import TOML, local_tz, make_env

S1, S2, S3, S4 = (f"{i}{i}{i}{i}{i}{i}{i}{i}-0000-4000-8000-00000000000{i}" for i in range(1, 5))
OWNERS = "\n[limits.owners]\nalice = ['alice']\nbob = ['work']\n"
T0 = datetime(2026, 12, 12, 11, 0, 0, tzinfo=timezone.utc)
TAIPEI = timezone(timedelta(hours=8))


def stamp(dt, tz):
    return dt.astimezone(tz).isoformat(timespec="seconds")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        pv = mock.patch.object(update, "current_version", lambda: "0.37.0")
        pv.start()
        self.addCleanup(pv.stop)
        self.make("\n[tree]\n")  # most tests are about a machine that wrote [tree]; the quiet ones say make("")

    def make(self, extra, rows=None):
        self.cfg = make_env(self.tmp, TOML + extra)
        self.state = self.cfg.state_dir
        write_rows(self.cfg.registry_path, rows or [
            Row("s1", "claude", "alice", "x1", "/c", id=S1), Row("s2", "claude", "alice", "x2", "/c", id=S2),
            Row("s3", "claude", "work", "x3", "/c", id=S3), Row("s4", "claude", "alice", "x4", "/c", state="retired", id=S4)],
                   "t", self.cfg.history_dir)

    def put(self, id_, *, parent="", owner="", at=T0, by="human"):
        def fn(t):
            e = t.ensure(id_)
            e.parent, e.owner, e.set_at, e.set_by = parent, owner, at.isoformat(timespec="seconds") if at else "", by
        tree.edit(self.state, fn)

    def log(self, when, text, tz=TAIPEI, label="tree"):
        self.state.mkdir(parents=True, exist_ok=True)
        with open(actionlog.log_path(self.cfg), "a", encoding="utf-8") as fh:
            fh.write(f"{stamp(when, tz)} [{label}] {text}\n")

    def ok_line(self, child, when=T0, verb="parent", result="ok", tz=TAIPEI):
        self.log(when, f"tree {verb} {child.name}#{child.id[:8]}（alice） → x#00000000（alice） 結果={result} caller=terminal tty=有 owner=alice", tz)

    def checks(self, raw=False):
        out = doctor._tree(self.cfg)
        return out if raw else [c for c in out if not c.title.startswith("上下級：mode")]  # the one summary line of a written [tree]

    def levels(self):
        return [(c.level, c.title) for c in self.checks()]


class QuietTest(Base):
    def test_nothing_at_all_without_a_section_or_a_file(self):
        self.make("")
        self.assertEqual(self.checks(), [])
        self.make(OWNERS)
        self.assertEqual(self.checks(), [])

    def test_run_checks_prints_the_same_as_before(self):
        self.make("")
        def run():
            return doctor.run_checks(self.cfg, FakeRunner(), now=T0, uid=os.getuid(), sampan_path="/x/sampan", which=lambda n: f"/bin/{n}",
                                     env={"PATH": "/usr/bin"}, platform="linux", current="0.22.0", latest_fn=lambda: "0.22.0")
        with mock.patch.object(doctor, "_tree", return_value=[]):
            expected = run()
        self.assertEqual(run(), expected)
        self.assertFalse((self.state / "tree.json").exists())

    def test_run_checks_includes_the_tree_lines(self):
        self.make("\n[tree]\n")
        out = doctor.run_checks(self.cfg, FakeRunner(), now=T0, uid=os.getuid(), sampan_path="/x/sampan", which=lambda n: f"/bin/{n}",
                                env={"PATH": "/usr/bin"}, platform="linux", current="0.22.0", latest_fn=lambda: "0.22.0")
        self.assertTrue(any(c.title.startswith("上下級") for c in out))

    def test_a_healthy_tree_json_without_a_section_says_nothing(self):
        self.make("")
        child = Named("s1", S1)
        self.put(S1, parent=S2)
        self.ok_line(child)
        self.assertEqual(self.checks(), [])
        self.assertTrue((self.state / "tree.json").exists())  # reading never rewrote it

    def test_a_healthy_section_gives_one_info_line(self):
        [c] = self.checks(raw=True)
        self.assertEqual(c.level, "info")
        self.assertIn("上下級", c.title)

    def test_the_doctor_never_creates_tree_json(self):
        self.make("\n[tree]\nroot = 'nothing'\n")
        self.checks()
        self.assertFalse((self.state / "tree.json").exists())


class NoSectionTest(Base):
    """Without a [tree] section doctor prints what 0.34.3 did, whatever tree.json holds; only a file that cannot be read and a loop are said."""

    def setUp(self):
        super().setUp()
        self.make("")

    def test_a_rotated_log_a_missing_log_and_a_forgotten_parent_say_nothing(self):
        gone = "deadbeef-0000-4000-8000-000000000000"
        self.put(S1, parent=S2, at=T0 - timedelta(days=3))  # no log at all: the trail cannot be compared
        self.put(S3, parent=gone)  # a parent that was forgotten
        self.put(gone, parent=S1)  # an entry whose session is gone
        self.assertEqual(self.checks(raw=True), [])
        self.log(T0, "tree parent x#00000000（alice） → y#00000000（alice） 結果=ok caller=terminal tty=有 owner=alice")  # now the log is newer: rotated
        self.assertEqual(self.checks(raw=True), [])
        self.put(S2, parent=S1, owner="zed", at=T0)  # a set_at no ok line accounts for, an owner that differs
        self.assertEqual([(c.level) for c in self.checks(raw=True) if "循環" not in c.title], [])

    def test_a_forged_entry_without_a_log_line_says_nothing(self):
        self.put(S1, parent=S2)
        self.log(T0 + timedelta(hours=1), "tree parent x#00000000（alice） → y#00000000（alice） 結果=ok caller=terminal tty=有 owner=alice")
        self.assertEqual(self.checks(raw=True), [])

    def test_a_broken_file_and_a_loop_are_still_fails(self):
        self.put(S1, parent=S2)
        self.put(S2, parent=S1)
        self.assertEqual([c.level for c in self.checks(raw=True)], ["fail"])
        (self.state / "tree.json").write_text("{oops")
        self.assertEqual([c.level for c in self.checks(raw=True)], ["fail"])

    def test_unknown_tree_keys_are_said_only_when_the_section_is_written(self):
        self.make("\n[tree]\nmodee = 'x'\n")
        out = self.checks()
        self.assertEqual([c.level for c in out], ["warn"])
        self.assertIn("modee", out[0].title)
        self.make("")
        self.assertEqual(self.checks(raw=True), [])


class NewerFileTest(Base):
    def test_a_file_from_a_later_version_is_a_warn_with_a_section_only(self):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "tree.json").write_text('{"version": 9, "sessions": {}}')
        out = self.checks()
        self.assertEqual([c.level for c in out], ["warn"])
        self.assertIn("較新版本", out[0].title)
        self.make("")
        (self.state / "tree.json").write_text('{"version": 9, "sessions": {}}')
        self.assertEqual(self.checks(raw=True), [])


class Named:
    def __init__(self, name, id_):
        self.name, self.id = name, id_


class FileProblemsTest(Base):
    def test_a_broken_file_is_a_fail(self):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "tree.json").write_text("{oops")
        [c] = self.checks()
        self.assertEqual(c.level, "fail")
        self.assertIn("tree.json", c.title)
        self.assertEqual((self.state / "tree.json").read_text(), "{oops")

    def test_a_loop_is_a_fail(self):
        self.put(S1, parent=S2)
        self.put(S2, parent=S1)
        self.ok_line(Named("s1", S1))
        self.ok_line(Named("s2", S2))
        out = [c for c in self.checks() if c.level == "fail"]
        self.assertEqual(len(out), 1)
        self.assertIn("循環", out[0].title)
        self.assertIn("s1", out[0].title)

    def test_an_entry_for_a_session_that_is_gone_is_a_warn_with_its_id(self):
        self.put("deadbeef-0000-4000-8000-000000000000", parent=S1)
        self.ok_line(Named("x", "deadbeef-0000-4000-8000-000000000000"))
        out = self.checks()
        self.assertEqual([c.level for c in out], ["warn"])
        self.assertIn("deadbeef", out[0].title)

    def test_a_parent_that_is_gone_is_a_warn(self):
        self.put(S1, parent="deadbeef-0000-4000-8000-000000000000")
        self.ok_line(Named("s1", S1))
        out = self.checks()
        self.assertEqual([c.level for c in out], ["warn"])
        self.assertIn("deadbeef", out[0].title)

    def test_an_explicit_owner_that_differs_from_the_profile_is_a_warn(self):
        self.make("\n[tree]\nmode = 'multi'\n" + OWNERS)
        self.put(S1, owner="bob")
        self.ok_line(Named("s1", S1), verb="owner")
        out = self.checks()
        self.assertEqual([c.level for c in out], ["warn"])
        self.assertIn("s1", out[0].title)
        self.assertIn("bob", out[0].title)


class SectionTest(Base):
    def test_a_root_that_is_unknown_retired_or_has_a_parent_is_a_fail(self):
        for root, why in (("ffffffff-0000-4000-8000-000000000000", "登記表裡沒有"), (S4, "retired")):
            with self.subTest(root=root):
                self.make(f'\n[tree]\nroot = "{root}"\n')
                fails = [c for c in self.checks() if c.level == "fail"]
                self.assertEqual(len(fails), 1, fails)
                self.assertIn(why, fails[0].title)
        self.make(f'\n[tree]\nroot = "{S1}"\n')
        self.put(S1, parent=S2)
        self.ok_line(Named("s1", S1))
        fails = [c for c in self.checks() if c.level == "fail"]
        self.assertEqual(len(fails), 1)
        self.assertIn("上級", fails[0].title)

    def test_loose_keys_that_fell_back_are_warns_and_notify_shape_errors_are_fails(self):
        self.make("\n[tree]\nsoft_ctx = 'x'\nidle_min = -1\n[notify.alice]\ntimeout_s = 5\n")
        out = self.checks()
        warns = [c for c in out if c.level == "warn"]
        self.assertEqual(len(warns), 2, out)
        self.assertTrue(all("[tree]" in c.title for c in warns))
        fails = [c for c in out if c.level == "fail"]
        self.assertEqual(len(fails), 1)
        self.assertIn("[notify.alice]", fails[0].title)

    def test_notify_problems_are_reported_even_without_a_tree_section(self):
        self.make("\n[notify.alice]\ncommand = ['relative']\n")
        fails = [c for c in self.checks() if c.level == "fail"]
        self.assertEqual(len(fails), 1)

    def stamp(self, **over):
        from sampan import treegate
        base = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "by": "human", "version": "0.37.0", "y10_checked": True, "root": "",
                "mode": "single", "owner": "alice", "never_stop_hash": treegate.never_stop_hash([S1])}
        tree.edit(self.state, lambda t: t.extra.__setitem__(tree.STAMP_KEY, {**base, **over}))

    SWITCH = f'\n[tree]\nmode = "single"\nowner = "alice"\nnever_stop = ["{S1}"]\ny10_checked = true\n'

    def test_enabled_without_a_stamp_is_a_warn_that_it_does_not_take_effect(self):
        self.make(self.SWITCH + "enabled = true\n")
        warns = [c for c in self.checks() if c.level == "warn"]
        self.assertTrue(any("沒有生效" in c.title and "沒有 enable 戳記" in c.title for c in warns), warns)

    def test_enabled_with_a_valid_stamp_says_the_switch_is_on(self):
        self.make(self.SWITCH + "enabled = true\n")
        self.stamp()
        self.assertTrue(any(c.level == "info" and "總開關已開" in c.title for c in self.checks()), self.levels())
        self.assertFalse([c for c in self.checks() if c.level == "warn"])

    def test_a_stale_stamp_is_a_warn(self):
        self.make(self.SWITCH + "enabled = true\n")
        self.stamp(owner="bob")
        self.assertTrue(any(c.level == "warn" and "owner" in c.title for c in self.checks()), self.levels())

    def test_a_stamp_without_enabled_is_an_info(self):
        self.make(self.SWITCH)
        self.stamp()
        self.assertTrue(any(c.level == "info" and "總開關沒開" in c.title for c in self.checks()), self.levels())

    def test_keys_that_only_0_38_uses_are_an_info(self):
        self.make('\n[tree]\nfloor_per_owner = 5\nowner_priority = ["alice"]\n')
        self.assertTrue(any(c.level == "info" and "之後的版本" in c.title and "floor_per_owner" in c.title for c in self.checks()))

    def test_a_chain_that_does_not_reach_the_root_is_a_warn(self):
        self.make(f'\n[tree]\nroot = "{S1}"\n')
        self.put(S2, parent=S3)  # s3 has no parent and is not the root
        self.ok_line(Named("s2", S2))
        warns = [c for c in self.checks() if c.level == "warn"]
        self.assertEqual(len(warns), 1, warns)
        self.assertIn("root", warns[0].title)
        self.assertIn("s2", warns[0].title)
        self.put(S3, parent=S1)
        self.ok_line(Named("s3", S3))
        self.assertEqual([c for c in self.checks() if c.level in ("warn", "fail")], [])

    def test_single_mode_with_two_owners_is_a_warn_only_when_the_section_is_written(self):
        self.make(OWNERS)
        self.assertEqual(self.checks(), [])
        self.make(OWNERS + "\n[tree]\n")
        warns = [c for c in self.checks() if c.level == "warn"]
        self.assertEqual(len(warns), 1)
        self.assertIn("single", warns[0].title)
        self.make(OWNERS + "\n[tree]\nowner = 'alice'\n")
        self.assertEqual(len([c for c in self.checks() if c.level == "warn"]), 1)

    def test_multi_mode_with_a_session_that_has_no_owner_is_a_warn_that_says_what_to_set(self):
        self.make('\n[tree]\nmode = "multi"\n')
        warns = [c for c in self.checks() if c.level == "warn"]
        self.assertEqual(len(warns), 1)
        self.assertIn("先設 [limits.owners] 或 [tree] owner", warns[0].title + warns[0].detail)
        self.assertNotIn("s4", warns[0].title)  # retired: not asked about
        self.make(OWNERS + '\n[tree]\nmode = "multi"\n')
        self.assertEqual([c for c in self.checks() if c.level == "warn"], [])


class TrailTest(Base):
    """Every set_at / set_by must have an ok line in actions.log for the same session, within five minutes (spec 3.6)."""

    def warns(self):
        return [c for c in self.checks() if c.level == "warn"]

    def test_a_matching_ok_line_passes_in_either_timezone(self):
        for tz in ("UTC", "Asia/Taipei"):
            for log_tz in (timezone.utc, TAIPEI):  # the log is local time with an offset, set_at is UTC: the same instant in two spellings
                with self.subTest(tz=tz, log_tz=log_tz), local_tz(tz):
                    (self.state / "tree.json").unlink(missing_ok=True)
                    actionlog.log_path(self.cfg).unlink(missing_ok=True)
                    self.put(S1, parent=S2, at=T0)
                    self.ok_line(Named("s1", S1), T0 + timedelta(seconds=40), tz=log_tz)
                    self.assertEqual(self.checks(), [])

    def test_the_log_written_by_actionlog_itself_matches(self):
        for tz in ("UTC", "Asia/Taipei"):
            with self.subTest(tz=tz), local_tz(tz):
                (self.state / "tree.json").unlink(missing_ok=True)
                actionlog.log_path(self.cfg).unlink(missing_ok=True)
                now = datetime.now(timezone.utc).replace(microsecond=0)
                self.put(S1, parent=S2, at=now)
                actionlog.append(self.cfg, "tree", [f"tree parent s1#{S1[:8]}（alice） → s2#{S2[:8]}（alice） 結果=ok caller=terminal tty=有 owner=alice"])
                self.assertEqual(self.checks(), [])

    def test_a_refused_line_does_not_count(self):
        for tz in ("UTC", "Asia/Taipei"):
            with self.subTest(tz=tz), local_tz(tz):
                (self.state / "tree.json").unlink(missing_ok=True)
                actionlog.log_path(self.cfg).unlink(missing_ok=True)
                self.put(S1, parent=S2)
                self.ok_line(Named("s2", S2))  # an older ok line of another session, so the log is not "rotated"
                self.ok_line(Named("s1", S1), result="拒絕：不同 owner 之間要身分驗證，這版不開放")
                [w] = self.warns()
                self.assertIn("s1", w.title)
                self.assertIn("沒有對應的操作紀錄", w.title)

    def test_a_line_more_than_five_minutes_away_does_not_count(self):
        self.put(S1, parent=S2)
        self.ok_line(Named("s2", S2), T0 - timedelta(minutes=30))
        self.ok_line(Named("s1", S1), T0 + timedelta(minutes=6))
        self.assertEqual(len(self.warns()), 1)
        actionlog.log_path(self.cfg).unlink()
        self.ok_line(Named("s2", S2), T0 - timedelta(minutes=30))
        self.ok_line(Named("s1", S1), T0 - timedelta(minutes=4))
        self.assertEqual(self.warns(), [])

    def test_the_session_in_the_line_must_be_the_one_changed(self):
        self.put(S1, parent=S2)
        self.log(T0, f"tree parent x#{S3[:8]}（alice） → s1#{S1[:8]}（alice） 結果=ok caller=terminal tty=有 owner=alice")  # s1 is only the parent here
        self.assertEqual(len(self.warns()), 1)

    def test_a_new_session_line_counts(self):
        self.put(S1, parent=S2, by=f"new_session:{S2}")
        self.log(T0, f"tree new_session s1#{S1[:8]}（alice） → s2#{S2[:8]}（alice） 結果=ok caller=session tty=無 owner=alice")
        self.assertEqual(self.checks(), [])

    def test_a_rotated_log_is_an_info_not_a_fail(self):
        self.put(S1, parent=S2, at=T0 - timedelta(days=3))
        self.log(T0, "tree parent x#00000000（alice） → y#00000000（alice） 結果=ok caller=terminal tty=有 owner=alice")  # the oldest line is newer than set_at
        out = self.checks()
        self.assertEqual([c.level for c in out], ["info"])
        self.assertIn("已輪替", out[0].title)

    def test_the_older_copy_of_the_log_is_read_too(self):
        self.put(S1, parent=S2)
        old = actionlog.log_path(self.cfg).with_name("actions.log.1")
        old.parent.mkdir(parents=True, exist_ok=True)
        old.write_text(f"{stamp(T0, TAIPEI)} [tree] tree parent s1#{S1[:8]}（alice） → s2#{S2[:8]}（alice） 結果=ok caller=terminal tty=有 owner=alice\n")
        self.log(T0 + timedelta(hours=2), "tree parent x#00000000（alice） → y#00000000（alice） 結果=ok caller=terminal tty=有 owner=alice")
        self.assertEqual(self.checks(), [])

    def test_no_log_at_all_cannot_be_compared_and_is_an_info(self):
        self.put(S1, parent=S2)
        out = self.checks()
        self.assertEqual([c.level for c in out], ["info"])

    def test_an_entry_without_marks_is_not_compared(self):
        self.put(S1, parent=S2, at=None, by="")
        self.assertEqual(self.checks(), [])

    def test_a_file_edited_by_hand_is_caught(self):
        self.put(S1, parent=S2)
        self.ok_line(Named("s1", S1))
        data = json.loads((self.state / "tree.json").read_text())
        data["sessions"][S3] = {"parent": S1, "set_at": T0.isoformat(), "set_by": "human"}
        (self.state / "tree.json").write_text(json.dumps(data))
        [w] = self.warns()
        self.assertIn("s3", w.title)


if __name__ == "__main__":
    unittest.main()
