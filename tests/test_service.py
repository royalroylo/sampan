"""sampan connect install / uninstall, connect --service and hub install --print: what is written, what is run, who may."""
import io
import os
import plistlib
import stat
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from sampan import cli, hubcmd, service
from sampan.send import AGENT_REFUSED, TERMINAL, Caller
from tests.fakes import FakeRunner, cp
from tests.helpers import make_env, no_systemd

SAMPAN = "/opt/tools/bin/sampan"
SECRETS = ("client_secret", "access_client_secret", "owner.key", "SECRET-VALUE-9f3")


class PlanTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.home, self.state = self.tmp / "home", self.tmp / "state"
        self.home.mkdir()

    def plan(self, platform, env=None):
        return service.plan(platform, self.home, self.state, SAMPAN, uid=501, env=env)

    def test_the_launch_agent_keeps_connect_running_with_a_path_and_no_credentials(self):
        pl = self.plan("darwin", {"SAMPAN_CONFIG": "/c/config.toml", "SAMPAN_STATE_DIR": "/c/state", "CLIENT_SECRET": "x"})
        data = plistlib.loads(pl.text.encode())
        self.assertEqual(pl.path, self.home / "Library" / "LaunchAgents" / f"{service.LABEL}.plist")
        self.assertEqual(data["ProgramArguments"], [SAMPAN, "connect", "--service"])
        self.assertTrue(data["KeepAlive"] and data["RunAtLoad"])
        self.assertEqual(data["ThrottleInterval"], service.THROTTLE)
        env = data["EnvironmentVariables"]
        self.assertEqual(set(env), {"PATH", "LANG", "LC_CTYPE", "SAMPAN_CONFIG", "SAMPAN_STATE_DIR"})  # nothing else gets through
        self.assertIn("/opt/homebrew/bin", env["PATH"])  # tmux has to be found
        for word in SECRETS:
            self.assertNotIn(word, pl.text)
        self.assertEqual(data["StandardOutPath"], str(self.state / "connect.out.log"))

    def test_the_systemd_unit_restarts_on_failure_and_holds_no_credentials(self):
        pl = self.plan("linux", {"SAMPAN_STATE_DIR": "/c/state dir"})
        self.assertEqual(pl.path, self.home / ".config" / "systemd" / "user" / "sampan-connect.service")
        lines = pl.text.splitlines()
        self.assertIn(f"ExecStart={SAMPAN} connect --service", lines)
        self.assertIn("Restart=on-failure", lines)
        self.assertIn(f"RestartSec={service.THROTTLE}", lines)
        self.assertIn("UMask=0077", lines)
        self.assertIn("WantedBy=default.target", lines)
        self.assertTrue(any(ln.startswith("Environment=") and "LANG=" in ln for ln in lines))
        self.assertTrue(any("'SAMPAN_STATE_DIR=/c/state dir'" in ln for ln in lines))  # a space is quoted
        self.assertIn(f"StandardOutput=append:{self.state / 'connect.out.log'}", lines)
        for word in SECRETS:
            self.assertNotIn(word, pl.text)

    def test_the_commands_and_the_notes(self):
        mac, lin = self.plan("darwin"), self.plan("linux")
        self.assertEqual(mac.install_cmds[-1], ["launchctl", "bootstrap", "gui/501", str(mac.path)])
        self.assertEqual(mac.install_cmds[0][:2], ["launchctl", "bootout"])
        self.assertEqual(lin.install_cmds[-1], ["systemctl", "--user", "enable", "--now", service.UNIT])
        self.assertTrue(any("登入" in n for n in mac.notes))
        self.assertTrue(any("enable-linger" in n for n in lin.notes))

    def test_the_hub_host_plist_runs_serve_as_the_hubs_own_user_with_no_credentials(self):
        data = plistlib.loads(service.hub_plist_text(SAMPAN, "/srv/hub", "hubuser", "127.0.0.1:8787", ["--clients-file", "/srv/hub/clients"]).encode())
        self.assertEqual(data["UserName"], "hubuser")
        self.assertEqual(data["ProgramArguments"], [SAMPAN, "hub", "serve", "--listen", "127.0.0.1:8787", "--clients-file", "/srv/hub/clients"])
        self.assertTrue(data["KeepAlive"])
        self.assertEqual(data["Umask"], 0o077)
        self.assertEqual(set(data["EnvironmentVariables"]), {"PATH", "LANG"})


class InstallTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.home, self.state = self.tmp / "home", self.tmp / "state"
        self.home.mkdir()
        old = os.umask(0o022)  # a loose umask: the logs must still end up private
        self.addCleanup(os.umask, old)

    def test_install_creates_private_logs_writes_the_file_then_runs_the_commands_in_order(self):
        pl = service.plan("darwin", self.home, self.state, SAMPAN, uid=501)
        run = FakeRunner(strict=True).on(["launchctl"], cp(0))
        ok, why = service.install(run, pl, self.state)
        self.assertEqual((ok, why), (True, ""))
        for log in pl.logs:
            self.assertEqual(stat.S_IMODE(log.stat().st_mode), 0o600)
        self.assertEqual(plistlib.loads(pl.path.read_bytes())["Label"], service.LABEL)
        self.assertEqual([c["args"][1] for c in run.calls], ["bootout", "bootstrap"])

    def test_a_failing_bootout_is_harmless_but_a_failing_bootstrap_is_reported(self):
        pl = service.plan("darwin", self.home, self.state, SAMPAN, uid=501)
        run = FakeRunner(strict=True).on(["launchctl", "bootout"], cp(3)).on(["launchctl", "bootstrap"], cp(5, "", "no such domain"))
        ok, why = service.install(run, pl, self.state)
        self.assertFalse(ok)
        self.assertIn("bootstrap", why)
        self.assertIn("no such domain", why)

    def test_installing_twice_is_the_same_as_once(self):
        pl = service.plan("linux", self.home, self.state, SAMPAN)
        run = FakeRunner(strict=True).on(["systemctl"], cp(0))
        service.install(run, pl, self.state)
        first = pl.path.read_text()
        service.install(run, pl, self.state)
        self.assertEqual(pl.path.read_text(), first)

    def test_uninstall_stops_and_removes_only_the_service_file(self):
        pl = service.plan("linux", self.home, self.state, SAMPAN)
        run = FakeRunner(strict=True).on(["systemctl"], cp(0))
        service.install(run, pl, self.state)
        keep = [self.state / "remote.db", self.state / "actions.log"]
        for p in keep:
            p.write_text("keep")
        existed, failed = service.uninstall(run, pl)
        self.assertEqual((existed, failed), (True, []))
        self.assertFalse(pl.path.exists())
        self.assertTrue(all(p.exists() for p in keep) and all(p.exists() for p in pl.logs))
        self.assertEqual(service.uninstall(run, pl)[0], False)  # nothing there the second time

    def test_systemd_problem_says_why_when_there_is_no_systemd(self):
        d = Path(tempfile.mkdtemp())
        self.assertIn("wsl.exe --shutdown", service.systemd_problem(FakeRunner(strict=True), root=str(d / "missing")))
        run = FakeRunner(strict=True).on(["systemctl", "--user", "show-environment"], cp(1))
        self.assertIn("systemctl --user", service.systemd_problem(run, root=str(d)))
        run = FakeRunner(strict=True).on(["systemctl", "--user", "show-environment"], cp(0))
        self.assertIsNone(service.systemd_problem(run, root=str(d)))

    def test_check_tells_what_is_there(self):
        env = {"SAMPAN_STATE_DIR": str(self.state)}
        pl = service.plan("darwin", self.home, self.state, SAMPAN, uid=501, env=env)
        run = FakeRunner(strict=True).on(["launchctl"], cp(0))
        self.assertEqual(service.check("darwin", self.home, self.state, SAMPAN, run, uid=501, env=env), ("missing", None))
        service.install(run, pl, self.state)
        self.assertEqual(service.check("darwin", self.home, self.state, SAMPAN, run, uid=501, env=env)[0], "ok")
        self.assertEqual(service.check("darwin", self.home, self.state, "/other/sampan", run, uid=501, env=env)[0], "wrong")
        self.assertEqual(service.check("darwin", self.home, self.state, SAMPAN, run, uid=501, env={"SAMPAN_STATE_DIR": "/elsewhere"})[0], "env")
        not_loaded = FakeRunner(strict=True).on(["launchctl", "print"], cp(113))
        self.assertEqual(service.check("darwin", self.home, self.state, SAMPAN, not_loaded, uid=501, env=env)[0], "not_running")
        pl.path.write_text("not a plist")
        self.assertEqual(service.check("darwin", self.home, self.state, SAMPAN, run, uid=501, env=env)[0], "unreadable")

    def test_a_systemd_unit_that_points_at_another_state_folder_is_not_ok(self):
        pl = service.plan("linux", self.home, self.state, SAMPAN, env={"SAMPAN_STATE_DIR": str(self.state)})
        run = FakeRunner(strict=True).on(["systemctl"], cp(0))
        service.install(run, pl, self.state)
        self.assertEqual(service.check("linux", self.home, self.state, SAMPAN, run, env={"SAMPAN_STATE_DIR": str(self.state)})[0], "ok")
        self.assertEqual(service.check("linux", self.home, self.state, SAMPAN, run, env={"SAMPAN_STATE_DIR": "/elsewhere"})[0], "env")

    def test_check_for_a_systemd_unit(self):
        pl = service.plan("linux", self.home, self.state, SAMPAN)
        run = FakeRunner(strict=True).on(["systemctl"], cp(0))
        service.install(run, pl, self.state)
        self.assertEqual(service.check("linux", self.home, self.state, SAMPAN, run)[0], "ok")
        self.assertEqual(service.check("linux", self.home, self.state, "/other/sampan", run)[0], "wrong")
        inactive = FakeRunner(strict=True).on(["systemctl", "--user", "is-active"], cp(3))
        self.assertEqual(service.check("linux", self.home, self.state, SAMPAN, inactive)[0], "not_running")


