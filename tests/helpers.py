import contextlib
import os
import time
from pathlib import Path

from sampan.config import load_config
from sampan.status import State, StatusRow

TOML = """
version = 1

[marketplaces]
claude-plugins-official = "anthropics/claude-plugins-official"
my-plugins = "owner/my-plugins"

[profiles.alice]
config_dir = "~/.claude"
default = true
label = "alice@example.com"
plugins = ["tools@my-plugins", "superpowers@claude-plugins-official"]

[profiles.work]
config_dir = "~/.claude-profiles/work"
label = "work@example.com"
plugins = ["tools@my-plugins"]
"""


def register(cfg, *names):
    """Put sessions with these names in the registry (folders.json refers to sessions by their registry id)."""
    from sampan.registry import Row, write_rows
    write_rows(cfg.registry_path, [Row(n, "claude", "alice", f"00000000-0000-4000-8000-{i:012d}", "/c")
                                   for i, n in enumerate(names)], "t", cfg.history_dir)


def make_env(tmp: Path, toml: str = TOML):
    home = tmp / "home"
    (home / ".claude" / "projects").mkdir(parents=True, exist_ok=True)
    (home / ".claude-profiles" / "work").mkdir(parents=True, exist_ok=True)
    path = tmp / "config.toml"
    path.write_text(toml)
    return load_config(path, home=home, state_dir=tmp / "state")


def km_source(r):
    """known_marketplaces.json source: owner/repo -> github, URL -> git, None -> local directory."""
    if not r:
        return {"source": "directory", "path": "/x"}
    if "://" in r or r.startswith("git@"):
        return {"source": "git", "url": r}
    return {"source": "github", "repo": r}


# POSIX TZ strings for the zones the tests use, so they do not depend on tzdata being installed (minimal Linux images have none)
POSIX_TZ = {"Asia/Tokyo": "JST-9", "Asia/Taipei": "CST-8", "America/New_York": "EST5EDT,M3.2.0,M11.1.0"}


@contextlib.contextmanager
def local_tz(name):
    """Run with the machine's local timezone set to `name` (e.g. "Asia/Tokyo"), then restore it."""
    old = os.environ.get("TZ")
    os.environ["TZ"] = POSIX_TZ.get(name, name)
    time.tzset()
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old
        time.tzset()


def status_row(name, state=State.RUNNING, *, agent="claude", profile="alice", agent_status="idle", tokens=None,
               sid="x", last=None, detail="", pane=None, tmux_alive=None, alias="", id="", model="", registry=None,
               live=None, sid_live=False):
    """A StatusRow for the ui tests; the one place that knows the row's field order. tmux_alive None: alive unless the
    state says there is no tmux (stopped, retired)."""
    if tmux_alive is None:
        tmux_alive = state not in (State.STOPPED, State.RETIRED)
    if registry is None:
        registry = "" if state in (State.UNREGISTERED, State.NO_AGENT) else ("retired" if state == State.RETIRED else "active")
    if live is None:
        live = ("running" if state in (State.RUNNING, State.AGENT_MISMATCH, State.PROFILE_MISMATCH, State.MULTI)
                else "unknown" if state == State.UNKNOWN else "stopped")
    return StatusRow(name, agent, profile, sid, state, detail, agent_status, last, tokens, pane=pane,
                     tmux_alive=tmux_alive, id=id, alias=alias, model=model, registry=registry, live=live, sid_live=sid_live)


def as_macos():
    """For setUpModule: the memory sampler reads the machine through the fake sysctl / vm_stat, whatever the host is
    (on Linux CI it would otherwise read the real /proc)."""
    import unittest
    from unittest import mock

    from sampan import resources
    p = mock.patch.object(resources, "PLATFORM", "darwin")
    p.start()
    unittest.addModuleCleanup(p.stop)


def no_systemd(test, problem="no systemd in tests"):
    """For a test that reaches sampan's systemd check on a Linux platform: answer it the same on every host. Without this
    the answer is whatever the machine says: a CI runner has /run/systemd/system and a real systemctl (the strict fake runner
    then has no rule for it, or the guard blocks the real call), a laptop and a bare container have neither."""
    from unittest import mock
    patch = mock.patch("sampan.service.systemd_problem", return_value=problem)
    patch.start()
    test.addCleanup(patch.stop)

