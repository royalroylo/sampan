"""[notify.<owner>] command, sampan notify test | list, and the doctor lines (0.36 stage 5). The fake scripts live in a temp dir."""
import fcntl
import hashlib
import io
import json
import os
import signal
import stat
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sampan import actionlog, doctor, notify
from sampan.send import TERMINAL, Caller, CallerUnsure
from tests.fakes import FakeRunner
from tests.helpers import TOML, as_macos, make_env

NOW = datetime(2026, 12, 12, 12, 0, 0, tzinfo=timezone.utc)


def setUpModule():
    as_macos()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.pids = []
        self.addCleanup(self.cleanup)
        self.msgs = []

    def cleanup(self):
        for pgid in self.pids:
            try:
                os.killpg(pgid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        __import__("shutil").rmtree(self.tmp, ignore_errors=True)

    def script(self, body, name="notify-script"):
        p = self.tmp / name
        p.write_text("#!/bin/sh\n" + body)
        p.chmod(0o755)
        return str(p)

    def make(self, command, timeout=None, extra=""):
        cmd = json.dumps(command)
        t = f"timeout_s = {timeout}\n" if timeout else ""
        self.cfg = make_env(self.tmp, TOML + f"\n[notify.alice]\ncommand = {cmd}\n{t}" + extra)
        self.state = self.cfg.state_dir
        return self.cfg.notify["alice"]

    def log(self):
        p = actionlog.log_path(self.cfg)
        return p.read_text() if p.exists() else ""

    def text(self):
        return "\n".join(self.msgs)


class ConfigTest(Base):
    def test_shape_errors_go_to_problems_and_never_raise(self):
        for body in ("timeout_s = 5\n", "command = 'x'\n", "command = ['relative']\n", "command = ['/x']\ntimeout_s = 0\n",
                     "command = ['/x']\ntimeout_s = 121\n", "command = ['/x']\ntimeout_s = true\n", "command = ['/x', 3]\n"):
            with self.subTest(body=body):
                cfg = make_env(self.tmp, TOML + "\n[notify.alice]\n" + body)
                self.assertTrue(cfg.notify["alice"].problems)


class RunCommandTest(Base):
    def run_it(self, body, *, timeout=5, message="hi", extra_argv=()):
        n = self.make([self.script(body), *extra_argv], timeout)
        t0 = time.monotonic()
        res = notify.run_command(n, message)
        return res, time.monotonic() - t0

    def test_message_goes_to_stdin_not_argv(self):
        res, _ = self.run_it(f'cat > "{self.tmp}/stdin"\necho "$@" > "{self.tmp}/argv"\n', message="秘密 message ü")
        self.assertEqual(res.code, 0)
        self.assertEqual((self.tmp / "stdin").read_text(encoding="utf-8"), "秘密 message ü")
        self.assertNotIn("message", (self.tmp / "argv").read_text())

    def test_argv_with_semicolon_and_spaces_is_plain_characters(self):
        res, _ = self.run_it(f'printf "%s|" "$@" > "{self.tmp}/argv"\ncat >/dev/null\n', extra_argv=["a; touch pwned", "b c", "$(x)"])
        self.assertEqual(res.code, 0)
        self.assertEqual((self.tmp / "argv").read_text(), "a; touch pwned|b c|$(x)|")
        self.assertFalse((self.tmp / "pwned").exists())

    def test_environment_is_exactly_the_four_variables(self):
        os.environ["SAMPAN_SECRET_TEST"] = "x"
        os.environ["TMUX"] = "x"
        self.addCleanup(os.environ.pop, "SAMPAN_SECRET_TEST", None)
        self.addCleanup(os.environ.pop, "TMUX", None)
        res, _ = self.run_it(f'cat >/dev/null\n/usr/bin/env > "{self.tmp}/env"\n')
        self.assertEqual(res.code, 0)
        env = dict(line.split("=", 1) for line in (self.tmp / "env").read_text().splitlines() if "=" in line)
        for noise in ("PWD", "SHLVL", "_", "OLDPWD"):  # the shell adds these itself
            env.pop(noise, None)
        self.assertEqual(sorted(env), ["HOME", "LANG", "PATH", "SAMPAN_NOTIFY_OWNER"])
        self.assertEqual(env["PATH"], "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin")
        self.assertEqual(env["HOME"], str(Path.home()))
        self.assertEqual(env["SAMPAN_NOTIFY_OWNER"], "alice")

    def test_lang_falls_back_to_c_utf8(self):
        old = os.environ.pop("LANG", None)
        if old is not None:
            self.addCleanup(os.environ.__setitem__, "LANG", old)
        res, _ = self.run_it(f'cat >/dev/null\necho "$LANG" > "{self.tmp}/lang"\n')
        self.assertEqual((self.tmp / "lang").read_text().strip(), "C.UTF-8")

    def test_a_timeout_kills_the_script_and_says_so(self):
        res, took = self.run_it(f'echo $$ > "{self.tmp}/pid"\nsleep 30\n', timeout=1)
        self.assertTrue(res.timed_out)
        self.assertLess(took, 5)
        pid = int((self.tmp / "pid").read_text())
        self.assertFalse(alive(pid))

    def test_output_is_cut_at_4kb_each(self):
        res, _ = self.run_it("cat >/dev/null\nhead -c 10000 /dev/zero | tr '\\0' a\nhead -c 9000 /dev/zero | tr '\\0' b >&2\n")
        self.assertEqual((res.code, res.out_len, res.err_len), (0, 4096, 4096))

    def test_a_missing_script_is_an_error_not_a_raise(self):
        n = self.make(["/path/to/notify-script"])
        res = notify.run_command(n, "x")
        self.assertIsNone(res.code)
        self.assertTrue(res.error)

    def test_a_background_child_that_keeps_stdout_does_not_hold_us_and_dies(self):
        res, took = self.run_it(f'cat >/dev/null\nsleep 30 &\necho $! > "{self.tmp}/bg"\necho $$ > "{self.tmp}/pid"\nexit 0\n', timeout=10)
        self.assertEqual(res.code, 0)
        self.assertFalse(res.timed_out)
        self.assertLess(took, 5)  # well inside timeout_s: it did not wait for the background child's pipe
        time.sleep(0.2)
        pid, bg = int((self.tmp / "pid").read_text()), int((self.tmp / "bg").read_text())
        self.assertFalse(alive(bg))
        self.assertFalse(alive(pid))  # the group's leader and its background child are both gone (a zombie that nobody reaps, as in a container, is not alive)

    def test_a_background_child_is_also_killed_on_timeout(self):
        res, took = self.run_it(f'sleep 30 &\necho $! > "{self.tmp}/bg"\necho $$ > "{self.tmp}/pid"\nsleep 30\n', timeout=1)
        self.assertTrue(res.timed_out)
        self.assertLess(took, 5)
        time.sleep(0.2)
        self.assertFalse(alive(int((self.tmp / "bg").read_text())))
        self.assertFalse(alive(int((self.tmp / "pid").read_text())))  # a zombie nobody reaps (a container without init) is not alive

    def test_a_script_that_ignores_sigterm_is_killed_after_half_a_second(self):
        res, took = self.run_it(f'trap "" TERM\necho $$ > "{self.tmp}/pid"\nsleep 1\nwhile :; do sleep 1; done\n', timeout=1)
        self.assertTrue(res.timed_out)
        self.assertLess(took, 5)
        self.assertFalse(alive(int((self.tmp / "pid").read_text())))


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:  # a zombie still answers kill 0
        out = os.popen(f"ps -o stat= -p {pid}").read().strip()
    except OSError:
        return True
    return bool(out) and not out.startswith("Z")


class TestCmd(Base):
    """sampan notify test <owner>: the confirmation code."""

    def setUp(self):
        super().setUp()
        # the script keeps what it was sent where the test can read the code, as a real channel would show it to a person
        self.n = self.make([self.script(f'cat > "{self.tmp}/sent"\n')])
        self.asked = []

    def code(self):
        return (self.tmp / "sent").read_text().rsplit("：", 1)[1].strip()

    def cmd(self, answers, *, tty=True, caller=TERMINAL, owner="alice", ask=None, runner=None):
        self.msgs.clear()
        it = iter(answers)

        def default_ask(prompt, wait=None):
            self.asked.append(prompt)
            a = next(it)
            if isinstance(a, Exception):
                raise a
            return self.code() if a == "CODE" else a

        def lookup(cfg, run, pid):
            if isinstance(caller, Exception):
                raise caller
            return caller
        kw = {"runner": runner} if runner else {}
        return notify.cmd_notify(self.cfg, FakeRunner(strict=True), self.msgs.append, "test", [owner], ask=ask or default_ask,
                                 isatty=lambda: tty, pid=1, lookup=lookup, now=lambda: NOW.isoformat(timespec="seconds"), **kw)

    def passed(self):
        p = self.state / "notify.json"
        return json.loads(p.read_text())["owners"] if p.exists() else {}

    def test_the_right_code_passes_and_is_recorded_with_the_argv_hash(self):
        self.assertEqual(self.cmd(["CODE"]), 0, self.text())
        rec = self.passed()["alice"]
        self.assertEqual(rec["passed_at"], NOW.isoformat(timespec="seconds"))
        self.assertEqual(rec["command_hash"], hashlib.sha256(json.dumps(list(self.n.command)).encode()).hexdigest())
        self.assertEqual(stat.S_IMODE((self.state / "notify.json").stat().st_mode), 0o600)
        self.assertEqual(json.loads((self.state / "notify.json").read_text())["version"], 1)

    def test_a_broken_notify_json_is_kept_and_the_person_is_told_what_to_do(self):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "notify.json").write_text("{oops")
        self.assertEqual(self.cmd(["CODE"]), 1)
        self.assertIn("notify.json 壞了", self.text())
        self.assertIn("移走它再重新 notify test", self.text())
        self.assertEqual((self.state / "notify.json").read_text(), "{oops")

    def test_the_message_has_the_code_and_the_machine_name(self):
        self.cmd(["CODE"])
        sent = (self.tmp / "sent").read_text()
        self.assertTrue(sent.startswith("sampan 通知測試。請回到 "))
        self.assertEqual(len(self.code()), 6)

    def test_three_wrong_codes_do_not_pass(self):
        self.assertEqual(self.cmd(["aaaaaa", "bbbbbb", "cccccc", "CODE"]), 1)
        self.assertEqual(len(self.asked), 3)
        self.assertEqual(self.passed(), {})
        self.assertIn("結果=未通過", self.log())

    def test_a_wrong_code_then_the_right_one_passes(self):
        self.assertEqual(self.cmd(["nope", "CODE"]), 0, self.text())
        self.assertIn("alice", self.passed())

    def test_a_lone_y_is_not_a_code(self):
        self.assertEqual(self.cmd(["y", "yes", "Y"]), 1)
        self.assertEqual(self.passed(), {})

    def test_a_timeout_or_eof_on_the_prompt_does_not_pass(self):
        for stop in (TimeoutError(), EOFError()):
            with self.subTest(stop=stop):
                self.assertEqual(self.cmd([stop]), 1)
                self.assertEqual(self.passed(), {})
        self.assertIn("逾時", self.log())

    def test_the_wait_is_600_seconds(self):
        self.assertEqual(notify.CONFIRM_WAIT_S, 600)
        waits = []
        self.cmd([], ask=lambda prompt, wait=None: waits.append(wait) or (_ for _ in ()).throw(TimeoutError()))
        self.assertEqual(waits, [600])

    def test_a_failing_command_does_not_ask_and_does_not_pass(self):
        self.make([self.script("cat >/dev/null\nexit 3\n")])
        self.assertEqual(self.cmd(["CODE"]), 1)
        self.assertEqual(self.asked, [])
        self.assertIn("結束碼 3", self.text())
        self.assertIn("不顯示", self.text())
        self.assertEqual(self.passed(), {})

    def test_no_tty_is_refused(self):
        self.assertEqual(self.cmd(["CODE"], tty=False), 2)
        self.assertIn("在 Claude 的 ! 裡跑不行，請在一般終端機執行", self.text())
        self.assertFalse((self.tmp / "sent").exists())
        self.assertIn("結果=拒絕", self.log())

    def test_an_agent_caller_is_refused(self):
        caller = Caller("s1", "alice", "claude", "%1")
        self.assertEqual(self.cmd(["CODE"], caller=caller), 2)
        self.assertFalse((self.tmp / "sent").exists())
        self.assertEqual(self.passed(), {})

    def test_an_unsure_caller_is_refused_and_says_why(self):
        self.assertEqual(self.cmd(["CODE"], caller=CallerUnsure("ps 讀不到")), 2)
        self.assertIn("ps 讀不到", self.text())
        self.assertIn("在 Claude 的 ! 裡跑不行，請在一般終端機執行", self.text())
        self.assertFalse((self.tmp / "sent").exists())

    def test_an_owner_without_notify_or_with_problems_is_refused(self):
        self.assertEqual(self.cmd(["CODE"], owner="bob"), 2)
        self.assertIn("[notify.bob]", self.text())
        self.make(["relative"])
        self.assertEqual(self.cmd(["CODE"]), 2)
        self.assertIn("絕對路徑", self.text())

    def test_a_wrong_command_line_is_a_usage_error(self):
        self.msgs.clear()
        self.assertEqual(notify.cmd_notify(self.cfg, FakeRunner(strict=True), self.msgs.append, "test", [], isatty=lambda: True, pid=1,
                                           lookup=lambda *a: TERMINAL), 2)
        self.assertIn("用法", self.text())

    def test_changing_the_argv_voids_the_pass(self):
        self.cmd(["CODE"])
        h = notify.load(self.state)["alice"]
        self.assertTrue(notify.is_current(h, self.n))
        n2 = self.make([self.script(f'cat > "{self.tmp}/sent"\n'), "--to", "alice"])
        self.assertFalse(notify.is_current(notify.load(self.state)["alice"], n2))

    def test_the_log_and_the_screen_have_no_code_even_when_the_script_echoes_stdin(self):
        self.make([self.script(f'cat | tee "{self.tmp}/sent"\ncat "{self.tmp}/sent" >&2\n')])
        buf = io.StringIO()
        with redirect_stdout(buf), redirect_stderr(buf):
            self.assertEqual(self.cmd(["CODE"]), 0, self.text())
            self.assertEqual(self.cmd(["wrong", "wrong", "wrong"]), 1)
        code = self.code()
        screen = buf.getvalue() + self.text() + "".join(self.asked)
        for where, text in (("screen", screen), ("log", self.log()), ("state", (self.state / "notify.json").read_text())):
            self.assertNotIn(code, text, where)
        self.assertNotIn("sampan 通知測試", self.log() + screen)
        self.assertIn("結束碼=0", self.log())
        self.assertIn("輸出長度=", self.log())

    def test_a_failing_script_that_echoes_the_message_shows_only_code_and_length(self):
        self.make([self.script(f'cat | tee "{self.tmp}/sent"\nexit 4\n')])
        self.assertEqual(self.cmd(["CODE"]), 1)
        self.assertNotIn(self.code(), self.text() + self.log())
        self.assertIn("結束碼 4", self.text())
        self.assertNotIn("sampan 通知測試", self.text() + self.log())

    def test_a_timed_out_script_is_not_a_pass(self):
        self.make([self.script("sleep 30\n")], timeout=1)
        self.assertEqual(self.cmd(["CODE"]), 1)
        self.assertIn("逾時", self.text())
        self.assertEqual(self.passed(), {})


