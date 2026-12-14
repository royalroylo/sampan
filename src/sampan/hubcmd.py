"""The commands of the hub: `sampan connect` (this machine's daemon and its keys), `sampan hub publish / unpublish / peers /
status` (this machine's side) and, on the hub host, `sampan hub serve / machines / approve / revoke / audit`.

Everything that changes something is refused to an agent while `[mcp] confirm` is on (the CLI wrapper checks that); the
reading commands are free.
"""
import fcntl
import os
import random
import re
import signal
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import actionlog, login, machine, remote
from . import hubproto as hp
from .config import Reloader
from .connect import KEY_KID, Connector, TransportError, file_problem, load_keys, write_key
from .hubhttp import load_credentials, transport_from_credentials
from .update import current_version

HUB_CONFIG = "hub.toml"
MAINTENANCE_EVERY = 3600  # seconds
IDLE_WAIT = 10  # seconds a poll waits when nothing has happened for a while: the slowest the daemon notices a new outgoing message
WAKE_STEPS = ((60, 2), (300, 5))  # (seconds since something happened, how long the next poll waits): shorter right after


def _utcnow():
    return datetime.now(timezone.utc)


# ---------- this machine ----------

def cmd_keygen(cfg, out, *, rotate=False, today=None):
    """Make the owner key (the one every machine of the owner shares) and say what to do with it. --rotate adds the next
    key (k2 after k1) to the file instead; the key this machine signs with does not change."""
    from . import keyring
    path = remote.key_path(cfg)
    today = today or keyring.today_utc()
    if rotate:
        if not load_keys(path):
            out(f"❌ 還沒有 owner key（{path}）：先 sampan connect keygen（輪替是在已有的金鑰上加下一把）")
            return 2
        if (p := file_problem(path) or keyring.link_problem(path)):
            out(f"❌ {p}")
            return 2
        kid, block = keyring.add_key(path, today)
        out(f"✔ 已在 {path} 加上 {kid}（這台機器簽章仍用原來那把）")
        out("把下面兩行用你自己的方式（不要經過 hub、不要貼進對話或記憶）加到你其他每台機器的同一個檔案，權限 600：")
        for line in block.splitlines():
            out(line)
        out(f"每台機器都放好之後，在每台跑 sampan connect keys use {kid}；舊信封過期（{keyring.RETIRE_SAFE_DAYS} 天）後，"
            "每台再 sampan connect keys retire <舊的>。sampan connect keys 看目前狀況。")
        return 0
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        line = write_key(path, created=today)
    except FileExistsError:
        out(f"❌ 已經有 {path}，不覆蓋。要在這台用同一把金鑰，把另一台的那一行貼進這個檔案（權限 600）；要換一把用 sampan connect keygen --rotate")
        return 2
    out(f"✔ 已建立 {path}（權限 600）")
    out("把下面這一行用你自己的方式（不要經過 hub、不要貼進對話或記憶）放到你其他每台機器的同一個位置，權限 600：")
    out(line)
    return 0


def cmd_keys(cfg, out, sub=None, kid=None, *, force=False, yes=False, now=None, stdin_tty=None):
    """sampan connect keys [use <kid> | retire <kid>]: the keys in the owner key file (never their values), which one this
    machine signs with, and when each was last used here. `use` and `retire` change this machine only."""
    import sys

    from . import keyring
    path = remote.key_path(cfg)
    keys = load_keys(path)
    now = now or _utcnow()
    if not keys:
        out(f"❌ 沒有 owner key（{path}）：sampan connect keygen")
        return 2
    if (p := file_problem(path)):
        out(f"❌ {p}")
        return 2
    store = remote.open_store(cfg)
    try:
        current = keyring.current_kid(path, store)
        if sub is None:
            created = dict(keyring.entries(path))
            out(f"owner key：{path}")
            for k, _ in keyring.entries(path):
                made = created.get(k)
                age = f"{keyring.age_days(made, now.date())} 天前" if made else "建立日期不明（在那一行上面加 # created=YYYY-MM-DD）"
                signed, verified = keyring.last_used(store, k, "signed"), keyring.last_used(store, k, "verified")
                out(f"  {k}{'（簽章用）' if k == current else ''}　建立 {made.isoformat() if made else '-'}（{age}）"
                    f"　最近簽章 {hp.iso(signed) if signed else '-'}　最近驗章 {hp.iso(verified) if verified else '-'}")
            return 0
        if kid is None or sub not in ("use", "retire"):
            out("❌ 用法：sampan connect keys [use <kid> | retire <kid>]")
            return 2
        if kid not in keys:
            out(f"❌ 檔案裡沒有 {kid}（有：{'、'.join(sorted(keys))}）")
            return 2
        if sub == "use":
            if kid == current:
                out(f"{kid} 已經是這台機器簽章用的")
                return 0
            if not yes:
                tty = sys.stdin.isatty() and sys.stdout.isatty() if stdin_tty is None else stdin_tty
                if not tty:
                    out("❌ 要在終端機確認（沒有終端機時要加 --yes）")
                    return 2
                out(f"換成 {kid} 簽章之後，還沒有 {kid} 的機器會丟掉這台寄出的信封（unknown-kid）。")
                if input(f"你其他每台機器都已經放好 {kid} 了嗎？(y/N) ").strip().lower() not in ("y", "yes"):
                    out("已取消")
                    return 0
            store.put(keyring.SIGN_KEY, kid)
            store.put(keyring.SWITCHED_KEY, hp.iso(now))
            actionlog.append(cfg, "hub", [f"簽章金鑰改用 {kid}"])
            out(f"✔ 這台機器之後用 {kid} 簽章（執行中的 sampan connect 下一輪就會換）")
            return 0
        problem = keyring.link_problem(path) or keyring.retire_problem(store, path, kid, now, force=force)
        if problem:
            out(f"❌ {problem}")
            return 2
        keyring.remove_key(path, kid)
        actionlog.append(cfg, "hub", [f"移除金鑰 {kid}"])
        out(f"✔ 已從 {path} 移除 {kid}")
        return 0
    finally:
        store.close()


def cmd_publish(cfg, out, session, alias=""):
    from .registry import RegistryError, load_rows
    try:
        names = {r.tmux for r in load_rows(cfg.registry_path, codex_profile=cfg.codex.profile)}
    except RegistryError as e:
        out(f"❌ {e}")
        return 2
    if session not in names:
        out(f"❌ 沒有登記的 session「{session}」（sampan status 看名稱）")
        return 2
    if alias and not hp.valid_name(alias):
        out("❌ 別名不可含斜線、控制字元，最多 64 字")
        return 2
    if alias and alias != session and alias in names:
        out(f"❌ 別名「{alias}」是這台機器另一個 session 的名稱：換一個，不然會被當成那個 session")
        return 2
    store = remote.open_store(cfg)
    clash = next((p["session"] for p in store.published() if p["session"] != session and alias and alias in (p["session"], p["alias"])), None)
    if clash:
        store.close()
        out(f"❌ 別名「{alias}」已經是已發布的「{clash}」的名稱或別名")
        return 2
    store.publish(session, alias)
    store.close()
    shown = f"{session}（別名 {alias}）" if alias else session
    out(f"✔ 已發布 {shown}：你其他的機器可以用「{machine.load_or_create(cfg.path).name}/{alias or session}」送訊息給它")
    out("   hub 下次 hello（每分鐘）就會看到；sampan connect 要在跑")
    actionlog.append(cfg, "hub", [f"發布 {session}" + (f"（別名 {alias}）" if alias else "")])
    return 0


