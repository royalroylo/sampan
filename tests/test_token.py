"""sampan token set: the credential file, the git settings, what happens when a step fails, and who may run it."""
import io
import os
import stat
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from sampan import cli, person, tokencmd
from sampan.runner import run as real_run
from tests.fakes import FakeRunner, cp
from tests.guard import allow_real_commands
from tests.test_cli_person_only import agent_lookup, terminal_lookup, unsure_lookup

SOURCE = "https://git.example.com/org/sampan"
KEY = "credential.https://git.example.com.helper"
TOKEN = "0123456789abcdef0123456789abcdef01234567"


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.cfgdir = self.dir / "cfg"
        self.cfgdir.mkdir()
        self.env = {"SAMPAN_CONFIG": str(self.cfgdir / "config.toml"), "SAMPAN_REPO": SOURCE}
        self.path = self.cfgdir / f"{tokencmd.CREDENTIAL_FILE}-git.example.com"
        self.msgs = []

    def set(self, run, token=TOKEN, **kw):
        kw.setdefault("host", "git.example.com")
        return tokencmd.set_token(run, self.msgs.append, token, env=self.env, home=self.dir, **kw)


class FakeGitTest(Base):
    def run_ok(self, old=None):
        r = FakeRunner(strict=True)
        r.on(["git", "config", "--global", "--get-all"], cp(rc=1) if old is None else cp(out="".join(v + "\0" for v in old)))
        r.on(["git", "config", "--global", "--unset-all"], cp(rc=5))
        r.on(["git", "config", "--global", "--add"], cp())
        return r

    def test_the_file_and_the_three_git_calls(self):
        r = self.run_ok()
        self.assertEqual(self.set(r), 0)
        self.assertEqual(self.path.read_text(), f"username=sampan-bot\npassword={TOKEN}\n")
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        calls = [c["args"][3:] for c in r.calls]
        self.assertEqual(calls, [["--get-all", "-z", KEY], ["--unset-all", KEY], ["--add", KEY, ""],
                                 ["--add", KEY, tokencmd.helper_string(self.path)]])
        self.assertEqual([p.name for p in self.cfgdir.iterdir()], [self.path.name])  # no temp file left

    def test_nothing_printed_holds_the_token(self):
        self.set(self.run_ok())
        self.assertNotIn(TOKEN, "\n".join(self.msgs))
        self.assertTrue(any("sampan doctor" in m for m in self.msgs))

    def test_a_second_run_replaces_the_file(self):
        self.set(self.run_ok())
        self.set(self.run_ok(old=["", tokencmd.helper_string(self.path)]), token="f" * 40, user="other-bot")
        self.assertEqual(self.path.read_text(), f"username=other-bot\npassword={'f' * 40}\n")

    def test_a_failing_git_step_puts_everything_back(self):
        self.path.write_text("username=old\npassword=oldtoken\n")
        old = ["osxkeychain-like", "!f() { true; }; f"]
        r = FakeRunner(strict=True)
        r.on(["git", "config", "--global", "--get-all"], cp(out="".join(v + "\0" for v in old)))
        r.on(["git", "config", "--global", "--unset-all"], cp(rc=0))
        n = {"adds": 0}

        def add(args):
            n["adds"] += 1
            return cp(rc=0) if n["adds"] == 1 else cp(rc=1, err=f"error: could not lock config file {self.dir}/.gitconfig")
        r.on(["git", "config", "--global", "--add"], add)
        self.assertEqual(self.set(r), 1)
        self.assertEqual(self.path.read_text(), "username=old\npassword=oldtoken\n")
        self.assertEqual([p.name for p in self.cfgdir.iterdir()], [self.path.name])
        tail = [c["args"][3:] for c in r.calls][-3:]  # the restore: unset, then the old values back in order
        self.assertEqual(tail, [["--unset-all", KEY], ["--add", KEY, old[0]], ["--add", KEY, old[1]]])
        text = "\n".join(self.msgs)
        self.assertIn("還原沒有完全成功", text)  # the restore adds fail here too (the fake fails every add after the first)
        self.assertNotIn("已還原", text)
        self.assertIn("git config --global --add", text)  # what to type by hand
        self.assertNotIn(TOKEN, text)

    def test_a_failed_step_whose_restore_works_says_restored(self):
        self.path.write_text("username=old\r\npassword=oldtoken\r\n")
        r = FakeRunner(strict=True)
        r.on(["git", "config", "--global", "--get-all"], cp(out="old-helper\0"))
        r.on(["git", "config", "--global", "--unset-all"], cp(rc=0))
        r.on(["git", "config", "--global", "--add"], lambda a: cp(rc=1, err="locked") if a[-1] != "old-helper" else cp())
        self.assertEqual(self.set(r), 1)
        self.assertIn("已還原", "\n".join(self.msgs))
        self.assertEqual(self.path.read_bytes(), b"username=old\r\npassword=oldtoken\r\n")  # never touched, line endings included
        self.assertEqual([c["args"][3:] for c in r.calls][-2:], [["--unset-all", KEY], ["--add", KEY, "old-helper"]])

    def test_a_multi_line_helper_stays_one_value(self):
        script = "!f() {\n  true\n}; f"
        r = FakeRunner(strict=True)
        r.on(["git", "config", "--global", "--get-all"], cp(out=f"{script}\0"))
        r.on(["git", "config", "--global", "--unset-all"], cp(rc=0))
        r.on(["git", "config", "--global", "--add"], lambda a: cp(rc=1) if a[-1] == "" else cp())
        self.set(r)
        self.assertEqual([c["args"][3:] for c in r.calls][-1], ["--add", KEY, script])

    def test_one_file_per_host_and_always_absolute(self):
        a = tokencmd.credential_path({"SAMPAN_CONFIG": "rel/config.toml"}, "https://a.example.com/o/r")
        b = tokencmd.credential_path({"SAMPAN_CONFIG": "rel/config.toml"}, "https://b.example.com:8443/o/r")
        self.assertNotEqual(a, b)
        self.assertTrue(a.is_absolute() and b.is_absolute())
        self.assertTrue(b.name.endswith("b.example.com_8443"))

    def test_a_home_that_cannot_be_read_is_refused(self):
        r = FakeRunner(strict=True)
        self.assertEqual(tokencmd.set_token(r, self.msgs.append, TOKEN, host="git.example.com", env=self.env, home=self.dir / "missing"), 1)
        self.assertEqual(r.calls, [])

    def test_a_first_failure_leaves_no_file_behind(self):
        r = FakeRunner(strict=True)
        r.on(["git", "config", "--global", "--get-all"], cp(rc=1))
        r.on(["git", "config", "--global"], cp(rc=1, err="fatal: unable to write"))
        self.assertEqual(self.set(r), 1)
        self.assertEqual(list(self.cfgdir.iterdir()), [])

    def test_refusals_run_nothing(self):
        r = FakeRunner(strict=True)
        for token in ("", "has space", "a@b", "a:b", "https://h/x", "line\nbreak"):
            with self.subTest(token=token):
                self.assertEqual(self.set(r, token=token), 1)
        self.assertEqual(self.set(r, user="a b"), 1)
        self.env["SAMPAN_REPO"] = "https://u:s3cr3t@git.example.com/o/r"
        self.assertEqual(self.set(r), 1)
        self.assertNotIn("s3cr3t", "\n".join(self.msgs))
        del self.env["SAMPAN_REPO"]  # the default source: nowhere to put a token
        self.assertEqual(self.set(r), 1)
        self.assertIn("公開", self.msgs[-1])
        self.assertEqual((r.calls, list(self.cfgdir.iterdir())), ([], []))

    def test_the_token_goes_only_to_the_host_the_person_named(self):
        r = FakeRunner(strict=True)
        self.assertEqual(self.set(r, host="evil.example.net"), 1)
        self.assertIn("--host", self.msgs[-1])
        self.assertEqual((r.calls, list(self.cfgdir.iterdir())), ([], []))
        self.assertEqual(self.set(self.run_ok(), host="GIT.example.com"), 0)  # case does not matter

    def test_a_home_that_is_not_the_users_is_refused(self):
        r = FakeRunner(strict=True)
        with mock.patch("sampan.tokencmd.os.geteuid", return_value=os.stat(self.dir).st_uid + 1):
            self.assertEqual(self.set(r), 1)
        self.assertIn("sudo -u", self.msgs[-1])
        self.assertEqual((r.calls, list(self.cfgdir.iterdir())), ([], []))

    def test_helper_string_quotes_the_path(self):
        for name in ("plain", "with space", "it's"):
            path = Path("/tmp") / name / "source-credential"
            out = subprocess.run(["sh", "-c", f'{tokencmd.helper_string(path)[1:]}'.replace("; f", "; f get")],
                                 capture_output=True, text=True)
            self.assertNotIn("syntax", out.stderr, name)  # the shell function parses; the file does not exist
            self.assertIn("No such file", out.stderr, name)


