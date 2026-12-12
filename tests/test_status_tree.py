"""Owner / parent in list_sessions, status, the info card and the limits report: only for a config with a [tree] section (0.36 stage 4)."""
import dataclasses
import unittest
from datetime import datetime, timezone

from sampan import limits, tree
from sampan.registry import load_rows
from sampan.status import cmd_status
from sampan.ui.cards import card_lines, gather_cards
from tests.fakes import cp
from tests.helpers import TOML, as_macos, status_row
from tests.test_limits_entries import OWNERS, World
from tests.test_mcp_server import Client, call, init, tool_json


def setUpModule():
    as_macos()


TREE = "\n[tree]\n"


def ids_of(w):
    return {r.tmux: r.id for r in load_rows(w.cfg.registry_path)}


def link(w, child, parent, owner=""):
    ids = ids_of(w)

    def fn(t):
        e = t.ensure(ids[child])
        e.parent = ids[parent]
        e.owner = owner
        e.set_at, e.set_by = "2026-12-12T11:00:00+00:00", "human"
    tree.edit(w.cfg.state_dir, fn)


def cards_runner(w):
    return w.runner().on(["tmux", "-u", "list-windows"], cp())


def status_text(w):
    out = []
    cmd_status(w.cfg, w.runner(), out.append)
    return out


def list_sessions(w):
    from sampan import mcp_server
    from sampan.send import TERMINAL
    from sampan.status import status_rows
    client = Client([init(1), call(2, "list_sessions", {})], last_id=2)
    mcp_server.serve(w.cfg, w.runner(), client, client, caller=TERMINAL, sleep=lambda _s: None, clock=lambda: 0.0,
                     status_fn=lambda cfg, run, snapshot_fn=None: status_rows(cfg, run, snapshot_fn=snapshot_fn),
                     watch_interval=None, parent_agent=True)
    return tool_json(client.response(2))


class WithoutASectionTest(unittest.TestCase):
    """No [tree]: nothing changes, whatever tree.json holds (new_session writes it by itself)."""

    def test_status_list_and_limits_are_the_same_with_and_without_a_tree_json(self):
        w = World(self, running=3, toml=TOML + OWNERS)
        before = (status_text(w), list_sessions(w))
        limits_before = []
        limits.cmd_limits(w.cfg, w.runner(), limits_before.append)
        link(w, "s1", "s0")
        self.assertTrue((w.cfg.state_dir / "tree.json").exists())
        after = (status_text(w), list_sessions(w))
        limits_after = []
        limits.cmd_limits(w.cfg, w.runner(), limits_after.append)
        strip = lambda data: {k: v for k, v in data.items() if k != "limits"}  # noqa: E731  the memory readings move
        self.assertEqual(before[0][:-1], after[0][:-1])
        self.assertEqual(strip(before[1]), strip(after[1]))
        self.assertEqual(limits_before[:-1], limits_after[:-1])
        for s in after[1]["sessions"]:
            self.assertFalse({"owner", "owner_from", "parent", "parent_id"} & set(s))
        self.assertNotIn("tree", after[1])

    def test_a_tree_json_from_a_later_version_says_nothing_without_a_section(self):
        w = World(self, running=3, toml=TOML + OWNERS)
        before = (status_text(w), list_sessions(w))
        w.cfg.state_dir.mkdir(parents=True, exist_ok=True)
        (w.cfg.state_dir / "tree.json").write_text('{"version": 9, "sessions": {}}')
        after = (status_text(w), list_sessions(w))
        self.assertEqual(before[0][:-1], after[0][:-1])
        self.assertNotIn("warning", after[1])

    def test_the_card_has_no_warning_without_a_section_even_for_a_broken_file(self):
        w = World(self, running=1, toml=TOML + OWNERS)
        w.cfg.state_dir.mkdir(parents=True, exist_ok=True)
        (w.cfg.state_dir / "tree.json").write_text("{oops")
        rows = [status_row("s0", id=ids_of(w)["s0"])]
        info = gather_cards(w.cfg, cards_runner(w), rows)["s0"]
        self.assertNotIn("tree_notice", info)
        self.assertFalse(any("⚠" in str(x) for x in card_lines(w.cfg, rows[0], info, datetime.now(timezone.utc))))

    def test_no_tree_json_is_created_by_showing_things(self):
        w = World(self, running=2, toml=TOML + TREE)
        status_text(w)
        list_sessions(w)
        limits.cmd_limits(w.cfg, w.runner(), lambda _l: None)
        gather_cards(w.cfg, cards_runner(w), [status_row("s0")])
        self.assertFalse((w.cfg.state_dir / "tree.json").exists())

    def test_the_card_has_no_owner_lines_without_tree_info(self):
        lines = [str(x) for x in card_lines(World(self, running=1).cfg, status_row("s0"), {"cwd": "/c"}, datetime.now(timezone.utc))]
        self.assertFalse(any("負責人" in x or "上級" in x for x in lines))


