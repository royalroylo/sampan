"""`sampan hub channel show | charter | archive | list --all`: the terminal side of 0.34.1."""
import contextlib
import io
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from sampan import cli, hubcmd
from sampan import hubproto as hp
from sampan.send import Caller
from tests.hub_person import Device, enroll, person_hub


class Cmd(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.db = self.dir / "hub.db"
        hub, _, _ = person_hub(path=self.db)
        self.alice = enroll(hub, Device("alice"), "alice")
        hub.close()
        self.file = self.dir / "charter.txt"
        self.file.write_text("rule one\nrule two\n", encoding="utf-8")
        self.new = self.dir / "new.txt"
        self.new.write_text("fresh one\nfresh two\n", encoding="utf-8")
        self.run_cli("create", "team", "--charter-file", str(self.file))
        self.run_cli("add", "team", "alice")

    def run_cli(self, *argv):
        args = cli.build_parser().parse_args(["hub", "channel", *argv, "--db", str(self.db)])
        lines = []
        return hubcmd.cmd_channel(args, lines.append), "\n".join(lines)

    def charter_text(self):
        return self.run_cli("show", "team")[1]


class CharterCommandTest(Cmd):
    def test_it_changes_and_tells_the_administrator_what_to_do_next(self):
        rc, text = self.run_cli("charter", "team", "--charter-file", str(self.new))
        self.assertEqual(rc, 0)
        self.assertIn("重新同意", text)
        self.assertIn("重新執行 sampan channel join team", text)
        self.assertIn("fresh one", self.charter_text())

    def test_no_reconsent_says_so(self):
        rc, text = self.run_cli("charter", "team", "--charter-file", str(self.new), "--no-reconsent")
        self.assertEqual(rc, 0)
        self.assertIn("成員不會重新同意", text)

    def test_the_same_text(self):
        rc, text = self.run_cli("charter", "team", "--charter-file", str(self.file))
        self.assertEqual((rc, "公約沒有變" in text), (0, True))

    def test_files_that_are_refused(self):
        big, bad, cut, empty = (self.dir / n for n in ("big", "bad", "cut", "empty"))
        big.write_bytes(b"x" * (hp.NOTICE_MAX + 1))
        bad.write_bytes(b"\xff\xfe")
        cut.write_bytes("好".encode()[:2])
        empty.write_bytes(b"")
        for path in (big, bad, cut, empty, self.dir / "missing"):
            rc, text = self.run_cli("charter", "team", "--charter-file", str(path))
            self.assertEqual(rc, 2, path.name)
            self.assertIn("❌", text)
        self.assertIn("超過", self.run_cli("charter", "team", "--charter-file", str(big))[1])  # says too big, not "unreadable"
        self.assertIn("UTF-8", self.run_cli("charter", "team", "--charter-file", str(cut))[1])
        self.assertIn("rule one", self.charter_text())

    def test_the_options_belong_to_their_commands(self):
        for argv in (("charter", "team"), ("show", "team", "--charter-file", str(self.new)), ("add", "team", "alice", "--no-reconsent"),
                     ("charter", "team", "--charter-file", str(self.new), "--all"), ("list", "--no-reconsent"), ("archive", "team", "--all"),
                     ("show", "team", "--all"), ("pause", "team", "--charter-file", str(self.new))):
            self.assertEqual(self.run_cli(*argv)[0], 2, argv)
        self.assertIn("rule one", self.charter_text())

    def test_a_channel_that_is_not_there(self):
        rc, text = self.run_cli("charter", "nope", "--charter-file", str(self.new))
        self.assertEqual(rc, 2)


class ShowListArchiveTest(Cmd):
    def test_show_prints_each_line_and_says_none_for_an_empty_charter(self):
        text = self.charter_text()
        self.assertIn("\n  rule one\n  rule two\n", text)
        self.assertIn("@alice", text)
        self.run_cli("create", "bare")
        self.assertIn("公約：（無）", self.run_cli("show", "bare")[1])

    def test_a_channel_made_without_a_charter_stores_text_and_the_members_list_works(self):
        """From the CLI, no --charter-file: the charter is "" (text), not b"" (a BLOB that is not JSON and breaks every
        member's list)."""
        import json

        from sampan.hub.core import HubCore
        self.assertEqual(self.run_cli("create", "bare")[0], 0)
        self.run_cli("add", "bare", "alice")
        empty = self.dir / "empty.txt"
        empty.write_bytes(b"")
        self.assertEqual(self.run_cli("create", "bare2", "--charter-file", str(empty))[0], 0)
        self.run_cli("add", "bare2", "alice")
        hub = HubCore(self.db)
        try:
            kinds = {r[0]: r[1] for r in hub.db.execute("SELECT name, typeof(charter) FROM channels WHERE name LIKE 'bare%'")}
            self.assertEqual(kinds, {"bare": "text", "bare2": "text"})
            channels = hub.directory(self.alice.who())["channels"]
            self.assertEqual({c["name"]: c["charter"] for c in channels if c["name"].startswith("bare")}, {"bare": "", "bare2": ""})
            json.dumps(channels)  # what the member's /v1/peers answers
        finally:
            hub.close()
        self.assertIn("公約：（無）", self.run_cli("show", "bare")[1])
        self.assertIn("公約：（無）", self.run_cli("show", "bare2")[1])

    def test_show_does_not_run_a_terminal_code_in_an_old_charter(self):
        con = sqlite3.connect(self.db)
        con.execute("UPDATE channels SET charter=? WHERE name='team'", ("ok\n\x1b[2Jbad",))
        con.commit()
        con.close()
        text = self.charter_text()
        self.assertNotIn("\x1b", text)
        self.assertIn("ok", text)

    def test_show_does_not_write(self):
        before = self.db.read_bytes()
        self.run_cli("show", "team")
        self.run_cli("list")
        self.assertEqual(self.db.read_bytes(), before)

    def test_show_an_unknown_name_lists_the_channels(self):
        rc, text = self.run_cli("show", "nope")
        self.assertEqual(rc, 2)
        self.assertIn("沒有這個頻道", text)
        self.assertIn("team", text)

    def test_archive_and_list(self):
        rc, text = self.run_cli("archive", "team")
        self.assertEqual(rc, 0)
        self.assertIn("已封存", text)
        self.assertIn("排隊", text)
        self.assertNotIn("team", self.run_cli("list")[1])
        self.assertIn("team（已封存）", self.run_cli("list", "--all")[1])
        self.assertIn("已封存", self.run_cli("show", "team")[1])
        self.assertIn("rule one", self.run_cli("show", "team")[1])
        rc, text = self.run_cli("archive", "team")  # again: not an error
        self.assertEqual((rc, "已經封存" in text), (0, True))
        for argv in (("add", "team", "alice"), ("resume", "team"), ("pause", "team"), ("remove", "team", "alice"),
                     ("charter", "team", "--charter-file", str(self.new)), ("create", "team")):
            rc, text = self.run_cli(*argv)
            self.assertEqual(rc, 2, argv)
        self.assertIn("已封存", self.run_cli("add", "team", "alice")[1])

    def test_usage_has_the_new_words(self):
        for word in ("show", "charter", "archive", "--all", "--no-reconsent"):
            self.assertIn(word, self.run_cli()[1])

    def test_an_agent_may_only_read(self):
        from sampan import config
        cfg = config.bare_config(Path(tempfile.mkdtemp()) / "config.toml", state_dir=Path(tempfile.mkdtemp()))
        agent = Caller("proj-a", "main", "claude", "%1", id="x")
        for argv, refused in ((["charter", "team", "--charter-file", str(self.new)], True), (["archive", "team"], True),
                              (["show", "team"], False), (["list", "--all"], False)):
            args = cli.build_parser().parse_args(["hub", "channel", *argv, "--db", str(self.db)])
            with mock.patch("sampan.send.command_caller", return_value=agent), contextlib.redirect_stdout(io.StringIO()):
                rc = cli._cmd_hub(cfg, None, args)
            self.assertEqual(rc == 2, refused, argv)


if __name__ == "__main__":
    unittest.main()