class ReadTokenTest(unittest.TestCase):
    def test_a_pipe_is_read_whole_and_stripped(self):
        self.assertEqual(tokencmd.read_token(io.StringIO(f"  {TOKEN}\n"), isatty=False), TOKEN)

    def test_a_terminal_is_asked_without_echo(self):
        self.assertEqual(tokencmd.read_token(io.StringIO(""), isatty=True, ask=lambda prompt: TOKEN + "\n"), TOKEN)

    def test_a_terminal_that_cannot_hide_the_input_is_refused(self):
        import getpass
        import warnings

        def visible(prompt):
            warnings.warn("Can not control echo on the terminal.", getpass.GetPassWarning)
            return TOKEN
        with self.assertRaises(tokencmd.TokenError) as cm:
            tokencmd.read_token(io.StringIO(""), isatty=True, ask=visible)
        self.assertNotIn(TOKEN, str(cm.exception))

    def test_a_bad_token_names_no_value(self):
        for bad in ("", "a b", "https://u:t@h/x"):
            with self.subTest(bad=bad), self.assertRaises(tokencmd.TokenError) as cm:
                tokencmd.read_token(io.StringIO(bad), isatty=False)
            self.assertNotIn("u:t", str(cm.exception))


class RealGitTest(Base):
    """A real git on a throwaway global config (tests/__init__ points GIT_CONFIG_GLOBAL at one): the helper really answers a get,
    and a refused login (erase) does not delete the token."""

    def git(self, *args, stdin=None):
        return subprocess.run(["git", *args], capture_output=True, text=True, input=stdin,
                              env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"})

    def test_get_answers_and_erase_leaves_the_file(self):
        with allow_real_commands("git"):
            self.assertTrue(Path(os.environ["GIT_CONFIG_GLOBAL"]).resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()))  # never the real one
            self.git("config", "--global", "--unset-all", "credential.helper")
            self.git("config", "--global", "--add", "credential.helper", "osxkeychain")
            self.git("config", "--global", "--add", KEY, "store --file=/nonexistent/other")
            self.assertEqual(self.set(real_run), 0, self.msgs)
            helpers = self.git("config", "--global", "--get-all", KEY).stdout.splitlines()
            self.assertEqual(helpers, ["", tokencmd.helper_string(self.path)])  # the old one is gone, the reset comes first
            ask = "protocol=https\nhost=git.example.com\npath=org/sampan\n\n"
            fill = self.git("credential", "fill", stdin=ask)
            self.assertEqual(fill.returncode, 0, fill.stderr)
            self.assertIn(f"password={TOKEN}", fill.stdout)
            self.assertIn("username=sampan-bot", fill.stdout)
            self.git("credential", "reject", stdin=ask + f"username=sampan-bot\npassword={TOKEN}\n\n")  # what git sends on a 401
            self.assertEqual(self.path.read_text(), f"username=sampan-bot\npassword={TOKEN}\n")
            self.assertIn(f"password={TOKEN}", self.git("credential", "fill", stdin=ask).stdout)
            self.assertEqual(self.set(real_run), 0)  # again: the settings do not pile up
            self.assertEqual(len(self.git("config", "--global", "--get-all", KEY).stdout.splitlines()), 2)
            self.git("config", "--global", "--unset-all", "credential.helper")
            self.git("config", "--global", "--unset-all", KEY)