class ExplicitSectionTest(unittest.TestCase):
    def world(self, extra=OWNERS + TREE, running=3):
        return World(self, running=running, toml=TOML + extra)

    def test_list_sessions_carries_owner_source_parent_and_the_tree_block(self):
        w = self.world(OWNERS + f"{TREE}mode = 'multi'\n")
        link(w, "s1", "s0")
        data = list_sessions(w)
        rows = {s["name"]: s for s in data["sessions"]}
        ids = ids_of(w)
        self.assertEqual((rows["s1"]["owner"], rows["s1"]["owner_from"], rows["s1"]["parent"], rows["s1"]["parent_id"]),
                         ("ann", "profile", "s0", ids["s0"]))
        self.assertEqual((rows["s0"]["parent"], rows["s0"]["parent_id"]), ("", ""))
        self.assertEqual(data["tree"], {"mode": "multi", "root": "", "enabled": False})

    def test_an_explicit_owner_and_the_single_owner_show_their_source(self):
        w = self.world(OWNERS + f"{TREE}owner = 'carol'\n")
        self.assertEqual({s["owner_from"] for s in list_sessions(w)["sessions"]}, {"single"})
        ids = ids_of(w)
        tree.edit(w.cfg.state_dir, lambda t: setattr(t.ensure(ids["s2"]), "owner", "dave"))
        rows = {s["name"]: s for s in list_sessions(w)["sessions"]}
        self.assertEqual((rows["s2"]["owner"], rows["s2"]["owner_from"]), ("dave", "set"))

    def test_the_root_is_named(self):
        w = self.world()
        root = ids_of(w)["s0"]
        w.cfg = dataclasses.replace(w.cfg, tree=dataclasses.replace(w.cfg.tree, root=root))
        self.assertEqual(list_sessions(w)["tree"]["root"], "s0")
        w.cfg = dataclasses.replace(w.cfg, tree=dataclasses.replace(w.cfg.tree, root="ffffffff-0000-4000-8000-000000000000"))
        self.assertEqual(list_sessions(w)["tree"]["root"], "")  # an id that is in no row names nobody

    def test_a_broken_tree_json_is_a_warning_and_the_list_still_stands(self):
        w = self.world()
        w.cfg.state_dir.mkdir(parents=True, exist_ok=True)
        (w.cfg.state_dir / "tree.json").write_text("{oops")
        data = list_sessions(w)
        self.assertIn("讀不到上下級設定", data["warning"])
        self.assertEqual(len(data["sessions"]), 3)
        self.assertEqual({s["parent"] for s in data["sessions"]}, {""})
        text = "\n".join(status_text(w))
        self.assertIn("讀不到上下級設定", text)
        self.assertEqual((w.cfg.state_dir / "tree.json").read_text(), "{oops")

    def test_a_tree_json_from_a_later_version_is_a_notice_in_status_and_list_sessions(self):
        w = self.world()
        w.cfg.state_dir.mkdir(parents=True, exist_ok=True)
        (w.cfg.state_dir / "tree.json").write_text('{"version": 9, "sessions": {}}')
        data = list_sessions(w)
        self.assertIn("tree.json 是較新版本寫的", data["warning"])
        self.assertIn("請升級 sampan", data["warning"])
        self.assertEqual(len(data["sessions"]), 3)
        self.assertIn("tree.json 是較新版本寫的", "\n".join(status_text(w)))

    def test_status_shows_one_more_column_only_with_a_section(self):
        w = self.world()
        link(w, "s1", "s0")
        out = status_text(w)
        self.assertIn("owner／上級", out[0])
        row = next(x for x in out if x.startswith("s1"))
        self.assertIn("ann／s0", row)
        row0 = next(x for x in out if x.startswith("s0"))
        self.assertIn("ann／-", row0)
        plain = World(self, running=3, toml=TOML + OWNERS)
        self.assertNotIn("owner／上級", status_text(plain)[0])

    def test_the_footer_and_the_limits_report_say_where_each_owner_comes_from(self):
        w = self.world()
        text = "\n".join(status_text(w))
        self.assertIn("ann 3（profile）", text)
        self.assertIn("owner 以 profile 推出（[limits.owners]）計入上限；tree 的明確 owner 只用於顯示", text)
        out = []
        limits.cmd_limits(w.cfg, w.runner(), out.append)
        full = "\n".join(out)
        self.assertIn("ann 3（profile）", full)
        self.assertIn("tree 的明確 owner 只用於顯示", full)
        rep = limits.report(w.cfg, w.runner())
        self.assertEqual(rep.as_json()["by_owner"], {"ann": 3})  # the json shape is untouched

    def test_no_note_when_nobody_is_an_owner(self):
        w = self.world(TREE)
        text = "\n".join(status_text(w))
        self.assertNotIn("owner 以 profile 推出", text)

    def test_the_info_card_gets_two_lines(self):
        w = self.world()
        link(w, "s1", "s0")
        rows = [status_row("s1", id=ids_of(w)["s1"])]
        info = gather_cards(w.cfg, cards_runner(w), rows)["s1"]
        self.assertEqual(info["tree"], {"owner": "ann", "owner_from": "profile", "parent": "s0"})
        lines = [str(x) for x in card_lines(w.cfg, rows[0], info, datetime.now(timezone.utc))]
        self.assertTrue(any("負責人" in x and "ann（profile）" in x for x in lines), lines)
        self.assertTrue(any("上級" in x and "s0" in x for x in lines), lines)

    def test_the_card_says_when_tree_json_cannot_be_read_or_is_from_a_later_version(self):
        for text, want in (("{oops", "讀不到上下級設定"), ('{"version": 9, "sessions": {}}', "tree.json 是較新版本寫的")):
            with self.subTest(text=text):
                w = self.world()
                w.cfg.state_dir.mkdir(parents=True, exist_ok=True)
                (w.cfg.state_dir / "tree.json").write_text(text)
                rows = [status_row("s1", id=ids_of(w)["s1"])]
                info = gather_cards(w.cfg, cards_runner(w), rows)["s1"]
                lines = [str(x) for x in card_lines(w.cfg, rows[0], info, datetime.now(timezone.utc))]
                self.assertTrue(any("⚠" in x and want in x for x in lines), lines)

    def test_a_healthy_card_has_no_warning_line(self):
        w = self.world()
        rows = [status_row("s1", id=ids_of(w)["s1"])]
        info = gather_cards(w.cfg, cards_runner(w), rows)["s1"]
        self.assertNotIn("tree_notice", info)
        self.assertFalse(any("⚠" in str(x) for x in card_lines(w.cfg, rows[0], info, datetime.now(timezone.utc))))

    def test_the_card_without_a_parent_says_so(self):
        w = self.world()
        info = gather_cards(w.cfg, cards_runner(w), [status_row("s0", id=ids_of(w)["s0"])])["s0"]
        lines = [str(x) for x in card_lines(w.cfg, status_row("s0"), info, datetime.now(timezone.utc))]
        self.assertTrue(any("上級" in x and "-" in x for x in lines), lines)


if __name__ == "__main__":
    unittest.main()