def cmd_unpublish(cfg, out, session):
    store = remote.open_store(cfg)
    done = store.unpublish(session)
    store.close()
    if not done:
        out(f"沒有發布「{session}」")
        return 1
    out(f"✔ 不再發布 {session}")
    actionlog.append(cfg, "hub", [f"取消發布 {session}"])
    return 0


def cmd_peers(cfg, out):
    store = remote.open_store(cfg)
    peers = store.peers_get()
    store.close()
    if not peers:
        out("還沒有其他機器的清單（sampan connect 沒在跑、這台還沒被 hub 核准，或你只有這一台）")
        return 0
    q = hp.printable  # what the hub hands over (other machines' names, sessions, aliases) is shown escaped
    for p in peers:
        out(f"{q(p['name'])}")
        for s in p["sessions"]:
            alias = f"（別名 {q(s['alias'])}）" if s.get("alias") else ""
            out(f"  {q(p['name'])}/{q(s['session'])}{alias}　{q(s.get('status') or '?')}")
        if not p["sessions"]:
            out("  （沒有發布任何 session）")
    return 0


def _print_checks(out, checks):
    from .doctor import ICON
    for level, title, detail in checks:
        out(f"{ICON[level]} {hp.printable(title)}")  # a title or detail can carry a machine's name
        if detail and level != "ok":
            out(f"     → {hp.printable(detail)}")


def cmd_status(cfg, run, out, *, now=None, platform=None):
    """What this machine's side of the hub is doing: the state the hub gave it, the outbox, then the same checks doctor makes
    (files, backups, the daemon and its service, the hub's answers, the clock). Exit 1 when one of them fails."""
    import sys

    from . import hubcheck
    from .doctor import current_sampan
    own = machine.load_or_create(cfg.path)
    out(f"這台機器：{own.name}（id {own.id[:8] or '?'}）")
    if (Path(cfg.state_dir) / "remote.db").exists():  # reading must not create anything
        store = remote.open_store(cfg)
        state = store.get("machine_state", "還沒連過 hub")
        out(f"hub 狀態：{hp.printable(state)}" + (f"（驗證碼 {hp.printable(store.get('verification_code'))}）" if state == "pending" and store.get("verification_code") else ""))
        pending = store.outbox_pending()
        out(f"待送出：{len(pending)} 則" + ("（hub 連不上或還沒核准時會留在這裡）" if pending else ""))
        out(f"已發布：{hp.printable('、'.join(p['session'] for p in store.published())) or '沒有'}")
        out(f"其他機器：{hp.printable('、'.join(p['name'] for p in store.peers_get())) or '沒有'}")
        store.close()
    else:
        out("hub 狀態：還沒連過 hub")
    env = {k: os.environ[k] for k in ("SAMPAN_CONFIG", "SAMPAN_STATE_DIR") if k in os.environ}
    checks = hubcheck.client_checks(cfg, run, now=now or _utcnow(), platform=platform or sys.platform, sampan_path=current_sampan(), env=env)
    _print_checks(out, checks)
    return 1 if any(c[0] == "fail" for c in checks) or any(c[0] == "warn" and c[1].startswith("沒有 ") for c in checks) else 0


def cmd_service(cfg, run, out, action, *, print_only=False, yes=False, platform=None, stdin_tty=None, sleep=None):
    """sampan connect install / uninstall: the LaunchAgent (macOS) or the systemd user unit (Linux, WSL) that keeps
    `sampan connect --service` running. --print only shows what it would write and run."""
    import sys

    from . import service
    from .doctor import current_sampan
    platform = platform or sys.platform
    platform = "darwin" if platform == "darwin" else "linux"
    env = {k: os.environ[k] for k in ("SAMPAN_CONFIG", "SAMPAN_STATE_DIR") if k in os.environ}
    pl = service.plan(platform, cfg.home, cfg.state_dir, current_sampan(), env=env)
    if pl.kind == "systemd" and not print_only:  # --print only shows: it needs no answer from systemctl
        problem = service.systemd_problem(run)
        if problem:
            out(f"❌ {problem}")
            return 2
    install = action == "install"
    out(f"{'會寫入' if install else '會移除'}：{pl.path}")
    if install:
        out("--- 內容（不含任何憑證；憑證與金鑰留在 ~/.config/sampan/hub/ 的 600 檔案）---")
        for line in pl.text.rstrip().splitlines():
            out(f"  {line}")
        out(f"會先建好（權限 600）的日誌：{'、'.join(str(p) for p in pl.logs)}")
    out("會執行：" + "；".join(" ".join(c) for c in (pl.install_cmds if install else pl.uninstall_cmds)))
    for note in pl.notes:
        out(f"ℹ {note}")
    if print_only:
        return 0
    if not yes:
        tty = sys.stdin.isatty() and sys.stdout.isatty() if stdin_tty is None else stdin_tty
        if not tty:
            out("❌ 要在終端機確認（沒有終端機時要加 --yes；agent 只有在使用者要求時才可以加）")
            return 2
        if input("確定？(y/N) ").strip().lower() not in ("y", "yes"):
            out("已取消")
            return 0
    if install:
        for what, path in (("owner key", remote.key_path(cfg)), ("credentials", remote.credentials_path(cfg))):
            if not path.exists():
                out(f"⚠ 還沒有 {what}（{path}）：服務會裝好，但在它們就緒之前 sampan connect 會馬上退出再重試")
        try:
            import time
            ok, why = service.install(run, pl, cfg.state_dir, sleep=sleep or time.sleep)
        except OSError as e:
            out(f"❌ 寫不出 {pl.path}：{e}")
            return 2
        if not ok:
            out(f"❌ {why}")
            return 2
        actionlog.append(cfg, "hub", [f"connect install：{pl.path}"])
        out(f"✔ 已安裝並啟動（sampan connect status 看狀態；日誌在 {cfg.state_dir}）")
        return 0
    existed, failed = service.uninstall(run, pl)
    actionlog.append(cfg, "hub", [f"connect uninstall：{pl.path}"])
    if not existed:
        out("沒有安裝過（沒有這個檔）")
        return 0
    if failed:
        out("⚠ 這些指令沒成功（服務可能原本就沒在跑）：" + "；".join(failed))
    out("✔ 已移除服務檔；憑證、owner key、remote.db 與日誌都沒動")
    return 0


def cmd_restart(cfg, run, out, *, platform=None, sleep=None):
    """sampan connect restart: make the service run the program that is on disk now (after an update). A service that is
    not installed, or whose file is not what this sampan writes, is not restarted: say what to do instead."""
    import sys
    import time

    from . import service
    from .doctor import current_sampan
    platform = platform or sys.platform
    platform = "darwin" if platform == "darwin" else "linux"
    env = {k: os.environ[k] for k in ("SAMPAN_CONFIG", "SAMPAN_STATE_DIR") if k in os.environ}
    pl = service.plan(platform, cfg.home, cfg.state_dir, current_sampan(), env=env)
    if pl.kind == "systemd" and (problem := service.systemd_problem(run)):
        out(f"連線服務沒有裝成 systemd 服務（{problem}）。")
        out("手動重開：結束正在跑的 sampan connect（ps 找到它，kill 它的 pid），再重新跑 sampan connect。")
        return 1
    verdict, prog = service.check(platform, cfg.home, cfg.state_dir, current_sampan(), run, env=env)
    if verdict == "missing":
        out("連線服務還沒安裝：sampan connect install 裝成服務；只在前景跑的 sampan connect 要自己結束再重開。")
        return 1
    if verdict in ("wrong", "env", "unreadable"):
        out(f"❌ 連線服務的檔案不是這個 sampan 會寫的，或讀不到（{prog or pl.path}）：確認是自己裝的，再跑 sampan connect install 重新安裝，不直接重開。")
        return 2
    ok, why = service.restart(run, pl, verdict, sleep=sleep or time.sleep, state_dir=cfg.state_dir)
    if not ok:
        out(f"❌ {why}")
        return 2
    actionlog.append(cfg, "hub", ["connect restart"])
    out("✔ 連線服務已重開，會用現在安裝的版本（sampan connect status 看狀態）")
    return 0


