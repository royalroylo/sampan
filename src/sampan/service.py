"""`sampan connect install / uninstall`: keep `sampan connect --service` running (macOS LaunchAgent, Linux and WSL
systemd user unit), and `sampan hub install --print`: the unit a hub host's administrator can put in place.

What is written holds no credential: the program line, PATH and LANG, and the two variables that point at this sampan's
config and state (SAMPAN_CONFIG, SAMPAN_STATE_DIR). The client secret and the owner key stay in their own 0600 files.
Nothing here runs by itself: the CLI calls it only for a person (an agent is refused there, as a guard against accidents,
not as a security boundary: the unit it would write has nothing in it worth stealing, and doctor shows an unexpected one).
"""
import os
import plistlib
import re
import shlex
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import procs
from .fsutil import PRIVATE_FILE, atomic_write, private_dir
from .launchd import ENV_KEYS, default_path_env

LABEL = "io.github.royalroylo.sampan-connect"
UNIT = "sampan-connect.service"
HUB_LABEL = "io.github.royalroylo.sampan-hub"
LOG_NAMES = ("connect.out.log", "connect.err.log")
THROTTLE = 30  # seconds between two starts: a daemon that dies at once (a bad credentials file) does not spin
BOOTOUT_WAIT_S, BOOTOUT_POLL_S = 10, 0.5  # launchd takes a moment to let go of a label: bootstrap right after bootout can fail with 5
BOOTSTRAP_BUSY = 5  # launchctl's exit code for "Bootstrap failed: 5: Input/output error" (the label is still being removed)
BOOTSTRAP_RETRY_S = 2
STALE_SLACK_S = 2  # ps gives the age in whole seconds


def program(sampan_path):
    return [str(sampan_path), "connect", "--service"]


def _variables(path_env, env):
    variables = {"PATH": path_env, "LANG": "en_US.UTF-8", "LC_CTYPE": "en_US.UTF-8"}
    variables.update({k: str(v) for k, v in (env or {}).items() if k in ENV_KEYS})
    return variables


def plist_text(sampan_path, state_dir, path_env, env=None):
    state_dir = Path(state_dir)
    return plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": program(sampan_path),
        "EnvironmentVariables": _variables(path_env, env),
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": THROTTLE,
        "Umask": 0o077,
        "StandardOutPath": str(state_dir / LOG_NAMES[0]),
        "StandardErrorPath": str(state_dir / LOG_NAMES[1]),
    }, sort_keys=False).decode()


def unit_text(sampan_path, state_dir, path_env, env=None):
    state_dir = Path(state_dir)
    lines = ["[Unit]", "Description=sampan connect (hub client)", "After=network-online.target", "", "[Service]", "Type=simple",
             f"ExecStart={' '.join(shlex.quote(a) for a in program(sampan_path))}"]
    lines += [f"Environment={shlex.quote(f'{k}={v}')}" for k, v in _variables(path_env, env).items()]
    lines += ["UMask=0077", "Restart=on-failure", f"RestartSec={THROTTLE}",
              f"StandardOutput=append:{state_dir / LOG_NAMES[0]}", f"StandardError=append:{state_dir / LOG_NAMES[1]}",
              "", "[Install]", "WantedBy=default.target", ""]
    return "\n".join(lines)


@dataclass
class Plan:
    kind: str  # "launchd" | "systemd"
    path: Path
    text: str
    logs: list = field(default_factory=list)
    install_cmds: list = field(default_factory=list)  # argv lists, in order; a failing "ignore" one is harmless
    ignore: set = field(default_factory=set)  # indexes in install_cmds that may fail
    uninstall_cmds: list = field(default_factory=list)
    notes: list = field(default_factory=list)  # for the person, never run