class ListTest(Base):
    def setUp(self):
        super().setUp()
        self.n = self.make(["/path/to/notify-script", "--to", "alice", "--token-like", "secret-looking"])

    def lst(self):
        self.msgs.clear()
        rc = notify.cmd_notify(self.cfg, FakeRunner(strict=True), self.msgs.append, "list", [], now=lambda: NOW.isoformat(timespec="seconds"))
        self.assertEqual(rc, 0)
        return self.text()

    def record(self, at, argv=None):
        notify.record_pass(self.state, "alice", argv or self.n.command, at.isoformat(timespec="seconds"))

    def test_only_the_first_element_is_shown(self):
        out = self.lst()
        self.assertIn("/path/to/notify-script …", out)
        self.assertNotIn("--to", out)
        self.assertNotIn("secret-looking", out)
        self.assertIn("從未通過", out)

    def test_single_element_has_no_ellipsis(self):
        self.make(["/path/to/notify-script"])
        self.assertNotIn("…", self.lst())

    def test_a_recent_pass_shows_its_time_and_no_flags(self):
        self.record(NOW - timedelta(days=1))
        out = self.lst()
        self.assertIn("2026-12-11", out)
        self.assertNotIn("超過 7 天", out)
        self.assertNotIn("已改", out)

    def test_an_old_pass_and_a_changed_argv_are_flagged(self):
        self.record(NOW - timedelta(days=8))
        self.assertIn("超過 7 天", self.lst())
        self.record(NOW, argv=("/path/to/other",))
        self.assertIn("已改", self.lst())

    def test_nothing_configured_says_so(self):
        self.make(["/x"])
        cfg = make_env(self.tmp, TOML)
        self.msgs.clear()
        self.assertEqual(notify.cmd_notify(cfg, FakeRunner(strict=True), self.msgs.append, "list", []), 0)
        self.assertIn("沒有", self.text())

    def test_list_works_for_an_agent_it_only_reads(self):
        self.assertIn("alice", self.lst())