PERSON_FLAGS = (("--device-client", "device_client"), ("--roles-claim", "roles_claim"), ("--require-role", "require_role"),
                ("--public-url", "public_url"))
NOTICE_LABEL = re.compile(r"[A-Za-z0-9._-]{1,32}")


def _person_flags_problem(args):
    """Why the flags for signed-in people do not make sense together, or None."""
    given = {flag: getattr(args, key, None) for flag, key in PERSON_FLAGS}
    notice_file, label = getattr(args, "notice_file", None), getattr(args, "notice_version", None)
    if not any(given.values()) and not (notice_file or label or getattr(args, "notice_edit", False)):
        return None
    missing = [flag for flag, value in given.items() if not value]
    if missing:
        return f"人的登入要同時給 {'、'.join(f for f, _ in PERSON_FLAGS)}；缺 {'、'.join(missing)}"
    if notice_file and not label:
        return "--notice-file 要一起給 --notice-version"
    if getattr(args, "notice_edit", False) and not notice_file:
        return "--notice-edit 要一起給 --notice-file"
    if label == "default-1":
        return "--notice-version 的 default-1 保留給內建須知"
    if label and not notice_file:
        return "--notice-version 要一起給 --notice-file"
    if label and not NOTICE_LABEL.fullmatch(label):
        return "--notice-version 只能用英數、點、底線、減號，最多 32 字"
    try:
        url = hp.origin(given["--public-url"])
    except ValueError as e:
        return f"--public-url 不能用：{e}"
    if url.startswith("http://") and url.split("//")[1].rsplit(":", 1)[0] not in ("127.0.0.1", "[::1]", "localhost"):
        return "--public-url 要是 https（只有本機可以 http）"
    return None


def cmd_hub_install(cfg, args, out, *, installed=None):
    """sampan hub install --print: the LaunchDaemon a hub host's administrator puts in place (printed, never written)."""
    import sys

    from . import service
    if not getattr(args, "print_only", False):
        out("❌ sampan hub install 只印不寫：加 --print，把印出的 plist 由有權限的人放進 /Library/LaunchDaemons")
        return 2
    user = getattr(args, "user", None)
    if not user or user in (".", "..") or not all((c.isascii() and c.isalnum()) or c in "_-." for c in user):
        out("❌ 要用 --user 給 hub 專屬 OS 使用者的名稱（英數、底線、減號）")
        return 2
    missing = [flag for flag, key in (("--issuer", "issuer"), ("--audience", "audience"), ("--jwks-url", "jwks_url"))
               if not getattr(args, key, None)]
    if missing:
        out(f"❌ 缺 {'、'.join(missing)}：hub serve 沒有這些起不來，不印一份啟動就退出的 plist")
        return 2
    problem = _person_flags_problem(args)
    if problem:
        out(f"❌ {problem}")
        return 2
    folder = f"/Users/{user}" if sys.platform == "darwin" else f"/home/{user}"
    state = Path(folder) / ".local" / "state" / "sampan-hub"
    if getattr(args, "db", None):
        state = Path(args.db).parent
    socket_arg = getattr(args, "socket", None)
    listen = getattr(args, "listen", None)
    if socket_arg is not None:
        if listen:
            out("❌ --socket 和 --listen 只能給一個")
            return 2
        listen = f"unix:{socket_arg or state / 'hub.sock'}"
    listen = listen or "127.0.0.1:8787"
    kind, where = parse_listen(listen)
    if kind is None:
        out(f"❌ {where}")
        return 2
    if kind == "unix":
        from .hub.server import SOCKET_PATH_MAX
        if not os.path.isabs(where) or len(os.fsencode(where)) > SOCKET_PATH_MAX or any(c.isspace() for c in where):
            out(f"❌ socket 的路徑要是絕對路徑、不含空白、最多 {SOCKET_PATH_MAX} 位元組：{where}")
            return 2
    extra = []
    for flag, value in (("--issuer", getattr(args, "issuer", None)), ("--audience", getattr(args, "audience", None)),
                        ("--jwks-url", getattr(args, "jwks_url", None)), ("--clients-file", getattr(args, "clients_file", None)),
                        *((flag, getattr(args, key, None)) for flag, key in PERSON_FLAGS),
                        ("--notice-file", getattr(args, "notice_file", None)), ("--notice-version", getattr(args, "notice_version", None))):
        if value:
            extra += [flag, str(value)]
    if getattr(args, "db", None):
        extra += ["--db", str(args.db)]
    mode = str(getattr(args, "socket_mode", None) or "600")
    if kind == "unix":
        try:
            if int(mode, 8) & ~0o660:
                raise ValueError
        except ValueError:
            out("❌ --socket-mode 要是八進位的權限，最寬 660（hub 不會用更寬的啟動）")
            return 2
    if kind == "unix" and mode != "600":
        extra += ["--socket-mode", mode]
    extra += ["--log-file", str(getattr(args, "log_file", None) or state / "hub.log")]  # rotated: 5 MB, 3 old files
    # the program the hub runs is the hub user's own install (`uv tool install` as that user), not the sampan of whoever prints
    # this: an administrator's or an agent's sampan would be a program the hub user does not own and cannot trust
    program = getattr(args, "program", None) or str(Path(folder) / ".local" / "bin" / "sampan")
    if not os.path.isabs(program) or any(c.isspace() for c in program):
        out("❌ --program 要是絕對路徑、不含空白")
        return 2
    out(service.hub_plist_text(program, state, user, listen, extra).rstrip())
    out("")
    installed = Path(installed or f"/Library/LaunchDaemons/{service.HUB_LABEL}.plist")
    try:
        had_notice = "--notice-file" in installed.read_text(errors="ignore")
    except OSError:
        had_notice = False
    if had_notice and not getattr(args, "notice_file", None):
        out(f"# ⚠ 新的 plist 少了 --notice-file（{installed} 裡有）：套用後會換成內建須知，所有人都要重新同意。要保留就加上 --notice-file 與 --notice-version。")
    out(f"# 放在 /Library/LaunchDaemons/{service.HUB_LABEL}.plist（擁有者 root:wheel、權限 644），然後（需要 sudo）：")
    out(f"#   sudo launchctl bootstrap system /Library/LaunchDaemons/{service.HUB_LABEL}.plist")
    out(f"# {program} 要先由 {user} 自己裝好（以 {user} 的身分 uv tool install；這台的家目錄是 {folder}，不是這個位置就用 --program）；plist 裡執行的是它，不是印這份的人的 sampan。")
    out(f"# 資料夾 {state} 要先由 {user} 建好（權限 700），hub 的資料庫、稽核檔、日誌與 socket 都在裡面；憑證不放在這個 plist。")
    if kind == "unix":
        out(f"# Unix socket：{where}（權限 {mode}，擁有者 {user}）。反向代理或 Tunnel 要用同一個使用者連它（service 寫成 unix:{where}）；")
        out("#   hub 沒在跑時沒有 socket，所以同一台機器上別的使用者占不到它；舊的失效 socket 啟動時會自己清掉，仍有人在用的會拒絕啟動。")
    out("# 重開機後：LaunchDaemon 在登入前就會起來（FileVault 解鎖之後）；計畫性重開機用 sudo fdesetup authrestart。")
    home = f"/Users/{user}" if sys.platform == "darwin" else f"/home/{user}"
    out(f"# 管理指令（approve／revoke…）：sudo -u {user} env -i HOME={home} PATH=/usr/bin:/bin {home}/.local/bin/sampan hub …（approve 要 --code）；")
    out("# sudoers 不要設 NOPASSWD，否則同一帳號底下的 agent 也能跑。")
    return 0