class WhoMayRunItTest(unittest.TestCase):
    """token set (and update --set-repo) are dispatched before the config is loaded: the refusal must not depend on it."""

    def setUp(self):
        p = mock.patch.dict("os.environ")
        p.start()
        self.addCleanup(p.stop)
        os.environ["SAMPAN_CONFIG"] = str(Path(tempfile.mkdtemp()) / "no-config.toml")  # there is no config file

    def cli(self, argv, lookup):
        buf = io.StringIO()
        with redirect_stdout(buf), mock.patch.object(person, "lookup", lookup), \
                mock.patch("sampan.tokencmd.read_token", return_value=TOKEN) as rd, \
                mock.patch("sampan.tokencmd.preflight", return_value=(None, None)), \
                mock.patch("sampan.tokencmd.set_token", return_value=0) as st, \
                mock.patch("sampan.cli._set_repo_inner", return_value=0, create=True):
            rc = cli.main(argv)
        return rc, buf.getvalue(), rd, st

    def test_an_agent_is_refused_and_nothing_is_read_or_stored(self):
        for lookup in (agent_lookup, unsure_lookup):
            rc, text, rd, st = self.cli(["token", "set", "--host", "git.example.com"], lookup)
            self.assertEqual(rc, 2)
            self.assertIn("sampan token set", text)
            rd.assert_not_called()
            st.assert_not_called()

    def test_the_source_is_checked_before_a_token_is_asked_for(self):
        """The public default, or a --host that is not the source's: refused without ever reading the token."""
        with mock.patch.object(person, "lookup", terminal_lookup), mock.patch("sampan.tokencmd.read_token") as rd, \
                mock.patch("sampan.tokencmd.set_token") as st, redirect_stdout(io.StringIO()) as buf:
            rc = cli.main(["token", "set", "--host", "git.example.com"])  # no source set: the default GitHub one
        self.assertEqual(rc, 1)
        self.assertIn("公開", buf.getvalue())
        rd.assert_not_called()
        st.assert_not_called()

    def test_ctrl_c_while_storing_is_a_clean_cancel(self):
        with mock.patch.object(person, "lookup", terminal_lookup), \
                mock.patch("sampan.tokencmd.preflight", return_value=(None, None)), \
                mock.patch("sampan.tokencmd.read_token", return_value=TOKEN), \
                mock.patch("sampan.tokencmd.set_token", side_effect=KeyboardInterrupt), redirect_stdout(io.StringIO()) as buf:
            rc = cli.main(["token", "set", "--host", "git.example.com"])
        self.assertEqual(rc, 130)
        self.assertIn("已取消", buf.getvalue())

    def test_a_person_gets_through(self):
        rc, _text, rd, st = self.cli(["token", "set", "--host", "git.example.com", "--user", "x-bot"], terminal_lookup)
        self.assertEqual(rc, 0)
        self.assertEqual((st.call_args.kwargs["user"], st.call_args.kwargs["host"]), ("x-bot", "git.example.com"))
        self.assertEqual(st.call_args.args[2], TOKEN)

    def test_set_repo_is_refused_for_an_agent_even_without_a_config(self):
        for lookup in (agent_lookup, unsure_lookup):
            rc, text, *_ = self.cli(["update", "--set-repo", SOURCE], lookup)
            self.assertEqual(rc, 2)
            self.assertIn("sampan update --set-repo", text)

    def test_plain_update_is_not_a_persons_alone(self):
        with mock.patch("sampan.cli._update_cmd", return_value=0) as uc, mock.patch.object(person, "lookup", side_effect=AssertionError):
            self.assertEqual(cli.main(["update", "--yes"]), 0)
        uc.assert_called_once()


class SetRepoTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.cfg = self.dir / "config.toml"
        p = mock.patch.dict("os.environ", {"SAMPAN_CONFIG": str(self.cfg), "SAMPAN_STATE_DIR": str(self.dir / "state")})
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop("SAMPAN_REPO", None)

    def call(self, url):
        buf = io.StringIO()
        with redirect_stdout(buf), mock.patch.object(person, "lookup", terminal_lookup):
            rc = cli.main(["update", "--set-repo", url])
        return rc, buf.getvalue()

    def test_writes_the_table_and_keeps_the_rest(self):
        base = 'version = 1\n# mine\n[profiles.a]\nconfig_dir = "~/.claude"\ndefault = true\n'
        self.cfg.write_text(base)
        rc, text = self.call("https://Git.Example.com/org/sampan.git")
        self.assertEqual(rc, 0, text)
        self.assertEqual(self.cfg.read_text(), base + '\n[update]\nrepo = "https://git.example.com/org/sampan"\n')

    def test_no_config_says_to_run_init(self):
        rc, text = self.call(SOURCE)
        self.assertEqual(rc, 1)
        self.assertIn("sampan init", text)
        self.assertFalse(self.cfg.exists())

    def test_a_bad_url_changes_nothing(self):
        self.cfg.write_text("version = 1\n")
        for url in ("https://u:s3cr3t@git.example.com/o/r", "http://git.example.com/o/r", "nonsense"):
            rc, text = self.call(url)
            self.assertEqual(rc, 1)
            self.assertNotIn("s3cr3t", text)
        self.assertEqual(self.cfg.read_text(), "version = 1\n")

    def test_a_change_that_makes_the_config_unreadable_is_put_back_and_says_so(self):
        base = 'version = 1\nupdate.repo = "https://old.example.com/a/b"\n[profiles.a]\nconfig_dir = "~/.claude"\ndefault = true\n'  # the [update] table we would add clashes with this
        self.cfg.write_text(base)
        rc, text = self.call(SOURCE)
        if rc == 0:  # config_edit saw the dotted key and replaced it: then there is nothing to put back
            self.assertIn("git.example.com", self.cfg.read_text())
            return
        self.assertEqual(self.cfg.read_text(), base)
        self.assertIn("update.repo", text)
        self.assertNotIn("本身有問題", text)

    def test_a_config_that_does_not_load_is_put_back_as_it_was(self):
        bad = "version = 1\n[limits]\nenforce = true\n"  # an old key the loader refuses, unrelated to the update source
        self.cfg.write_text(bad)
        rc, text = self.call(SOURCE)
        self.assertEqual(rc, 1)
        self.assertEqual(self.cfg.read_text(), bad)
        self.assertIn("沒有改動", text)


