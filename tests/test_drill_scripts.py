"""The hub drills (scripts/hub-drill): `--self-test` runs the whole drill against a throwaway hub and two machines in a temp
folder; it must pass, leave nothing behind, never touch the real HOME, and never print a key, token or secret."""
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.loopback import needs_loopback

DRILL = Path(__file__).resolve().parent.parent / "scripts" / "hub-drill"
SRC = Path(__file__).resolve().parent.parent / "src"


def run_drill(test, name, extra=(), env_extra=None):  # extra: more arguments after --self-test
    home = Path(tempfile.mkdtemp())
    test.addCleanup(shutil.rmtree, home, True)
    tmpdir = Path(tempfile.mkdtemp())
    test.addCleanup(shutil.rmtree, tmpdir, True)
    wrapper = home / "sampan"
    wrapper.write_text(f'#!/bin/sh\nPYTHONPATH="{SRC}" exec "{sys.executable}" -m sampan "$@"\n')
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR)
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), "TMPDIR": str(tmpdir), "SAMPAN_BIN": str(wrapper),
           "SAMPAN_DRILL_PY": sys.executable, "PYTHONPATH": str(SRC), **(env_extra or {})}
    done = subprocess.run(["sh", str(DRILL / name), "--self-test", *extra], env=env, capture_output=True, text=True, timeout=240,
                          stdin=subprocess.DEVNULL)
    return done, home, tmpdir


class DrillTest(unittest.TestCase):
    def check(self, name, must_say, env_extra=None):
        done, home, tmpdir = run_drill(self, name, env_extra=env_extra)
        text = done.stdout + done.stderr
        self.assertEqual(done.returncode, 0, text)
        self.assertIn("演練通過", done.stdout)
        self.assertNotIn("FAIL", done.stdout)
        for line in must_say:
            self.assertIn(line, done.stdout)
        self.assertEqual(list(tmpdir.iterdir()), [], "the drill left its temp folder behind")
        self.assertEqual([p.name for p in home.iterdir()], ["sampan"], "the drill wrote into HOME")
        # nothing that looks like a key, a token or a secret (32+ characters of base64url) was printed
        self.assertIsNone(re.search(r"[A-Za-z0-9_-]{32,}", text), "a long secret-looking string was printed")
        self.assertNotIn("stub.", text)

    @needs_loopback
    def test_the_revoke_drill_passes_and_leaves_nothing_behind(self):
        self.check("revoke.sh", ["撤銷後 desktop 的下一次 hello 就被拒", "重新登記後 laptop → desktop 又送得到"])

    @needs_loopback
    def test_the_rotate_drill_passes_including_the_unknown_kid_mistake(self):
        self.check("rotate.sh", ["desktop 丟掉它：unknown-kid", "退役後 laptop → desktop 仍通", "兩台都只剩 k2"])

    @needs_loopback
    def test_the_person_drill_passes_and_leaves_nothing_behind(self):
        self.check("person.sh", ["alice 看不到 bob", "bob 不受影響", "不同意：exit 3", "核准後機器是 active", "connect consent 之後稽核沒有 consent-mismatch", "同一個帳號再登入不用再輸入同意", "整段下來（含登出再登入）稽核沒有 consent-mismatch"])

    @needs_loopback
    def test_both_drills_also_pass_with_the_hub_on_a_unix_socket(self):
        for name in ("revoke.sh", "rotate.sh"):
            done, home, tmpdir = run_drill(self, name, extra=("--unix",))
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn("演練通過", done.stdout)
            self.assertIn("Unix socket（權限 srw-------）", done.stdout)
            self.assertEqual(sorted(Path("/tmp").glob("sampan-drill-sock.*")), [], "the socket folder was left behind")
            self.assertEqual(list(tmpdir.iterdir()), [])

    @needs_loopback
    def test_a_slow_start_of_the_stub_and_the_hub_is_waited_for_not_raced(self):
        # the fake token endpoint and the hub each start 11 seconds late: longer than the 5 and 10 seconds v0.30.0 waited
        self.check("revoke.sh", ["重新登記後 laptop → desktop 又送得到"], env_extra={"SAMPAN_DRILL_START_DELAY": "11"})

    def test_the_scripts_refuse_without_a_mode(self):
        for name in ("revoke.sh", "rotate.sh"):
            done = subprocess.run(["sh", str(DRILL / name)], capture_output=True, text=True, stdin=subprocess.DEVNULL)
            self.assertEqual(done.returncode, 2, name)
            self.assertIn("usage", done.stderr)

    def test_the_real_mode_of_revoke_needs_the_machine_name(self):
        done = subprocess.run(["sh", str(DRILL / "revoke.sh"), "--real"], capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(done.returncode, 2)


class StubIdpTest(unittest.TestCase):
    @needs_loopback
    def test_the_stub_hands_out_a_token_only_for_a_right_secret(self):
        import json
        import subprocess as sp
        import time
        import urllib.error
        import urllib.parse
        import urllib.request
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        (d / "clients").write_text("client-a s3cret\n")
        proc = sp.Popen([sys.executable, "-I", str(DRILL / "stubidp.py"), str(d / "clients"), str(d / "port")],
                        env={**os.environ, "SAMPAN_DRILL_START_DELAY": "6"})
        self.addCleanup(proc.wait)
        self.addCleanup(proc.terminate)
        for _ in range(600):  # up to a minute: a slow runner must not decide this test
            if (d / "port").exists() and (d / "port").read_text():
                break
            self.assertIsNone(proc.poll(), "the stub exited before it listened")
            time.sleep(0.1)
        else:
            self.fail("the stub did not write its port in a minute")
        url = f"http://127.0.0.1:{(d / 'port').read_text()}/token"

        def call(secret):
            data = urllib.parse.urlencode({"client_id": "client-a", "client_secret": secret}).encode()
            try:
                with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=5) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())
        status, body = call("s3cret")
        self.assertEqual((status, body["access_token"]), (200, "stub.client-a.sub-client-a"))
        self.assertEqual(call("wrong")[0], 401)
        self.assertEqual(call("")[0], 401)
        (d / "clients").write_text("client-a other\n")  # read again on every request
        self.assertEqual(call("s3cret")[0], 401)
        self.assertEqual(call("other")[0], 200)


if __name__ == "__main__":
    unittest.main()