def _lock(cfg):
    """One sampan connect per state folder. The file object (keep it alive), or None when another one holds it."""
    from .fsutil import PRIVATE_FILE, private_dir
    private_dir(cfg.state_dir)
    fh = os.fdopen(os.open(Path(cfg.state_dir) / "connect.lock", os.O_WRONLY | os.O_CREAT, PRIVATE_FILE), "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


def build_connector(cfg, run, store, *, clock=_utcnow, transport=None, version=None, status_fn=None):
    """(Connector, None), or (None, why not): credentials, keys and machine id are all there."""
    version = version or current_version()
    creds = None
    signed_in = login.logged_in(cfg)
    if signed_in and (problem := login.problem(cfg)) and not isinstance(problem, login.Mismatch):  # a mismatch halts the daemon, see run_loop
        return None, problem
    if transport is None and not signed_in:
        try:
            creds = load_credentials(remote.credentials_path(cfg))
        except (ValueError, OSError) as e:
            return None, f"credentials.toml 不能用：{type(e).__name__}"
        if isinstance(creds, str):
            return None, creds
    keys = load_keys(remote.key_path(cfg))
    # a signed-in machine may only be in channels, which need no owner key; its own-device path stays shut without one
    if not keys and not (signed_in and not remote.key_path(cfg).exists()):
        return None, f"沒有 owner key（{remote.key_path(cfg)}）：sampan connect keygen，再把那一行放到你其他的機器"
    problem = file_problem(remote.key_path(cfg))
    if problem:
        return None, problem
    own = machine.load_or_create(cfg.path)
    if not own.id:
        return None, "讀不到或寫不了 machine.toml，沒有機器 id"
    try:
        if transport is None:
            transport = (login.transport(cfg, clock=clock, version=version) if signed_in
                         else transport_from_credentials(creds, clock=clock, version=version))
    except (ValueError, login.LoginError) as e:
        return None, f"{'login.toml' if signed_in else 'credentials.toml'} 的內容不能用：{e}"

    def log(line):
        actionlog.append(cfg, "hub", [line])
    hooks = remote.make_hooks(cfg, run, store, log=log, now_fn=clock, **({"status_fn": status_fn} if status_fn else {}))
    return Connector(store, transport, hooks, machine_id=own.id, machine_name=own.name, version=version, keys=keys,
                     kid=KEY_KID if KEY_KID in keys or not keys else sorted(keys)[0], clock=clock, key_path=remote.key_path(cfg),
                     local_code=lambda: login.machine_code(cfg, own.id) if login.logged_in(cfg) else None,
                     commit=lambda: hp.commit_of(login.bound(cfg, login.read_login(cfg)["hub_url"])) if login.logged_in(cfg) else None), None


BACKOFF = {  # machine state → (first wait, longest wait) in seconds between two passes that did not get anywhere
    "active": (2, 60), "pending": (15, 60), "person-pending": (15, 60), "key-lost": (600, 3600), "unknown": (15, 60), "unsupported": (300, 1800), "revoked": (600, 3600)}
JITTER = 0.2  # each wait is moved by up to ±20%, so machines that lost the hub together do not come back together
CREDS_CHECK_EVERY = 5  # seconds: how often a long wait looks at whether credentials.toml changed


def retry_delay(state, failures, rng=random.random):
    first, longest = BACKOFF.get(state, BACKOFF["unknown"])
    base = min(longest, first * 2 ** max(0, min(failures, 12) - 1))
    return base * (1 - JITTER + 2 * JITTER * rng())


def credentials_watcher(cfg, clock, version):
    """() -> a new transport when the credentials or the sign-in changed since the last call (and load), else None. The
    first call only notes things as they are: the transport the daemon started with already came from them. A refresh
    token the daemon rotated itself is no change."""
    path = remote.credentials_path(cfg)

    def sig():
        if login.logged_in(cfg):
            return ("login", login.signature(cfg))
        try:
            st = os.stat(path)
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_ino, st.st_size)

    seen = {"sig": sig()}

    def changed():
        now = sig()
        if now is None or now == seen["sig"]:
            return None
        seen["sig"] = now
        try:
            if now[0] == "login":
                if login.problem(cfg):  # both credential files, a loose mode…: keep talking through what we have
                    return None
                return login.transport(cfg, clock=clock, version=version)
            creds = load_credentials(path)
            if isinstance(creds, str):  # half written, or too open: wait for the next change rather than log it every time
                return None
            return transport_from_credentials(creds, clock=clock, version=version)
        except (ValueError, OSError, TypeError, KeyError, login.LoginError):  # keep talking through what we have
            return None
    return changed


class Pace:
    """How long the next poll waits. A poll is a blocked request, so the daemon only sees what other processes did (a message
    queued in the outbox, a session that answered) once it returns: short right after something happened, longer as it
    stays quiet. Only an event counts (poke); a state that merely persists (a message nobody answered) does not."""

    def __init__(self, clock, idle=IDLE_WAIT):
        self.clock, self.idle, self.last = clock, idle, None

    def poke(self):
        self.last = self.clock()

    def wait(self):
        if self.last is None:
            return self.idle
        age = (self.clock() - self.last).total_seconds()
        for limit, seconds in WAKE_STEPS:
            if age < limit:
                return min(seconds, self.idle)
        return self.idle