class CommandTest(unittest.TestCase):
    def setUp(self):
        self.cfg = make_env(Path(tempfile.mkdtemp()))
        self.cfg.state_dir.mkdir(parents=True, exist_ok=True)
        self.out = []
        p = mock.patch("sampan.doctor.current_sampan", return_value=SAMPAN)
        p.start()
        self.addCleanup(p.stop)

    def run_cmd(self, action, run=None, **kw):
        self.out.clear()
        return hubcmd.cmd_service(self.cfg, run or FakeRunner(strict=True), self.out.append, action, platform="darwin", **kw)

    def test_print_shows_the_file_and_the_commands_and_touches_nothing(self):
        run = FakeRunner(strict=True)  # strict: any command at all would raise
        self.assertEqual(self.run_cmd("install", run, print_only=True), 0)
        text = "\n".join(self.out)
        self.assertIn("connect", text)
        self.assertIn("--service", text)
        self.assertIn("launchctl bootstrap", text)
        self.assertEqual(run.calls, [])
        self.assertFalse((self.cfg.home / "Library").exists())
        self.assertFalse((self.cfg.state_dir / "connect.out.log").exists())

    def test_without_a_terminal_and_without_yes_nothing_is_written(self):
        self.assertEqual(self.run_cmd("install", stdin_tty=False), 2)
        self.assertIn("終端機", "\n".join(self.out))
        self.assertFalse((self.cfg.home / "Library").exists())

    def test_yes_installs_and_warns_about_a_missing_key_and_credentials(self):
        run = FakeRunner(strict=True).on(["launchctl"], cp(0))
        self.assertEqual(self.run_cmd("install", run, yes=True), 0)
        text = "\n".join(self.out)
        self.assertIn("還沒有 owner key", text)
        self.assertIn("還沒有 credentials", text)
        self.assertTrue((self.cfg.home / "Library" / "LaunchAgents" / f"{service.LABEL}.plist").exists())
        self.assertIn("connect install", (self.cfg.state_dir / "actions.log").read_text())

    def test_uninstall_when_nothing_was_installed_says_so(self):
        run = FakeRunner(strict=True).on(["launchctl"], cp(0))
        self.assertEqual(self.run_cmd("uninstall", run, yes=True), 0)
        self.assertIn("沒有安裝過", "\n".join(self.out))

    def test_print_on_linux_does_not_ask_systemctl_and_install_still_does(self):
        for print_only, asked in ((True, 0), (False, 1)):
            with mock.patch("sampan.service.systemd_problem", return_value="沒有在跑 systemd") as probe:
                out = []
                rc = hubcmd.cmd_service(self.cfg, FakeRunner(strict=True), out.append, "install", platform="linux",
                                        print_only=print_only, yes=True)
            self.assertEqual(probe.call_count, asked, print_only)
            self.assertEqual(rc, 0 if print_only else 2)
            if print_only:
                self.assertIn("systemctl --user", "\n".join(out))
                self.assertNotIn("沒有在跑 systemd", "\n".join(out))

    def test_a_linux_box_without_systemd_gets_the_reason_and_nothing_is_written(self):
        run = FakeRunner(strict=True)
        with mock.patch("sampan.service.systemd_problem", return_value="沒有在跑 systemd"):
            out = []
            rc = hubcmd.cmd_service(self.cfg, run, out.append, "install", platform="linux", yes=True)
        self.assertEqual(rc, 2)
        self.assertIn("沒有在跑 systemd", "\n".join(out))
        self.assertFalse((self.cfg.home / ".config").exists())

    def test_hub_install_passes_the_database_and_takes_a_bracketed_loopback(self):
        args = SimpleNamespace(print_only=True, user="hubuser", listen="[::1]:8787", issuer="https://idp.example.com", audience="hub",
                               jwks_url="https://idp.example.com/certs", clients_file=None, db="/srv/hub/hub.db")
        out = []
        self.assertEqual(hubcmd.cmd_hub_install(self.cfg, args, out.append), 0)
        text = "\n".join(out)
        self.assertIn("<string>--db</string>", text)
        self.assertIn("<string>/srv/hub/hub.db</string>", text)

    def test_hub_install_prints_a_launch_daemon_and_refuses_without_print_or_user(self):
        args = SimpleNamespace(print_only=True, user="hubuser", listen=None, issuer="https://idp.example.com", audience="sampan-hub",
                               jwks_url="https://idp.example.com/certs", clients_file="/srv/hub/clients", db=None)
        out = []
        self.assertEqual(hubcmd.cmd_hub_install(self.cfg, args, out.append), 0)
        text = "\n".join(out)
        self.assertIn("<key>UserName</key>", text)
        self.assertIn("--clients-file", text)
        self.assertIn("NOPASSWD", text)
        for flags in ({"print_only": False}, {"user": None}, {"user": "a b"}, {"listen": "0.0.0.0:8787"}):
            bad, out = SimpleNamespace(**{**vars(args), **flags}), []
            self.assertEqual(hubcmd.cmd_hub_install(self.cfg, bad, out.append), 2, flags)

    def test_hub_install_without_issuer_audience_or_jwks_url_prints_no_plist(self):
        args = SimpleNamespace(print_only=True, user="hubuser", listen=None, issuer="https://idp.example.com", audience="hub",
                               jwks_url="https://idp.example.com/certs", clients_file=None, db=None)
        for flag, key in (("--issuer", "issuer"), ("--audience", "audience"), ("--jwks-url", "jwks_url")):
            bad, out = SimpleNamespace(**{**vars(args), key: None}), []
            self.assertEqual(hubcmd.cmd_hub_install(self.cfg, bad, out.append), 2, key)
            self.assertIn(flag, "\n".join(out))
            self.assertNotIn("<plist", "\n".join(out))
        both = SimpleNamespace(**{**vars(args), "issuer": None, "audience": None})
        out = []
        self.assertEqual(hubcmd.cmd_hub_install(self.cfg, both, out.append), 2)
        self.assertIn("--issuer", "\n".join(out))
        self.assertIn("--audience", "\n".join(out))

    def test_the_hub_plist_path_is_the_system_paths_only(self):
        import plistlib
        out = []
        args = SimpleNamespace(print_only=True, user="hubuser", listen=None, issuer="https://idp.example.com", audience="hub",
                               jwks_url="https://idp.example.com/certs", clients_file=None, db=None)
        self.assertEqual(hubcmd.cmd_hub_install(self.cfg, args, out.append), 0)
        text = "\n".join(out)
        plist = plistlib.loads(text[:text.index("</plist>") + len("</plist>")].encode())
        path = plist["EnvironmentVariables"]["PATH"]
        self.assertNotIn("/opt/homebrew", path)
        self.assertNotIn("/usr/local", path)
        self.assertEqual(path.split(":"), ["/usr/bin", "/bin", "/usr/sbin", "/sbin"])


