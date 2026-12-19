"""A whole exchange between two machines, then a search of everything either side wrote or printed for what must never be
there (the text of a message, a secret, the owner key), and of the files for permissions that are too open."""
import json
import os
import stat
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from sampan import hubcheck, hubcmd, remote
from sampan.connect import load_keys
from tests import test_hub_e2e as e2e
from tests.fakes import FakeRunner
from tests.helpers import no_systemd
from tests.loopback import needs_loopback

BODY = "SENTINEL-BODY-7c1e please run the tests"
SECRET = "SENTINEL-SECRET-91ab"
REASON = f"lost it; CLIENT_SECRET={SECRET} Authorization: Bearer {SECRET}\nsecond line"


class LeakTest(unittest.TestCase):
    submit = e2e.E2E.submit

    def setUp(self):  # noqa: D102  the exchange's own setUp, then the same answer from systemd on every host
        e2e.E2E.setUp(self)
        no_systemd(self)  # the same answer on every host

    def everything(self):
        """Every text a person or a file could end up with, from both machines and the hub."""
        texts = {}
        for m in (self.laptop, self.desktop):
            state = Path(m.cfg.state_dir)
            for name in ("actions.log", "actions.log.1", "connect.out.log", "connect.err.log"):
                if (state / name).exists():
                    texts[f"{m.name}:{name}"] = (state / name).read_text()
            out = []
            hubcmd.cmd_status(m.cfg, FakeRunner(strict=True), out.append, now=self.clock(), platform="linux")
            texts[f"{m.name}:status"] = "\n".join(out)
            texts[f"{m.name}:checks"] = json.dumps(hubcheck.client_checks(m.cfg, FakeRunner(strict=True), now=self.clock(), platform="linux",
                                                                          sampan_path="/opt/sampan"), ensure_ascii=False)
        folder = Path(self.hub.path).parent
        texts["hub:audit table"] = json.dumps(self.hub.audit_log(1000), ensure_ascii=False)
        texts["hub:audit.log"] = (folder / "audit.log").read_text()
        args = type("A", (), {"db": str(self.hub.path), "listen": None})()
        out = []
        hubcmd.cmd_hub_status(args, out.append, run=FakeRunner(strict=True), platform="linux", now=self.clock())
        texts["hub:status"] = "\n".join(out)
        out = []
        hubcmd.cmd_machines(args, out.append)
        hubcmd.cmd_audit(type("A", (), {"db": str(self.hub.path), "limit": 1000, "since": None, "event": None})(), out.append)
        texts["hub:machines+audit"] = "\n".join(out)
        with urllib.request.urlopen(self.server.url + "/health") as r:
            texts["hub:/health"] = r.read().decode()
        try:
            urllib.request.urlopen(urllib.request.Request(self.server.url + "/v1/hello", data=b"{}", method="POST",
                                                          headers={"Authorization": "Bearer nonsense-" + SECRET, "User-Agent": e2e.UA}))
        except urllib.error.HTTPError as e:
            texts["hub:401 body"] = e.read().decode()
        return texts

    def exchange(self):
        d = self.submit(BODY)
        self.laptop.tick()
        self.desktop.tick()
        self.laptop.tick()
        for _ in range(3):  # failed logins, a refused name
            try:
                urllib.request.urlopen(urllib.request.Request(self.server.url + "/v1/hello", data=b"{}", method="POST",
                                                              headers={"Authorization": f"Bearer {SECRET}", "User-Agent": e2e.UA}))
            except urllib.error.HTTPError:
                pass
        self.hub.revoke("desktop", reason=REASON)
        self.desktop.tick()
        self.laptop.tick()
        return d

    @needs_loopback
    def test_no_log_output_or_response_holds_the_text_a_secret_or_the_key(self):
        self.exchange()
        key_lines = [ln.partition(":")[2].strip() for ln in remote.key_path(self.laptop.cfg).read_text().splitlines() if ":" in ln]
        self.assertTrue(key_lines and all(len(k) > 20 for k in key_lines))
        for where, text in self.everything().items():
            self.assertTrue(text is not None, where)
            for needle in (BODY, "SENTINEL-BODY", SECRET, *key_lines):
                self.assertNotIn(needle, text, f"{needle[:14]}… found in {where}")

    @needs_loopback
    def test_the_audit_trail_still_says_what_happened(self):
        self.exchange()
        text = self.everything()["hub:machines+audit"]
        for action in ("machine-revoked", "auth-failed", "machine-registered", "machine-approved"):
            self.assertIn(action, text)

    @needs_loopback
    def test_the_health_answer_is_exactly_ok_and_proto(self):
        self.exchange()
        with urllib.request.urlopen(self.server.url + "/health") as r:
            self.assertEqual(json.loads(r.read()), {"ok": True, "proto": 1})

    @needs_loopback
    def test_every_file_either_side_keeps_is_private(self):
        self.exchange()
        for m in (self.laptop, self.desktop):
            owner_key = load_keys(remote.key_path(m.cfg))
            self.assertTrue(owner_key)
            for root in (Path(m.cfg.state_dir), remote.hub_dir(m.cfg)):
                for path in root.rglob("*") if root.exists() else ():
                    mode = stat.S_IMODE(path.stat().st_mode)
                    if path.is_file() and path.name not in ("machine.toml",):
                        self.assertEqual(mode & 0o077, 0, f"{path} is {mode:o}")
        folder = Path(self.hub.path).parent
        for name in ("hub.db", "hub.db-wal", "hub.db-shm", "audit.log"):
            if (folder / name).exists():
                self.assertEqual(stat.S_IMODE((folder / name).stat().st_mode) & 0o077, 0, name)

    @needs_loopback
    def test_files_made_under_a_loose_umask_are_still_private(self):
        old = os.umask(0o022)
        self.addCleanup(os.umask, old)
        self.exchange()
        for m in (self.laptop, self.desktop):
            for name in ("remote.db", "actions.log", "log.salt"):
                path = Path(m.cfg.state_dir) / name
                if path.exists():
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode) & 0o077, 0, f"{m.name}:{name}")


if __name__ == "__main__":
    unittest.main()
