"""Whether a newer sampan exists, and the update when the user presses U in the ui.

Source repo = SAMPAN_REPO, else [update] repo in config.toml, else the public default (repo()); an https URL without
user:token@ (validate_repo). Latest version = the highest vX.Y.Z tag in the source repo (git ls-remote, 10 s timeout); the
result is cached with the repo it came from in <state_dir>/update-check.json and the network is not touched again for 6
hours. If it cannot be determined (offline, no permission, timeout) it counts as unknown and nothing is shown. A dev version (0.4.6.dev3+gabc) counts as 0.4.6, i.e. not older than v0.4.6;
unparseable version numbers are not announced.

Update: uv tool install --reinstall git+REPO@v<latest> (pinned to the latest tag found; unpinned if none was found), then confirm
the version with a fresh child process sampan --version. (uv tool upgrade is not tried: it does nothing for an install pinned to a
tag, and it follows the source recorded at install time.) Child processes that reach the network get git_env(): they never stop
to ask for credentials. All child processes go through injectable run/stream, so tests never touch the network or a real installation.
U in the ui and sampan update re-check now (force, skipping the cache); with force, do_update returns True when the reinstall exits 0 even if the version did not change.
The scheduled sampan save does not check.

After `sampan update` (and U in the ui): after_update_notices names the sessions whose `sampan mcp serve` started
before this install (they still run the old code until restarted) and says when Codex's sampan tables need
`sampan mcp install`. An update from 0.16 ran 0.16's code, which knows nothing of this, so the 0.17 migration leaves
NOTICE_MARKER in the state dir and the next command that may print shows the notices once (show_pending_notices).
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import threading
import tomllib
from datetime import datetime, timedelta, timezone
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as metadata_version
from pathlib import Path
from urllib.parse import urlsplit

from . import paths, procs
from .fsutil import PRIVATE_FILE, atomic_write, private_dir
from .tmux import Tmux

DEFAULT_REPO = "https://github.com/royalroylo/sampan"
REPO_ENV = "SAMPAN_REPO"
PACKAGE = "sampan"
TTL = timedelta(hours=6)
TIMEOUT = 10
CACHE = "update-check.json"


class RepoError(ValueError):
    """An update source that is not acceptable. The message never contains the URL (it may carry a token)."""


def validate_repo(url, *, allow_insecure=False):
    """The normal form of an update source: https://host[:port]/path, no .git, no trailing slash, lower-case host.
    A user:token@ part, whitespace, control characters, a query or a fragment are refused (a token in the URL would reach
    ps, uv's install record and the printed command). http:// and file:// only with allow_insecure, which tests pass:
    nothing in the program or its settings turns it on."""
    if not isinstance(url, str) or not url.strip() or url != url.strip():
        raise RepoError("更新來源要是 https 網址")
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url):
        raise RepoError("更新來源不可含空白或控制字元")
    if "@" in url:
        raise RepoError("更新來源不可含帳號或 token（user:token@）；token 用 sampan token set 設定")
    if "?" in url or "#" in url:
        raise RepoError("更新來源不可含 ? 或 #")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise RepoError("更新來源不是有效的網址") from None
    ok = ("https", "http", "file") if allow_insecure else ("https",)
    if parts.scheme not in ok:
        raise RepoError("更新來源要是 https 網址" if not allow_insecure else "更新來源的通訊協定不認得")
    if parts.scheme != "file" and not parts.hostname:
        raise RepoError("更新來源缺少主機")
    path = parts.path.rstrip("/")
    if not re.fullmatch(r"[A-Za-z0-9._~/%+=,-]*", path):
        raise RepoError("更新來源的路徑只能有英數字與 . _ ~ / % + = , -")
    if path.endswith(".git"):
        path = path[:-4]
    if parts.scheme != "file" and not path.strip("/"):
        raise RepoError("更新來源缺少路徑")
    host = (parts.hostname or "").lower()
    if parts.scheme != "file" and not re.fullmatch(r"[a-z0-9.-]+|[0-9a-f:.]+", host):
        raise RepoError("更新來源的主機名稱不對")
    if ":" in host:
        host = f"[{host}]"
    netloc = host + (f":{port}" if port else "")
    return f"{parts.scheme}://{netloc}{path}"


def configured_repo(env=None):
    """[update] repo of config.toml read straight from the file (no load_config: `sampan update` and `sampan token set` work on
    a machine without a config, and a broken unrelated setting must not stop an update). Missing, unreadable or without the key → None."""
    env = os.environ if env is None else env
    try:
        data = tomllib.loads(paths.config_path(env).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    table = data.get("update")
    value = table.get("repo") if isinstance(table, dict) else None
    return value if isinstance(value, str) else None


def repo_origin(env=None):
    """Where repo() takes the source from: "env" (SAMPAN_REPO), "config" ([update] repo) or "default"."""
    env = os.environ if env is None else env
    if env.get(REPO_ENV):
        return "env"
    return "config" if configured_repo(env) is not None else "default"


def repo(env=None, *, allow_insecure=False):
    """The update source: SAMPAN_REPO, else [update] repo, else DEFAULT_REPO. Raises RepoError for one that is not acceptable
    (never falls back to the default behind the user's back)."""
    env = os.environ if env is None else env
    value = env.get(REPO_ENV) or configured_repo(env)
    return validate_repo(value, allow_insecure=allow_insecure) if value else DEFAULT_REPO


def reinstall_cmd(tag=None, *, source=None):
    """uv tool install --reinstall from the source repo, pinned to vTAG when the tag is known (else unpinned)."""
    return ["uv", "tool", "install", "--reinstall", f"git+{source or repo()}" + (f"@v{tag}" if tag else "")]


def git_env(base=None):
    """The environment of a child process that reaches the network: git never stops to ask for credentials (no terminal
    prompt, no Git Credential Manager window, no askpass program of an editor or of Windows)."""
    env = dict(os.environ if base is None else base)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"
    for k in ("GIT_ASKPASS", "SSH_ASKPASS", "SSH_ASKPASS_REQUIRE"):
        env.pop(k, None)
    # a core.askPass program in the user's git settings is a prompt too: blank it for this child (git 2.31+; older ones ignore it)
    try:
        n = int(env.get("GIT_CONFIG_COUNT") or 0)
    except ValueError:
        n = 0
    env.update({"GIT_CONFIG_COUNT": str(n + 1), f"GIT_CONFIG_KEY_{n}": "core.askPass", f"GIT_CONFIG_VALUE_{n}": ""})
    return env


def installed_source(run=None):
    """The source the installed sampan was installed from, in validate_repo's normal form (the query uv records, ?rev= or
    ?tag=, is dropped; a file:// development install is returned as it is). Unreadable or unknown shape → None."""
    run = run or _run
    try:
        r = run(["uv", "tool", "dir"])
        if r.returncode != 0:
            return None
        text = (Path((r.stdout or "").strip()) / PACKAGE / "uv-receipt.toml").read_text(encoding="utf-8")
        reqs = tomllib.loads(text)["tool"]["requirements"]
        git = next(q["git"] for q in reqs if q.get("name") == PACKAGE and isinstance(q.get("git"), str))
        parts = urlsplit(git)
        return validate_repo(parts._replace(query="", fragment="").geturl(), allow_insecure=True)
    except (OSError, ValueError, KeyError, StopIteration, TypeError):
        return None


_TAG = re.compile(r"refs/tags/v(\d+)\.(\d+)\.(\d+)$")
_BASE = re.compile(r"v?(\d+)\.(\d+)\.(\d+)(?:$|[.+\-]|[a-z])")


def _now():
    return datetime.now(timezone.utc)


def current_version():
    """Generated from the git tag at install time (hatch-vcs), e.g. 0.2.0, 0.2.1.dev3+g79b7d82."""
    try:
        return metadata_version(PACKAGE)
    except PackageNotFoundError:
        return "unknown"


def _run(args, *, env=None):
    """run with a timeout: timeout → rc 124, program not found → rc 127. stdin is not the terminal (git will not stop to ask for credentials)."""
    try:
        return subprocess.run(list(args), env=env, capture_output=True, text=True, timeout=TIMEOUT,
                              stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(list(args), 124, "", "timeout")
    except OSError as e:
        return subprocess.CompletedProcess(list(args), 127, "", str(e))


def _stream(args, on_line, env=None):
    """Run args, handing stdout/stderr to on_line line by line; returns the exit code (127 if the program is not found)."""
    try:
        p = subprocess.Popen(list(args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             text=True, bufsize=1, env=env)
    except OSError as e:
        on_line(str(e))
        return 127
    with p:
        for line in p.stdout:
            on_line(line.rstrip("\n"))
    return p.wait()


def base_version(v):
    """(major, minor, patch) of a version; a dev version uses its base. Unparseable, or 0.0.0+unknown (no git info) → None."""
    if not v or "unknown" in v:
        return None
    m = _BASE.match(v.strip())
    return tuple(int(x) for x in m.groups()) if m else None


_CLEAN = re.compile(r"v?(\d+\.\d+\.\d+)$")


def clean_release(v):
    """"0.6.1" for a clean release version (no dev or local part), else None: the tag to pin a reinstall to when the latest is unknown."""
    m = _CLEAN.match((v or "").strip())
    return m.group(1) if m else None


def _highest(stdout):
    found = []
    for line in (stdout or "").splitlines():
        m = _TAG.search(line.strip())
        if m:
            found.append(tuple(int(x) for x in m.groups()))
    return ".".join(map(str, max(found))) if found else None


def probe(run=_run, source=None):
    """(latest tag or None, reason): one git ls-remote of the source. reason is "" on success, "none" when the repo answered with no
    vX.Y.Z tag, "timeout", "error" for any other failure. The raw git output is never returned (it may name the URL)."""
    try:
        r = run(["git", "ls-remote", "--tags", "--refs", source or repo()], env=git_env())
    except Exception:  # noqa: BLE001  a failed version check must not affect anything
        return None, "error"
    if r.returncode == 124:
        return None, "timeout"
    if r.returncode != 0:
        return None, "error"
    latest = _highest(r.stdout)
    return latest, "" if latest else "none"


def latest_tag(run=_run):
    """The highest vX.Y.Z in the repo (without the v, e.g. "0.4.6"); None on any failure (an unusable source included)."""
    try:
        return probe(run)[0]
    except RepoError:
        return None


def newer(current, latest):
    """True only if latest is newer than current; False if either is unparseable (nothing is shown)."""
    cur, new = base_version(current), base_version(latest)
    return cur is not None and new is not None and new > cur


# ── cache ──


def _current_source():
    """The normal form of the configured source, or None when it is not acceptable (the cache is then neither read nor written)."""
    try:
        return repo()
    except RepoError:
        return None


def read_cache(state_dir, source=None):
    """(latest or None, checked_at); file missing or broken → None. source: the repo the answer must come from; a cache written
    for another source is no answer (a file without a repo field was written for the default)."""
    try:
        data = json.loads((Path(state_dir) / CACHE).read_text())
        at = datetime.fromisoformat(data["checked_at"])
        latest = data["latest"]
        cached_from = data.get("repo", DEFAULT_REPO)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if at.tzinfo is None or not (latest is None or isinstance(latest, str)):
        return None
    if source is not None and cached_from != source:
        return None
    return latest, at


def write_cache(state_dir, latest, at, source=None):
    path = Path(state_dir) / CACHE
    try:
        private_dir(path.parent)
        data = {"checked_at": at.isoformat(), "latest": latest, "repo": source or DEFAULT_REPO}
        atomic_write(path, json.dumps(data) + "\n", mode=PRIVATE_FILE)
    except OSError:
        pass


def fresh(at, now):
    return at is not None and timedelta(0) <= now - at < TTL


def check(state_dir, *, run=_run, now=_now, force=False):
    """(latest or None, checked_at): use the cache while it is fresh (within 6 hours), otherwise query the network and write the cache back (null is recorded too if nothing was found).
    force=True: skip the cache and query now (U in the ui, sampan update)."""
    t = now()
    source = _current_source()
    if source is None:
        return None, t
    cached = None if force else read_cache(state_dir, source)
    if cached is not None and fresh(cached[1], t):
        return cached
    latest = latest_tag(run)
    write_cache(state_dir, latest, t, source)
    return latest, t


def _thread(fn):
    threading.Thread(target=fn, daemon=True, name="sampan-update-check").start()


class Checker:
    """For the ui: start() checks in the background (the list appears first), tick() re-checks while waiting for a key if the cache has expired; hint() is the line to show."""

    def __init__(self, current, state_dir, *, run=_run, now=_now, spawn=_thread):
        self.current, self.state_dir, self.run, self.now, self._spawn = current, state_dir, run, now, spawn
        self.latest, self.checked_at = None, None
        self._busy = False

    def load_cache(self):
        """Read the cache only (however old, no network): for --plain."""
        cached = read_cache(self.state_dir, _current_source())
        if cached is not None:
            self.latest, self.checked_at = cached

    def refresh(self, force=False):
        self.latest, self.checked_at = check(self.state_dir, run=self.run, now=self.now, force=force)

    def _bg(self):
        try:
            self.refresh()
        except Exception:  # noqa: BLE001  a failed background check is treated as unknown
            pass
        finally:
            self._busy = False

    def start(self):
        if self._busy:
            return
        self._busy = True
        self._spawn(self._bg)

    def tick(self):
        if not self._busy and not fresh(self.checked_at, self.now()):
            self.start()

    def available(self):
        """Return the newer version if there is one (e.g. "0.4.6"), otherwise None."""
        return self.latest if newer(self.current, self.latest) else None

    def hint(self):
        new = self.available()
        return f"有新版 v{new}（目前 {self.current}），按 U 更新" if new else None


# ── update ──


def installed_version(run=_run):
    """Version reported by a fresh child process sampan --version; unreadable → None."""
    try:
        r = run(["sampan", "--version"])
    except Exception:  # noqa: BLE001
        return None
    parts = (r.stdout or "").split()
    return parts[1] if r.returncode == 0 and len(parts) >= 2 and parts[0] == "sampan" else None


def do_update(out, *, current, stream=_stream, run=_run, which=shutil.which, latest=None, force=False,
              reopen=True):
    """Update sampan; returns whether it succeeded (the caller restarts sampan on success). Output goes line by line to out.
    One step: uv tool install --reinstall from the source repo. Without force, success = the version really changed.
    latest: the version to pin (e.g. "0.6.1"); if not given, look up the highest tag in the repo now, and reinstall unpinned if that fails.
    force=True: returns True when the reinstall exits 0 and the installed version is readable, even when that version equals current.
    reopen=False (sampan update): the success line does not say sampan reopens."""
    try:
        source = repo()
    except RepoError as e:
        out(f"❌ {e}")
        return False
    if which("uv") is None:
        out(f"❌ 找不到 uv；請在終端機手動更新：{' '.join(reinstall_cmd(latest, source=source))}")
        return False
    tag = latest if latest is not None else latest_tag(run)
    cmd = reinstall_cmd(tag, source=source)
    out(f"▶ {' '.join(cmd)}")
    rc = stream(cmd, lambda line: out(f"  {line}"), env=git_env())
    after = installed_version(run)
    if force:
        if rc == 0 and after:
            out(f"✔ 已重新安裝 {after}" + ("，重新開啟 sampan…" if reopen else ""))
            return True
        out(f"❌ 重新安裝沒有成功（exit {rc}，版本 {after or '讀不到'}）；可以在終端機手動執行：{' '.join(cmd)}")
        return False
    if after and after != current:
        out(f"✔ 已更新到 {after}" + ("，重新開啟 sampan…" if reopen else ""))
        return True
    out(f"⚠ 執行後版本仍是 {after or '（讀不到）'}" + (f"（exit {rc}）" if rc else ""))
    out(f"❌ 更新沒有成功，仍是 {current}；可以在終端機手動執行：{' '.join(cmd)}")
    return False


# ── after an update ──

_SERVE = re.compile(r"(?:^|[\s/])sampan\s+mcp\s+serve(?:\s|$)")
RESTART_NOTICE = ("這些 session 要重開才會用新版：{names}（在 sampan 畫面按 S）。",
                  "重開之前，它們用 sampan 送訊息會失敗；收件端會先用貼全文。")
CODEX_STALE = "Codex 的 sampan 工具表要更新：跑 sampan mcp install 補上"


def installed_at():
    """When the installed package was written (mtime of its __init__.py: the update rewrote it); None if unreadable."""
    try:
        return (Path(__file__).with_name("__init__.py")).stat().st_mtime
    except OSError:
        return None


def running_0_16_servers(run, *, installed_at=installed_at):
    """The tmux sessions (names, in pane order, each once) running a `sampan mcp serve` that started before the
    installed package was written, i.e. the version before this update. installed_at: a timestamp, or a function
    giving one. A server outside tmux, one whose start time ps cannot give, or tmux unreadable: not listed."""
    at = installed_at() if callable(installed_at) else installed_at
    if at is None:
        return []
    cutoff = datetime.fromtimestamp(int(at))  # local time, whole seconds like ps lstart
    table = procs.list_procs(run)
    servers = [p for p in table.values() if not p.zombie and _SERVE.search(p.args)]
    if not servers:
        return []
    panes = Tmux(run).panes() or []
    names = []
    for pane in panes:
        for p in servers:
            if not procs.is_descendant(table, p.pid, pane.pane_pid):
                continue
            started = procs.start_time(p.pid, run)
            if started is not None and datetime.fromisoformat(started) < cutoff and pane.session not in names:
                names.append(pane.session)
    return names


_SHIM = re.compile(r"^python[0-9.]*$")


def sampan_command(args):
    """The sub-command words of a `sampan …` process, or None when the command line is not a sampan process. Decided from
    argv (the program is `sampan`, or a python running the sampan script or `-m sampan`), never from a substring, so an
    editor with sampan in its file name is not one."""
    try:
        words = shlex.split(args)
    except ValueError:
        words = args.split()
    if not words:
        return None
    first = os.path.basename(words[0])
    if first == "sampan":
        return words[1:]
    if _SHIM.match(first) and len(words) > 1:
        if words[1] == "-m" and len(words) > 2 and words[2] == "sampan":
            return words[3:]
        if os.path.basename(words[1]) == "sampan":
            return words[2:]
    return None


def stale_sampan_processes(run, *, installed_at=installed_at, me=None):
    """The sampan processes that started before the installed package was written (so they run the version before the
    last update), as dicts {pid, command, where}: where is the tmux session it runs in, "codex" for one under a Codex
    app-server, "" for one outside both. A process whose start time ps cannot give counts as old (never guess it is new).
    The process asking (me, default this one) and its ancestors are left out. installed_at unknown → None: the question
    cannot be answered, and the caller must not treat that as "none"."""
    at = installed_at() if callable(installed_at) else installed_at
    if at is None:
        return None
    cutoff = datetime.fromtimestamp(int(at))
    table = procs.list_procs(run)
    skip, cur = set(), table.get(os.getpid() if me is None else me)
    while cur is not None and cur.pid not in skip:
        skip.add(cur.pid)
        cur = table.get(cur.ppid)
    found = []
    for p in table.values():
        if p.zombie or p.pid in skip:
            continue
        words = sampan_command(p.args)
        if words is None:
            continue
        started = procs.start_time(p.pid, run)
        if started is not None and datetime.fromisoformat(started) >= cutoff:
            continue
        found.append((p, " ".join(words[:2]) or "（畫面）"))
    if not found:
        return []
    panes = Tmux(run).panes() or []
    out = []
    for p, command in found:
        where = next((pane.session for pane in panes if procs.is_descendant(table, p.pid, pane.pane_pid)), "")
        if not where:
            anc, seen = table.get(p.ppid), set()
            while anc is not None and anc.pid not in seen:
                seen.add(anc.pid)
                if "codex" in anc.args and "app-server" in anc.args:
                    where = "codex"
                    break
                anc = table.get(anc.ppid)
        out.append({"pid": p.pid, "command": command, "where": where})
    return out


def restart_notice(names):
    """The two lines naming the sessions to restart; none when there are none."""
    if not names:
        return []
    return [RESTART_NOTICE[0].format(names="、".join(names)), RESTART_NOTICE[1]]


def _codex_stale(cfg):
    from . import codex_approval  # imports mcp_server, which imports this module
    try:
        text = (Path(cfg.codex.home) / "config.toml").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    return codex_approval.needs_fix(text, cfg.mcp_confirm)


STALE_DAEMON_NOTICE = "連線服務還在跑升級前的程式，要重開才會用新版：sampan connect restart"


def stale_daemon_notice(run, cfg, *, now=None, written_at=None):
    """The line telling to restart the connect service, only when a daemon of this installation really started before the
    installed program was written (none: no service, or already restarted). Errors in looking never reach the update."""
    import sys

    from . import service
    from .doctor import current_sampan
    platform = "darwin" if sys.platform == "darwin" else "linux"
    env = {k: os.environ[k] for k in ("SAMPAN_CONFIG", "SAMPAN_STATE_DIR") if k in os.environ}
    try:
        verdict = None
        if platform == "darwin" or service.systemd_problem(run) is None:
            verdict, _ = service.check(platform, cfg.home, cfg.state_dir, current_sampan(), run, env=env)
        found = service.stale_daemons(run, platform=platform, sampan_path=current_sampan(), now=now or datetime.now().astimezone(),
                                      env=env, verdict=verdict, **({"written_at": written_at} if written_at is not None else {}))
    except Exception:  # noqa: BLE001  a hint must not fail an update that has succeeded
        return None
    return STALE_DAEMON_NOTICE if found else None


def after_update_notices(run, cfg=None, *, installed_at=installed_at, now=None, written_at=None):
    """Lines to print after a successful `sampan update`: the sessions to restart, the connect service when it still runs
    the old program, then (with a config whose Codex is enabled) a hint when Codex's sampan tables are out of date."""
    lines = restart_notice(running_0_16_servers(run, installed_at=installed_at))
    if cfg is not None and (line := stale_daemon_notice(run, cfg, now=now, written_at=written_at)):
        lines.append(line)
    if cfg is not None and cfg.codex.enabled and _codex_stale(cfg):
        lines.append(CODEX_STALE)
    return lines


NOTICE_MARKER = "upgrade-notice"


def mark_upgrade_notice(state_dir):
    """Leave the marker that makes the next command show the notices (after a migration: the update ran old code).
    Best-effort: a marker that cannot be written only means no notice."""
    try:
        atomic_write(Path(state_dir) / NOTICE_MARKER, "", mode=PRIVATE_FILE)
    except OSError:
        pass


def show_pending_notices(cfg, run, out, *, installed_at=installed_at):
    """When the marker is there, print after_update_notices (nothing when there is nothing to say) and remove it.
    A lookup that fails keeps the marker for the next command and prints nothing."""
    marker = Path(cfg.state_dir) / NOTICE_MARKER
    if not marker.exists():
        return
    try:
        lines = after_update_notices(run, cfg, installed_at=installed_at)
    except Exception:  # noqa: BLE001  a notice must never break the command it rides on
        return
    for line in lines:
        out(line)
    marker.unlink(missing_ok=True)