class CliGuardTest(unittest.TestCase):
    def setUp(self):
        no_systemd(self)  # `connect install --print` on Linux asks whether systemd is usable
        self.cfg = make_env(Path(tempfile.mkdtemp()))
        p = mock.patch("sampan.cli.load_config", return_value=self.cfg)
        p.start()
        self.addCleanup(p.stop)

    def run_cli(self, argv, caller):
        buf = io.StringIO()
        with redirect_stdout(buf), mock.patch("sampan.send.command_caller", return_value=caller), \
                mock.patch("sampan.hubcmd.cmd_connect", return_value=0) as daemon, mock.patch("sampan.doctor.current_sampan", return_value=SAMPAN):
            rc = cli.main(argv)
        return rc, buf.getvalue(), daemon

    def test_an_agent_cannot_install_or_uninstall_but_may_print(self):
        agent = Caller("a", "alice", "claude", "%1")
        for argv in (["connect", "install"], ["connect", "uninstall"], ["hub", "install"]):
            rc, text, _ = self.run_cli(argv, agent)
            self.assertEqual(rc, 2, argv)
            self.assertIn(AGENT_REFUSED, text, argv)  # the gate refused it, not some other exit 2 (no systemd, no --print)
        rc, text, _ = self.run_cli(["connect", "install", "--print"], agent)
        self.assertEqual(rc, 0)
        rc, text, _ = self.run_cli(["hub", "install", "--print", "--user", "hubuser", "--issuer", "https://idp.example.com",
                                     "--audience", "hub", "--jwks-url", "https://idp.example.com/certs"], agent)
        self.assertEqual(rc, 0)
        self.assertFalse((self.cfg.home / "Library").exists())

    def run_service(self, lookup):
        buf = io.StringIO()
        with redirect_stdout(buf), mock.patch("sampan.send.lookup_caller", **lookup), \
                mock.patch("sampan.hubcmd.cmd_connect", return_value=0) as daemon:
            rc = cli.main(["connect", "--service"])
        return rc, daemon

    def test_service_starts_the_daemon_when_nobody_can_tell_who_runs_it(self):
        from sampan.send import CallerUnsure
        rc, daemon = self.run_service({"side_effect": CallerUnsure("讀不到行程表", "")})  # ps unreadable: a restart must not be refused
        self.assertEqual(rc, 0)
        daemon.assert_called_once()
        rc, daemon = self.run_service({"return_value": TERMINAL})
        self.assertEqual(rc, 0)
        daemon.assert_called_once()

    def test_service_is_no_way_round_the_gate_for_an_agent_the_lookup_finds(self):
        for found in (Caller("a", "alice", "claude", "%1"), Caller(None, "", "claude", None, kind="unregistered")):
            rc, daemon = self.run_service({"return_value": found})
            self.assertEqual(rc, 2)
            daemon.assert_not_called()

    def test_service_refuses_an_agent_that_was_found_even_when_its_pane_could_not_be_read(self):
        from sampan.send import CallerUnsure
        rc, daemon = self.run_service({"side_effect": CallerUnsure("讀不到 tmux", "claude")})
        self.assertEqual(rc, 2)
        daemon.assert_not_called()

    def test_without_service_an_unsure_caller_is_still_refused(self):
        unsure = Caller(None, "", "", None, kind="unregistered")
        rc, text, daemon = self.run_cli(["connect"], unsure)
        self.assertEqual(rc, 2)
        daemon.assert_not_called()

    def test_service_cannot_be_mixed_with_another_action(self):
        for extra in (["install"], ["keygen"], ["--once"], ["--print"]):
            rc, text, daemon = self.run_cli(["connect", "--service", *extra], TERMINAL)
            self.assertEqual(rc, 2, extra)
            daemon.assert_not_called()


if __name__ == "__main__":
    unittest.main()
