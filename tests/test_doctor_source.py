"""sampan doctor and a private update source: reachable, git asks only sampan's file, the file is usable, and the two ways
the source can differ from what the person set. Never a token, never git's own error text."""
import os
import re
import stat
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from sampan import tokencmd, update
from sampan.doctor import _credential_file_problem, effective_helpers, run_checks
from tests.fakes import FakeRunner, cp
from tests.helpers import make_env

NOW = datetime(2026, 12, 19, 9, 0, tzinfo=timezone.utc)
SOURCE = "https://git.example.com/org/sampan"
TOKEN = "0123456789abcdef0123456789abcdef01234567"
SHA = "0123456789abcdef0123456789abcdef01234567"


def z(*pairs):
    """`git config --list -z` text: key, newline, value, NUL."""
    return "".join(f"{k}\n{v}\0" for k, v in pairs)


class EffectiveHelpersTest(unittest.TestCase):
    URL = SOURCE

    def test_order_and_resets(self):
        h = effective_helpers
        self.assertEqual(h(z(("credential.helper", "osxkeychain")), self.URL), ["osxkeychain"])
        self.assertEqual(h(z(("credential.helper", "osxkeychain"), ("credential.https://git.example.com.helper", ""),
                              ("credential.https://git.example.com.helper", "mine")), self.URL), ["mine"])
        # the reset first, the other one after it: the other one is still run
        self.assertEqual(h(z(("credential.https://git.example.com.helper", ""), ("credential.helper", "manager")), self.URL), ["manager"])
        self.assertEqual(h("", self.URL), [])

    def test_only_a_matching_section_url_counts(self):
        h = effective_helpers
        for other in ("https://other.example.com", "http://git.example.com", "https://git.example.com:8443",
                      "https://git.example.com/other", "https://*.example.com"):
            self.assertEqual(h(z((f"credential.{other}.helper", "x")), self.URL), [], other)
        for same in ("https://git.example.com", "https://GIT.example.com/", "https://git.example.com/org"):
            self.assertEqual(h(z((f"credential.{same}.helper", "x")), self.URL), ["x"], same)

    def test_a_multi_line_value_is_one_helper_and_other_keys_are_ignored(self):
        script = "!f() {\n true\n}; f"
        self.assertEqual(effective_helpers(z(("user.name", "x"), ("credential.helper", script), ("credential.useHttpPath", "true")), self.URL), [script])


class CredentialFileTest(unittest.TestCase):
    def test_problems(self):
        d = Path(tempfile.mkdtemp())
        f = d / "c"
        self.assertIn("不存在", _credential_file_problem(f))
        f.write_text(f"username=u\npassword={TOKEN}\n")
        f.chmod(0o644)
        self.assertIn("權限", _credential_file_problem(f))
        f.chmod(0o600)
        self.assertEqual(_credential_file_problem(f), "")
        for body in ("username=u\n", "password=x\n", "username=\npassword=\n", ""):
            f.write_text(body)
            self.assertIn("不完整", _credential_file_problem(f), body)


class SourceChecksTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = make_env(self.tmp)
        self.cfgfile = self.tmp / "sampan-config.toml"
        self.env = {"PATH": "/usr/bin", "SAMPAN_CONFIG": str(self.cfgfile), "SAMPAN_REPO": SOURCE}
        self.cred = tokencmd.credential_path(self.env, SOURCE)
        self.cred.parent.mkdir(parents=True, exist_ok=True)

    def good_credential(self):
        self.cred.write_text(f"username=sampan-bot\npassword={TOKEN}\n")
        self.cred.chmod(0o600)

    def runner(self, *, tags=True, helpers=None, git_rc=0):
        r = FakeRunner()
        r.on(["git", "ls-remote"], cp(out=f"{SHA}\trefs/tags/v0.38.1\n") if tags else cp(rc=128, err=f"fatal: could not read Username for 'https://sampan-bot:{TOKEN}@git.example.com'"))
        key = "credential.https://git.example.com.helper"
        helpers = [("", ""), ] if helpers is None else helpers
        want = [(key, ""), (key, tokencmd.helper_string(self.cred))] if helpers == "ours" else helpers
        r.on(["git", "config", "--list"], cp(rc=git_rc, out=z(*want) if want != [("", "")] else ""))
        return r

    def titles(self, r, **kw):
        out = run_checks(self.cfg, r, now=NOW, uid=os.getuid(), sampan_path="/x/sampan", which=lambda n: f"/bin/{n}", env=self.env,
                         platform="linux", current="0.38.1", **kw)
        return [(c.level, c.title) for c in out if "更新來源" in c.title or "憑證" in c.title or "token 檔" in c.title
                or "SAMPAN_REPO" in c.title or "安裝時" in c.title or "開發安裝" in c.title], out

    def test_the_default_source_adds_nothing_and_asks_nothing_twice(self):
        env = {"PATH": "/usr/bin", "SAMPAN_CONFIG": str(self.cfgfile)}
        r = FakeRunner().on(["git", "ls-remote"], cp(out=f"{SHA}\trefs/tags/v0.38.1\n"))
        out = run_checks(self.cfg, r, now=NOW, uid=os.getuid(), sampan_path="/x/sampan", which=lambda n: f"/bin/{n}", env=env,
                         platform="linux", current="0.38.1")
        self.assertFalse([c for c in out if "更新來源" in c.title or "憑證" in c.title])
        self.assertEqual(r.called(["git", "config"]), [])

    def test_git_config_is_read_from_home_not_from_whatever_repo_we_are_in(self):
        self.good_credential()
        r = self.runner(helpers="ours")
        self.titles(r)
        self.assertEqual(r.calls[[c["args"][:3] for c in r.calls].index(["git", "config", "--list"])]["cwd"], str(Path.home()))

    def test_the_helper_with_the_real_path_of_a_symlinked_folder_is_fine(self):
        self.good_credential()
        key = "credential.https://git.example.com.helper"
        helper_real = tokencmd.helper_string(Path(os.path.realpath(self.cred)))
        r = self.runner(helpers=[(key, ""), (key, helper_real)])
        got, _ = self.titles(r)
        self.assertEqual(got, [("ok", "更新來源可連線（git.example.com）（來自環境變數 SAMPAN_REPO）")])

    def test_a_home_that_cannot_be_entered_does_not_stop_doctor(self):
        self.good_credential()
        r = self.runner(helpers="ours")
        orig = r.__call__
        def boom(args, **kw):
            if list(args[:3]) == ["git", "config", "--list"]:
                raise PermissionError(13, "denied")
            return orig(args, **kw)
        got, _ = self.titles(boom)
        self.assertIn(("warn", "讀不到 git 的設定，沒辦法檢查憑證 helper"), got)

    def test_everything_fine(self):
        self.good_credential()
        r = self.runner(helpers="ours")
        got, _ = self.titles(r)
        self.assertEqual(got, [("ok", "更新來源可連線（git.example.com）（來自環境變數 SAMPAN_REPO）")])
        self.assertEqual(len(r.called(["git", "ls-remote"])), 1)  # one lookup for the version and the source check together

    def test_unreachable_is_a_failure_and_prints_nothing_of_git(self):
        self.good_credential()
        got, out = self.titles(self.runner(tags=False, helpers="ours"))
        self.assertEqual(got[0][0], "fail")
        self.assertIn("連不到更新來源", got[0][1])
        text = "\n".join(f"{c.title}\n{c.detail}" for c in out)
        self.assertNotIn(TOKEN, text)
        self.assertNotIn("could not read", text)

    def test_a_helper_before_our_reset_is_cleared_and_fine(self):
        self.good_credential()
        key = "credential.https://git.example.com.helper"
        helpers = [("credential.helper", "osxkeychain"), (key, ""), (key, tokencmd.helper_string(self.cred))]
        got, _ = self.titles(self.runner(helpers=helpers))
        self.assertEqual([lv for lv, _t in got], ["ok"])

    def test_a_helper_after_ours_is_a_warning(self):
        self.good_credential()
        key = "credential.https://git.example.com.helper"
        helpers = [(key, ""), (key, tokencmd.helper_string(self.cred)), ("credential.helper", "osxkeychain")]
        got, out = self.titles(self.runner(helpers=helpers))
        self.assertEqual(got[-1][0], "warn")
        self.assertIn("憑證還會經過其他 helper（osxkeychain）", got[-1][1])
        self.assertIn("可能被存進鑰匙圈", "\n".join(c.detail for c in out if "憑證" in c.title))
        self.assertNotIn(TOKEN, "\n".join(f"{c.title}\n{c.detail}" for c in out))

    def test_a_reset_after_ours_removes_ours(self):
        self.good_credential()
        key = "credential.https://git.example.com.helper"
        helpers = [(key, tokencmd.helper_string(self.cred)), (key, ""), ("credential.helper", "manager")]
        got, _ = self.titles(self.runner(helpers=helpers))
        self.assertIn("不是由 sampan 的專用檔提供（manager）", got[-1][1])

    def test_nothing_or_someone_elses_helper(self):
        self.good_credential()
        got, _ = self.titles(self.runner(helpers=[("credential.helper", "")]))
        self.assertIn("沒有為 git.example.com 設定憑證", got[-1][1])
        got, _ = self.titles(self.runner(helpers=[("credential.helper", "store --file=/x/y")]))
        self.assertIn("不是由 sampan 的專用檔提供（store）", got[-1][1])

    def test_a_missing_or_open_credential_file(self):
        got, _ = self.titles(self.runner(helpers="ours"))
        self.assertTrue(any("token 檔不存在" in t for _, t in got), got)
        self.cred.write_text(f"username=u\npassword={TOKEN}\n")
        self.cred.chmod(0o644)
        got, out = self.titles(self.runner(helpers="ours"))
        self.assertTrue(any("權限太寬" in t for _, t in got), got)
        self.assertNotIn(TOKEN, "\n".join(f"{c.title}\n{c.detail}" for c in out))

    def test_unreadable_git_config_is_a_warning_not_a_pass(self):
        self.good_credential()
        got, out = self.titles(self.runner(helpers="ours", git_rc=128))
        self.assertTrue(any(c.level == "warn" and "讀不到 git 的設定" in c.title for c in out))

    def test_env_and_config_that_disagree(self):
        self.good_credential()
        self.cfgfile.write_text('version = 1\n[update]\nrepo = "https://other.example.com/org/sampan"\n')
        got, out = self.titles(self.runner(helpers="ours"))
        mism = [c for c in out if "跟設定檔的 [update] repo 不一樣" in c.title]
        self.assertEqual([c.level for c in mism], ["warn"])
        self.assertIn("unset SAMPAN_REPO", mism[0].detail)
        self.cfgfile.write_text(f'version = 1\n[update]\nrepo = "{SOURCE}"\n')  # same: nothing to say
        self.assertFalse([c for c in self.titles(self.runner(helpers="ours"))[1] if "不一樣" in c.title])

    def test_the_installed_source_differs(self):
        self.good_credential()
        receipts = Path(tempfile.mkdtemp())
        (receipts / "sampan").mkdir()
        (receipts / "sampan" / "uv-receipt.toml").write_text(
            '[tool]\nrequirements = [{ name = "sampan", git = "https://github.com/royalroylo/sampan?tag=v0.38.0" }]\n')
        r = self.runner(helpers="ours").on(["uv", "tool", "dir"], cp(out=f"{receipts}\n"))
        got, _ = self.titles(r)
        self.assertIn(("warn", "安裝時的來源（github.com）跟設定的來源（git.example.com）不一樣"), got)
        (receipts / "sampan" / "uv-receipt.toml").write_text(
            '[tool]\nrequirements = [{ name = "sampan", git = "https://git.example.com/org/sampan?rev=abc" }]\n')
        self.assertFalse([t for _, t in self.titles(r)[0] if "安裝時" in t])
        (receipts / "sampan" / "uv-receipt.toml").write_text(
            '[tool]\nrequirements = [{ name = "sampan", git = "file:///Users/x/Projects/sampan?rev=feat" }]\n')
        self.assertTrue([t for lv, t in self.titles(r)[0] if lv == "info" and "開發安裝" in t])

    def test_an_unusable_source_is_a_failure_that_names_no_value(self):
        self.env["SAMPAN_REPO"] = "https://u:s3cr3t@git.example.com/org/sampan"
        r = FakeRunner(strict=False)
        _, out = self.titles(r)
        bad = [c for c in out if c.level == "fail" and "不能用" in c.title]
        self.assertEqual(len(bad), 1)
        self.assertNotIn("s3cr3t", "\n".join(f"{c.title}\n{c.detail}" for c in out))