class WriteFailureTest(Base):
    def test_a_file_that_cannot_be_written_is_not_called_a_git_failure(self):
        r = FakeRunner(strict=True)
        r.on(["git", "config", "--global", "--get-all"], cp(rc=1))
        with mock.patch("sampan.tokencmd.atomic_write", side_effect=OSError(28, "No space left on device")):
            self.assertEqual(self.set(r), 1)
        text = "\n".join(self.msgs)
        self.assertIn("憑證檔寫入失敗", text)
        self.assertNotIn("git config 寫入失敗", text)
        self.assertNotIn("git config --global --add", text)  # no git snippet: git was never run
        self.assertEqual([c for c in r.calls if "--add" in c["args"] or "--unset-all" in c["args"]], [])

    def test_ctrl_c_in_the_middle_puts_the_git_settings_back_and_goes_on_up(self):
        calls = []

        def run(args, **kw):
            calls.append(list(args[3:]))
            if args[3:5] == ["--get-all", "-z"]:
                return cp(out="store\0")
            if args[3] == "--add" and sum(1 for c in calls if c[0] == "--add") == 2:
                raise KeyboardInterrupt
            return cp()

        with self.assertRaises(KeyboardInterrupt):
            self.set(run)
        key = "credential.https://git.example.com.helper"
        self.assertEqual(calls[-2:], [["--unset-all", key], ["--add", key, "store"]])  # the old helper is back
        self.assertFalse(self.path.exists())
        self.assertEqual(list(self.cfgdir.glob(".source-credential*")), [])  # and no half-written file

    def test_a_git_that_is_missing_or_not_allowed_is_said_so_without_git_lines(self):
        for run in (lambda args, **kw: cp(rc=127, err="no git"), mock.Mock(side_effect=PermissionError(13, "denied"))):
            self.msgs.clear()
            self.assertEqual(self.set(run), 1)
            text = "\n".join(self.msgs)
            self.assertIn("需要 git", text)
            self.assertNotIn("git config --global", text)
            self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main()