class StateFileTest(Base):
    def test_a_broken_file_is_not_replaced_and_the_reason_says_what_to_do(self):
        n = self.make([self.script("exit 0\n")])
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "notify.json").write_text("{oops")
        with self.assertRaises(OSError) as cm:
            notify.record_pass(self.state, "alice", n.command, NOW.isoformat(timespec="seconds"))
        self.assertIn("notify.json 壞了", str(cm.exception))
        self.assertIn("移走它再重新 notify test", str(cm.exception))
        self.assertEqual((self.state / "notify.json").read_text(), "{oops")

    def test_a_wrong_shape_is_broken_too_but_a_missing_file_is_fine(self):
        n = self.make([self.script("exit 0\n")])
        self.state.mkdir(parents=True, exist_ok=True)
        notify.record_pass(self.state, "alice", n.command, NOW.isoformat(timespec="seconds"))  # no file yet: created
        (self.state / "notify.json").write_text('{"version": 1, "owners": []}')
        with self.assertRaises(OSError):
            notify.record_pass(self.state, "bob", n.command, NOW.isoformat(timespec="seconds"))

    def test_the_lock_is_waited_for_a_limited_time_only(self):
        n = self.make([self.script("exit 0\n")])
        self.state.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.state / notify.LOCK_FILE, os.O_WRONLY | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        t0 = time.monotonic()
        with self.assertRaises(OSError) as cm:
            notify.record_pass(self.state, "alice", n.command, NOW.isoformat(timespec="seconds"), lock_wait=0.3)
        self.assertIn("正被另一個指令寫入", str(cm.exception))
        self.assertLess(time.monotonic() - t0, 5)
        self.assertFalse((self.state / "notify.json").exists())

    def test_a_later_versions_file_is_not_written_and_says_to_upgrade(self):
        n = self.make([self.script("exit 0\n")])
        self.state.mkdir(parents=True, exist_ok=True)
        text = json.dumps({"version": 2, "owners": {"bob": {"passed_at": "t", "command_hash": "h"}}})
        (self.state / "notify.json").write_text(text)
        with self.assertRaises(OSError) as cm:
            notify.record_pass(self.state, "alice", n.command, NOW.isoformat(timespec="seconds"))
        self.assertIn("請升級 sampan", str(cm.exception))
        self.assertEqual((self.state / "notify.json").read_text(), text)
        self.assertTrue(notify.state_newer(self.state))
        self.assertEqual(notify.load(self.state), {"bob": {"passed_at": "t", "command_hash": "h"}})

    def test_a_rewrite_keeps_unknown_keys_and_entries_without_passed_at(self):
        n = self.make([self.script("exit 0\n")])
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "notify.json").write_text(json.dumps({"version": 1, "future": {"x": 1}, "owners": {"bob": {"note": "kept"}}}))
        notify.record_pass(self.state, "alice", n.command, NOW.isoformat(timespec="seconds"))
        data = json.loads((self.state / "notify.json").read_text())
        self.assertEqual(data["future"], {"x": 1})
        self.assertEqual(data["owners"]["bob"], {"note": "kept"})
        self.assertIn("alice", data["owners"])
        self.assertNotIn("bob", notify.load(self.state))  # still not a pass

    def test_a_bad_version_is_a_broken_file(self):
        self.make([self.script("exit 0\n")])
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "notify.json").write_text('{"version": "x", "owners": {}}')
        self.assertIn("version", notify.read_state(self.state)[1])

    def test_the_wait_is_ten_seconds(self):
        self.assertEqual(notify.LOCK_WAIT_S, 10)


