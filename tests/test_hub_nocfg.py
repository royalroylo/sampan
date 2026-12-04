"""A hub host is the deployer's machine: it never ran `sampan init`, so the commands that run there must not need a config file (0.31.1)."""
import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from sampan import cli
from sampan.send import TERMINAL

NOCFG = "找不到設定檔"
INSTALL = ["hub", "install", "--print", "--user", "hubu", "--issuer", "https://id.example.com", "--audience", "sampan-hub",
           "--jwks-url", "https://id.example.com/jwks", "--socket"]


class NoConfig(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        env = {"HOME": str(self.home), "SAMPAN_CONFIG": str(self.home / ".config" / "sampan" / "config.toml"),
               "SAMPAN_STATE_DIR": str(self.home / ".local" / "state" / "sampan")}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        q = mock.patch("sampan.send.command_caller", return_value=TERMINAL)
        q.start()
        self.addCleanup(q.stop)
        q = mock.patch("sampan.send.lookup_caller", return_value=TERMINAL)  # what `hub serve` asks (never the real process table)
        q.start()
        self.addCleanup(q.stop)

    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = cli.main(argv)
        return rc, out.getvalue() + err.getvalue()

    def test_install_print_works_without_a_config_and_prints_the_plist(self):
        rc, text = self.run_cli(INSTALL)
        self.assertEqual(rc, 0, text)
        self.assertNotIn(NOCFG, text)
        self.assertIn("<plist", text)
        self.assertIn("unix:", text)
        self.assertIn("/.local/bin/sampan", text)

    def test_install_print_is_the_same_with_a_config(self):
        _, bare = self.run_cli(INSTALL)
        cfg = Path(os.environ["SAMPAN_CONFIG"])
        cfg.parent.mkdir(parents=True)
        cfg.write_text('version = 1\n[profiles.work]\nconfig_dir = "~/.claude"\ndefault = true\n')
        rc, with_cfg = self.run_cli(INSTALL)
        self.assertEqual(rc, 0, with_cfg)
        self.assertEqual(bare, with_cfg)

    def test_the_other_hub_host_commands_do_not_ask_for_a_config(self):
        db = str(self.home / "hub.db")
        for argv in (["hub", "machines", "--db", db], ["hub", "audit", "--db", db], ["hub", "status", "--host", "--db", db],
                     ["hub", "approve", "laptop", "--code", "123456", "--db", db], ["hub", "revoke", "laptop", "--db", db],
                     ["hub", "serve", "--db", db]):
            rc, text = self.run_cli(argv)
            self.assertEqual(rc, 2, argv)
            self.assertNotIn(NOCFG, text, argv)
            self.assertNotIn("sampan init", text, argv)
            self.assertFalse((self.home / "hub.db").exists(), argv)
        rc, text = self.run_cli(["hub", "machines", "--db", db])
        self.assertIn("找不到 hub 資料庫", text)  # its own message

    def test_hub_status_host_without_a_database_says_so_not_the_config(self):
        rc, text = self.run_cli(["hub", "status", "--host", "--listen", f"unix:{self.home / 'hub.sock'}"])
        self.assertEqual(rc, 2)
        self.assertIn("找不到 hub 資料庫", text)

    def test_install_without_print_reaches_its_own_refusal(self):
        rc, text = self.run_cli(["hub", "install", "--user", "hubu"])
        self.assertEqual(rc, 2)
        self.assertIn("只印不寫", text)

    def test_serve_with_an_unreadable_process_table_is_not_refused(self):
        from sampan.send import CallerUnsure
        with mock.patch("sampan.send.lookup_caller", side_effect=CallerUnsure("讀不到行程表", "")):
            with mock.patch("os.getppid", return_value=1):  # started by the service manager
                rc, text = self.run_cli(["hub", "serve"])
            self.assertNotIn("MCP", text)  # not the agent refusal: serve's own missing-option message
            self.assertIn("--issuer", text)
            with mock.patch("os.getppid", return_value=4242):  # started from a shell: no benefit of the doubt
                rc, text = self.run_cli(["hub", "serve"])
            self.assertEqual(rc, 2)
            self.assertNotIn("--issuer", text)
        with mock.patch("sampan.send.lookup_caller", side_effect=CallerUnsure("讀不到 tmux", "claude")), \
                mock.patch("os.getppid", return_value=1):  # an agent that was found is refused whoever the parent is
            rc, text = self.run_cli(["hub", "serve"])
        self.assertEqual(rc, 2)
        self.assertNotIn("--issuer", text)

    def test_serve_reaches_its_own_checks(self):
        rc, text = self.run_cli(["hub", "serve"])  # no issuer: serve's own refusal, not the missing config
        self.assertEqual(rc, 2)
        self.assertIn("--issuer", text)
        self.assertNotIn(NOCFG, text)

    def test_nothing_is_created_for_these_commands(self):
        self.run_cli(INSTALL)
        self.assertFalse((self.home / ".config").exists())
        self.assertFalse((self.home / ".local" / "state" / "sampan" / "registry.json").exists())

    def test_every_other_command_still_needs_the_config(self):
        for argv in (["status"], ["hub", "peers"], ["hub", "publish", "x"], ["hub", "status"], ["connect", "status"],
                     ["doctor"], ["limits"], ["send", "a", "b"]):
            rc, text = self.run_cli(argv)
            self.assertEqual(rc, 2, argv)
            self.assertIn(NOCFG, text, argv)

    def test_a_broken_config_is_still_reported_for_them(self):
        cfg = Path(os.environ["SAMPAN_CONFIG"])
        cfg.parent.mkdir(parents=True)
        cfg.write_text("version = 7\n")
        rc, text = self.run_cli(["hub", "machines"])
        self.assertEqual(rc, 2)
        self.assertIn("version", text)

    def test_the_agent_gate_stays_on_without_a_config(self):
        from sampan.send import Caller
        agent = Caller("a", "alice", "claude", "%1")
        from sampan.send import AGENT_REFUSED
        with mock.patch("sampan.send.command_caller", return_value=agent), mock.patch("sampan.send.lookup_caller", return_value=agent):
            for argv in (["hub", "serve", "--dev"], ["hub", "approve", "laptop"], ["hub", "revoke", "laptop"]):
                rc, text = self.run_cli(argv)
                self.assertEqual(rc, 2, argv)
                self.assertIn(AGENT_REFUSED, text, argv)
            # printing is not an action
            self.assertEqual(self.run_cli(INSTALL)[0], 0)


if __name__ == "__main__":
    unittest.main()