class NoUserInfoAnywhereTest(unittest.TestCase):
    """Nothing printed, handed to uv, or run may carry user:token@ (it would reach ps, uv's install record and the screen)."""
    AT = re.compile(r"://[^/\s]*@")

    def test_update_flow_and_doctor(self):
        from sampan import cli
        shown, argvs = [], []
        d = Path(tempfile.mkdtemp())
        env = {"SAMPAN_REPO": SOURCE, "SAMPAN_CONFIG": str(d / "c.toml"), "SAMPAN_STATE_DIR": str(d / "state")}
        run = FakeRunner().on(["git", "ls-remote"], cp(out=f"{SHA}\trefs/tags/v9.0.0\n")).on(["sampan", "--version"], cp(out="sampan 9.0.0\n"))

        def stream(args, on_line, env=None):
            argvs.append(args)
            return 0
        with mock.patch.dict(os.environ, env), mock.patch("sampan.cli.out", shown.append):
            cli._update_cmd(True, False, run=run, stream=stream, which=lambda n: "/x/uv", current="0.38.0",
                            isatty=lambda: False, state_dir=d / "state", notices=lambda r: [])
            cli._update_cmd(True, True, run=run, stream=stream, which=lambda n: "/x/uv", current="9.0.0",
                            isatty=lambda: False, state_dir=d / "state", notices=lambda r: [])
            cfg = make_env(d)
            checks = run_checks(cfg, run, now=NOW, uid=os.getuid(), sampan_path="/x/sampan", which=lambda n: f"/bin/{n}",
                                env=env, platform="linux", current="0.38.0")
        argvs += [c["args"] for c in run.calls]
        text = "\n".join(shown + [" ".join(a) for a in argvs] + [f"{c.title} {c.detail}" for c in checks])
        self.assertIn("git+https://git.example.com/org/sampan@v9.0.0", text)
        self.assertIsNone(self.AT.search(text), self.AT.search(text))

    def test_a_url_with_userinfo_is_refused_everywhere_it_can_enter(self):
        bad = "https://sampan-bot:s3cr3t@git.example.com/org/sampan"
        d = Path(tempfile.mkdtemp())
        (d / "c.toml").write_text(f'version = 1\n[update]\nrepo = "{bad}"\n')
        with mock.patch.dict(os.environ, {"SAMPAN_CONFIG": str(d / "c.toml")}):
            os.environ.pop("SAMPAN_REPO", None)
            with self.assertRaises(update.RepoError):
                update.repo()
        with mock.patch.dict(os.environ, {"SAMPAN_REPO": bad}):
            with self.assertRaises(update.RepoError):
                update.repo()
        self.assertEqual(stat.S_IMODE(d.stat().st_mode) & 0, 0)


if __name__ == "__main__":
    unittest.main()