def plan(platform, home, state_dir, sampan_path, *, uid=None, env=None):
    """What install would write and run. platform: sys.platform."""
    home, state_dir = Path(home), Path(state_dir)
    logs = [state_dir / n for n in LOG_NAMES]
    if platform == "darwin":
        domain = f"gui/{os.getuid() if uid is None else uid}"
        path = home / "Library" / "LaunchAgents" / f"{LABEL}.plist"
        return Plan("launchd", path, plist_text(sampan_path, state_dir, default_path_env(home), env), logs,
                    [["launchctl", "bootout", f"{domain}/{LABEL}"], ["launchctl", "bootstrap", domain, str(path)]], {0},
                    [["launchctl", "bootout", f"{domain}/{LABEL}"]],
                    ["LaunchAgent 只在你登入之後執行；重開機後要先登入一次。"])
    path = home / ".config" / "systemd" / "user" / UNIT
    return Plan("systemd", path, unit_text(sampan_path, state_dir, default_path_env(home), env), logs,
                [["systemctl", "--user", "daemon-reload"], ["systemctl", "--user", "enable", UNIT],
                 ["systemctl", "--user", "restart", UNIT]], set(),  # restart: a service that already runs loads the new program too
                [["systemctl", "--user", "disable", "--now", UNIT], ["systemctl", "--user", "daemon-reload"]],
                ["登出後要繼續跑，需要 loginctl enable-linger <你的使用者名稱>（sampan 不替你做）。"])


def systemd_problem(run, root="/run/systemd/system"):
    """Why `systemctl --user` cannot be used here (a sentence for the person), or None when it can."""
    if not os.path.isdir(root):
        return ("這台沒有在跑 systemd。WSL：在 /etc/wsl.conf 加上 [boot] 與 systemd=true，然後在 Windows 執行 wsl.exe --shutdown 再開；"
                "其他系統：自己用 cron 或在前景執行 sampan connect --service")
    r = run(["systemctl", "--user", "show-environment"])
    if r.returncode != 0:
        return "systemctl --user 不能用（沒有使用者的 systemd？用 ssh 登入的話要有 PAM 的 systemd session）"
    return None


def prepare_logs(logs, state_dir):
    """The log files the service manager will append to, created private first (it opens them itself, with whatever mode it
    likes, if they are not there)."""
    private_dir(state_dir)
    for path in logs:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, PRIVATE_FILE)
        os.close(fd)
        os.chmod(path, PRIVATE_FILE)


def _failure(argv, r):
    first = ((r.stderr or r.stdout or "").strip().splitlines() or [str(r.returncode)])[0]
    return f"{' '.join(argv)} 失敗（{first}）"


def _label_gone(run, pl):
    """launchctl print of the label fails once the job is unloaded."""
    return run(["launchctl", "print", f"{pl.install_cmds[1][2]}/{LABEL}"]).returncode != 0


def install(run, pl, state_dir, *, sleep=time.sleep):
    """Write the file and start it. (True, "") or (False, why). Raises OSError when a file cannot be written.
    launchd: after bootout, wait (at most BOOTOUT_WAIT_S) until the label is gone, and when bootstrap still answers 5
    wait a moment and try once more; a second failure says to run it again in a few seconds."""
    prepare_logs(pl.logs, state_dir)
    pl.path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(pl.path, pl.text, mode=0o644)
    for i, argv in enumerate(pl.install_cmds):
        r = run(argv)
        if pl.kind == "launchd" and i == 0:
            waited = 0.0
            while waited < BOOTOUT_WAIT_S and not _label_gone(run, pl):
                sleep(BOOTOUT_POLL_S)
                waited += BOOTOUT_POLL_S
        if pl.kind == "launchd" and i == 1 and r.returncode == BOOTSTRAP_BUSY:
            sleep(BOOTSTRAP_RETRY_S)
            r = run(argv)
            if r.returncode != 0:
                return False, _failure(argv, r) + "；launchd 可能還在卸載舊的，等幾秒再跑一次 sampan connect install"
        if r.returncode != 0 and i not in pl.ignore:
            return False, _failure(argv, r)
    return True, ""


def uninstall(run, pl):
    """Stop it and remove the file. Credentials, keys, remote.db and the logs stay. (existed, [failed commands])."""
    existed = pl.path.exists()
    failed = []
    for argv in pl.uninstall_cmds:
        if run(argv).returncode != 0 and existed:
            failed.append(" ".join(argv))
    try:
        pl.path.unlink()
    except FileNotFoundError:
        pass
    return existed, failed


def check(platform, home, state_dir, sampan_path, run, *, uid=None, env=None):
    """("ok"|"missing"|"unreadable"|"wrong"|"env"|"not_running", program or None): is the service this sampan would install
    there, and running. A unit that points elsewhere or holds other variables is "wrong"/"env": something else wrote it."""
    pl = plan(platform, home, state_dir, sampan_path, uid=uid, env=env)
    if not pl.path.exists():
        return "missing", None
    try:
        text = pl.path.read_text(encoding="utf-8") if pl.kind == "systemd" else None
        data = plistlib.loads(pl.path.read_bytes()) if pl.kind == "launchd" else None
    except (OSError, ValueError, plistlib.InvalidFileException):
        return "unreadable", None
    if pl.kind == "launchd":
        got = data.get("ProgramArguments") if isinstance(data, dict) else None
        if got != program(sampan_path):
            return "wrong", got
        variables = data.get("EnvironmentVariables") if isinstance(data.get("EnvironmentVariables"), dict) else {}
        if {k: variables.get(k) for k in ENV_KEYS} != {k: (env or {}).get(k) for k in ENV_KEYS}:
            return "env", got
        if run(["launchctl", "print", pl.install_cmds[1][2] + "/" + LABEL]).returncode != 0:
            return "not_running", got
        return "ok", got
    want = f"ExecStart={' '.join(shlex.quote(a) for a in program(sampan_path))}"
    if want not in text.splitlines():
        return "wrong", next((ln for ln in text.splitlines() if ln.startswith("ExecStart=")), None)
    have = {}
    for ln in text.splitlines():
        if ln.startswith("Environment="):
            try:
                key, _, value = shlex.split(ln[len("Environment="):])[0].partition("=")
            except (ValueError, IndexError):
                continue
            have[key] = value
    if {k: have.get(k) for k in ENV_KEYS} != {k: (env or {}).get(k) for k in ENV_KEYS}:
        return "env", want
    if run(["systemctl", "--user", "is-active", UNIT]).returncode != 0:
        return "not_running", want
    return "ok", want


def hub_plist_text(sampan_path, state_dir, user, listen, extra_args):
    """The LaunchDaemon for the hub host (printed, never written by sampan): `sampan hub serve` as the hub's own user.
    extra_args: the arguments after `hub serve` the administrator chose (listen address, issuer, audience, clients file)."""
    return plistlib.dumps({
        "Label": HUB_LABEL,
        "UserName": user,
        "ProgramArguments": [str(sampan_path), "hub", "serve", "--listen", listen, *extra_args],
        "EnvironmentVariables": {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "en_US.UTF-8"},
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": THROTTLE,
        "Umask": 0o077,
        "WorkingDirectory": str(state_dir),
        "StandardOutPath": str(Path(state_dir) / "hub.out.log"),
        "StandardErrorPath": str(Path(state_dir) / "hub.err.log"),
    }, sort_keys=False).decode()


# ---------- restart, and a daemon older than the installed program ----------

def restart(run, pl, verdict, *, sleep=time.sleep, state_dir=None):
    """Load the program on disk into the service: (True, "") or (False, why). verdict: service.check's.
    systemd: daemon-reload and restart. launchd: a loaded job with the right plist is kicked (kickstart -k: it needs no
    bootstrap, so no error 5); a plist that is right but not loaded goes through bootout and bootstrap (install). A unit or
    plist that is not what this sampan writes (wrong, env, unreadable) or missing is never restarted: install it again."""
    if verdict in ("missing", "unreadable", "wrong", "env"):
        return False, ("連線服務還沒安裝" if verdict == "missing" else "連線服務的檔案不是這個 sampan 會寫的或讀不到")
    if pl.kind == "systemd":
        for argv in (["systemctl", "--user", "daemon-reload"], ["systemctl", "--user", "restart", UNIT]):
            r = run(argv)
            if r.returncode != 0:
                return False, _failure(argv, r)
        return True, ""
    if verdict == "not_running":  # right plist, not loaded: what install does
        return install(run, pl, state_dir or pl.path.parent, sleep=sleep)
    target = f"{pl.install_cmds[1][2]}/{LABEL}"
    r = run(["launchctl", "kickstart", "-k", target])
    return (True, "") if r.returncode == 0 else (False, _failure(["launchctl", "kickstart", "-k", target], r))