class DoctorTest(Base):
    def test_a_later_versions_notify_json_is_a_warn(self):
        self.make([self.script("exit 0\n")])
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "notify.json").write_text('{"version": 2, "owners": {}}')
        self.assertIn("較新版本", [c for c in self.checks() if c.level == "warn"][0].title)

    def test_a_broken_notify_json_is_a_fail_only_when_notify_is_configured(self):
        self.make([self.script("exit 0\n")])
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "notify.json").write_text("{oops")
        fails = [c for c in self.checks() if c.level == "fail"]
        self.assertEqual(len(fails), 1)
        self.assertIn("notify.json 壞了", fails[0].title)
        self.cfg = make_env(self.tmp, TOML)
        self.assertEqual(self.checks(), [])

    def checks(self):
        return doctor._notify(self.cfg, NOW)

    def test_nothing_without_a_notify_section(self):
        self.cfg = make_env(self.tmp, TOML)
        self.assertEqual(self.checks(), [])

    def test_a_shape_problem_is_left_to_the_tree_check(self):
        self.make(["relative"])
        self.assertEqual(self.checks(), [])

    def test_a_missing_command_is_a_fail(self):
        self.make(["/path/to/notify-script"])
        fails = [c for c in self.checks() if c.level == "fail"]
        self.assertEqual(len(fails), 1)
        self.assertIn("/path/to/notify-script", fails[0].title)

    def test_a_script_that_is_not_executable_is_a_fail(self):
        p = self.script("exit 0\n")
        os.chmod(p, 0o644)
        self.make([p])
        self.assertTrue(any(c.level == "fail" for c in self.checks()))

    def test_a_fresh_pass_is_an_info_and_an_old_one_a_warn(self):
        n = self.make([self.script("exit 0\n")])
        self.assertEqual([c.level for c in self.checks()], ["info"])  # never passed: info
        notify.record_pass(self.state, "alice", n.command, (NOW - timedelta(days=1)).isoformat(timespec="seconds"))
        [c] = self.checks()
        self.assertEqual(c.level, "info")
        self.assertIn("2026-12-11", c.title)
        notify.record_pass(self.state, "alice", n.command, (NOW - timedelta(days=8)).isoformat(timespec="seconds"))
        self.assertEqual([c.level for c in self.checks()], ["warn"])

    def test_a_changed_argv_is_a_warn(self):
        self.make([self.script("exit 0\n")])
        notify.record_pass(self.state, "alice", ("/path/to/other",), NOW.isoformat(timespec="seconds"))
        self.assertEqual([c.level for c in self.checks()], ["warn"])

    def test_run_checks_includes_them(self):
        self.make(["/path/to/notify-script"])
        out = doctor.run_checks(self.cfg, FakeRunner(), now=NOW, uid=os.getuid(), sampan_path="/x/sampan", which=lambda n: f"/bin/{n}",
                                env={"PATH": "/usr/bin"}, platform="linux", current="0.22.0", latest_fn=lambda: "0.22.0")
        self.assertTrue(any(c.level == "fail" and "/path/to/notify-script" in c.title for c in out))


if __name__ == "__main__":
    unittest.main()
