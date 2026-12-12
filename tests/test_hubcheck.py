"""doctor and `hub status` checks of the hub's operating side: each one good and bad, and the three ways of saying "could
not tell" (never a pass)."""
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from sampan import doctor, hubcheck, remote, service
from sampan.connect import write_key
from tests.fakes import FakeRunner, cp
from tests.helpers import make_env, no_systemd

NOW = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
SAMPAN = "/opt/tools/bin/sampan"


def titles(checks, level=None):
    return [c[1] for c in checks if level is None or c[0] == level]


def levels(checks):
    return {c[0] for c in checks}


class ClientTest(unittest.TestCase):
    def setUp(self):
        no_systemd(self)  # the same answer on every host
        stale = mock.patch("sampan.service.stale_daemons", return_value=[])  # the daemon's age has its own tests
        self.stale = stale.start()
        self.addCleanup(stale.stop)
        self.cfg = make_env(Path(tempfile.mkdtemp()))
        self.state = Path(self.cfg.state_dir)
        self.state.mkdir(parents=True, exist_ok=True)
        os.chmod(self.state, 0o700)
        self.hub = remote.hub_dir(self.cfg)
        self.hub.mkdir(parents=True, exist_ok=True)
        os.chmod(self.hub, 0o700)
        write_key(remote.key_path(self.cfg))
        creds = remote.credentials_path(self.cfg)
        creds.write_text('hub_url = "https://hub.example.com"\n')
        os.chmod(creds, 0o600)

    def checks(self, run=None, platform="linux", **kw):
        return hubcheck.client_checks(self.cfg, run or FakeRunner(strict=True), now=NOW, platform=platform, sampan_path=SAMPAN, **kw)

    def put(self, **state):
        store = remote.open_store(self.cfg)
        for k, v in state.items():
            store.put(k, v)
        store.close()
        os.chmod(self.state / "remote.db", 0o600)

    def test_a_machine_with_nothing_to_do_with_a_hub_is_left_alone(self):
        empty = make_env(Path(tempfile.mkdtemp()))
        self.assertFalse(hubcheck.uses_hub(empty))
        self.assertEqual(doctor._hub(empty, FakeRunner(strict=True), NOW, "linux", SAMPAN), [])
        self.assertTrue(hubcheck.uses_hub(self.cfg))
        self.assertTrue(doctor._hub(self.cfg, FakeRunner(strict=True), NOW, "linux", SAMPAN))

    def test_files_that_are_private_pass_and_each_loose_one_fails(self):
        self.assertIn("hub 的憑證、金鑰、資料庫與日誌檔權限正確（檔 600、資料夾 700）", titles(self.checks(), "ok"))
        for path, mode in ((remote.key_path(self.cfg), 0o640), (remote.credentials_path(self.cfg), 0o644)):
            os.chmod(path, mode)
            bad = titles(self.checks(), "fail")
            self.assertTrue(any(str(path) in t for t in bad), path)
            os.chmod(path, 0o600)
        os.chmod(self.hub, 0o755)
        self.assertTrue(any(str(self.hub) in t for t in titles(self.checks(), "fail")))

    def test_the_log_files_a_service_manager_opens_are_checked_too(self):
        log = self.state / service.LOG_NAMES[0]
        log.write_text("")
        os.chmod(log, 0o644)
        self.assertTrue(any(service.LOG_NAMES[0] in t for t in titles(self.checks(), "fail")))

    def test_a_missing_key_or_credentials_is_a_warning_that_says_where(self):
        remote.key_path(self.cfg).unlink()
        warn = titles(self.checks(), "warn")
        self.assertTrue(any("沒有 owner key" in t and "owner.key" in t for t in warn))

    def test_backups_on_macos_included_excluded_and_could_not_tell(self):
        def run(out, rc=0):
            return FakeRunner(strict=True).on(["tmutil", "isexcluded"], cp(rc, out)).on(["launchctl"], cp(0))
        self.put(machine_state="active")
        ok = self.checks(run("[Excluded]  /x"), platform="darwin")
        self.assertIn("hub 資料夾 已排除在 Time Machine 之外", titles(ok, "ok"))
        bad = self.checks(run("[Included]  /x"), platform="darwin")
        self.assertTrue(any("沒有排除" in t for t in titles(bad, "warn")))
        unknown = self.checks(run("tmutil: permission denied", 1), platform="darwin")
        self.assertTrue(any("無法判斷" in t and "備份排除" in t for t in titles(unknown, "info")))
        self.assertFalse(any("Time Machine" in t for t in titles(unknown, "ok")))  # not knowing is not passing

    def test_backups_on_another_system_say_not_applicable_and_a_synced_folder_warns(self):
        self.assertTrue(any("不適用" in t for t in titles(self.checks(), "info")))
        self.assertTrue(any("未偵測到" in t for t in titles(self.checks(), "info")))  # a guess from the path, said as such
        synced = [(("x", Path("/Users/u/Library/Mobile Documents/com~apple~CloudDocs/hub")))]
        out = hubcheck.backup_checks(FakeRunner(strict=True), synced, "linux")
        self.assertTrue(any("同步" in c[1] for c in out if c[0] == "warn"))

    def test_a_daemon_older_than_the_installed_program_fails_with_the_command(self):
        self.stale.return_value = [(4242, 1.0)]
        lock = self.state / "connect.lock"
        lock.write_text("")
        with mock.patch("sampan.hubcheck._running", return_value=True):
            fails = [(t, h) for lvl, t, h in self.checks() if lvl == "fail" and "升級前" in t]
        self.assertEqual(len(fails), 1)
        self.assertIn("升級前的程式", fails[0][0])
        self.assertIn("pid 4242", fails[0][0])
        self.assertIn("sampan connect restart", fails[0][1])

    def test_a_current_daemon_and_no_daemon_add_nothing(self):
        self.stale.return_value = []
        with mock.patch("sampan.hubcheck._running", return_value=True):
            self.assertFalse(any("升級前" in t for _l, t, _h in self.checks()))
        self.stale.return_value = [(1, 1.0)]
        with mock.patch("sampan.hubcheck._running", return_value=False):  # connect.lock says nothing runs: a pid that is no daemon
            self.assertFalse(any("升級前" in t for _l, t, _h in self.checks()))

    def test_a_check_that_cannot_look_does_not_break_the_others(self):
        self.stale.side_effect = RuntimeError("ps exploded")
        with mock.patch("sampan.hubcheck._running", return_value=True):
            self.assertTrue(any(t.startswith("hub 的憑證") for _l, t, _h in self.checks()))

    def test_a_401_is_info_for_two_minutes_then_one_failing_line_with_no_last_good_line(self):
        self.put(machine_state="active", last_ok=(NOW - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"))
        for age, level in ((timedelta(seconds=90), "info"), (timedelta(minutes=2), "fail"), (timedelta(hours=3), "fail")):
            self.put(refused_401_since=(NOW - age).strftime("%Y-%m-%dT%H:%M:%SZ"))
            rows = [(lvl, t, h) for lvl, t, h in self.checks() if "401" in t]
            self.assertEqual([r[0] for r in rows], [level], age)
            self.assertIn("sampan connect login", rows[0][2])
            self.assertIn("hub 版本", rows[0][2])
            self.assertFalse(any("上次成功連上" in t or "分鐘連不上" in t for _l, t, _h in self.checks()), age)

    def test_signed_in_without_agreeing_fails_while_nothing_runs_and_says_how_to_go_on(self):
        (self.hub / "login.toml").write_text('consent_pending = "1"\n')
        os.chmod(self.hub / "login.toml", 0o600)
        with mock.patch("sampan.login.logged_in", return_value=True), mock.patch("sampan.login.problem", return_value=None), \
                mock.patch("sampan.hubcheck._running", return_value=False):
            rows = [(lvl, t, h) for lvl, t, h in self.checks() if "還沒同意使用須知" in t]
        self.assertEqual([(r[0], r[2]) for r in rows], [("fail", "sampan connect consent")])
        for running in (True,):  # a daemon that runs says it itself (consent-required): no second line
            with mock.patch("sampan.login.logged_in", return_value=True), mock.patch("sampan.login.problem", return_value=None), \
                    mock.patch("sampan.hubcheck._running", return_value=running):
                self.assertFalse(any("還沒同意使用須知" in t for _l, t, _h in self.checks()))

    def test_unreachable_wins_over_an_old_401(self):
        self.put(machine_state="active", refused_401_since=(NOW - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                 down_since=(NOW - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ"))
        titles_ = [t for _l, t, _h in self.checks()]
        self.assertTrue(any("連不上" in t for t in titles_))
        self.assertFalse(any("401" in t for t in titles_))

    def test_the_daemon_running_or_not(self):
        lock = self.state / "connect.lock"
        self.assertTrue(any("還沒執行過" in t for t in titles(self.checks(), "info")))
        fd = os.open(lock, os.O_WRONLY | os.O_CREAT, 0o600)
        os.close(fd)
        self.assertTrue(any("沒有在執行" in t for t in titles(self.checks(), "warn")))
        import fcntl
        fh = open(lock, "w")  # noqa: SIM115  held for the check
        self.addCleanup(fh.close)
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.assertIn("sampan connect 正在執行", titles(self.checks(), "ok"))

    def test_the_service_states(self):
        run = FakeRunner(strict=True).on(["launchctl"], cp(0)).on(["tmutil"], cp(0, "[Excluded] x"))
        self.assertTrue(any("沒有安裝" in t for t in titles(self.checks(run, platform="darwin"), "info")))
        env = {}
        pl = service.plan("darwin", self.cfg.home, self.state, SAMPAN, env=env)
        service.install(run, pl, self.state, sleep=lambda s: None)
        self.assertIn("常駐服務已安裝並在執行", titles(self.checks(run, platform="darwin", env=env), "ok"))
        pl.path.write_text(pl.path.read_text().replace(SAMPAN, "/tmp/evil"))
        self.assertTrue(any("不是這個 sampan 會寫的" in t for t in titles(self.checks(run, platform="darwin", env=env), "warn")))

    def test_what_the_hub_said_about_this_machine(self):
        self.put(machine_state="revoked")
        revoked = self.checks()
        self.assertTrue(any("已撤銷" in t for t in titles(revoked, "fail")))
        self.assertTrue(any("新的 credentials.toml" in c[2] for c in revoked if c[0] == "fail"))
        self.put(machine_state="pending", verification_code="AB1-23C")
        pend = [c for c in self.checks() if c[0] == "warn" and "等 hub 核准" in c[1]]
        self.assertIn("AB1-23C", pend[0][2])
        self.put(machine_state="unsupported")
        self.assertTrue(any("協定不相容" in t for t in titles(self.checks(), "fail")))
        self.put(machine_state="active")
        self.assertIn("hub 已核准這台機器", titles(self.checks(), "ok"))

    def test_how_long_the_hub_has_been_out_of_reach(self):
        for minutes, level in ((3, "info"), (11, "warn"), (61, "fail")):
            self.put(down_since=(NOW - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ"))
            hit = [c for c in self.checks() if "連不上" in c[1]]
            self.assertEqual((hit[0][0], f"{minutes} 分鐘" in hit[0][1]), (level, True), minutes)
        self.put(down_since="", last_ok="2026-12-01T11:59:00Z")
        self.assertTrue(any("上次成功連上 hub：2026-12-01T11:59:00Z" in t for t in titles(self.checks(), "ok")))

    def test_the_clock_gap_at_the_edges(self):
        self.put(clock_skew_s="not a number")
        self.assertTrue(any("還沒量過" in t for t in titles(self.checks(), "info")))
        for skew, level, word in ((20, "ok", "只差"), (-299, "ok", "只差"), (301, "warn", "快"), (-301, "warn", "慢"), (899, "warn", "快"), (900, "fail", "快")):
            self.put(clock_skew_s=str(skew))
            hit = [c for c in self.checks() if "時鐘" in c[1]]
            self.assertEqual(hit[0][0], level, skew)
            self.assertIn(word, hit[0][1])


class HostTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        os.chmod(self.dir, 0o700)
        self.db = self.dir / "hub.db"
        self.db.write_text("x")
        os.chmod(self.db, 0o600)
        self.uid = os.getuid()

    def checks(self, **kw):
        kw = {"run": FakeRunner(strict=True), "now": NOW, "platform": "linux", "uid": self.uid, "skews": {}, **kw}
        return hubcheck.host_checks(self.db, kw.pop("run"), **kw)

    def test_permissions_and_owner(self):
        self.assertIn("hub 的資料夾與檔案權限、擁有者正確", titles(self.checks(), "ok"))
        os.chmod(self.db, 0o644)
        self.assertTrue(any("hub.db" in t and "644" in t for t in titles(self.checks(), "fail")))
        os.chmod(self.db, 0o600)
        self.assertTrue(any("擁有者不是目前的使用者" in t for t in titles(self.checks(uid=self.uid + 1), "fail")))

    def test_another_user_who_cannot_read_gets_could_not_tell_not_a_pass(self):
        os.chmod(self.dir, 0)
        self.addCleanup(os.chmod, self.dir, 0o700)
        out = self.checks()
        self.assertTrue(any("無法判斷" in t for t in titles(out, "info")))
        self.assertNotIn("hub 的資料夾與檔案權限、擁有者正確", titles(out, "ok"))

    def test_integrity_is_checked_only_when_asked_and_said_so_when_not(self):
        self.assertTrue(any("未檢查" in t for t in titles(self.checks(deep=False), "info")))
        import sqlite3
        sqlite3.connect(self.db).close()
        os.chmod(self.db, 0o600)
        self.assertIn("資料庫完整性檢查通過", titles(self.checks(deep=True), "ok"))
        self.db.write_bytes(b"this is not a database at all" * 50)
        os.chmod(self.db, 0o600)
        broken = self.checks(deep=True)
        self.assertTrue(any("完整性" in t for t in titles(broken, "fail")) or any("無法判斷" in t for t in titles(broken, "info")))
        self.assertNotIn("資料庫完整性檢查通過", titles(broken, "ok"))

    def test_the_hubs_own_clock_is_judged_by_what_the_machines_report(self):
        self.assertTrue(any("還沒有機器回報" in t for t in titles(self.checks(), "info")))
        self.assertTrue(any("只差不到 5 分鐘" in t for t in titles(self.checks(skews={"a": 10, "b": -30}), "ok")))
        same = self.checks(skews={"a": 400, "b": 420, "c": 5})
        self.assertTrue(any("hub 的時鐘可能" in t for t in titles(same, "warn")))
        one = self.checks(skews={"a": 400, "b": -420, "c": 5})  # opposite directions: the machines are off, not the hub
        self.assertFalse(any("hub 的時鐘可能" in t for t in titles(one, "warn")))
        self.assertTrue(any("a（+400 秒）" in t for t in titles(one, "warn")))
        alone = self.checks(skews={"a": 400})  # one machine cannot tell which clock is wrong
        self.assertFalse(any("hub 的時鐘可能" in t for t in titles(alone, "warn")))

    def test_pending_offline_stuck_events_and_health(self):
        rows = {"machines": [{"name": "laptop", "state": "pending"}, {"name": "desktop", "state": "active", "online": False, "last_seen": "z"},
                             {"name": "nas", "state": "active", "online": True}],
                "stuck": 2, "events": {"auth-failed": 3}}
        out = self.checks(rows=rows, health={"ok": True, "proto": 1})
        self.assertTrue(any("等核准的機器：laptop" in t for t in titles(out, "warn")))
        self.assertTrue(any("離線的機器：desktop" in t for t in titles(out, "info")))
        self.assertTrue(any("2 封信等了超過 1 小時" in t for t in titles(out, "warn")))
        self.assertTrue(any("auth-failed ×3" in t for t in titles(out, "info")))
        self.assertIn("/health 只回 ok 與 proto", titles(out, "ok"))
        leaky = self.checks(health={"ok": True, "proto": 1, "machines": 3})
        self.assertTrue(any("machines" in t for t in titles(leaky, "fail")))
        self.assertTrue(any("沒有檢查" in t for t in titles(self.checks(health=None), "info")))


if __name__ == "__main__":
    unittest.main()
