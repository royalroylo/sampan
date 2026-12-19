"""install.sh: syntax and the options that exit before doing anything. The real test is scripts/linux-smoke/install-test.sh."""
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "install.sh"


def sh(*args):
    # a minimal environment with a throwaway HOME: nothing of the real machine is visible to the script
    with tempfile.TemporaryDirectory() as home:
        return subprocess.run(["sh", str(SCRIPT), *args], capture_output=True, text=True, timeout=30,
                              stdin=subprocess.DEVNULL, env={"PATH": "/usr/bin:/bin", "HOME": home})


class InstallShTest(unittest.TestCase):
    def test_syntax(self):
        r = subprocess.run(["sh", "-n", str(SCRIPT)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_everything_runs_from_main_on_the_last_line(self):
        lines = SCRIPT.read_text().rstrip("\n").split("\n")
        self.assertEqual(lines[-1], 'main "$@"')
        self.assertTrue(lines[0].startswith("#!/bin/sh"))

    def test_help_exits_before_doing_anything(self):
        r = sh("--help")
        self.assertEqual(r.returncode, 0)
        for word in ("--yes", "--no-init", "--version"):
            self.assertIn(word, r.stdout)

    def test_unknown_option_fails(self):
        r = sh("--no-such-option")
        self.assertEqual(r.returncode, 1)
        self.assertIn("unknown option", r.stderr)

    def test_version_needs_a_value(self):
        r = sh("--version")
        self.assertEqual(r.returncode, 1)
        self.assertIn("needs a value", r.stderr)

    def test_path_hint_tests_the_original_path_and_init_runs_with_it(self):
        text = SCRIPT.read_text()
        self.assertIn("ORIG_PATH=\"$PATH\"", text)
        self.assertIn('case ":$ORIG_PATH:" in', text)
        self.assertIn('PATH="$ORIG_PATH" "$BIN_DIR/sampan" $init_args', text)
        self.assertNotIn('PATH="$BIN_DIR:$PATH"\n    export PATH', text)  # the adjusted PATH must not leak into the hint

    def test_installer_never_forces_over_foreign_executables(self):
        text = SCRIPT.read_text()
        self.assertIn("tool install --reinstall", text)
        self.assertNotIn("install --force", text)

    def test_no_prompt_of_any_kind_for_the_lookup(self):
        text = SCRIPT.read_text()
        for needle in ("GCM_INTERACTIVE=never", "GIT_TERMINAL_PROMPT=0", "unset GIT_ASKPASS SSH_ASKPASS", "no_prompt git ls-remote", 'no_prompt "$UV" tool install', 'REPO_URL="${SAMPAN_REPO:-$DEFAULT_REPO_URL}"',
                       'FALLBACK_VERSION="v0.39.0"'):
            self.assertIn(needle, text)

    def test_version_without_v_is_normalised(self):
        self.assertIn('case "$VERSION" in "" | v*) ;; *) VERSION="v$VERSION" ;; esac', SCRIPT.read_text())

    def test_macos_checks_xcode_tools_and_probes_homebrew(self):
        text = SCRIPT.read_text()
        for needle in ("xcode-select -p", "xcode-select --install", "/opt/homebrew/bin", "/usr/local/bin"):
            self.assertIn(needle, text)


class StubbedInstallTest(unittest.TestCase):
    """Runs install.sh against stub tmux/uv/git in a throwaway PATH and HOME; the stubs only log their arguments."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.log = self.root / "calls.log"
        self.stub("tmux", "exit 0")
        self.stub("git", "exit 1")  # ls-remote fails: the latest-tag lookup falls back
        self.stub("uv", f'echo "$*" >> {self.log}\ncase "$1 $2" in\n'
                        '"tool dir") echo "$HOME/.local/bin" ;;\n'
                        f'"tool install") echo "prompt=$GIT_TERMINAL_PROMPT gcm=$GCM_INTERACTIVE askpass=${{GIT_ASKPASS-unset}} count=$GIT_CONFIG_COUNT '
                        f'key=$GIT_CONFIG_KEY_0 value=[$GIT_CONFIG_VALUE_0] key1=${{GIT_CONFIG_KEY_1-}}" >> {self.root}/uv-env.log\n'
                        'exit "${STUB_UV_INSTALL_RC:-0}" ;;\nesac')

    def stub(self, name, body):
        path = self.bin / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)

    def run_sh(self, *args, tty=None, install_rc="0", init_rc="0", extra_env=None):
        home = self.root / "home"
        (home / ".local" / "bin").mkdir(parents=True, exist_ok=True)
        env = {"PATH": f"{self.bin}:/usr/bin:/bin", "HOME": str(home), "STUB_UV_INSTALL_RC": install_rc,
               "SAMPAN_INSTALL_TTY": str(tty or self.root / "no-such-tty"), "STUB_INIT_RC": init_rc, **(extra_env or {})}
        return subprocess.run(["sh", str(SCRIPT), *args], capture_output=True, text=True, timeout=30,
                              stdin=subprocess.DEVNULL, env=env)

    def with_init_stubs(self):
        """A fake claude on PATH, a readable tty file and a sampan stub that logs its arguments."""
        self.stub("claude", "exit 0")
        (self.root / "home" / ".local" / "bin").mkdir(parents=True, exist_ok=True)
        sampan = self.root / "home" / ".local" / "bin" / "sampan"
        sampan.write_text(f'#!/bin/sh\necho "sampan $*" >> {self.log}\n[ "$1" = init ] && exit "$STUB_INIT_RC"\nexit 0\n')
        sampan.chmod(0o755)
        tty = self.root / "tty"
        tty.write_text("\n")
        return tty

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_fallback_version_is_installed_with_reinstall_when_the_lookup_fails(self):
        self.run_sh("--no-init")
        self.assertTrue(any(c.startswith("tool install --reinstall git+") and c.endswith("@v0.39.0") for c in self.calls()), self.calls())
        self.assertFalse([c for c in self.calls() if "uninstall" in c])

    PRIVATE = "https://git.example.com:8443/org/sampan"

    def test_the_install_step_never_stops_to_ask_for_credentials(self):
        """uv runs git for a git+https spec: it gets the same no-prompt environment as the version lookup, also past a
        GIT_ASKPASS of the caller and a GIT_CONFIG_COUNT that is already set."""
        self.run_sh("--no-init", "--version", "v0.38.1", extra_env={"GIT_ASKPASS": "/bin/ask", "GIT_CONFIG_COUNT": "1",
                                                                    "GIT_CONFIG_KEY_0": "a.b", "GIT_CONFIG_VALUE_0": "c"})
        line = (self.root / "uv-env.log").read_text()
        self.assertIn("prompt=0 gcm=never askpass=unset count=2 key=a.b value=[c] key1=core.askPass", line)
        self.run_sh("--no-init", "--version", "v0.38.1")
        self.assertIn("count=1 key=core.askPass value=[]", (self.root / "uv-env.log").read_text())

    def test_the_source_has_the_same_normal_form_as_sampan(self):
        """A .git ending, a trailing slash or capitals are the same source; the public default stays the default (no private
        source help, no refusal); a source without a path is refused like sampan's own check does."""
        self.with_init_stubs()
        r = self.run_sh("--no-init", "--version", "v0.38.1", extra_env={"SAMPAN_REPO": "https://GitHub.com/royalroylo/sampan.git/"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("tool install --reinstall git+https://github.com/royalroylo/sampan@v0.38.1", self.calls())
        self.assertNotIn("update source is not saved", r.stdout)
        for bare in ("https://git.example.com", "https://git.example.com/"):
            r = self.run_sh("--no-init", extra_env={"SAMPAN_REPO": bare})
            self.assertEqual(r.returncode, 1)
            self.assertIn("needs a path", r.stderr)

    def test_the_by_hand_steps_follow_sampan_config(self):
        r = self.run_sh("--no-init", extra_env={"SAMPAN_REPO": self.PRIVATE, "SAMPAN_CONFIG": f"{self.root}/cfg dir/config.toml"})
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"'{self.root}/cfg dir/source-credential-git.example.com_8443'", r.stderr)

    def test_the_config_dir_is_a_plain_absolute_path_like_sampans(self):
        for cfg, bad in (("rel/config.toml", True), (f"{self.root}/a/./config.toml", True), (f"{self.root}/a/../config.toml", True)):
            with self.subTest(cfg=cfg):
                r = self.run_sh("--no-init", extra_env={"SAMPAN_REPO": self.PRIVATE, "SAMPAN_CONFIG": cfg})
                self.assertEqual(r.returncode, 1)
                self.assertIn("SAMPAN_CONFIG must be", r.stderr)
        r = self.run_sh("--no-init", extra_env={"SAMPAN_REPO": self.PRIVATE, "SAMPAN_CONFIG": f"{self.root}//cfg//config.toml"})
        self.assertIn(f" {self.root}/cfg/source-credential-git.example.com_8443", r.stderr)
        r = self.run_sh("--no-init", extra_env={"SAMPAN_REPO": self.PRIVATE, "HOME": f"{self.root}/home/"})
        self.assertNotIn("//", r.stderr.replace("https://", ""))

    def test_the_by_hand_line_starts_from_a_fresh_file_and_says_which_shell(self):
        r = self.run_sh("--no-init", extra_env={"SAMPAN_REPO": self.PRIVATE})
        self.assertIn("bash or zsh", r.stderr)
        self.assertRegex(r.stderr, r"rm -f \S+source-credential-git\.example\.com_8443; \( umask 077;")

    def test_what_sampan_refuses_in_a_source_install_sh_refuses_too(self):
        for bad in ("https:///org/x", "https://git.example.com:/o/r", "https://git.example.com:80a/o/r", "https://git.example.com/o:x/r",
                    "https://git.example.com/o/[r]"):
            with self.subTest(bad=bad):
                r = self.run_sh("--no-init", extra_env={"SAMPAN_REPO": bad})
                self.assertEqual(r.returncode, 1)
                self.assertIn("SAMPAN_REPO", r.stderr)

    def test_a_git_config_count_with_a_leading_zero_is_a_number(self):
        self.run_sh("--no-init", "--version", "v0.38.1", extra_env={"GIT_CONFIG_COUNT": "08"})
        self.assertIn("count=9", (self.root / "uv-env.log").read_text())

    def test_a_private_source_without_git_says_so(self):
        # (git cannot be taken off PATH here: macOS ships /usr/bin/git) the check is in front of the lookup and names git
        text = SCRIPT.read_text()
        self.assertIn('is_private_source && ! have git && die "git is required', text)
        self.assertLess(text.index('is_private_source && ! have git'), text.index("VERSION=$(latest_version)"))

    def test_a_source_with_a_token_or_a_query_is_refused_before_anything_runs(self):
        for bad in ("https://sampan-bot:s3cr3t@git.example.com/o/r", "http://git.example.com/o/r", "https://git.example.com/o/r x",
                    "https://git.example.com/o/r'x", "https://git.example.com/o/r&x", "https://git.example.com/o/r$(x)",
                    "https://git.example.com/o/r?a=b", "https://git.example.com/o/r#f", "git.example.com/o/r"):
            with self.subTest(bad=bad):
                r = self.run_sh("--no-init", extra_env={"SAMPAN_REPO": bad})
                self.assertEqual(r.returncode, 1)
                self.assertIn("SAMPAN_REPO", r.stderr)
                self.assertNotIn("s3cr3t", r.stdout + r.stderr)
                self.assertEqual(self.calls(), [])

    def test_a_private_source_that_cannot_be_reached_never_falls_back(self):
        r = self.run_sh("--no-init", extra_env={"SAMPAN_REPO": self.PRIVATE})  # the git stub fails the ls-remote
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.calls(), [])  # nothing was installed
        self.assertNotIn("v0.38.1", r.stdout + r.stderr)
        for needle in ("read -rs T", "source-credential-git.example.com_8443", "credential.https://git.example.com:8443.helper",
                       "test \"$1\" = get", "--version vX.Y.Z", "chmod 600"):
            self.assertIn(needle, r.stderr)

    def test_the_by_hand_helper_is_the_one_sampan_sets(self):
        """install.sh's by-hand lines are what `sampan token set` does: the same file name, the same helper string character for
        character (sampan doctor compares them), also for a HOME with a space or a quote and a host in capitals."""
        import shlex

        from sampan import tokencmd
        for home_name in ("home", "Dev User", "it's"):
            with self.subTest(home=home_name):
                home = self.root / home_name
                (home / ".local" / "bin").mkdir(parents=True, exist_ok=True)
                env = {"PATH": f"{self.bin}:/usr/bin:/bin", "HOME": str(home), "SAMPAN_INSTALL_TTY": str(self.root / "no-tty"),
                       "SAMPAN_REPO": "https://Git.Example.com:8443/org/sampan"}
                r = subprocess.run(["sh", str(SCRIPT), "--no-init"], capture_output=True, text=True, timeout=30,
                                   stdin=subprocess.DEVNULL, env=env)
                self.assertEqual(r.returncode, 1)
                path = home / ".config" / "sampan" / "source-credential-git.example.com_8443"
                lines = [shlex.split(line) for line in r.stderr.splitlines() if line.startswith("  git config")]
                key = "credential.https://git.example.com:8443.helper"
                self.assertEqual(lines, [["git", "config", "--global", "--unset-all", key], ["git", "config", "--global", "--add", key, ""],
                                         ["git", "config", "--global", "--add", key, tokencmd.helper_string(path)]])
                self.assertIn(f"> {shlex.quote(str(path))} )", r.stderr)

    def test_a_given_version_skips_the_lookup_for_a_private_source(self):
        self.run_sh("--no-init", "--version", "0.38.1", extra_env={"SAMPAN_REPO": self.PRIVATE})
        self.assertTrue(any(c == f"tool install --reinstall git+{self.PRIVATE}@v0.38.1" for c in self.calls()), self.calls())

    def test_the_private_source_is_reminded_when_it_is_not_saved(self):
        self.with_init_stubs()  # a sampan binary where uv says the tool bin dir is
        r = self.run_sh("--no-init", "--version", "0.38.1", extra_env={"SAMPAN_REPO": self.PRIVATE})
        self.assertIn(f"SAMPAN_REPO={self.PRIVATE} sampan init", r.stdout)
        self.assertIn(f"sampan update --set-repo {self.PRIVATE}", r.stdout)
        self.assertIn("sampan token set --host git.example.com:8443", r.stdout)
        self.assertIsNone(re.search(r"://[^/\s]*@", r.stdout + r.stderr))  # no user:token@ in anything printed
        cfg = self.root / "home" / ".config" / "sampan"
        cfg.mkdir(parents=True)
        (cfg / "config.toml").write_text("version = 1\n")
        r = self.run_sh("--no-init", "--version", "0.38.1", extra_env={"SAMPAN_REPO": self.PRIVATE})
        self.assertIn(f"sampan update --set-repo {self.PRIVATE}", r.stdout)
        self.assertNotIn("sampan init   ", r.stdout)
        (cfg / "config.toml").write_text("version = 1\n[update]\n")  # a table without the key is not saved either
        r = self.run_sh("--no-init", "--version", "0.38.1", extra_env={"SAMPAN_REPO": self.PRIVATE})
        self.assertIn(f"sampan update --set-repo {self.PRIVATE}", r.stdout)
        (cfg / "config.toml").write_text(f'version = 1\n[update]\nrepo = "{self.PRIVATE}"\n')
        r = self.run_sh("--no-init", "--version", "0.38.1", extra_env={"SAMPAN_REPO": self.PRIVATE})
        self.assertNotIn("is not saved", r.stdout)

    def test_the_public_default_says_nothing_about_a_source(self):
        r = self.run_sh("--no-init")
        self.assertNotIn("update source", r.stdout)

    def test_failed_install_fails_the_script(self):
        r = self.run_sh("--yes", "--no-init", install_rc="1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("failed", r.stderr)

    def test_version_without_v_gets_a_v(self):
        self.run_sh("--yes", "--no-init", "--version", "0.6.1")
        self.assertTrue(any(c.endswith("@v0.6.1") for c in self.calls()), self.calls())
        self.log.unlink()
        self.run_sh("--yes", "--no-init", "--version=v0.6.2")
        self.assertTrue(any(c.endswith("@v0.6.2") for c in self.calls()), self.calls())

    def test_yes_is_passed_through_to_init(self):
        tty = self.with_init_stubs()
        self.run_sh("--yes", tty=tty)
        self.assertIn("sampan init --yes", self.calls())
        self.log.unlink()
        self.run_sh(tty=tty)
        self.assertIn("sampan init", self.calls())
        self.assertNotIn("sampan init --yes", self.calls())

    def test_failing_init_does_not_abort_the_installer(self):
        tty = self.with_init_stubs()
        r = self.run_sh("--yes", tty=tty, init_rc="2")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("sampan init did not finish (exit 2). Run 'sampan init' yourself in a terminal.", r.stdout)
        self.assertIn("sampan --version", self.calls())


if __name__ == "__main__":
    unittest.main()
