"""The checks of the hub's operating side, shared by `sampan doctor`, `sampan connect status` and `sampan hub status --host`.

A check that cannot be made is never a pass: when the answer is unknown the line says so ("無法判斷", "未偵測到", "未檢查")
and it is "info", not "ok". Nothing here prints a token, a secret, a key or the text of a message.

Each function returns [(level, title, detail)] with level ok / info / warn / fail, the same levels doctor uses.
"""
import fcntl
import json
import os
import sqlite3
import stat
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote

from . import hubproto as hp
from . import login, remote, service
from .connect import file_problem

DOWN_WARN = timedelta(minutes=10)  # "the hub has been out of reach for N minutes": a warning from here
DOWN_FAIL = timedelta(minutes=60)  # and an error from here
REFUSED_FAIL = timedelta(minutes=2)  # the hub answers 401 for this long (two hellos): an error; shorter is a hub restarting
SKEW_WARN = hp.SKEW_WARN
SKEW_FAIL = hp.SKEW_REJECT
STUCK_AFTER = timedelta(hours=1)  # an envelope still waiting after this long
KEY_WARN_DAYS = 150  # an owner key this old is a reminder to rotate it ...
KEY_FAIL_DAYS = 180  # ... and this old an error (a reminder only: nothing is blocked)
SECRET_WARN_DAYS = 30  # days before an OAuth client secret or Access token expires that the reminder starts
EXPIRY_FIELDS = (("client_secret_expires", "OAuth client secret"), ("access_secret_expires", "Access service token"))
SYNC_HINTS = ("Mobile Documents", "Dropbox", "Google Drive", "GoogleDrive", "OneDrive", "iCloud", "CloudStorage", "Nextcloud")


def uses_hub(cfg):
    """Whether this machine has anything to do with a hub (so doctor says nothing to a person who never set one up)."""
    state = Path(cfg.state_dir)
    signing = (remote.hub_dir(cfg) / n for n in (login.IDP_FILE, login.LOGIN_FILE))
    return any(p.exists() for p in (remote.key_path(cfg), remote.credentials_path(cfg), state / "remote.db", *signing))


def _dir_problem(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    if not stat.S_ISDIR(st.st_mode):
        return f"{path} 不是資料夾"
    if st.st_mode & 0o077:
        return f"{path} 的權限是 {st.st_mode & 0o777:o}，別人進得去（要 700）"
    return None


def _read_state(state_dir):
    """remote.db's state table as a dict (read only: nothing is created), {} when there is none or it cannot be read."""
    path = Path(state_dir) / "remote.db"
    if not path.exists():
        return {}
    try:
        con = sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True, timeout=2)
        try:
            return {k: json.loads(v) for k, v in con.execute("SELECT key, value FROM state")}
        finally:
            con.close()
    except (sqlite3.Error, ValueError, OSError):
        return {}


def _tmutil(run, path):
    """"excluded" | "included" | None (could not tell): `tmutil isexcluded` prints [Excluded] or [Included] first."""
    try:
        r = run(["tmutil", "isexcluded", str(path)])
    except OSError:
        return None
    first = (r.stdout or "").lstrip()[:12]
    if first.startswith("[Excluded]"):
        return "excluded"
    if first.startswith("[Included]"):
        return "included"
    return None


def backup_checks(run, paths, platform):
    """Whether these paths are kept out of Time Machine and out of the usual sync folders."""
    out = []
    if platform != "darwin":
        out.append(("info", "備份排除：這個系統不適用（只有 macOS 的 Time Machine 能檢查）", ""))
    else:
        for label, path in paths:
            if not Path(path).exists():
                continue
            verdict = _tmutil(run, path)
            if verdict == "excluded":
                out.append(("ok", f"{label} 已排除在 Time Machine 之外", ""))
            elif verdict == "included":
                out.append(("warn", f"{label} 沒有排除在 Time Machine 之外（備份會含有訊息或憑證）",
                            f"請有權限的人執行 tmutil addexclusion {path}（hub 資料夾要看是固定路徑或屬性排除）"))
            else:
                out.append(("info", f"{label} 的備份排除：無法判斷（tmutil 讀不到，或不是這個資料夾的擁有者）", ""))
    synced = [str(p) for _, p in paths if any(h in str(p) for h in SYNC_HINTS)]
    if synced:
        out.append(("warn", "這些檔案在看起來會被雲端同步的資料夾裡", "、".join(synced)))
    else:
        out.append(("info", "同步資料夾：未偵測到（只能用路徑判斷，看不出雲端工具另外設定的同步）", ""))
    return out


