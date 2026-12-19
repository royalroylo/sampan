import hashlib
import json
import os
import pwd
import re
import shlex
import shutil
import sqlite3
import sys
import tomllib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit

from . import actionlog, codex_approval, codex_daemon, heartbeat, launchd, mcp_install, migrate, procs, store, verified
from . import deps as deps_mod
from . import update as update_mod
from .claude_state import read_session_files, stale_session_files
from .clock import fmt_local, parse_iso
from .codex_state import _state_db
from .config import claude_added, same_source, source_key, valid_source
from .hook import hook_status
from .observe import PROC_ROOT, SPLIT_HINT, live_by_pane, multi_agent_sessions
from .plugins import read_state
from .procs import claude_pids, list_procs
from .registry import RegistryError, load_rows
from .status import LABELS, State, status_rows
from .tmux import Tmux, unreadable_message

ICON = {"ok": "✅", "info": "ℹ️ ", "warn": "⚠️ ", "fail": "❌"}


@dataclass(frozen=True)
class Check:
    level: str
    title: str
    detail: str = ""


def _present(cfg):
    """Profiles whose directory still exists; missing ones are left alone (claude is not run, no directory is created)."""
    return [p for p in cfg.profiles.values() if Path(p.config_dir).is_dir()]


def _profile_dirs(cfg):
    out = []
    for p in cfg.profiles.values():
        if not Path(p.config_dir).is_dir():
            out.append(Check("warn", f"{p.name}：設定裡的目錄 {p.config_dir} 不存在，已略過",
                             "目錄被刪掉或搬走了；復原它，或從 config.toml 移除這個 profile（sampan 不會自己建立）"))
    claude = [p for p in cfg.all_profiles.values() if p.agent == "claude"]
    out += [Check("info", f"{p.name} 已停用") for p in claude if p.disabled]
    default = cfg.default_profile
    if not default.uses_home:
        # `default = true` only says which profile `sampan new` picks; whether Claude runs without CLAUDE_CONFIG_DIR is
        # decided by where the profile lives (0.18.1; before it the default one always ran without the variable)
        home = cfg.home_profile
        out.append(Check("info", f"預設 profile {default.name} 的 config_dir 不是 ~/.claude，啟動時會帶 CLAUDE_CONFIG_DIR={default.config_dir}",
                         f"沒帶變數的 Claude 用的是 ~/.claude（{home.name if home else '設定檔裡沒有 profile 對應它'}）；"
                         f"這種 session 看起來會是「profile 不符」（登記 {default.name}）：sampan restart <名稱> 重開就對了"))
    root = cfg.home / ".claude-profiles"
    known = {Path(p.config_dir) for p in claude}  # a disabled profile's directory is not a new one
    for d in sorted(root.iterdir()) if root.is_dir() else []:
        if d.is_dir() and d not in known and ".retired." not in d.name:
            out.append(Check("info", f"{d} 有 profile 目錄但不在設定裡",
                             f"要管理它：sampan profile add {d.name} --dir {d}"))
    return out


def _owners(cfg, uid):
    out = []
    for p in _present(cfg):
        for f in (p.claude_json, Path(p.config_dir) / ".credentials.json", Path(p.config_dir) / "settings.json"):
            if f.exists() and f.stat().st_uid != uid:
                out.append(Check("fail", f"{f} 擁有者不是目前使用者（uid {f.stat().st_uid}）",
                                 f"在一般終端機執行：sudo chown $(whoami) {f}"))
    return out or [Check("ok", "設定檔擁有者正確")]


def _in_use(st, marketplace):
    """Which plugins this profile has installed or enabled from a marketplace."""
    return sorted(pid for pid in set(st.installed) | st.enabled if pid.split("@", 1)[-1] == marketplace)


def _keep_unlisted(p, name, where, used, src):
    add = f"{name} = \"{src}\"" if src else f"{name} = <來源>"
    return Check("warn", f"{p.name}：{where} {name} 不在清單，但還有 {len(used)} 個 plugin 從它載入（{', '.join(used)}）",
                 f"不要移除（這些 plugin 會失效）；要讓 sampan 管理就再跑 sampan init，或在 [marketplaces] 加上 {add}")


def _not_installed(cfg, p, st):
    """What the list asks for but a sync never got in (e.g. marketplace add failed); doctor used to call this matching.
    A marketplace with the wrong source is reported on its own, and sync skips its plugins, so they are not repeated."""
    fix = f"sampan plugins sync --profile {p.name}（看它印出的錯誤：常見是私有 repo 沒有認證）"
    out = [Check("fail", f"{p.name}：清單上的 marketplace {m} 沒有加進來", fix)
           for m in sorted({pid.split("@", 1)[1] for pid in p.plugins} - set(st.marketplaces))]
    wrong = {m for m, repo in st.marketplaces.items() if m in cfg.marketplaces and not same_source(repo, cfg.marketplaces[m])}
    missing = [pid for pid in p.plugins if pid not in st.installed and pid.split("@", 1)[1] not in wrong]
    if missing:
        out.append(Check("fail", f"{p.name}：清單上的 plugin 沒裝上：{', '.join(missing)}", fix))
    return out


def _plugins(cfg):
    out = []
    for p in _present(cfg):
        st = read_state(p)
        for name in sorted(st.extra_marketplaces - set(cfg.marketplaces)):
            used = _in_use(st, name)
            if used:
                if name not in st.marketplaces:
                    out.append(_keep_unlisted(p, name, "settings.json 的 extraKnownMarketplaces", used, None))
                continue
            out.append(Check("fail", f"{p.name}：settings.json 的 extraKnownMarketplaces 有清單外項目 {name}",
                             "從該 profile 的 settings.json 移除"))
        out += _scoped(cfg, p, st)
        out += _not_installed(cfg, p, st)
        for name, repo in sorted(st.marketplaces.items()):
            if name not in cfg.marketplaces:
                used = _in_use(st, name)
                if used:
                    out.append(_keep_unlisted(p, name, "marketplace", used, repo))
                elif not claude_added(name, repo):
                    out.append(Check("fail", f"{p.name}：清單外的 marketplace {name}（{repo or '本機或不支援的來源'}）",
                                     f"CLAUDE_CONFIG_DIR={p.config_dir} claude plugin marketplace remove {name}"))
            elif not same_source(repo, cfg.marketplaces[name]):
                out.append(Check("fail", f"{p.name}：marketplace {name} 的來源是 {repo or '本機或不支援的來源'}，應為 {cfg.marketplaces[name]}",
                                 "直接修 known_marketplaces.json 的 source 再 marketplace update（update 不會改來源）"))
        names_by_repo = {}
        for k, v in st.marketplaces.items():
            if valid_source(v):
                names_by_repo.setdefault(source_key(v), []).append(k)
        for names in names_by_repo.values():
            if len(names) > 1:
                out.append(Check("fail", f"{p.name}：{', '.join(sorted(names))} 指向同一個 repo {st.marketplaces[names[0]]}",
                                 "只留清單上的名稱"))
    return out or [Check("ok", "plugin 與 marketplace 設定符合清單")]


def _home_sessions(cfg, profile):
    try:
        rows = load_rows(cfg.registry_path, codex_profile=cfg.codex.profile)
    except (RegistryError, OSError):
        return []
    return [r.tmux for r in rows if r.state == "active" and r.profile == profile.name and Path(r.cwd) == cfg.home]


def _scoped(cfg, p, st):
    out, home_ids = [], []
    for pid, scope, path in st.scoped:
        if scope == "local":
            out.append(Check("warn", f"{p.name}：{pid} 在 {path} 另有 local scope 安裝",
                             "與 user scope 重複，日後升版可能分岔；sampan plugins sync --prune 會移除"))
        elif path and Path(path) == cfg.home:
            if not p.uses_home:  # the ~/.claude profile's ~/.claude/settings.json is its user settings anyway
                home_ids.append(pid)
        else:
            out.append(Check("warn", f"{p.name}：{pid} 在 {path} 有 {scope} scope 安裝",
                             f"由 {path}/.claude/settings.json 啟用（進 git），要移除請改那個檔案"))
    if home_ids:
        names = _home_sessions(cfg, p)
        out.append(Check("warn", f"{p.name}：{len(home_ids)} 個 plugin 以 project scope 從 ~/.claude/settings.json 載入",
                         f"{p.name} 有 session 的工作目錄是 ~，會把 預設 profile 的 ~/.claude/settings.json（含權限與 hook）"
                         f"當成專案設定讀入；把這些 session 改到專案目錄："
                         + (", ".join(names) if names else "（登記表裡沒有，可能是手動開的）")))
    return out