def run_loop(cfg, run, conn, store, *, stop, once=False, wait=IDLE_WAIT, sleep=time.sleep, clock=_utcnow,
             rng=random.random, creds_changed=None, reload=None):
    """The daemon: a pass of the connector, then what the receiving side owes (advance what came in, queue its receipts and
    replies), then the cancels; over and over. A pass with an error, or a machine the hub does not serve (pending, revoked,
    too old), waits before the next: growing, per state, with jitter. A new credentials.toml ends a wait at once and the
    daemon talks through the new transport (the old client was revoked and the owner made another).
    `wait` is the longest a poll waits (the quiet case); it is shorter for a while after a message went out or came in,
    after a receipt or reply was queued, or after the list of messages still owed an answer changed. An error pass keeps
    its own backoff: the short wait only applies to a pass that got through."""
    failures, last_maintenance = 0, clock()
    pace = Pace(clock, wait)
    open_seen = tuple(remote.open_inbound(store))
    while not stop.is_set():
        if reload is not None and reload():  # a changed config.toml (a profile added): the bindings' state at once
            conn.hooks.log("讀到新的 config.toml（profiles、codex、notify、wake、limits、tree）")
            conn.hello_now()
            pace.poke()
        if creds_changed is not None:
            fresh = creds_changed()
            if fresh is not None:
                conn.use_transport(fresh)
                failures = 0
        if conn.state == "active" and store.outbox_due():
            pace.poke()  # something is about to leave: its answer may follow soon
        try:
            out = conn.tick(wait=0 if once else pace.wait())
        except Exception as e:  # noqa: BLE001  a file that went wrong between two passes (machine.secret opened up…) is not the end
            out = {"error": f"{type(e).__name__}: {e}"}
            conn.hooks.log(f"一輪失敗：{out['error']}")
        if (out.get("send") or {}).get("sent") or (out.get("pull") or {}).get("taken"):
            pace.poke()
        try:
            if remote.pump_inbound(cfg, run, store, conn, sleep=sleep, now_fn=clock):
                pace.poke()  # a receipt or a reply was queued
            if conn.state == "active" and store.outbox_due():  # only what is due: a message waiting for its retry is not
                if conn.send_outbox()["sent"]:
                    pace.poke()
            if conn.state not in conn.HALTED:
                remote.process_cancels(store, conn.transport)
        except TransportError as e:
            out["error"] = f"hub 連不上：{e}"
        except Exception as e:  # noqa: BLE001  the daemon must not die of one bad pass; the reason goes to the log
            out["error"] = f"{type(e).__name__}: {e}"
            conn.hooks.log(f"一輪失敗：{out['error']}")
        open_now = tuple(remote.open_inbound(store))
        if open_now != open_seen:  # one more message owed an answer, or one fewer; the list being non-empty is not an event
            open_seen = open_now
            pace.poke()
        if (clock() - last_maintenance).total_seconds() >= MAINTENANCE_EVERY:
            conn.maintenance()
            last_maintenance = clock()
        if once:
            return out
        if out.get("error") or conn.state != "active":
            failures += 1
            left = retry_delay(conn.state, failures, rng)
            while left > 0 and not stop.is_set():
                step = min(left, CREDS_CHECK_EVERY)
                if stop.wait(step):
                    break
                left -= step
                if creds_changed is not None and (fresh := creds_changed()) is not None:
                    conn.use_transport(fresh)
                    failures = 0
                    break
        else:
            failures = 0
    return None


def cmd_connect(cfg, run, out, *, once=False, wait=IDLE_WAIT):
    store = remote.open_store(cfg)
    conn, problem = build_connector(cfg, run, store)
    if conn is None:
        out(f"❌ {problem}")
        store.close()
        return 2
    lock = _lock(cfg)
    if lock is None:
        out("❌ 已經有 sampan connect 在跑（同一個狀態資料夾只能一個）")
        store.close()
        return 2
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    conn.hooks.log("sampan connect 開始")
    worker = None
    if not once:  # the wake switch's reattaches and idle stops (0.38) run beside the loop, never in it
        from .wakework import WakeWorker
        worker = WakeWorker(cfg, run, stop)
        worker.start()
    try:
        result = run_loop(cfg, run, conn, store, stop=stop, once=once, wait=wait,
                          creds_changed=None if once else credentials_watcher(cfg, _utcnow, current_version()),
                          reload=None if once else Reloader(cfg, record=True).maybe)
    finally:
        stop.set()
        if worker is not None:
            worker.join()  # a stop or a launch in progress is given a moment; one cut short fails closed (its claim)
        conn.hooks.log("sampan connect 結束")
        store.close()
        lock.close()
    if once:
        out(f"機器狀態：{hp.printable(conn.state)}" + (f"（驗證碼 {hp.printable(conn.code)}）" if conn.state == "pending" and conn.code else ""))
        if result.get("error"):
            out(f"⚠ {hp.printable(result['error'])}")
        return 1 if result.get("error") else 0
    return 0


# ---------- the hub host ----------

def _hub_db(args, env=os.environ):
    return Path(args.db or env.get("SAMPAN_HUB_DB") or Path.home() / ".local" / "state" / "sampan-hub" / "hub.db")


def old_note(version):
    return f"資料庫還是 v{version}：請重啟 hub 以完成遷移"


V1_NOTE = old_note(1)


def _open_core(args, *, write=False, revoking=False, readonly=False):
    """(core, None) or (None, why not). These commands never migrate: an older database is read only, and writing to it
    waits for `hub serve`. readonly: a current database too is opened for reading only. revoking: the one exception, a version 2 database takes it as it is (version 1: cmd_revoke)."""
    from .hub import schema
    from .hub.core import HubCore
    path = _hub_db(args)
    try:
        os.stat(path)
    except FileNotFoundError:
        return None, f"找不到 hub 資料庫 {path}（sampan hub serve 跑過、或用 --db 指定）"
    except PermissionError:
        return None, "denied"
    try:
        found = schema.version(path)
        if found == 2 and revoking:
            return HubCore(path, compat=True), None
        if found in (1, 2):
            if write:
                return None, f"資料庫還是 v{found}：請先重啟 hub 以升級資料庫"
            return HubCore(path, readonly=True), None
        return HubCore(path, readonly=readonly), None
    except schema.UpgradeError as e:
        return None, str(e)