def daemon_pid(platform, run, uid=None):
    """The pid the service manager says runs the service, or None (not loaded, not running, the manager cannot say)."""
    if platform == "darwin":
        r = run(["launchctl", "print", f"gui/{os.getuid() if uid is None else uid}/{LABEL}"])
        m = re.search(r"^\s*pid\s*=\s*(\d+)\s*$", r.stdout or "", re.M) if r.returncode == 0 else None
        return int(m.group(1)) if m else None
    r = run(["systemctl", "--user", "show", "-p", "MainPID", UNIT])
    m = re.search(r"^MainPID=(\d+)$", r.stdout or "", re.M) if r.returncode == 0 else None
    return int(m.group(1)) if m and int(m.group(1)) > 0 else None


def package_written_at(sampan_path=None):
    """When the installed package was put there: the later of the mtime of its __init__.py and of its `sampan-*.dist-info`
    folder (an installer that links files from a cache keeps their old mtime, but it creates the dist-info folder new; ctime
    is not used, because on Linux a hard link to a cached file changes its ctime whenever another environment links the same
    cache file). None when it cannot be told: unreadable, or, with sampan_path, when the running module is not inside the
    installation that program belongs to (a checkout or worktree run through `uv run` says nothing about the installed one)."""
    here = Path(__file__).resolve()
    if sampan_path is not None:
        try:
            root = Path(os.path.realpath(str(sampan_path))).parent.parent  # <venv>/bin/sampan -> <venv>
        except OSError:
            return None
        if root not in here.parents:
            return None
    try:
        times = [here.with_name("__init__.py").stat().st_mtime]
        times += [d.stat().st_mtime for d in here.parent.parent.glob("sampan-*.dist-info")]
    except OSError:
        return None
    return max(times)


def _is_daemon(args, sampan_path):
    """Whether a command line is `<sampan_path> [global flags] connect [--service]`: the daemon of this installation,
    not `sampan connect status`, `sampan hub serve` or a daemon of another installation."""
    tokens = args.split()
    try:
        want = os.path.realpath(str(sampan_path))
        i = next(k for k, t in enumerate(tokens) if os.path.realpath(t) == want)
    except (StopIteration, OSError):
        return False
    rest = tokens[i + 1:]
    while rest and rest[0].startswith("-"):
        rest = rest[1:]
    return bool(rest) and rest[0] == "connect" and all(t == "--service" for t in rest[1:])


def stale_daemons(run, *, platform, sampan_path, now, uid=None, env=None, verdict=None, written_at=None):
    """[(pid, started)] of the connect daemons of this installation that started before the installed program was written
    (epoch seconds; they load modules lazily from a package that was replaced under them). With the service installed, right and
    loaded, the service manager's pid is the one looked at; otherwise (no service, WSL without systemd) the process
    table, only this user's processes with this installation's program and this state directory. A start time that
    cannot be read judges nothing. now: an aware datetime."""
    if verdict in ("wrong", "env"):  # the unit is not this sampan's: nothing says which program it runs; install it again
        return []
    at = package_written_at(sampan_path) if written_at is None else written_at() if callable(written_at) else written_at
    if at is None:
        return []
    uid = os.getuid() if uid is None else uid
    pids = []
    if verdict == "ok":  # only a unit this sampan wrote, loaded and running
        if (pid := daemon_pid(platform, run, uid)) is not None:
            pids = [pid]
    if not pids:
        r = run(["ps", "-U", str(uid), "-o", "pid=,args="])
        for line in (r.stdout or "").splitlines() if r.returncode == 0 else ():
            first, _, args = line.strip().partition(" ")
            if first.isdigit() and _is_daemon(args, sampan_path):
                pids.append(int(first))
        keys = ("SAMPAN_CONFIG", "SAMPAN_STATE_DIR")
        pids = [p for p in pids
                if (got := procs.proc_env(run, p)) is not None and {k: got.get(k) for k in keys} == {k: (env or {}).get(k) for k in keys}]
    out = []
    for pid in pids:
        age = procs.elapsed_s(pid, run)
        if age is None:
            continue
        started = now.timestamp() - age
        if started < at - STALE_SLACK_S:
            out.append((pid, started))
    return out
