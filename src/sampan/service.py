"""`sampan connect install / uninstall`: keep `sampan connect --service` running (macOS LaunchAgent, Linux and WSL
systemd user unit), and `sampan hub install --print`: the unit a hub host's administrator can put in place.

What is written holds no credential: the program line, PATH and LANG, and the two variables that point at this sampan's
config and state (SAMPAN_CONFIG, SAMPAN_STATE_DIR). The client secret and the owner key stay in their own 0600 files.
Nothing here runs by itself: the CLI calls it only for a person (an agent is refused there, as a guard against accidents,
not as a security boundary: the unit it would write has nothing in it worth stealing, and doctor shows an unexpected one).
"""
import os
import plistlib
import shlex
from dataclasses import dataclass, field
from pathlib import Path

from .fsutil import PRIVATE_FILE, atomic_write, private_dir
from .launchd import ENV_KEYS, default_path_env

LABEL = "io.github.royalroylo.sampan-connect"
UNIT = "sampan-connect.service"
HUB_LABEL = "io.github.royalroylo.sampan-hub"
LOG_NAMES = ("connect.out.log", "connect.err.log")
THROTTLE = 30  # seconds between two starts: a daemon that dies at once (a bad credentials file) does not spin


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
                [["systemctl", "--user", "daemon-reload"], ["systemctl", "--user", "enable", "--now", UNIT]], set(),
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


def install(run, pl, state_dir):
    """Write the file and start it. (True, "") or (False, why). Raises OSError when a file cannot be written."""
    prepare_logs(pl.logs, state_dir)
    pl.path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(pl.path, pl.text, mode=0o644)
    for i, argv in enumerate(pl.install_cmds):
        r = run(argv)
        if r.returncode != 0 and i not in pl.ignore:
            return False, f"{' '.join(argv)} 失敗（{(r.stderr or r.stdout or '').strip().splitlines()[0] if (r.stderr or r.stdout) else r.returncode}）"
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
        "EnvironmentVariables": {"PATH": "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin", "LANG": "en_US.UTF-8"},
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": THROTTLE,
        "Umask": 0o077,
        "WorkingDirectory": str(state_dir),
        "StandardOutPath": str(Path(state_dir) / "hub.out.log"),
        "StandardErrorPath": str(Path(state_dir) / "hub.err.log"),
    }, sort_keys=False).decode()