def _running(cfg):
    """True / False / None: whether a `sampan connect` holds connect.lock (None: no lock file to ask)."""
    path = Path(cfg.state_dir) / "connect.lock"
    if not path.exists():
        return None
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return None
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def client_checks(cfg, run, *, now, platform, sampan_path, env=None, uid=None):
    """This machine's side: files, backups, the daemon and its service, the hub's answers, the clock."""
    out = []
    state_dir = Path(cfg.state_dir)
    hub = remote.hub_dir(cfg)
    # --- files
    problems, missing, configured = [], [], []
    signed_in = login.logged_in(cfg)
    for label, path in (("owner key", remote.key_path(cfg)), ("credentials", remote.credentials_path(cfg))):
        if not path.exists() and not (signed_in and label == "credentials"):
            if label == "credentials" and (hub / login.IDP_FILE).exists():
                configured.append("已用 sampan connect configure 設定，但還沒登入")
                continue
            missing.append(f"沒有 {label}（{path}）")
    signing = [hub / n for n in (login.IDP_FILE, login.LOGIN_FILE, login.SECRET_FILE)]
    for path in (*signing, remote.key_path(cfg), remote.credentials_path(cfg), state_dir / "remote.db", state_dir / "actions.log",
                 state_dir / "connect.lock", state_dir / "log.salt", *(state_dir / n for n in service.LOG_NAMES)):
        if (p := file_problem(path)):
            problems.append(p)
    for path in (hub, state_dir):
        if (p := _dir_problem(path)):
            problems.append(p)
    for m in configured:
        out.append(("warn", m, "sampan connect login"))
    for m in missing:
        out.append(("warn", m, "sampan connect keygen 建立 owner key；credentials.toml 見 docs/hub.md"))
    if problems:
        out.extend(("fail", p, "chmod 600（檔案）／chmod 700（資料夾）") for p in problems)
    elif not missing and not configured:
        out.append(("ok", "hub 的憑證、金鑰、資料庫與日誌檔權限正確（檔 600、資料夾 700）", ""))
    out.extend(login_checks(cfg, now))
    # --- backups
    out.extend(backup_checks(run, (("hub 資料夾", hub), ("remote.db", state_dir / "remote.db")), platform))
    # --- the daemon and its service
    running = _running(cfg)
    if running is True:
        out.append(("ok", "sampan connect 正在執行", ""))
        import time as _time

        from .config import reload_lag
        if (lag := reload_lag(cfg, _time.time())) is not None:  # 0.38: it reads config.toml again by itself, normally within a pass
            out.append((lag[0], lag[1], "sampan connect restart"))
    elif running is False:
        out.append(("warn", "sampan connect 沒有在執行", "sampan connect install 裝成常駐服務，或前景執行 sampan connect"))
    else:
        out.append(("info", "sampan connect：還沒執行過（沒有 connect.lock）", ""))
    verdict = None
    if platform == "darwin" or (platform.startswith("linux") and service.systemd_problem(run) is None):
        verdict, prog = service.check("darwin" if platform == "darwin" else "linux", cfg.home, state_dir, sampan_path, run, env=env, uid=uid)
        if verdict == "ok":
            out.append(("ok", "常駐服務已安裝並在執行", ""))
        elif verdict == "missing":
            out.append(("info", "常駐服務沒有安裝（sampan connect install）", ""))
        elif verdict == "not_running":
            out.append(("warn", "常駐服務的檔案正確，但服務沒有載入或沒在執行", "sampan connect install 重新載入"))
        elif verdict == "unreadable":
            out.append(("warn", "常駐服務的檔案讀不到或格式不對", "sampan connect install 重新安裝"))
        else:  # wrong / env: not what this sampan would write
            out.append(("warn", "常駐服務的檔案不是這個 sampan 會寫的（呼叫的程式或環境變數不同）",
                        f"目前：{prog}；確認是自己裝的，再 sampan connect install 覆蓋"))
    else:
        out.append(("info", "常駐服務：這台不能用 systemd 或不是支援的系統，無法判斷（前景執行 sampan connect）", ""))
    if running is not False:  # a daemon that started before the installed program was written runs half old, half new code
        try:
            stale = service.stale_daemons(run, platform="darwin" if platform == "darwin" else "linux", sampan_path=sampan_path,
                                          now=now, uid=uid, env=env, verdict=verdict)
        except Exception:  # noqa: BLE001  one check that cannot look must not take the others down
            stale = []
        for pid, _started in stale:
            out.append(("fail", f"連線服務（pid {pid}）還在跑升級前的程式",
                        "sampan connect restart（沒有裝成服務的：結束那個行程再重開 sampan connect）"))
    # --- what the hub said
    state = _read_state(state_dir)
    machine_state = state.get("machine_state")
    if signed_in and running is not True and machine_state != "consent-required":
        try:
            declined = bool((login.read_login(cfg) or {}).get("consent_pending"))
        except login.LoginError:
            declined = False
        if declined:  # signed in, but the notice was not agreed to: nothing is running to say so
            out.append(("fail", "帳號已登入，但這台還沒同意使用須知", "sampan connect consent"))
    if machine_state == "person-pending":
        out.append(("warn", "帳號還在等管理者核准", _code_hint(cfg)))
    elif machine_state == "consent-required":
        out.append(("fail", "使用須知要重新同意", "sampan connect consent"))
    elif machine_state == "login-required":
        out.append(("fail", "要重新登入", "sampan connect login"))
    elif machine_state == "config-mismatch":
        out.append(("fail", "設定與登入不一致", "sampan connect logout 後重新 sampan connect login"))
    elif machine_state == "key-lost":
        out.append(("fail", "這台機器的密鑰和 hub 記的不同", login.KEY_LOST_HINT))
    elif machine_state == "revoked" and signed_in:
        out.append(("fail", "hub 已撤銷這台機器或你的帳號", "請問 hub 管理者"))
    elif machine_state == "revoked":
        out.append(("fail", "hub 已撤銷這台機器",
                    "請 hub 管理者核對；要重新登記：換新的 credentials.toml（新的 OAuth client），sampan connect 會自動重新連，再請管理者核准"))
    elif machine_state == "pending":
        hint = _code_hint(cfg) if signed_in else f"驗證碼 {_code_text(state.get('verification_code'))}，請管理者比對後核准"
        out.append(("warn", "這台機器還在等 hub 核准", hint))
    elif machine_state == "unsupported":
        out.append(("fail", "hub 和這個 sampan 的協定不相容", "更新 sampan（sampan update），或請管理者確認 hub 的版本"))
    elif machine_state == "active":
        out.append(("ok", "hub 已核准這台機器", ""))
    last_ok = hp.parse_time(state.get("last_ok")) if state.get("last_ok") else None
    down = hp.parse_time(state.get("down_since")) if state.get("down_since") else None
    if down is not None:
        minutes = max(0, int((now - down).total_seconds() // 60))
        level = "fail" if now - down >= DOWN_FAIL else "warn" if now - down >= DOWN_WARN else "info"
        out.append((level, f"hub 已 {minutes} 分鐘連不上",
                    "訊息會留在待送（outbox）重試；先看網路、Tunnel／代理與 hub 主機（docs/hub.md 的「掛掉了怎麼辦」）"))
    elif (refused := hp.parse_time(state.get("refused_401_since")) if state.get("refused_401_since") else None) is not None:
        # one line for both: the hub is reached, but it does not take this machine (last_ok stopped moving, so no "last good" line)
        level = "fail" if now - refused >= REFUSED_FAIL else "info"
        out.append((level, f"hub 拒絕這台的身分（401），從 {refused.astimezone().strftime('%H:%M')} 起",
                    "sampan connect login；若剛升級 hub，請管理者確認 hub 版本支援登入"))
    elif last_ok is not None:
        out.append(("ok", f"上次成功連上 hub：{hp.iso(last_ok)}", ""))
    elif machine_state is None and not out_has_fail(out):
        out.append(("info", "還沒連過 hub", ""))
    # --- ages and expiry dates
    out.extend(expiry_checks(cfg, state, now))
    # --- the clock
    skew = state.get("clock_skew_s")
    try:
        skew = int(skew) if skew is not None else None
    except (TypeError, ValueError):
        skew = None
    if skew is None:
        out.append(("info", "時鐘偏差：還沒量過（要連上 hub 一次）", ""))
    else:
        gap = timedelta(seconds=abs(skew))
        text = f"這台機器的時鐘比 hub {'快' if skew > 0 else '慢'} {int(gap.total_seconds() // 60)} 分 {int(gap.total_seconds() % 60)} 秒"
        if gap >= SKEW_FAIL:
            out.append(("fail", text + "（超過 15 分鐘，hub 會拒收訊息）", "校正系統時間（開網路校時）"))
        elif gap >= SKEW_WARN:
            out.append(("warn", text + "（超過 5 分鐘）", "校正系統時間（開網路校時）"))
        else:
            out.append(("ok", f"時鐘和 hub 只差 {int(gap.total_seconds())} 秒", ""))
    return out


def _code_hint(cfg):
    """The line to send the administrator, computed here."""
    try:
        return "把這一行傳給管理者：" + login.code_line(cfg, login.read_login(cfg))
    except (login.LoginError, ValueError, TypeError, KeyError):
        return "sampan connect login"


def login_checks(cfg, now):
    """The signed-in way: the files agree, and how long the sign-in still lasts when the provider said."""
    if not login.logged_in(cfg):
        if remote.credentials_path(cfg).exists():
            return [("info", "用 credentials.toml 連 hub（舊方式，之後的版本會移除）", "改用登入：docs/hub.md")]
        return []
    if (why := login.problem(cfg)):
        return [("fail", why, "")]
    data = login.read_login(cfg)
    until = hp.parse_time(data.get("refresh_expires")) if data.get("refresh_expires") else None
    if until is None:
        return []
    left = until - now
    if left <= timedelta(days=1):
        return [("fail", f"登入快到期或已到期（{data['refresh_expires']}）", "sampan connect login")]
    if left <= timedelta(days=7):
        return [("warn", f"登入 {left.days} 天後到期", "sampan connect login")]
    return [("ok", f"登入到 {data['refresh_expires']}", "")]


def expiry_checks(cfg, state, now):
    """Reminders about age: the owner key's, and the dates the owner wrote in credentials.toml for the OAuth client secret and
    the Access service token (sampan cannot know those; without a date nothing is said and nothing is guessed)."""
    from . import keyring
    from .connect import load_keys
    from .hubhttp import load_credentials
    out, today = [], now.date()
    key = remote.key_path(cfg)
    keys = load_keys(key)
    if keys:
        chosen = state.get(keyring.SIGN_KEY)
        kid = chosen if chosen in keys else keyring.default_kid(keys)
        made = dict(keyring.entries(key)).get(kid)
        if made is None:
            out.append(("info", f"owner key {kid} 的建立日期不明，算不出年齡", f"在 {key} 那一行上面加 # created=YYYY-MM-DD"))
        else:
            days = keyring.age_days(made, today)
            if days >= KEY_FAIL_DAYS:
                out.append(("fail", f"owner key {kid} 已經 {days} 天沒換（超過 {KEY_FAIL_DAYS} 天）", "sampan connect keygen --rotate，步驟見 docs/hub.md 的「金鑰輪替」"))
            elif days >= KEY_WARN_DAYS:
                out.append(("warn", f"owner key {kid} 已經 {days} 天沒換（超過 {KEY_WARN_DAYS} 天）", "sampan connect keygen --rotate，步驟見 docs/hub.md 的「金鑰輪替」"))
            else:
                out.append(("ok", f"owner key {kid} 建立 {days} 天", ""))
    creds = load_credentials(remote.credentials_path(cfg)) if remote.credentials_path(cfg).exists() else None
    if isinstance(creds, dict):
        from datetime import date
        for field, label in EXPIRY_FIELDS:
            raw = creds.get(field)
            if raw is None:
                continue
            try:
                when = raw if isinstance(raw, date) else date.fromisoformat(str(raw))
            except ValueError:
                out.append(("warn", f"credentials.toml 的 {field} 不是日期（要 YYYY-MM-DD）", ""))
                continue
            left = (when - today).days
            if left < 0:
                out.append(("fail", f"{label} 已經過期 {-left} 天（{field} = {when.isoformat()}）", "到身分提供者／反向代理換新的，更新 credentials.toml（含這個日期）"))
            elif left <= SECRET_WARN_DAYS:
                out.append(("warn", f"{label} 還有 {left} 天到期（{field} = {when.isoformat()}）", "到身分提供者／反向代理換新的，更新 credentials.toml（含這個日期）"))
            else:
                out.append(("ok", f"{label} 還有 {left} 天到期", ""))
    return out


def out_has_fail(checks):
    return any(c[0] == "fail" for c in checks)


# ---------- the hub host ----------


def _stat(path, follow=True):
    """(stat, None), (None, "missing") or (None, "denied"): whether this user may look at the path at all."""
    try:
        return (os.stat(path) if follow else os.lstat(path)), None
    except FileNotFoundError:
        return None, "missing"
    except PermissionError:
        return None, "denied"
    except OSError:
        return None, "denied"


def _code_text(code):
    """The verification code the hub handed over, for a terminal: letters, digits and dashes only (doctor prints this raw)."""
    import re
    return re.sub(r"[^0-9A-Za-z-]", "?", str(code))[:40] if code else "（還沒有）"


def host_checks(db_path, run, *, now, platform, uid, skews, rows=None, deep=False, health=None, socket_path=None):
    """The hub host's side. rows: {"machines": [...], "stuck": n, "events": {...}} read from the database by the caller (so
    this module needs no hub import); skews: {machine: seconds}; health: the parsed answer of GET /health or None."""
    out = []
    db_path = Path(db_path)
    folder = db_path.parent
    denied = False
    bad = []
    for path, want in ((folder, 0o700), (db_path, 0o600), (Path(str(db_path) + "-wal"), 0o600), (Path(str(db_path) + "-shm"), 0o600),
                       (folder / "audit.log", 0o600)):
        st, why = _stat(path)
        if why == "denied":
            denied = True
            break
        if st is None:
            continue
        if st.st_mode & 0o077 & ~want:
            bad.append(f"{path} 的權限是 {st.st_mode & 0o777:o}（要 {want:o}）")
        if st.st_uid != uid:
            bad.append(f"{path} 的擁有者不是目前的使用者")
    if denied:
        out.append(("info", "hub 資料夾與檔案的權限、擁有者：無法判斷（不是 hub 專屬使用者，讀不到）", "用 hub 的使用者跑：sudo -u <hub 使用者> env -i HOME=<hub 家目錄> PATH=/usr/bin:/bin <hub 家目錄>/.local/bin/sampan hub status --host"))
    elif bad:
        out.extend(("fail", b, "chmod／chown 修正（hub 的資料夾 700、檔案 600，屬於 hub 專屬使用者）") for b in bad)
    else:
        out.append(("ok", "hub 的資料夾與檔案權限、擁有者正確", ""))
    if deep and not denied:
        try:
            con = sqlite3.connect(f"file:{quote(str(db_path))}?mode=ro", uri=True, timeout=5)
            try:
                res = con.execute("PRAGMA integrity_check").fetchone()[0]
            finally:
                con.close()
            out.append(("ok", "資料庫完整性檢查通過", "") if res == "ok" else ("fail", f"資料庫完整性檢查失敗：{str(res)[:120]}", "從備份還原前先停 hub"))
        except sqlite3.Error as e:
            out.append(("info", f"資料庫完整性：無法判斷（{type(e).__name__}）", ""))
    else:
        out.append(("info", "資料庫完整性：未檢查（sampan hub status --host 才會檢查）" if not deep else "資料庫完整性：未檢查（讀不到）", ""))
    out.extend(backup_checks(run, (("hub 資料夾", folder),), platform))
    if socket_path:
        out.extend(socket_checks(socket_path, uid))
    # --- the clock: told by the machines, not by the hub itself
    ahead = [v for v in skews.values()]
    if not ahead:
        out.append(("info", "時鐘：還沒有機器回報偏差（機器要 0.29 以上、連上 hub 一次）", ""))
    else:
        big = {n: v for n, v in skews.items() if abs(v) >= SKEW_WARN.total_seconds()}
        same = len(ahead) >= 2 and len(big) * 3 >= len(ahead) * 2 and (all(v > 0 for v in big.values()) or all(v < 0 for v in big.values()))
        if same:
            direction = "慢" if next(iter(big.values())) > 0 else "快"
            out.append(("warn", f"hub 的時鐘可能{direction}了：{len(big)}／{len(ahead)} 台機器的偏差同方向且超過 5 分鐘", "校正 hub 主機的系統時間"))
        elif big:
            out.append(("warn", "這些機器的時鐘偏差超過 5 分鐘：" + "、".join(f"{n}（{v:+d} 秒）" for n, v in sorted(big.items())), "校正那些機器的時間"))
        else:
            out.append(("ok", f"{len(ahead)} 台機器的時鐘和 hub 都只差不到 5 分鐘", ""))
    # --- machines and envelopes
    rows = rows or {}
    pending = [m for m in rows.get("machines", []) if m.get("state") == "pending"]
    offline = [m for m in rows.get("machines", []) if m.get("state") == "active" and not m.get("online")]
    if pending:
        out.append(("warn", "等核准的機器：" + "、".join(m["name"] for m in pending), "sampan hub approve <owner/名稱> --code <驗證碼>"))
    if offline:
        out.append(("info", "看起來離線的機器：" + "、".join(f"{m['name']}（最後 {m.get('last_seen') or '-'}）" for m in offline), ""))
    if rows.get("stuck"):
        out.append(("warn", f"{rows['stuck']} 封信等了超過 1 小時還沒被取走", "對應的機器離線，或沒有在取信"))
    if rows.get("notice_warning"):
        out.append(("warn", rows["notice_warning"], "檢查 hub serve 的 --notice-file 與 --notice-version"))
    events = rows.get("events") or {}
    odd = events.get("sub-mismatch", 0) + events.get("sub-is-person", 0)
    if odd:
        out.append(("warn", f"機器 client 的 sub 異常 {odd} 次（近 24 小時）",
                    "sampan hub audit --event sub-mismatch（或 sub-is-person）；檢查身分提供者是否讓那個 client 做了 client credentials 以外的事"))
    if events:
        out.append(("info", "最近 24 小時的事件：" + "、".join(f"{k} ×{v}" for k, v in sorted(events.items())), "sampan hub audit --since …"))
    if health is not None and not isinstance(health, dict):
        out.append(("fail", "/health 回的不是 JSON 物件", ""))
    elif health is not None:
        extra = set(health) - {"ok", "proto"}
        if health.get("ok") is True and not extra:
            out.append(("ok", "/health 只回 ok 與 proto", ""))
        else:
            out.append(("fail", "/health 回了不該有的內容：" + "、".join(sorted(extra)) if extra else "/health 沒有回 ok", ""))
    else:
        out.append(("info", "/health：沒有檢查（hub 不在 --listen 的位址，或沒有在跑）", ""))
    return out


def socket_checks(path, uid):
    """The hub's Unix socket: there, a socket, owned by the hub's user, and not open to anyone else; its folder private."""
    out = []
    st, why = _stat(path, follow=False)  # a link is not the socket (the hub refuses to start on one)
    if why == "denied":
        return [("info", f"Unix socket {path}：無法判斷（不是 hub 專屬使用者，讀不到）", "")]
    if st is None:
        return [("fail", f"Unix socket {path} 不存在", "hub 沒在跑，或 --listen 給的路徑不是它在用的那個")]
    if not stat.S_ISSOCK(st.st_mode):
        return [("fail", f"{path} 不是 socket（或是符號連結）", "")]
    problems = []
    if st.st_uid != uid:
        problems.append("擁有者不是目前的使用者")
    if stat.S_IMODE(st.st_mode) & ~0o660:
        problems.append(f"權限是 {st.st_mode & 0o777:o}，其他人讀寫得到（最寬 660）")
    fst, _ = _stat(Path(path).parent)
    if fst is not None and fst.st_mode & 0o022:
        problems.append(f"資料夾的權限是 {fst.st_mode & 0o777:o}，群組或其他人寫得進去")
    if problems:
        out.extend(("fail", f"Unix socket {path}：{p}", "chmod／chown 修正（socket 600，資料夾 700）") for p in problems)
    else:
        out.append(("ok", f"Unix socket {path} 的擁有者與權限正確（{st.st_mode & 0o777:o}）", ""))
    return out


def stuck_cutoff(now):
    return hp.iso(now - STUCK_AFTER)
