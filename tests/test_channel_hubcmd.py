"""`sampan hub channel …` on the hub host."""
import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from sampan import cli
from sampan.send import Caller
from tests.hub_person import Device, enroll, person_hub


class HubChannelCommandTest(unittest.TestCase):
    def setUp(self):
        folder = Path(tempfile.mkdtemp())
        self.db = folder / "hub.db"
        hub, _, _ = person_hub(path=self.db)
        enroll(hub, Device("alice"), "alice")
        hub.close()
        self.charter = folder / "charter.txt"
        self.charter.write_text("be kind\n", encoding="utf-8")

    def run_cli(self, *argv, caller=None):
        out = io.StringIO()
        parser = cli.build_parser()
        args = parser.parse_args(["hub", "channel", *argv, "--db", str(self.db)])
        from sampan import hubcmd
        lines = []
        rc = hubcmd.cmd_channel(args, lines.append)
        out.write("\n".join(lines))
        return rc, out.getvalue()

    def test_create_add_pause_list(self):
        self.assertEqual(self.run_cli("create", "team", "--charter-file", str(self.charter))[0], 0)
        self.assertEqual(self.run_cli("add", "team", "alice")[0], 0)
        self.assertEqual(self.run_cli("pause", "team")[0], 0)
        rc, text = self.run_cli("list")
        self.assertEqual(rc, 0)
        self.assertIn("team（暫停中）", text)
        self.assertIn("@alice", text)
        self.assertEqual(self.run_cli("resume", "team")[0], 0)
        self.assertEqual(self.run_cli("remove", "team", "alice")[0], 0)

    def test_usage_and_refusals(self):
        for argv in ((), ("create",), ("add", "team"), ("pause", "team", "alice"), ("destroy", "team")):
            self.assertEqual(self.run_cli(*argv)[0], 2, argv)
        self.assertEqual(self.run_cli("add", "nochannel", "alice")[0], 2)

    def test_an_agent_may_only_list(self):
        from sampan import config
        cfg = config.bare_config(Path(tempfile.mkdtemp()) / "config.toml", state_dir=Path(tempfile.mkdtemp()))
        agent = Caller("proj-a", "main", "claude", "%1", id="x")
        for argv, refused in ((["create", "team"], True), (["add", "team", "alice"], True), (["list"], False)):
            args = cli.build_parser().parse_args(["hub", "channel", *argv, "--db", str(self.db)])
            with mock.patch("sampan.send.command_caller", return_value=agent), contextlib.redirect_stdout(io.StringIO()):
                rc = cli._cmd_hub(cfg, None, args)
            self.assertEqual(rc == 2, refused, argv)


if __name__ == "__main__":
    unittest.main()