def _auth(cfg, run):
    out = []
    for p in _present(cfg):
        r = run(["claude", "auth", "status", "--json"], env=p.env(os.environ))
        try:
            data = json.loads(r.stdout)
        except ValueError:
            out.append(Check("warn", f"{p.name}：讀不到登入狀態", (r.stderr or r.stdout).strip()[:200]))
            continue
        if data.get("loggedIn"):
            out.append(Check("ok", f"{p.name}：已登入 {data.get('email', '')}".rstrip()))
        else:
            out.append(Check("fail", f"{p.name}：未登入", f"sampan claude {p.name} 後執行 /login"))
    return out


KEYCHAIN_SERVICE = "Claude Code-credentials"  # Claude adds "-" + sha256(CLAUDE_CONFIG_DIR)[:8] when the variable is set
KEYCHAIN_UNKNOWN_TIME = datetime.min.replace(tzinfo=timezone.utc)  # the item exists but its time cannot be read
KEYCHAIN_FALLBACK_ACCOUNT = "claude-code-user"
# An estimate, not a documented limit: a Claude that can open the keychain rewrites its copy whenever it renews the
# login (about every 8 hours of use), so a copy unwritten this long has gone unused and its login may have lapsed
# (one last written 9/20 had by 10/30). How long a Claude login really lasts unused is not published.
KEYCHAIN_STALE = timedelta(days=7)
_MDAT_RE = re.compile(r'"mdat"<timedate>=\S*\s+"(\d{14})Z')
_ACCT_RE = re.compile(r'"acct"<blob>="([^"]*)"')
_ACCOUNT_OK = re.compile(r"^[a-zA-Z0-9._-]+$")


def _keychain_service(p):
    return KEYCHAIN_SERVICE if p.uses_home else \
        f"{KEYCHAIN_SERVICE}-{hashlib.sha256(str(p.config_dir).encode()).hexdigest()[:8]}"


def _keychain_account(env):
    """The account Claude files its login under (Claude Code 2.1.287): $USER, else the login name; claude-code-user when
    that has other characters. Items of the same service under another account are never read by Claude."""
    try:
        name = env.get("USER") or pwd.getpwuid(os.getuid()).pw_name
    except (KeyError, OSError):
        return KEYCHAIN_FALLBACK_ACCOUNT
    return name if _ACCOUNT_OK.match(name) else KEYCHAIN_FALLBACK_ACCOUNT


def _keychain_item(run, service, account=None):
    """(account | None, last written) of the first login keychain item named service, under account when given; None when
    there is none or it cannot be read. Only the item's attributes are read (never -w / -g: no secret, and no permission
    dialog)."""
    r = run(["security", "find-generic-password", *(["-a", account] if account else []), "-s", service],
            timeout=5)  # a locked keychain may ask to unlock
    if r.returncode != 0:
        return None
    out = r.stdout or ""
    m, a = _MDAT_RE.search(out), _ACCT_RE.search(out)
    when = datetime.strptime(m.group(1), "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc) if m else KEYCHAIN_UNKNOWN_TIME
    return (a.group(1) if a else None), when


def _two_logins(cfg, run, platform, account=None, now=None):
    """macOS: a profile with a login both in the keychain and in .credentials.json. Claude uses the keychain copy (the
    item under its account) and the file only when the keychain cannot be opened, renewing whichever it used; so the
    file being newer is normal (any `claude` run where the keychain cannot be opened renews it). The risk is a keychain
    copy nothing has renewed for KEYCHAIN_STALE: a start that uses it may find the profile logged out. The keychain can
    also hold an item of the same name under another account (left by a Claude run as another user): Claude never
    reads it, so it is not judged, only named."""
    if platform != "darwin":
        return []
    account = account or _keychain_account(os.environ)
    now = now or datetime.now(timezone.utc)
    out = []
    for p in _present(cfg):
        if p.agent != "claude":
            continue
        svc = _keychain_service(p)
        first = _keychain_item(run, svc)  # the first item of that name, whatever its account
        if first is None:
            continue  # none, or the keychain cannot be read
        kc = first[1] if first[0] in (account, None) else (_keychain_item(run, svc, account) or (None, None))[1]
        if first[0] not in (account, None):
            when = "" if first[1] == KEYCHAIN_UNKNOWN_TIME else f"（{fmt_local(first[1])}）"
            out.append(Check("info", f"{p.name}：鑰匙圈裡還有一份帳號 {first[0]} 的登入{when}，Claude 不會用它",
                             f"Claude 只讀帳號 {account} 那份。用不到可以刪（只刪這一份）："
                             f"security delete-generic-password -a {shlex.quote(first[0])} -s \"{svc}\""))
        f = Path(p.config_dir) / ".credentials.json"
        if kc is None or not f.is_file():
            continue
        ft = datetime.fromtimestamp(f.stat().st_mtime, timezone.utc)
        when = "" if kc == KEYCHAIN_UNKNOWN_TIME else f" {fmt_local(kc)}"
        title = f"{p.name}：登入資訊有兩份（鑰匙圈{when}、.credentials.json {fmt_local(ft)}）"
        why = f"Claude 先用鑰匙圈那份（帳號 {account}），鑰匙圈打不開時才用檔案那份，用到哪份就更新哪份。"
        if kc != KEYCHAIN_UNKNOWN_TIME and now - kc > KEYCHAIN_STALE:
            days = (now - kc).days
            out.append(Check("warn", title + f"，鑰匙圈那份 {days} 天沒更新",
                             why + "鑰匙圈那份很久沒人用，可能已經失效，Claude 用到它時這個 profile 會變成未登入"
                             "（Remote Control 也連不上）。"
                             f"處理：在桌面開的終端機、不進 tmux，跑 sampan claude {p.name} 再 /login；"
                             "鑰匙圈那份更新後，這裡就降成 ℹ️"))
        else:  # contents cannot be compared without reading the secrets: only the times are
            out.append(Check("info", title,
                             why + "在 SSH 的 shell 裡跑 claude（包括 sampan 的 doctor、plugins 指令）會更新檔案那份，"
                             "這是正常的。"
                             f"不想留兩份：確認登入正常後，把 {f} 改名備份"
                             "（之後鑰匙圈打不開時，這個 profile 會要求登入）"))
    return out


def _stale(cfg, run):
    stale = stale_session_files(_present(cfg), claude_pids(list_procs(run)))
    if not stale:
        return [Check("ok", "沒有殘留的 session 檔")]
    return [Check("warn", f"有 {len(stale)} 個殘留的 session 檔（pid 已不存在）",
                  "不影響 save（只讀活著且在 pane 底下的 pid），可手動刪除：" + ", ".join(str(f) for f in stale[:5]))]


RETENTION_OK_DAYS = 90  # a transcript kept at least this long is fine; shorter (or Claude Code's default of 30) is a warning
RETENTION_DEFAULT_DAYS = 30  # Claude Code deletes transcripts of sessions inactive this long when cleanupPeriodDays is not set
RETENTION_WISH = 36500
# Claude Code's settings reference (checked 2026-12-12): default 30, a whole number of days, minimum 1; "Setting 0 fails
# validation"; allowed in user, project, local and managed settings, the highest level that sets it wins
RETENTION_ZERO = "0 不是有效值（Claude Code 的最小值是 1，0 會讓設定檔驗證失敗）；建議改成 " + str(RETENTION_WISH) + "。"
RETENTION_CAVEAT = "專案層或受管設定可能覆蓋這個值（這裡只看這個 profile 的 settings.json）。"


def _cleanup_days(profile):
    """(days, set) of cleanupPeriodDays in the profile's settings.json: set False and the default when the file is missing,
    not JSON, has no such key or holds something that is not a whole number of days (0 or more)."""
    try:
        data = json.loads((Path(profile.config_dir) / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return RETENTION_DEFAULT_DAYS, False
    value = data.get("cleanupPeriodDays") if isinstance(data, dict) else None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return RETENTION_DEFAULT_DAYS, False
    return value, True


def _transcript_retention(cfg):
    """How long Claude Code keeps conversation transcripts (settings.json cleanupPeriodDays) for each projects/ folder:
    profiles that share one (a symlink) count together, and the shortest of them is what deletes everyone's. Only says;
    never edits a settings file. Codex profiles are not Claude Code: skipped."""
    groups = {}
    for p in _present(cfg):
        if p.agent != "claude" or p.disabled:
            continue
        groups.setdefault(os.path.realpath(p.projects_dir), []).append((p.name, *_cleanup_days(p)))
    out = []
    for members in groups.values():
        name, days, is_set = min(members, key=lambda m: m[1])
        names = "、".join(m[0] for m in members)
        shared = f"（{names} 共用同一個 projects/，最短的 {name} 會刪掉大家的紀錄）" if len(members) > 1 else ""
        label = f"profile {name}" if len(members) == 1 else f"profile {names}"
        if is_set and days == 0:
            out.append(Check("warn", f"{label} 的 cleanupPeriodDays 是 0{shared}", RETENTION_ZERO + RETENTION_CAVEAT))
        elif days < RETENTION_OK_DAYS:
            how = f"{days} 天" if is_set else f"{RETENTION_DEFAULT_DAYS} 天（沒設，是預設值）"
            out.append(Check("warn", f"{label} 的對話紀錄只保存 {how}{shared}",
                             f"被刪掉的 session 接不回來；建議在 settings.json 設 \"cleanupPeriodDays\": {RETENTION_WISH}。" + RETENTION_CAVEAT))
        else:
            out.append(Check("ok", f"{label} 的對話紀錄保存 {days} 天"))
    return out


def _action_log(cfg):
    path = actionlog.log_path(cfg)
    ts = parse_iso(actionlog.last_stamp(cfg))
    return [Check("info", f"操作紀錄：{path}" + (f"（最後一筆 {fmt_local(ts)}）" if ts else "（還沒有紀錄）"),
                  "plugin、來源、重開、forget、switch 的訊息都記在這裡")]


def _data_format(cfg):
    from . import migrate_017
    reg, fol, dis = migrate.versions(cfg)
    backup = migrate.last_backup_any(cfg.state_dir)
    def v(n):
        return "（沒有）" if n is None else f" v{n}"
    title = f"資料格式：登記表{v(reg)}、資料夾{v(fol)}、派工{v(dis)}；上次備份 {backup if backup else '（沒有）'}"
    if migrate_017.reverted(cfg):
        return [Check("warn", title, migrate_017.REVERTED_NOTE)]
    if migrate.needed(cfg) or migrate_017.needed(cfg):
        return [Check("warn", title, "還是舊格式：下一個指令會自動升級，或先跑 sampan migrate --dry-run 看")]
    return [Check("info", title, "降版到 0.16 前先跑 sampan migrate --revert")]


def _profile_mismatch(cfg, run, rows_fn):
    """Sessions whose agent runs under another profile than the registry says. One that has no CLAUDE_CONFIG_DIR runs in
    ~/.claude: what 0.18.0 and older did to the profile of `default = true` once it was moved away from ~/.claude."""
    try:
        rows = rows_fn(cfg, run)
    except Exception:  # noqa: BLE001  (a doctor check never stops the others)
        return []
    home = cfg.home_profile
    out = []
    for r in rows:
        if r.state is not State.PROFILE_MISMATCH:
            continue
        registered = r.detail.strip("（）").removeprefix("登記 ")
        why = ""
        if home is not None and r.profile == home.name and registered in cfg.profiles and not cfg.profiles[registered].uses_home:
            why = f"（沒有 CLAUDE_CONFIG_DIR：用的是 ~/.claude，不是 {registered} 自己的目錄）"
        out.append(Check("warn", f"{r.name}：登記在 {registered}，實際跑在 {r.profile}{why}",
                         f"sampan restart {r.name} 重開，就會用登記的 {registered} 啟動（要改用 {r.profile} 則 sampan switch {r.name} {r.profile}）"))
    return out


def _limits(cfg, run):
    """Over the session limit, memory yellow / red (limits.py); nothing when all is well or nothing can be read."""
    from . import limits
    return [Check(level, title, detail) for level, title, detail in limits.doctor_lines(cfg, run)]


TRAIL_WINDOW = timedelta(minutes=5)  # a tree.json setting and the ok line in actions.log for it are written within this of each other
_TREE_LINE = re.compile(r"^(\S+) \[tree\] tree (?:parent|owner|new_session) \S*?#([0-9a-f]{8})\b.* 結果=ok(?: |$)")


def _tree_trail(cfg):
    """(oldest time in the action log or None, [(time, short id)] of its ok `tree …` lines): actions.log and its one older copy."""
    oldest, found = None, []
    for path in (actionlog.log_path(cfg).with_name(actionlog.LOG_NAME + ".1"), actionlog.log_path(cfg)):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            when = parse_iso(line.split(" ", 1)[0])  # an aware datetime in both spellings (+08:00 and +00:00): never compared as text
            if when is None:
                continue
            oldest = when if oldest is None or when < oldest else oldest
            m = _TREE_LINE.match(line)
            if m:
                found.append((when, m.group(2)))
    return oldest, found


def _tree_switch(cfg, tr, t, by_id):
    """The switch of the tree tools: [tree] enabled and the stamp `sampan tree enable` wrote must both hold."""
    from . import tree as tree_mod
    from . import treegate
    stamp = tree_mod.stamp_of(tr)
    problem = treegate.stamp_problem(cfg, tr) if stamp is not None else "沒有 enable 戳記"
    if t.enabled and problem:
        return [Check("warn", f"[tree] enabled = true，但沒有生效：{problem}", "sampan tree enable（逐項檢查後寫戳記）；戳記和 config 兩邊都成立才生效")]
    if t.enabled:
        pending = sum(1 for i, e in tr.entries.items() if e.parent and not e.confirmed_at and i in by_id)
        text = f"總開關已開：戳記 {stamp.get('at', '?')}（版本 {stamp.get('version', '?')}）"
        if pending:
            return [Check("info", text + f"；{pending} 個上級還沒確認（不生效）", "sampan tree confirm <session>")]
        return [Check("info", text)]
    if stamp is not None and not problem:
        return [Check("info", "有 enable 戳記但 [tree] enabled 不是 true：總開關沒開", "要用就把 config.toml 的 [tree] enabled 改成 true")]
    return []


def _tree(cfg):
    """[tree], tree.json and the notify tables: nothing at all without a [tree] section and without a tree.json (then only a wrong [notify.*] is said).
    Without a [tree] section (a tree.json that only new_session wrote) it says only what could not be read or is a loop, so such a machine's doctor
    prints what 0.34.3 did; with a section it checks everything and gives one info line. Reads only."""
    from . import tree as tree_mod
    t = cfg.tree
    out = []
    for n in cfg.notify.values():
        for p in n.problems:
            out.append(Check("fail", p, "sampan notify test 不會用這個設定；改好 config.toml"))
    has_file = (cfg.state_dir / tree_mod.FILE).exists()
    if not t.explicit and not has_file:
        return out
    try:
        rows = load_rows(cfg.registry_path, codex_profile=cfg.codex.profile)
    except RegistryError:
        rows = []  # the registry is reported elsewhere; what needs it is skipped
    by_id = {r.id: r for r in rows if r.id}

    def name(i):
        return by_id[i].tmux if i in by_id else i[:8]
    try:
        tr = tree_mod.load(cfg.state_dir)
    except tree_mod.TreeError as e:
        return out + [Check("fail", str(e), "上下級設定讀不出：list／status 會當成沒有設定；改之前請先備份")]
    if t.explicit:
        n = sum(1 for e in tr.entries.values() if not e.is_empty())
        out.append(Check("info", f"上下級：mode {t.mode}" + (f"，owner {t.owner}" if t.owner else "") + (f"，root {name(t.root)}" if t.root else "")
                         + f"，{n} 個 session 有設定"))
        out += [Check("warn", p, "改 config.toml；這個鍵用了預設值") for p in t.problems]
        if t.unknown:
            out.append(Check("warn", "[tree] 有這版不認得的鍵：" + "、".join(t.unknown), "拼錯了就改 config.toml；是較新版本的鍵就會被忽略"))
        if tr.newer:
            out.append(Check("warn", tree_mod.NEWER_NOTICE, "請升級 sampan"))
        out += _tree_switch(cfg, tr, t, by_id)
        late = [k for k, v in (("owner_priority", t.owner_priority), ("floor_per_owner", t.floor_per_owner != 3),
                               ("cross_owner_stop", t.cross_owner_stop)) if v]
        if late:
            out.append(Check("info", "[tree] " + "、".join(late) + " 這版還沒有作用（之後的版本才有）"))
    if t.explicit and t.root:
        root = by_id.get(t.root)
        if rows and root is None:
            out.append(Check("fail", f"[tree] root 指的 id（{t.root[:8]}）登記表裡沒有", "sampan tree root <session> 看要寫什麼"))
        elif root is not None and root.state == "retired":
            out.append(Check("fail", f"[tree] root {root.tmux} 已是 retired", "換一個 root，或 sampan activate"))
        elif root is not None and tr.get(t.root).parent:
            out.append(Check("fail", f"[tree] root {root.tmux} 有上級（{name(tr.get(t.root).parent)}），root 不能有上級",
                             f"sampan tree parent {root.tmux} --none"))
    looped = sorted(i for i in tr.entries if i in tr.parent_chain(i))
    if looped:
        out.append(Check("fail", "上下級設定有循環：" + "、".join(name(i) for i in looped), "改掉其中一個的上級：sampan tree parent <session> --none"))
    if not t.explicit:
        return out  # a tree.json without a [tree] section: only the broken file and a loop are worth a line
    gone = sorted(i for i, e in tr.entries.items() if not e.is_empty() and i not in by_id) if rows else []
    if gone:
        out.append(Check("warn", "tree.json 有登記表裡沒有的 session：" + "、".join(i[:8] for i in gone),
                         "session 已被 forget 或改過 id；sampan tree prune 可以清掉（--dry-run 先看）"))
    dangling = sorted({e.parent for e in tr.entries.values() if e.parent and e.parent not in by_id}) if rows else []
    if dangling:
        out.append(Check("warn", "有上級指向登記表裡沒有的 session：" + "、".join(i[:8] for i in dangling),
                         "sampan tree parent <session> --none 清掉，或 sampan tree prune"))
    if t.explicit and t.root and t.root in by_id and not looped:
        lost = sorted(name(i) for i, e in tr.entries.items() if e.parent and i in by_id and (tr.parent_chain(i) or [""])[-1] != t.root)
        if lost:
            out.append(Check("warn", "上級鏈走不到 root：" + "、".join(lost), "sampan tree parent <session> <上級> 接上去"))
    differ = sorted(f"{name(i)}（{e.owner}，profile 是 {cfg.limits.owner_of(by_id[i].profile)}）" for i, e in tr.entries.items()
                    if e.owner and i in by_id and cfg.limits.owner_of(by_id[i].profile) not in ("", e.owner))
    if differ:
        out.append(Check("warn", "明確 owner 和 profile 推出的不同：" + "、".join(differ),
                         "明確 owner 這版只用於顯示，上限仍用 profile 的 owner（[limits.owners]）"))
    if t.explicit and t.mode == "single" and len(cfg.limits.owners) >= 2:
        out.append(Check("warn", f"[tree] mode 是 single，但 [limits.owners] 有 {len(cfg.limits.owners)} 個 owner：單人模式下全部算同一個 owner",
                         "是兩個人共用的機器就設 mode = \"multi\""))
    if t.explicit and t.mode == "multi":
        empty = sorted(r.tmux for r in rows if r.id and r.state != "retired" and not tree_mod.effective_owner(cfg, tr, r)[0])
        if empty:
            out.append(Check("warn", "multi 模式下這些 session 沒有 owner：" + "、".join(empty), "先設 [limits.owners] 或 [tree] owner"))
    out += _tree_trail_checks(cfg, tr, by_id, name)
    return out


def _wake(cfg):
    """The wake switch (0.38): nothing at all when no session has it and [wake] is fine. A broken wake.json (fail:
    nothing is woken or idle-stopped), a wrong [wake] value (warn), and per switched-on session whether its owner's
    notices reach anyone (warn) and whether it is suspended (warn). Reads only."""
    from . import wakeswitch
    out = [Check("warn", p, "改 config.toml 的 [wake]") for p in cfg.wake.problems]
    out += [Check("info", f"[wake] 有不認得的設定：{k}", "") for k in cfg.wake.unknown]
    try:
        ents = wakeswitch.load(cfg.state_dir)
    except wakeswitch.WakeError as e:
        return out + [Check("fail", f"{e}：叫醒與閒置停全部當成關閉", "移走 state/wake.json 後，在終端機重新 sampan wake on")]
    if not ents:
        return out
    try:
        regs = {r.id: r for r in load_rows(cfg.registry_path, codex_profile=cfg.codex.profile)}
    except RegistryError:
        regs = {}
    for sid, e in sorted(ents.items()):
        reg = regs.get(sid)
        name = reg.tmux if reg else sid[:8]
        owner = wakeswitch.notice_owner(cfg, reg.profile if reg else "")
        out.append(Check("info", f"{name} 開了叫醒與閒置停（{cfg.wake.idle_stop_min} 分鐘）", ""))
        if not owner or owner not in cfg.notify:
            out.append(Check("warn", f"{name} 開了叫醒，但 owner {owner or '（未定）'} 沒有 [notify.<owner>]：叫不醒時只寫 actions.log",
                             "設 [notify.<owner>]（或 [limits.owners]／[tree] owner）後 sampan notify test"))
        if wakeswitch.mark(e) == "suspended":
            out.append(Check("warn", f"{name} 的叫醒已暫停：{(e.get('suspended') or {}).get('why') or '連續失敗'}", f"sampan wake on {name}"))
    return out


def _ctx(cfg):
    """The context check before a send (0.39): nothing at all when there is no [ctx] and no ctx.json. A wrong [ctx]
    value (warn), a ctx.json that cannot be read (warn: the check lets everything through), roles without pm while a
    session is labelled pm, and a label that [ctx.roles] does not know (info). Reads only."""
    from . import ctxstore
    c = cfg.ctx
    out = [Check("warn", p, "改 config.toml 的 [ctx]") for p in c.problems]
    out += [Check("info", f"[ctx] 有不認得的設定：{k}", "") for k in c.unknown]
    try:
        ents = ctxstore.load(cfg.state_dir)
    except ctxstore.CtxError as e:
        return out + [Check("warn", f"{e}：送訊息前的 context 檢查先當作沒有個別設定", "移走 state/ctx.json 後，在終端機重新 sampan ctx limit／role")]
    from .ctxcmd import LABEL
    out += [Check("info", f"[ctx.roles] 的標籤 {k!r} 不符合 sampan ctx role 的格式（小寫英數、_、-，1 到 20 字）：設不出這個標籤，這一項用不到", "改 config.toml 的 [ctx.roles]")
            for k, _v in c.roles if not LABEL.match(k)]
    if not c.explicit and not ents:
        return out
    try:
        regs = {r.id: r for r in load_rows(cfg.registry_path, codex_profile=cfg.codex.profile)}
    except RegistryError:
        regs = {}
    roles = dict(c.roles)
    gone = sorted(sid for sid in ents if regs and sid not in regs)
    if gone:
        out.append(Check("info", f"ctx.json 有 {len(gone)} 個 session 已不在登記表：{'、'.join(i[:8] for i in gone)}",
                         "不影響送訊息；要清掉就在終端機對還在的 session 重設，或移走 state/ctx.json"))
    for sid, e in sorted(ents.items()):
        name = regs[sid].tmux if sid in regs else sid[:8]
        role = e.get("role")
        if role == "pm" and "pm" not in roles:
            out.append(Check("warn", f"[ctx.roles] 沒有 pm：標成 pm 的 {name} 現在用 [ctx] limit（{c.limit}）", "在 [ctx.roles] 加 pm = 數字"))
        elif isinstance(role, str) and role and role not in roles and not isinstance(e.get("limit"), int):
            out.append(Check("info", f"{name} 的標籤 {role} 不在 [ctx.roles]：用 [ctx] limit（{c.limit}）", ""))
    if c.explicit:
        out.append(Check("info", f"context 檢查：mode {c.mode}，門檻 {c.limit}", ""))
    return out


def _notify(cfg, now):
    """One line per [notify.<owner>] that is well formed: command[0] exists and can run (fail), when `notify test` last passed (info; warn when it is
    over 7 days, or the argv changed since). A wrong shape is said by _tree. Reads only."""
    from . import notify as notify_mod
    out = []
    passes, problem = notify_mod.read_state(cfg.state_dir) if cfg.notify else ({}, "")
    if problem:
        out.append(Check("fail", notify_mod.broken_message(problem), "壞檔不會被覆寫；移走（或修好）state/notify.json 後，對每個 owner 重新 sampan notify test"))
    elif cfg.notify and notify_mod.state_newer(cfg.state_dir):
        out.append(Check("warn", notify_mod.NEWER_NOTICE, "請升級 sampan；在那之前 notify test 不會寫入"))
    for owner, n in sorted(cfg.notify.items()):
        if n.problems or not n.command:
            continue
        head = n.command[0]
        if not (os.path.isfile(head) and os.access(head, os.X_OK)):
            out.append(Check("fail", f"[notify.{owner}] 的指令 {head} 不存在或不能執行", "改 config.toml 的 command，或把腳本放回去、chmod +x"))
            continue
        rec = passes.get(owner)
        if not rec:
            out.append(Check("info", f"[notify.{owner}] 還沒有通過 notify test", f"sampan notify test {owner}"))
        elif not notify_mod.is_current(rec, n):
            out.append(Check("warn", f"[notify.{owner}] 的指令改過，之前的 notify test 通過不算（最後通過 {notify_mod.when(rec)}）", f"sampan notify test {owner}"))
        elif notify_mod.stale(rec, now):
            out.append(Check("warn", f"[notify.{owner}] 最後通過 notify test 是 {notify_mod.when(rec)}，超過 {notify_mod.STALE_DAYS} 天", f"sampan notify test {owner}"))
        else:
            out.append(Check("info", f"[notify.{owner}] 最後通過 notify test：{notify_mod.when(rec)}"))
    return out


def _tree_trail_checks(cfg, tr, by_id, name):
    """A setting in tree.json that no ok line in actions.log accounts for was probably edited by hand. It catches a change made the usual way
    (spec 3.6), not a forged one: the log can be written by anybody with the same account."""
    marked = {i: parse_iso(e.set_at) for i, e in tr.entries.items() if e.set_at and e.set_by and not e.is_empty()}
    marked = {i: w for i, w in marked.items() if w is not None}
    if not marked:
        return []
    oldest, found = _tree_trail(cfg)
    if oldest is None:
        return [Check("info", "沒有操作紀錄可以比對 tree.json 的設定", "actions.log 不存在或讀不到")]
    unmatched = sorted(i for i, w in marked.items()
                       if not any(short == i[:8] and abs(when - w) <= TRAIL_WINDOW for when, short in found))
    stale = [i for i in unmatched if marked[i] < oldest - TRAIL_WINDOW]  # older than anything the log still holds: rotated away, not missing
    out = []
    if stale:
        out.append(Check("info", "操作紀錄已輪替，無法比對這些設定：" + "、".join(name(i) for i in stale), "actions.log 只留最近的一段"))
    bad = [name(i) for i in unmatched if i not in stale]
    if bad:
        out.append(Check("warn", "tree.json 的這項設定沒有對應的操作紀錄（可能被直接改過檔）：" + "、".join(bad),
                         "只抓得到照正常路徑改錯的；actions.log 裡要有同一個 session、結果=ok、前後 5 分鐘內的 tree 行"))
    return out


def _lifecycle(cfg, run, rows_fn):
    """Sessions in a state nobody should leave them in: retired but still running (`retire --no-stop`, an older sampan, or
    started by hand), and active ones that are stopped on a profile that cannot start them (disabled, or gone from the
    config). Only warns: stopping a session interrupts things, so it is the user's call."""
    try:
        rows = rows_fn(cfg, run)
    except Exception:  # noqa: BLE001  (a doctor check never stops the others)
        return []
    out = []
    parked = sorted(r.name for r in rows if r.registry == "retired" and r.live == "running")
    if parked:
        first = parked[0]
        out.append(Check("warn", f"retired 但仍在執行：{'、'.join(parked)}",
                         f"要下線：sampan retire {first}（會補停；忙的先等它閒）或 sampan stop {first}；要留著：sampan activate {first}"))
    for r in rows:
        if r.state is State.RETIRED and r.anomaly:
            trust = r.anomaly == LABELS[State.AWAIT_TRUST]
            how = (f"停在信任提示，sampan 不替你回答：tmux attach -t {r.name} 進去選 No, exit（它結束後登記就是乾淨的 retired）；"
                   f"要用它就 sampan activate {r.name}" if trust else
                   f"sampan status 看詳情；不要它了就 sampan retire {r.name}（補停），要用就 sampan activate {r.name}")
            out.append(Check("warn", f"{r.name}：retired，但{r.anomaly}", how))
    off, gone = {}, {}
    for r in rows:
        if r.registry != "active" or r.live != "stopped" or r.agent != "claude":
            continue
        owner = cfg.all_profiles.get(r.profile)
        if owner is None:
            gone.setdefault(r.profile, []).append(r.name)
        elif owner.disabled:
            off.setdefault(r.profile, []).append(r.name)
    for prof, names in sorted(off.items()):
        out.append(Check("info", f"已停用的 profile {prof} 上還登記著 {len(names)} 個 active session：{'、'.join(sorted(names))}",
                         f"接不回，直到 sampan profile enable {prof}；不要它們了就 sampan retire"))
    for prof, names in sorted(gone.items()):
        out.append(Check("warn", f"profile {prof} 已不在設定檔，登記在它上面的 active session 接不回：{'、'.join(sorted(names))}",
                         f"補回 profile（sampan profile add {prof}），或不要它們了就 sampan retire／forget"))
    return out


def _dispatch_store(cfg, run, now, rows_fn, alive, start_of):
    """The state dir must not be on a Windows drive (/mnt under WSL); and the registered, running Claude sessions that
    have no valid heartbeat (their sampan MCP is not up for this conversation) are listed."""
    problem = store.mnt_problem(cfg.state_dir)
    if problem:
        return [Check("fail", problem, "派工的資料庫（dispatches.db）要在 Linux 檔案系統上；sampan 不會在這裡送派工")]
    if not (Path(cfg.state_dir) / store.DB_FILE).exists():
        return []
    try:
        rows = [r for r in rows_fn(cfg, run) if r.state == State.RUNNING and r.agent == "claude" and r.id]
    except (RegistryError, OSError) as e:
        return [Check("warn", "讀不到登記表，沒辦法檢查心跳", str(e))]
    try:
        conn = store.connect(cfg.state_dir)
        conn.execute("SELECT 1 FROM inboxes LIMIT 1")
    except (store.StoreError, sqlite3.Error, OSError) as e:
        return [Check("fail", "派工資料庫讀不了，沒辦法檢查心跳", str(e))]
    try:
        stale = [r.name for r in rows
                 if heartbeat.valid(conn, session_id=r.id, conversation=r.sid, now=now, alive=alive, start_of=start_of) is None]
    finally:
        conn.close()
    if not stale:
        return [Check("ok", "執行中的 Claude session 都有有效的心跳")]
    return [Check("warn", "沒有有效心跳的 Claude session：" + "、".join(stale),
                  "它們收不到門鈴，派工會改貼全文；sampan MCP 沒載入、版本低於 0.17，或換了對話都會這樣（重開那個 session 試試）")]


def _save_log(cfg, now):
    label = launchd.LABEL
    try:
        last = cfg.save_log.read_text().strip().splitlines()[-1]
        ts = parse_iso(last.split(" ", 1)[0])
    except (OSError, IndexError):
        ts = None
    if ts is None:
        return [Check("warn", "自動存檔沒有紀錄", f"確認 launchd {label} 已載入")]
    if now - ts > timedelta(hours=2):
        return [Check("warn", f"自動存檔最後一次是 {fmt_local(ts)}，超過 2 小時",
                      f"launchctl print gui/$(id -u)/{label}")]
    if " error " in f" {last} ":
        return [Check("warn", "自動存檔最後一次失敗", last)]
    return [Check("ok", f"自動存檔正常（{fmt_local(ts)}）")]


def current_sampan():
    """The sampan on PATH, else the path this process was started as. Not resolved: a uv tool's ~/.local/bin/sampan is a
    symlink into the tool's own venv, and the stable path is the one to record."""
    return shutil.which("sampan") or str(Path(sys.argv[0]).absolute())


def _launchd(cfg, run, sampan_path):
    path = launchd.plist_path(cfg.home)
    state, program = launchd.check(cfg.home, sampan_path, run)
    if state == "missing":
        return [Check("warn", f"自動存檔排程沒有安裝（找不到 {path}）", "執行 sampan init 安裝")]
    if state == "unreadable":
        return [Check("warn", f"自動存檔排程的 plist 讀不到或格式不對（{path}）", "執行 sampan init 重新安裝")]
    if state == "wrong":
        return [Check("warn", "自動存檔排程呼叫的不是目前的 sampan",
                      f"plist 是 {program}，目前是 {launchd.expected_program(sampan_path)}；執行 sampan init 重新安裝")]
    if state == "schedule":
        return [Check("warn", "自動存檔排程是舊版的（每小時一次，或睡眠時會暫停的舊計時方式）",
                      "執行 sampan init 重新安裝（改成每 5 分鐘，睡眠中錯過的會在醒來時補跑）")]
    if state == "not_loaded":
        return [Check("warn", "自動存檔排程的 plist 正確，但 launchd 沒有載入（不會自動存檔）",
                      f"執行 sampan init 重新載入，或 launchctl bootstrap gui/$(id -u) {path}")]
    return [Check("ok", "自動存檔排程指向目前的 sampan")]


def _hooks(cfg):
    out = []
    for p in _present(cfg):
        state = hook_status(p)
        if state == "installed":
            out.append(Check("ok", f"{p.name}：SessionStart hook 已安裝"))
        elif state == "stale":
            out.append(Check("warn", f"{p.name}：SessionStart hook 指向的 sampan 已不存在",
                             "重新安裝：sampan init；或從該 profile 的 settings.json 移除"))
    return out


def _statusline(cfg, now):
    from . import statusline_setup as sl
    from .usage import claude_usage, usage_text
    out = []
    for p in _present(cfg):
        data, _why = sl._read(p)
        if data is None:
            continue
        toks = sl._tokens(sl._command(data) or "")
        if toks is None:
            out.append(Check("info", f"{p.name}：沒有安裝 sampan 狀態列",
                             "要記下 Claude 的 5h／週額度：sampan statusline install"))
        elif os.path.isabs(toks[0]) and not Path(toks[0]).exists():
            out.append(Check("warn", f"{p.name}：狀態列指向的 sampan 已不存在（{toks[0]}）",
                             "重新安裝：sampan statusline install"))
        else:
            out.append(Check("info", f"{p.name}：狀態列已接上（額度 {usage_text(claude_usage(cfg, p), now) or '還沒有資料'}）"))
    return out


def _codex(cfg):
    if not cfg.codex.enabled:
        return []
    db = _state_db(cfg.codex.home)
    if db is None:
        return [Check("warn", f"讀不到 Codex 的 state_*.sqlite（{cfg.codex.home}）",
                      f"沒有用 Codex 的話：sampan profile disable {cfg.codex.profile}")]
    try:
        con = sqlite3.connect(f"file:{quote(str(db))}?mode=ro", uri=True)
        try:
            con.execute("select id from threads limit 1").fetchall()
        finally:
            con.close()
    except sqlite3.Error as e:
        return [Check("warn", f"Codex 的 {db.name} 讀不到：{e}", "Codex 對話只能靠 lsof 找到 rollout，退回比對會失效")]
    return [Check("ok", "Codex 狀態資料庫可讀")]


def _codex_registered(cfg, run):
    """A Codex session registered on a review subagent's conversation (nothing can be sent to it, restore would resume
    the wrong one): what `sampan save` will do about it, or why it cannot (the same judgement save uses)."""
    from . import codex_subagent
    if not cfg.codex.enabled:
        return []
    try:
        rows = load_rows(cfg.registry_path, codex_profile=cfg.codex.profile)
    except (RegistryError, OSError):
        return []
    if not any(r.agent == "codex" and r.state != "retired" and r.session_id for r in rows):
        return []
    decisions = codex_subagent.plan_rows(cfg, run, rows, ())
    if not decisions:
        return [Check("ok", "登記的 Codex 對話都是主對話")]
    out = []
    for d in decisions:
        r = d.row
        title = f"{r.tmux}：登記的 Codex 對話是審查小代理（{r.session_id[:8]}），不是主對話"
        if d.parent is None:
            detail = f"{d.problem}，所以 sampan save 不會改；請在畫面接上它再存檔，或 sampan forget {r.tmux} 後重新登記"
        elif cfg.heal_subagent:
            detail = f"跑一次 sampan save 會改回父對話（{d.parent[:8]}）"
        else:
            detail = "設定檔 [save] heal_subagent 是 false，不會自動改回；打開它再跑 sampan save"
        out.append(Check("warn", title, detail))
    return out


def _codex_daemon(cfg, run, snapshot_fn=None):
    """Whether the Codex app-server daemon answers (one snapshot, ≤3 s); nothing without an enabled Codex profile."""
    if not cfg.codex.enabled:
        return []
    try:
        snap = (snapshot_fn or codex_daemon.snapshot)(cfg.codex.home, run, now=datetime.now(timezone.utc))
    except Exception:  # noqa: BLE001  doctor reports, it never crashes on the daemon
        snap = None
    if snap is None:
        return [Check("info", "Codex 常駐服務沒在執行（codex remote-control start）")]
    return [Check("info", f"Codex 常駐服務：執行中（{snap.home}）")]


def _codex_approval(cfg):
    """Codex's approval_mode tables for sampan's acting tools disagree with [mcp] confirm (e.g. the user chose
    "always allow" in Codex, which writes "approve"), or a config.toml Codex cannot read. Absent: quiet."""
    try:
        text = (Path(cfg.codex.home) / "config.toml").read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as e:
        return [Check("warn", f"Codex config.toml 讀不了：{e}")]
    try:
        tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        return [Check("warn", f"Codex config.toml 讀不了：{e}")]
    wrong = codex_approval.mismatched(text, cfg.mcp_confirm)
    if not wrong:
        return []
    if cfg.mcp_confirm:
        missing = codex_approval.absent(text)
        if set(wrong) <= set(missing) and any(t not in wrong for t in codex_approval.ACTING_TOOLS):
            # set up by an older sampan: only the newer tools lack their tables (the others still ask)
            return [Check("warn", f"Codex 的 sampan 工具表要更新（{'、'.join(wrong)}）：跑 sampan mcp install 補上")]
        return [Check("warn", "Codex 的 sampan 工具沒設成每次詢問（[mcp] confirm = true）：跑 sampan mcp install 補上")]
    return [Check("warn", "Codex 的 sampan 工具還設著每次詢問（[mcp] confirm = false）：跑 sampan mcp install 拿掉")]


def _mcp(cfg):
    """Where the sampan MCP is installed; quiet when it is nowhere."""
    st = mcp_install.status(cfg)
    here = [n for n, v in st.items() if v]
    codex = _codex_approval(cfg) if cfg.codex.enabled else []  # a broken config.toml reads as "not installed" in st
    return (_mcp_where(st, here) if here else []) + _inbox_allow(cfg, st) + codex


def _inbox_allow(cfg, st):
    """Which Claude profiles with the sampan MCP let the agent take and answer mail without a prompt (an optional
    consent, so never a warning); quiet when no Claude profile has the MCP."""
    names = [p.name for p in cfg.profiles.values() if st.get(p.name)]
    if not names:
        return []
    yes = [n for n in names if mcp_install.allow_status(cfg.profiles[n].config_dir)]
    no = [n for n in names if n not in yes]
    hint = "要免按允許：sampan mcp install --allow-inbox"
    if not no:
        return [Check("info", f"取信／回覆不用按允許：{'、'.join(yes)}")]
    if not yes:
        return [Check("info", f"取信／回覆要按允許：{'、'.join(no)}", hint)]
    return [Check("info", f"取信／回覆不用按允許：{'、'.join(yes)}；要按：{'、'.join(no)}", hint)]


def _mcp_where(st, here):
    missing = [n for n, v in st.items() if not v]
    if not missing:
        return [Check("info", f"sampan MCP：裝在 {'、'.join(here)}")]
    return [Check("info", f"sampan MCP：裝在 {'、'.join(here)}；未裝：{'、'.join(missing)}", "sampan mcp install 補裝")]


def _multi_agent(cfg, run, proc_root):
    tmux = Tmux(run)
    panes = tmux.panes()
    if panes is None:
        return [Check("warn", unreadable_message(tmux.unreadable_reason),
                      "多 agent 等依賴 tmux 的檢查略過；確認 tmux 能正常執行（tmux ls）再跑一次 sampan doctor")]
    procs = list_procs(run)
    found, _warnings = live_by_pane(cfg, run, panes, procs, proc_root)
    return [Check("warn", f"{s}：同一個 tmux session 有多個 agent，sampan 不記、不接回、不停、不搬", SPLIT_HINT)
            for s in sorted(multi_agent_sessions(procs, panes, found))]


def _claude_versions(cfg, run):
    """Which Claude Code versions are running, and whether sampan's screen reading has been checked on them. The
    versions come from the running sessions' own files (every process, so a session left on an older release shows too);
    `claude --version` only when no session is running. Never fails the doctor: what cannot be read is not reported."""
    live, _warnings = read_session_files(_present(cfg), claude_pids(list_procs(run)))
    counts = verified.count_versions([lc.version for lc in live])
    where = "個 session 在跑"
    if not counts:
        try:
            r = run(["claude", "--version"], timeout=5)
        except Exception:  # noqa: BLE001  a missing or hanging claude is the deps check's business
            return []
        m = re.search(r"\d+\.\d+\.\d+\S*", r.stdout or "") if r.returncode == 0 else None
        if m is None:
            return []
        counts, where = {m.group(0): 1}, "claude --version"
    top = verified.newest("claude")
    out = []
    for version, n in counts.items():
        who = f"{n} {where}" if where != "claude --version" else where
        verdict = verified.judge("claude", version)
        if verdict == "verified":
            out.append(Check("ok", f"Claude Code {version}（{who}）：sampan 查證過這個版本的畫面"))
        elif verdict == "newer":
            out.append(Check("warn", f"Claude Code {version}（{who}）比 sampan 查證過的版本（最新 {top}）新，畫面判斷可能失效",
                             "輸入框、信任選單、Remote Control 校正是讀畫面文字的；認不得時 sampan 不按鍵、不貼，不會亂動，"
                             "但可能送不出訊息或校正不了名稱。先更新 sampan（sampan update）；還是不行就回報這個版本"))
        elif verdict == "older":
            out.append(Check("info", f"Claude Code {version}（{who}）不在 sampan 查證過的版本裡（最新 {top}）",
                             "舊一點的版本多半沒問題，只是沒有查證過"))
        else:
            out.append(Check("info", f"Claude Code 版本「{version}」的格式 sampan 不認得，無法判斷畫面是否查證過"))
    return out


def _deps(cfg, which, env, platform):
    return [Check(d.level, d.title, d.hint) for d in deps_mod.check(which, env, cfg.home, platform=platform)
            if d.level != "ok" or d.name in ("tmux", "claude")]


def _source_host():
    """The host of the update source for a message (never the whole URL); an unusable source says so."""
    try:
        return urlsplit(update_mod.repo()).hostname or "（本機）"
    except update_mod.RepoError:
        return "（設定不能用）"


def _version(current, latest_fn):
    """sampan version and the latest version (latest_fn looks up the repo tag, cached)."""
    try:
        latest = latest_fn()
    except Exception:  # noqa: BLE001  if it cannot be found, it is simply unknown
        latest = None
    if latest is None:
        return [Check("info", f"sampan 版本：{current}（查不到最新版本）",
                      f"連不到更新來源 {_source_host()}（沒有網路或沒有權限）；6 小時後再查")]
    if update_mod.newer(current, latest):
        return [Check("warn", f"sampan 版本：{current}（最新 v{latest}，sampan 畫面按 U 更新）",
                      f"或在終端機執行：{' '.join(update_mod.reinstall_cmd(latest))}")]
    if update_mod.base_version(current) is None:
        return [Check("info", f"sampan 版本：{current}（最新 v{latest}；這個版本號無法比較）")]
    return [Check("ok", f"sampan 版本：{current}（已是最新）")]


def effective_helpers(config_z, url):
    """The credential helpers git runs for url, from `git config --list -z` (entries NUL-separated, key and value split by a
    newline): `credential.helper` and `credential.<url>.helper` in the order they appear, an empty value resetting the list.
    A section url counts when it has the same scheme, host and port as url and its path (if any) is a prefix of url's path;
    wildcards and other forms are taken as not matching."""
    want = urlsplit(url)
    want_path = want.path.rstrip("/")
    helpers = []
    for entry in config_z.split("\0"):
        key, _, value = entry.partition("\n")
        key = key.strip()
        if key == "credential.helper":
            pass
        elif key.startswith("credential.") and key.endswith(".helper"):
            got = urlsplit(key[len("credential."):-len(".helper")])
            got_path = got.path.rstrip("/")
            if (got.scheme, got.netloc.lower()) != (want.scheme, want.netloc.lower()) or not (
                    got_path == "" or want_path == got_path or want_path.startswith(got_path + "/")):
                continue
        else:
            continue
        if value == "":
            helpers = []
        else:
            helpers.append(value)
    return helpers


def _helper_label(helper):
    """A helper for a message: the program name only (`!` shell functions and paths can say more than needed)."""
    word = helper.lstrip("!").split()[0] if helper.strip("!").split() else helper
    return word.rsplit("/", 1)[-1]


def _source(cfg, run, probe, env, installed_run):
    """The private update source (checked only when it is not the public default): can it be reached, does git ask only
    sampan's credential file for it, does that file exist; and the two ways the source can differ from what the
    person thinks. Never prints a token, a URL with credentials or git's own error text."""
    from . import tokencmd
    try:
        source = update_mod.repo(env)
    except update_mod.RepoError as e:
        return [Check("fail", "更新來源的設定不能用", str(e))]
    checks = []
    origin = update_mod.repo_origin(env)
    from_env = "（來自環境變數 SAMPAN_REPO）" if origin == "env" else ""
    host = urlsplit(source).netloc
    configured = update_mod.configured_repo(env)
    if (os.environ if env is None else env).get(update_mod.REPO_ENV) and configured is not None:
        try:
            if update_mod.validate_repo(configured) != source:
                checks.append(Check("warn", "環境變數 SAMPAN_REPO 跟設定檔的 [update] repo 不一樣（環境變數贏）",
                                    f"目前用 {host}；要用設定檔的來源請 unset SAMPAN_REPO（tmux server 的環境與 shell 啟動檔都要看）"))
        except update_mod.RepoError:
            pass
    installed = update_mod.installed_source(installed_run)
    if installed is not None and installed != source:
        if installed.startswith("file://"):
            checks.append(Check("info", "sampan 是從本機資料夾裝的（開發安裝）；sampan update 會改裝成設定的來源",
                                f"設定的來源：{host}"))
        else:
            checks.append(Check("warn", f"安裝時的來源（{urlsplit(installed).netloc}）跟設定的來源（{host}）不一樣",
                                "下次 sampan update 會改從設定的來源重裝"))
    if source == update_mod.DEFAULT_REPO:
        return checks
    latest, reason = probe
    if latest is not None:
        checks.append(Check("ok", f"更新來源可連線（{host}）{from_env}"))
    else:
        why = {"timeout": "逾時", "none": "連得上但沒有任何版本標籤"}.get(reason, "連不上或沒有權限")
        checks.append(Check("fail", f"連不到更新來源（{host}）：{why}{from_env}",
                            "先跑 sampan token set；token 打錯、被撤銷或網路不通也會這樣"))
    path = tokencmd.credential_path(env, source)
    key = tokencmd.credential_key(source)
    try:
        r = run(["git", "config", "--list", "-z"], env=update_mod.git_env(), cwd=str(Path.home()))  # not inside some repo whose own config would count
    except OSError:  # HOME cannot be entered, git cannot be started
        r = None
    helpers = effective_helpers(r.stdout or "", source) if r is not None and r.returncode == 0 else None
    want = tokencmd.helper_string(path)
    real = tokencmd.helper_string(Path(os.path.realpath(path)))  # the same file through a symlinked folder is the same file
    if helpers is None:
        checks.append(Check("warn", "讀不到 git 的設定，沒辦法檢查憑證 helper"))
    elif helpers in ([want], [real]):
        pass
    elif not helpers:
        checks.append(Check("warn", f"沒有為 {host} 設定憑證", "跑 sampan token set"))
    elif want in helpers:
        others = "、".join(_helper_label(h) for h in helpers if h != want)
        checks.append(Check("warn", f"{host} 的 git 憑證還會經過其他 helper（{others}）",
                            "token 可能被存進鑰匙圈或 Windows 憑證，登入失敗時還可能被它們刪掉；重跑 sampan token set"))
    else:
        others = "、".join(_helper_label(h) for h in helpers)
        checks.append(Check("warn", f"{host} 的 git 憑證不是由 sampan 的專用檔提供（{others}）",
                            f"重跑 sampan token set（設定的 key：{key}）"))
    problem = _credential_file_problem(path)
    if problem:
        checks.append(Check("warn", f"token 檔{problem}：{path}", "重跑 sampan token set"))
    return checks


def _credential_file_problem(path):
    """Why the credential file is not usable ("" when it is): missing, readable by others, or without both lines. Only looks; prints no value."""
    try:
        st = path.stat()
        text = path.read_text(encoding="utf-8")
    except OSError:
        return "不存在或讀不到"
    if st.st_mode & 0o077:
        return "的權限太寬（要 600）"
    lines = text.splitlines()
    if not any(line.startswith("username=") and len(line) > 9 for line in lines) or \
            not any(line.startswith("password=") and len(line) > 9 for line in lines):
        return "的內容不完整（要有 username= 與 password= 兩行）"
    return ""


# options a .tmux.conf may use that older tmux builds reject (the version that added them, from tmux's CHANGES). An
# unknown option makes tmux show an error screen on every attach; distributions often ship an older tmux than Homebrew.
TMUX_OPTION_SINCE = {
    "extended-keys": (3, 2), "pane-border-lines": (3, 2), "terminal-features": (3, 2),
    "allow-passthrough": (3, 3), "pane-border-indicators": (3, 3),
    "popup-style": (3, 3), "popup-border-style": (3, 3), "popup-border-lines": (3, 3),
    "menu-style": (3, 4), "menu-selected-style": (3, 4), "menu-border-style": (3, 4), "menu-border-lines": (3, 4),
    "extended-keys-format": (3, 5),
}
_SET_COMMANDS = {"set", "set-option", "setw", "set-window-option"}
_TMUX_VERSION_RE = re.compile(r"tmux (?:next-)?(\d+)\.(\d+)")


def _tmux_conf(cfg, run):
    """Options in ~/.tmux.conf (or ~/.config/tmux/tmux.conf) newer than the tmux installed here. Read only: nothing is
    started (no tmux server is run to try the file); a version tmux -V does not show as N.N is not judged."""
    r = run(["tmux", "-V"])
    m = _TMUX_VERSION_RE.search(r.stdout or "") if r.returncode == 0 else None
    if not m:
        return []
    have = (int(m.group(1)), int(m.group(2)))
    found = []
    for conf in (cfg.home / ".tmux.conf", cfg.home / ".config/tmux/tmux.conf"):
        try:
            lines = conf.read_text(errors="replace").splitlines()
        except OSError:
            continue
        depth = 0  # inside %if … %endif: usually a version guard, not judged
        for no, line in enumerate(lines, 1):
            words = line.split("#", 1)[0].split()
            if words and words[0] == "%if":
                depth += 1
            elif words and words[0] == "%endif":
                depth = max(0, depth - 1)
            if depth or not words or words[0] not in _SET_COMMANDS:
                continue
            flags, rest = [], words[1:]
            while rest and rest[0].startswith("-"):
                flags.append(rest.pop(0))
                if flags[-1] == "-t" and rest:  # -t takes a target
                    rest.pop(0)
            if any("q" in f for f in flags):  # set -q: tmux stays quiet about an option it does not know
                continue
            name = rest[0] if rest else None
            since = TMUX_OPTION_SINCE.get(name)
            if since and since > have:
                found.append((name, since, f"{conf.name}:{no}"))
    if not found:
        return []
    names = "、".join(dict.fromkeys(f"{n}（{a}.{b}）" for n, (a, b), _ in found))
    return [Check("warn", f"tmux 設定用到這台 tmux {have[0]}.{have[1]} 不認得的選項：{names}",
                  f"每次接上 tmux 都會跳錯誤畫面。拿掉或註解掉這幾行（{'、'.join(w for _, _, w in found)}），"
                  f"或升級 tmux；改完要重開 tmux server 錯誤畫面才會消失")]


def _detach_key(cfg, run):
    """The jump-out key ([ui] detach_key) clashes with a tmux binding sampan did not write."""
    from .detach_key import conflict
    why = conflict(cfg, run)
    return [Check("warn", why)] if why else []


def _hub(cfg, run, now, platform, sampan_path):
    """The hub client's checks, only on a machine that has anything to do with a hub."""
    from . import hubcheck
    if not hubcheck.uses_hub(cfg):
        return []
    env = {k: os.environ[k] for k in ("SAMPAN_CONFIG", "SAMPAN_STATE_DIR") if k in os.environ}
    return [Check(level, title, detail) for level, title, detail in
            hubcheck.client_checks(cfg, run, now=now, platform=platform, sampan_path=sampan_path, env=env)]


def _ctx_alerts(cfg, now):
    """state/ctx-alerts.json (0.39): nothing when there is no file. A file that cannot be used, one a later version wrote, and
    the context warnings in the last 24 hours that nobody received. Reads only."""
    from . import ctxalerts
    if not (cfg.state_dir / ctxalerts.FILE).exists():
        return []
    try:
        known = {r.id for r in load_rows(cfg.registry_path, codex_profile=cfg.codex.profile) if r.id} or None
    except RegistryError:
        known = None
    recent, orphans, problem, newer = ctxalerts.report(cfg.state_dir, now, known)
    out = []
    if orphans:
        out.append(Check("info", f"{ctxalerts.FILE} 有 {len(orphans)} 個上游 session 已不在登記表：{'、'.join(i[:8] for i in orphans)}",
                         "下一次寫入時會自動清掉"))
    if problem:
        out.append(Check("warn", f"{ctxalerts.FILE} {problem}：context 提醒先當作沒有", f"移走 state/{ctxalerts.FILE}"))
    if newer:
        out.append(Check("warn", ctxalerts.NEWER, "sampan update"))
    if recent:
        last = recent[-1]
        out.append(Check("warn", f"最近 24 小時有 {len(recent)} 次 context 警告沒有人收到（最近一次：{last.get('sender')} → {last.get('target')}，"
                                 f"約 {ctxalerts._k(last.get('tokens'))}）",
                         "在 config.toml 設 [notify.<owner>] 並跑 sampan notify test，或用 sampan tree 設上級"))
    return out


def run_checks(cfg, run, *, now, uid, sampan_path=None, proc_root=PROC_ROOT, which=shutil.which, env=None,
               current=None, latest_fn=None, probe_run=None, platform=sys.platform, daemon_fn=None, rows_fn=status_rows, alive=os.kill,
               start_of=procs.start_time):
    """latest_fn by default uses the run passed in to look up the latest version (honouring the cache); cmd_doctor passes a version with a timeout."""
    sampan_path = sampan_path or current_sampan()
    current = current or update_mod.current_version()
    asker = probe_run or run
    try:
        private = update_mod.repo(env) != update_mod.DEFAULT_REPO
    except update_mod.RepoError:
        private = False
    probe = update_mod.probe(asker, update_mod.repo(env)) if private else (None, "")  # one ls-remote for the version and the source check
    if private:
        update_mod.write_cache(cfg.state_dir, probe[0], now, update_mod.repo(env))
    latest_fn = latest_fn or ((lambda: probe[0]) if private else (lambda: update_mod.check(cfg.state_dir, run=asker)[0]))
    return (_version(current, latest_fn) + _source(cfg, run, probe, env, run) + _deps(cfg, which, env, platform) + _claude_versions(cfg, run) + _profile_dirs(cfg) + _owners(cfg, uid) + _plugins(cfg) + _auth(cfg, run) + _two_logins(cfg, run, platform) + _stale(cfg, run)
            + _hooks(cfg) + _statusline(cfg, now) + _codex(cfg) + _codex_registered(cfg, run) + _codex_daemon(cfg, run, daemon_fn) + _mcp(cfg) + _detach_key(cfg, run) + _tmux_conf(cfg, run) + _multi_agent(cfg, run, proc_root) + _action_log(cfg) + _data_format(cfg)
            + _profile_mismatch(cfg, run, rows_fn)
            + _lifecycle(cfg, run, rows_fn)
            + _limits(cfg, run)
            + _tree(cfg)
            + _notify(cfg, now)
            + _wake(cfg)
            + _ctx(cfg)
            + _ctx_alerts(cfg, now)
            + _dispatch_store(cfg, run, now, rows_fn, alive, start_of)
            + _transcript_retention(cfg)
            + _hub(cfg, run, now, platform, sampan_path)
            + (_launchd(cfg, run, sampan_path) + _save_log(cfg, now) if platform == "darwin" else
               [Check("info", "這台不是 macOS，沒有自動存檔排程（需要時自己跑 sampan save，或用 cron／systemd timer）")]))


def cmd_doctor(cfg, run, out):
    checks = run_checks(cfg, run, now=datetime.now(timezone.utc), uid=os.getuid(), probe_run=update_mod._run)
    for c in checks:
        out(f"{ICON[c.level]} {c.title}")
        if c.detail and c.level != "ok":
            out(f"     → {c.detail}")
    return 1 if any(c.level == "fail" for c in checks) else 0