def _ago(when, now):
    seen = hp.parse_time(when)
    if seen is None:
        return "-"
    minutes = int(max(0, (now - seen).total_seconds()) // 60)
    return f"{minutes} 分鐘前" if minutes < 120 else f"{minutes // 60} 小時前"


IDLE_AFTER = timedelta(days=7)  # as hub.people (this module is imported without the hub's)


def _owner_text(owner):
    return "pending" if str(owner or "").startswith("pending:") else str(owner or "self")


def cmd_machines(args, out):
    core, problem = _open_core(args)
    if core is None:
        out(f"❌ {problem}")
        return 2
    rows = core.machines()
    now, old = core.clock(), core.version if core.version < 3 else None
    core.close()
    if getattr(args, "json", False):
        out(_json_text([{"ref": m["ref"], "owner": _owner_text(m["owner"]), "name": m["name"], "kind": m["kind"], "state": m["state"],
                         "sub": m["sub"] if m["kind"] == "client" else None,
                         "tombstone": m.get("tombstone"), "first_seen": m["first_seen"], "last_seen": m["last_seen"],
                         "version": hp.clean_version(m["version"]), "proto_min": m["proto_min"], "proto_max": m["proto_max"],
                         "online": bool(m["online"]) if m["state"] == "active" else None,
                         "code": m["code"] if m["state"] == "pending" else None} for m in rows]))
        return 0
    if not rows:
        out("還沒有機器連過來")
    p = hp.printable
    for m in rows:
        extra = ""
        if m["state"] == "pending":
            extra = ("　碼由使用者端算出，請向本人取得" if m["kind"] == "person"
                     else f"　驗證碼 {m['code']}（跟那台機器 sampan connect 印的比對）")
        if m["state"] == "active":
            extra = "　線上" if m["online"] else f"　看起來離線（最後連線 {_ago(m['last_seen'], now)}）"
            seen = hp.parse_time(m["last_seen"])
            if m["kind"] == "person" and seen is not None and now - seen > IDLE_AFTER:
                extra += "　很久沒連線（不用了就撤銷）"
        ref = f"#{m['ref']} " if m["ref"] else ""
        out(f"{ref}{p(_owner_text(m['owner']))}/{p(m['name'])}　{p(m['state'])}　最後連線 {p(m['last_seen'] or '-')}　"
            f"版本 {p(hp.clean_version(m['version']) or '-')}{extra}")
    if old:
        out(f"⚠ {old_note(old)}")
    return 0


CHANNEL_USAGE = ("❌ 用法：sampan hub channel create NAME [--charter-file FILE]｜add NAME HANDLE｜remove NAME HANDLE｜pause NAME｜resume NAME｜"
                 "show NAME｜charter NAME --charter-file FILE [--no-reconsent]｜archive NAME｜list [--all]")


def _read_charter(path):
    """The file's bytes (one more than the most, so a file that is too big says so), or the reason it can not be read."""
    try:
        with open(path, "rb") as fh:
            return fh.read(hp.NOTICE_MAX + 1), None
    except OSError as e:
        return None, f"公約檔讀不到（{type(e).__name__}）"


def cmd_channel(args, out):
    """sampan hub channel …: channels and their members, on the hub host."""
    sub, name, handle = args.name, args.person, args.member
    needs = {"create": (True, False), "add": (True, True), "remove": (True, True), "pause": (True, False), "resume": (True, False),
             "show": (True, False), "charter": (True, False), "archive": (True, False), "list": (False, False)}
    if sub not in needs or (bool(name), bool(handle)) != needs[sub]:
        out(CHANNEL_USAGE)
        return 2
    no_reconsent, show_all = getattr(args, "no_reconsent", False), getattr(args, "all", False)
    if (args.charter_file and sub not in ("create", "charter")) or (no_reconsent and sub != "charter") or (show_all and sub != "list") \
            or (sub == "charter" and not args.charter_file):
        out(CHANNEL_USAGE)
        return 2
    charter = ""
    if args.charter_file:
        charter, why = _read_charter(args.charter_file)
        if why:
            out(f"❌ {why}：要是 UTF-8、{hp.NOTICE_MAX} 位元組內")
            return 2
    reading = sub in ("list", "show")
    core, problem = _open_core(args, write=not reading, readonly=reading)
    if core is None:
        out(f"❌ {problem}")
        return 2
    if core.version < 3:
        core.close()
        out(f"❌ {old_note(core.version)}")
        return 2
    p = hp.printable
    try:
        if sub == "create":
            core.channel_create(name, charter)
            out(f"✔ 已建立頻道 {p(name)}")
        elif sub == "add":
            core.channel_add(name, handle)
            out(f"✔ {p(handle)} 加進頻道 {p(name)}：本人要在自己的機器 sampan channel join {p(name)} <session> 才收得到")
        elif sub == "remove":
            core.channel_remove(name, handle)
            out(f"✔ {p(handle)} 移出頻道 {p(name)}：1 秒內生效，排隊中的訊息已丟掉")
        elif sub in ("pause", "resume"):
            core.channel_pause(name, sub == "pause")
            out(f"✔ 頻道 {p(name)} " + ("已暫停：新訊息拒收，排隊中的先不遞送" if sub == "pause" else "已恢復"))
        elif sub == "charter":
            done = core.channel_charter(name, charter, reconsent=not no_reconsent)
            if not done["changed"]:
                out(f"公約沒有變：頻道 {p(name)} 的公約和這個檔一樣，沒有動任何東西")
            elif done["reconsent"]:
                out(f"✔ 頻道 {p(name)} 的公約已換：成員要重新同意。已立刻清掉這個頻道所有接上的 session 和排隊、已送達未取走的訊息；"
                    f"成員資格還在。請另外告訴成員重新執行 sampan channel join {p(name)} <session>（換公約後約 1 分鐘內 join 可能還拿到舊資料，等一下再 join）")
            else:
                out(f"✔ 頻道 {p(name)} 的公約文字已換，成員不會重新同意，接上的 session 和訊息都沒動")
        elif sub == "archive":
            if core.channel_archive(name)["already"]:
                out(f"頻道 {p(name)} 已經封存")
            else:
                out(f"✔ 頻道 {p(name)} 已封存：成員全部移出，排隊中和已送達未取走的訊息已丟掉，不再收訊息，名字不能再用；"
                    f"請另外告訴成員。（暫停會留著排隊訊息，封存不會）")
        elif sub == "show":
            c = core.channel_show(name)
            out(f"頻道 {p(c['name'])}" + ("（已封存）" if c["archived"] else "（暫停中）" if c["paused"] else ""))
            out(f"建立時間：{p(c['created_at'])}")
            out("公約：" + ("" if c["charter"] else "（無）"))
            for line in c["charter"].rstrip("\n").split("\n") if c["charter"] else ():
                out("  " + p(line))
            out("成員：" + ("" if c["members"] else "（無）"))
            for m in c["members"]:
                sessions = "、".join(p(s) for s in m["sessions"]) or "還沒接上"
                out(f"  @{p(m['handle'])}　{sessions}")
        else:
            rows = core.channel_list(all=show_all)
            if not rows:
                out("還沒有頻道")
            for c in rows:
                out(f"{p(c['name'])}" + ("（已封存）" if c["archived"] else "（暫停中）" if c["paused"] else ""))
                for m in c["members"]:
                    sessions = "、".join(p(s) for s in m["sessions"]) or "還沒接上"
                    out(f"  @{p(m['handle'])}　{sessions}")
    except sqlite3.Error as e:
        out(f"❌ 沒有改動：資料庫正忙或有衝突（{type(e).__name__}），再試一次")
        return 2
    except hp.ProtoError as e:
        out(f"❌ {p(e.message)}")
        return 2
    finally:
        core.close()
    return 0


PERSON_FIELDS = ("ref", "state", "handle", "label", "owner", "machines", "pcode", "notice_label", "notice_at", "notice_ok", "idle")


def cmd_people(args, out):
    """sampan hub people [approve|revoke <#ref or handle>]."""
    sub, target = args.name, args.person
    if sub not in (None, "approve", "revoke") or (sub and not target):
        out("❌ 用法：sampan hub people [approve|revoke <#ref 或名稱>]")
        return 2
    core, problem = _open_core(args, write=sub is not None, revoking=sub == "revoke")
    if core is None:
        out(f"❌ {problem}")
        return 2
    if core.version == 1:  # no people table to read
        core.close()
        out("❌ 資料庫還是 v1：請先重啟 hub 以升級資料庫")
        return 2
    p = hp.printable
    try:
        if sub == "approve":
            done = core.approve_person(target, args.code, args.handle, join_owner=args.join_owner, confirm_join=args.confirm_join,
                                       first_machine=args.first_machine, machine_code=args.machine_code, note=args.note)
            out(f"✔ 已核准 {p(done['handle'])}（owner {p(done['owner'])}）" + (f"，機器 {p(done['machine'])}" if done["machine"] else ""))
            return 0
        if sub == "revoke":
            done = core.revoke_person(target, reason=args.reason)
            if done.get("already"):
                out(f"{p(done['name'])} 已經是撤銷的（沒有再做什麼）")
                return 0
            out(f"✔ 已撤銷 {p(done['name'])} 和他們的所有機器：1 秒內生效；身分提供者那邊的帳號或角色也要一併停用")
            return 0
        rows = core.people()
    except sqlite3.Error as e:
        out(f"❌ 沒有改動：資料庫正忙或有衝突（{type(e).__name__}），再試一次")
        return 2
    except hp.ProtoError as e:
        out(f"❌ {p(e.message)}")
        return 2
    finally:
        core.close()
    if args.json:
        out(_json_text([{k: r[k] for k in PERSON_FIELDS} for r in rows]))
        return 0
    if not rows:
        out("還沒有人登入過")
    for r in rows:
        notice = f"須知：{p(r['notice_label'])}、{p(r['notice_at'])}" if r["notice_ok"] else "須知：未同意目前版本"
        extra = f"　人的驗證碼 {r['pcode']}" if r["pcode"] else ""
        out(f"#{r['ref']}　{p(r['handle'] or '-')}　{p(r['state'])}　{p(r['label'] or '-')}　owner {p(r['owner'] or '-')}　"
            f"機器 {r['machines']}　{notice}{extra}")
        for line in r["idle"]:
            out(f"     很久沒連線的機器（不用了就撤銷）：{p(line)}")
    return 0


def _json_text(rows):
    """One JSON document (ASCII only: nothing in it can act on a terminal), the keys in a fixed order."""
    import json
    return json.dumps(rows, ensure_ascii=True, separators=(",", ":"))


def cmd_approve(args, out):
    """Approve a pending machine. The verification code is required (a machine client prints its own; a person sends
    theirs): approving by name alone would let a stranger's request, or a stolen client, in without anyone having compared
    anything."""
    if not args.code:
        out("❌ 要給 --code：那台機器的驗證碼（機器憑證的機器：sampan hub machines 會列出，跟那台機器上印的比對相同才核准；"
            "人的機器：用本人傳來的碼）")
        return 2
    core, problem = _open_core(args, write=True)
    if core is None:
        out(f"❌ {problem}")
        return 2
    try:
        done = core.approve(args.name, actor="admin", code=args.code, owner=getattr(args, "owner", None))
    except sqlite3.Error as e:
        out(f"❌ 沒有核准：資料庫正忙或有衝突（{type(e).__name__}），再試一次")
        return 2
    except hp.ProtoError as e:
        out(f"❌ {hp.printable(e.message)}")
        return 2
    finally:
        core.close()
    out(f"✔ 已核准 {hp.printable(done['name'])}")
    for line in done["idle"]:
        out(f"  同一個人很久沒連線的機器，重灌過的話是否撤銷：{hp.printable(line)}")
    return 0


def cmd_revoke(args, out):
    from .hub import schema
    reason = getattr(args, "reason", "") or ""
    path = _hub_db(args)
    try:
        result = None
        if path.exists() and schema.version(path) == 1:  # upgraded, not restarted yet: an emergency does not wait
            result = schema.revoke_v1(path, args.name, actor="admin", reason=reason)
        if result is None:
            core, problem = _open_core(args, write=True, revoking=True)
            if core is None:
                out(f"❌ {problem}")
                return 2
            try:
                result = core.revoke(args.name, actor="admin", reason=reason)
            finally:
                core.close()
    except hp.ProtoError as e:
        out(f"❌ {hp.printable(e.message)}")
        return 2
    except (sqlite3.Error, schema.UpgradeError) as e:
        out(f"❌ 沒有撤銷：資料庫開不了或正忙（{type(e).__name__}），再試一次")
        return 2
    if result.get("already"):
        out(f"{args.name} 已經是撤銷的（沒有再做什麼）")
        return 0
    out(f"✔ 已撤銷 {args.name}：hub 在跑的話 1 秒內生效（不等 token 過期）；等它的訊息已丟掉")
    if result.get("kind") == "person":
        out("  同一台機器重新登入會變成新的一台、要重新核准；那台機器可能被盜的話，owner key 也要換。")
        return 0
    out("  還要由有權限的人做：停用它的 OAuth client 與（有用的話）service token；")
    out("  如果那台機器可能被盜：owner key 也要換（它另外存在那台機器上，撤銷擋不住它仍持有的金鑰）。")
    out(f"  同一台機器要重新登記：換新的 OAuth client 與 credentials.toml，把新 client 加進允許清單，sampan connect 會自己重連，"
        f"再 sampan hub approve {args.name} --code <新的驗證碼>")
    return 0


def cmd_audit(args, out):
    core, problem = _open_core(args)
    if core is None:
        out(f"❌ {problem}")
        return 2
    since = getattr(args, "since", None)
    if since:
        full = {10: since + "T00:00:00Z", 16: since + ":00Z", 19: since + "Z"}.get(len(since), since)
        if hp.parse_time(full) is None:
            out("❌ --since 要是日期或時間（例如 2026-12-01 或 2026-12-01T08:00，UTC）")
            core.close()
            return 2
        since = hp.iso(hp.parse_time(full))
    rows = list(reversed(core.audit_log(args.limit, since=since, action=getattr(args, "event", None))))
    core.close()
    if getattr(args, "json", False):  # oldest first, like the lines below
        out(_json_text([{"at": a["at"], "actor": a["actor"], "action": a["action"], "subject": a["subject"] or "",
                         "detail": a["detail"] or ""} for a in rows]))
        return 0
    p = hp.printable
    for a in rows:
        out(f"{p(a['at'])}　{p(a['actor'])}　{p(a['action'])}　{p(a['subject'] or '')}　{p(a['detail'] or '')}".rstrip())
    return 0


def _health(listen, fetch=None):
    """The parsed answer of GET /health on the address the hub was given, or None when nothing answers there."""
    import json
    import urllib.request
    kind, where = parse_listen(listen)
    if kind == "unix":
        url = f"unix:{where}"
        try:
            if fetch is not None:
                return fetch(url)
            return _unix_health(where)
        except (OSError, ValueError):
            return None
    host, _, port = (listen or "127.0.0.1:8787").rpartition(":")
    url = f"http://{host if host not in ('', '::1') else '127.0.0.1'}:{port}/health"
    try:
        if fetch is not None:
            return fetch(url)
        with urllib.request.urlopen(url, timeout=2) as r:  # noqa: S310  a loopback address
            return json.loads(r.read(4096))
    except (OSError, ValueError):
        return None


def _unix_health(path):
    """GET /health over a Unix socket (urllib cannot): the parsed answer, or an OSError / ValueError."""
    import http.client
    import json
    import socket

    class Conn(http.client.HTTPConnection):
        def connect(self):
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.sock.settimeout(2)
            self.sock.connect(path)
    conn = Conn("localhost", timeout=2)
    try:
        conn.request("GET", "/health")
        resp = conn.getresponse()
        return json.loads(resp.read(4096))
    finally:
        conn.close()


def cmd_hub_status(args, out, *, run=None, now=None, platform=None, uid=None, fetch=None):
    """The hub host's side: counts, then the checks (permissions, integrity, backups, clocks the machines reported, who is
    pending or offline, /health). Run it as the hub's own user: another user cannot read the files, and the answer says so."""
    import sys

    from . import hubcheck
    from .runner import run as default_run
    now = now or _utcnow()
    path = _hub_db(args)
    machines, skews, rows = None, {}, {}
    try:
        core, problem = _open_core(args)
    except Exception:  # noqa: BLE001  sqlite cannot open a file this user may not read
        core, problem = None, "denied"
    if core is None and problem != "denied":
        out(f"❌ {problem}")
        return 2
    if core is not None:
        st = core.status()
        out(f"機器：{st['machines'] or '沒有'}")
        out(f"信封：{st['envelopes'] or '沒有'}")
        out(f"協定：{st['proto']}　最低客戶端協定：{st['min_client_proto']}")
        machines = [dict(m, name=(f"#{m['ref']} " if _owner_text(m["owner"]) == "pending" else "") + core.display(m))
                    for m in core.machines()]
        skews = {f"{_owner_text(owner)}/{name}": v for (owner, name), v in core.skews().items()}
        rows = {"machines": machines, "stuck": core.stuck(hubcheck.stuck_cutoff(now)),
                "events": core.event_counts(hp.iso(now - timedelta(hours=24))), "notice_warning": core.meta("notice_warning", "")}
        if core.version < 3:
            out(f"⚠ {old_note(core.version)}")
        core.close()
    else:
        out("機器與信封：讀不到資料庫（不是 hub 專屬使用者？）")
    kind, where = parse_listen(getattr(args, "listen", None))
    checks = hubcheck.host_checks(path, run or default_run, now=now, platform=platform or sys.platform, uid=uid if uid is not None else os.getuid(),
                                  skews=skews, rows=rows, deep=True, health=_health(getattr(args, "listen", None), fetch),
                                  socket_path=where if kind == "unix" else None)
    _print_checks(out, checks)
    return 1 if any(c[0] == "fail" for c in checks) else 0


def _rotating_log(path, max_bytes=5 * 1024 * 1024):
    """A line logger writing to `path` (mode 600), 5 MB a file and 3 old files kept; every file it makes is 600 too."""
    import logging
    from logging.handlers import RotatingFileHandler

    class Private(RotatingFileHandler):
        def _open(self):
            fd = os.open(self.baseFilename, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            os.fchmod(fd, 0o600)
            return os.fdopen(fd, "a", encoding="utf-8")

    handler = Private(path, maxBytes=max_bytes, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%dT%H:%M:%S%z"))
    logger = logging.getLogger(f"sampan.hub.{path}")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.handlers[:] = [handler]
    return logger.info


def parse_listen(listen):
    """("tcp", (host, port)) or ("unix", path) from a --listen value, or (None, why not)."""
    listen = listen or "127.0.0.1:8787"
    if listen.startswith("unix:"):
        return "unix", listen[5:]
    host, _, port = listen.rpartition(":")
    if host.strip("[]") not in ("127.0.0.1", "::1", "localhost"):
        return None, "hub 只聽本機（127.0.0.1）或 Unix socket（unix:<路徑>）；對外請走 Tunnel／反向代理"
    try:
        return "tcp", (host, int(port))
    except ValueError:
        return None, f"--listen 的埠不對：{listen}"


def cmd_serve(args, out):
    """Run the hub: http.server on the given loopback address or Unix socket. Tokens: --dev takes the stub identity
    provider's (never for real use); otherwise OIDC (RS256) with --issuer, --audience and --jwks-url, which needs the
    sampan[hub] extra."""
    from .hub import schema
    from .hub.auth import OidcVerifier, StubVerifier, fetch_json
    from .hub.core import HubCore
    from .hub.server import HubServer, UnixSocketError
    kind, where = parse_listen(args.listen)
    if kind is None:
        out(f"❌ {where}")
        return 2
    address = where if kind == "unix" else (where[0], where[1])
    problem = _person_flags_problem(args)
    if problem:
        out(f"❌ {problem}")
        return 2
    device = getattr(args, "device_client", None)
    try:
        socket_mode = int(str(getattr(args, "socket_mode", "600") or "600"), 8)
    except ValueError:
        out("❌ --socket-mode 要是八進位的權限（例如 600、660）")
        return 2
    if kind == "unix" and socket_mode & ~0o660:
        out("❌ --socket-mode 最寬 660（其他人不能讀寫；也不給執行位元）")
        return 2
    if args.dev:
        verifier = StubVerifier(device_client=device)
        out("⚠ --dev：用測試用的 token 驗證，只能在開發時用")
    else:
        if not (args.issuer and args.audience and args.jwks_url):
            out("❌ 要給 --issuer、--audience 與 --jwks-url（或 --dev 做開發測試）")
            return 2
        clients_file = getattr(args, "clients_file", None)
        if not getattr(args, "client", None) and not clients_file:
            out("❌ 要用 --client（可重複）或 --clients-file 列出允許連 hub 的 OAuth client（每台機器一個）：同一個身分提供者、同一個 audience 的其他 client 不該能在這裡登記機器")
            return 2
        allowed = set(args.client or [])
        if clients_file:
            from .hub.clients import ClientsFile
            try:
                allowed = ClientsFile(clients_file, extra=allowed)
            except ValueError as e:
                out(f"❌ {e}")
                return 2
        if device and device in allowed:
            out(f"❌ 允許清單不能有 --device-client 的 id（{device}）：人和機器憑證是兩條路")
            return 2
        if allowed.any_prefix("person:") if clients_file else any(c.startswith("person:") for c in allowed):
            out("❌ 允許清單不能有 person: 開頭的 client id（hub 用它當人的機器的鍵）")
            return 2
        try:
            ua = hp.user_agent(current_version())
            verifier = OidcVerifier(args.issuer, args.audience, args.jwks_url, fetch=lambda url: fetch_json(url, ua=ua),
                                    allowed_clients=allowed, device_client=device,
                                    roles_claim=getattr(args, "roles_claim", None), require_role=getattr(args, "require_role", None))
        except RuntimeError as e:
            out(f"❌ {e}")
            return 2
    os.umask(0o077)  # nothing this process makes (database, audit file, log, socket) is ever readable by anyone else
    path = _hub_db(args)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    log = print_flush = (lambda line: print(line, flush=True))
    if getattr(args, "log_file", None):
        try:
            log = _rotating_log(args.log_file)
        except OSError as e:
            out(f"❌ 日誌檔 {args.log_file} 不能用：{type(e).__name__}")
            return 2
    try:  # the address first: an older hub still on it ends this before the database is touched
        server = HubServer(address, None, verifier, log=log, reject_proxied=bool(args.dev), socket_mode=socket_mode,
                           max_unauth=max(1, int(getattr(args, "max_unauth", 16) or 16)))
    except UnixSocketError as e:
        out(f"❌ {e}")
        return 2
    except OSError as e:
        out(f"❌ 聽不起來（{e.strerror or type(e).__name__}）：{args.listen or '127.0.0.1:8787'}")
        return 2
    try:
        held = _serve_lock(path)
    except OSError as e:
        server.server_close()
        out(f"❌ 鎖檔打不開（{e.strerror or type(e).__name__}）")
        return 2
    if held is None:
        server.server_close()
        out(f"❌ 已經有另一個 hub serve 在用 {path}")
        return 2
    try:
        backup = schema.upgrade(path)
        core = HubCore(path)
    except (schema.UpgradeError, sqlite3.Error, OSError) as e:
        server.server_close()
        held.close()
        out(f"❌ {e}" if isinstance(e, schema.UpgradeError) else f"❌ 資料庫 {path} 開不起來（{type(e).__name__}）")
        return 2
    server.core = core
    if backup:
        out(f"資料庫已升到版本 {schema.SCHEMA_VERSION}（升級前的備份：{backup}）")
    if device:
        core.set_public_origin(args.public_url)
        for warning in core.set_notice(getattr(args, "notice_file", None), getattr(args, "notice_version", None),
                                       edit=getattr(args, "notice_edit", False)):
            out(f"⚠ {hp.printable(warning)}")
            log(f"notice: {hp.printable(warning)}")
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    server.start()
    out(f"hub 在 {server.url} 上（資料庫 {path}）")

    def janitor():
        while not stop.wait(60):
            try:
                core.tick()
            except Exception as e:  # noqa: BLE001
                print_flush(f"tick 失敗：{type(e).__name__}")
    t = threading.Thread(target=janitor, daemon=True)
    t.start()
    try:
        stop.wait()
    finally:
        server.stop()
        core.close()
        held.close()
    return 0


def _serve_lock(path):
    """One `hub serve` per database: held for as long as the process lives. None when another one has it."""
    fh = os.fdopen(os.open(path.parent / "hub.serve.lock", os.O_WRONLY | os.O_CREAT, 0o600), "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh
