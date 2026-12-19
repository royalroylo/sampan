"""What doctor and status print on a machine with no [ctx], no ctx.json, no ctx-alerts.json and no [tree] (0.39 P2).

The golden files in tests/golden/ were made at the P2 base commit, before any P2 change; test_ctx_golden compares them
with what runs now, so a P2 change that makes a quiet machine print one more line fails there.
"""
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from sampan import doctor, status, update
from sampan.registry import Row, write_rows
from tests.fakes import FakeRunner
from tests.helpers import TOML, make_env

NOW = datetime(2026, 12, 12, 11, 0, 0, tzinfo=timezone.utc)
ID = "11111111-0000-4000-8000-000000000001"
GOLDEN = Path(__file__).parent / "golden"


def render():
    """{"doctor": [[level, title, detail], ...], "status": [line, ...]} for a quiet machine; the temp folder is <TMP>."""
    tmp = Path(tempfile.mkdtemp())
    try:
        cfg = make_env(tmp, TOML)
        write_rows(cfg.registry_path, [Row("s1", "claude", "alice", "x1", "/c", id=ID)], "t", cfg.history_dir)
        with mock.patch.object(update, "current_version", lambda: "0.37.0"):
            checks = doctor.run_checks(cfg, FakeRunner(), now=NOW, uid=os.getuid(), sampan_path="/x/sampan",
                                       which=lambda n: f"/bin/{n}", env={"PATH": "/usr/bin"}, platform="linux",
                                       current="0.37.0", latest_fn=lambda: "0.37.0")
        lines = []
        status.cmd_status(cfg, FakeRunner(), lines.append)
        lines = [ln.split("｜記憶體")[0] for ln in lines]  # memory and load change from run to run
        raw = {"doctor": [[c.level, c.title, c.detail] for c in checks], "status": lines}
        return _norm(raw, str(tmp))
    finally:
        __import__("shutil").rmtree(tmp, ignore_errors=True)


def _norm(x, tmp):
    if isinstance(x, str):
        return x.replace(tmp, "<TMP>")
    if isinstance(x, list):
        return [_norm(i, tmp) for i in x]
    if isinstance(x, dict):
        return {k: _norm(v, tmp) for k, v in x.items()}
    return x
