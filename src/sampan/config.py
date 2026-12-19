import math
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .detach_key import KEY_RE


class ConfigError(Exception):
    pass


HEAL_SUBAGENT_DEFAULT = True  # [save] heal_subagent when the file does not say (the one place the default is set)
SOURCE_RULE = "GitHub owner/repo 或 git 網址（https://…、ssh://…、git@host:path）"
_GITHUB_RE = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9_.-]*/[A-Za-z0-9_.-]+$")
_URL_RE = re.compile(r"^(?:https?|ssh)://[^/\s]+/\S+$|^[\w.-]+@[\w.-]+:\S+$")


_HTTP_USERINFO_RE = re.compile(r"^(https?://)[^/@\s]+@")
_ANY_USERINFO_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)[^/@\s]+@")


def strip_credentials(src):
    """Strip user:token@ from http(s) URLs (Claude stores it in known_marketplaces.json) so it never reaches the config file or the screen."""
    return _HTTP_USERINFO_RE.sub(r"\1", src) if isinstance(src, str) else src


def redact(text):
    """Text with the user/token part of every scheme://user:token@ URL in it replaced by ***, for showing command errors."""
    return _ANY_USERINFO_RE.sub(r"\1***@", text)


def valid_source(src):
    """Whether a marketplace source is one sampan can manage: GitHub owner/repo, or a git URL."""
    return isinstance(src, str) and bool(_GITHUB_RE.match(src) or _URL_RE.match(src))


def usable_source(src):
    """Whether sampan may pass src to claude and write it to the config: a valid source without credentials."""
    return valid_source(src) and strip_credentials(src) == src


def source_key(src):
    """Normalised source used for comparison."""
    s = strip_credentials(src.strip()).rstrip("/").lower()
    s = s[:-4] if s.endswith(".git") else s
    for prefix in ("https://github.com/", "http://github.com/", "ssh://git@github.com/", "git@github.com:"):
        if s.startswith(prefix):
            return s[len(prefix):]
    return s


OFFICIAL_MARKETPLACE = ("claude-plugins-official", "anthropics/claude-plugins-official")


def claude_added(name, src):
    """Claude's own official marketplace, which Claude adds by itself: left alone when the config does not list it."""
    return name == OFFICIAL_MARKETPLACE[0] and same_source(src, OFFICIAL_MARKETPLACE[1])


def same_source(a, b):
    """Whether two marketplace sources point to the same repo (a github.com URL equals owner/repo; .git and case are ignored)."""
    return valid_source(a) and valid_source(b) and source_key(a) == source_key(b)


@dataclass(frozen=True)
class Profile:
    name: str
    config_dir: Path
    label: str
    plugins: tuple
    default: bool  # which profile `sampan new` and the pickers choose when none is named; nothing else
    claude_json: Path
    agent: str = "claude"  # "claude" or "codex"; for Codex, config_dir is CODEX_HOME
    disabled: bool = False
    uses_home: bool = False  # config_dir is ~/.claude: Claude runs without CLAUDE_CONFIG_DIR, its .claude.json is ~/.claude.json

    @property
    def projects_dir(self):
        return self.config_dir / "projects"

    def env(self, base):
        env = dict(base)
        if self.uses_home:
            env.pop("CLAUDE_CONFIG_DIR", None)
        else:
            env["CLAUDE_CONFIG_DIR"] = str(self.config_dir)
        return env


@dataclass(frozen=True)
class CodexConfig:
    enabled: bool
    home: Path
    profile: str = ""  # name of the Codex profile in effect; "" when there is none


LIMIT_KEYS = ("max_sessions", "count_mode", "pressure_guard", "swapout_per_min", "reserve_gb", "per_session_gb",
              "min_auto", "red_floor", "reserve_per_owner", "protect")


@dataclass(frozen=True)
class Limits:
    """[limits]: how many agents may run at once, and when a memory red light stops new ones (limits.py, resources.py).
    Absent section = these defaults, in force."""
    max_sessions: object = "auto"  # "auto", an integer, or 0 (no count limit)
    count_mode: str = "warn"  # "warn": over the limit only warns; "block": it refuses too
    pressure_guard: bool = True  # False: a memory red light is shown but never refuses
    swapout_per_min: int = 1000  # Swapouts per minute above which memory is "being written out"
    reserve_gb: float = 8  # constant of the "auto" formula (not the real system use)
    per_session_gb: float = 0.5  # constant of the "auto" formula
    min_auto: int = 4  # lower bound of "auto"
    red_floor: int = 4  # without [limits.owners]: agents still allowed in total under a memory red light
    reserve_per_owner: int = 3  # per owner in [limits.owners]
    protect: tuple = ("*-pm",)  # name patterns never offered as a session to stop
    owners: tuple = ()  # ((owner, (profile, ...)), ...)
    explicit: bool = False  # a [limits] section was written
    unknown: tuple = ()  # keys of [limits] this sampan does not know (ignored; the doctor says so)

    def owner_of(self, profile):
        """The owner a profile belongs to; "" (the others) when it is in no list."""
        for name, profiles in self.owners:
            if profile in profiles:
                return name
        return ""


TREE_KEYS = ("enabled", "mode", "owner", "root", "owner_priority", "y10_checked", "soft_ctx", "hard_ctx", "idle_min",
             "regrace_min", "cooldown_min", "root_rate", "parent_rate", "floor_per_owner", "never_stop", "codex_restore",
             "rc_checked", "cross_owner_stop")
NOTIFY_KEYS = ("command", "timeout_s")
NOTIFY_TIMEOUT_DEFAULT = 20
OWNER_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_PATTERN_RE = re.compile(r"^[^\s\x00-\x1f]+$")


@dataclass(frozen=True)
class TreeCfg:
    """[tree]: parent / owner settings (tree.py). Absent section = these defaults. 0.36 only stores and shows them: nothing here switches a feature on.
    mode, owner and root are checked strictly (a wrong value is a ConfigError); the others fall back to their default and say why in `problems`."""
    enabled: bool = False
    mode: str = "single"  # "single" (one person: every session has the same owner) or "multi"
    owner: str = ""  # single mode: the owner every session without its own setting has
    root: str = ""  # Row.id of the root session
    owner_priority: tuple = ()
    y10_checked: bool = False
    soft_ctx: int = 250000
    hard_ctx: int = 400000
    idle_min: int = 30
    regrace_min: int = 30
    cooldown_min: int = 30
    root_rate: int = 12
    parent_rate: int = 6
    floor_per_owner: int = 3
    never_stop: tuple = ()
    codex_restore: bool = False
    rc_checked: bool = False
    cross_owner_stop: bool = False
    explicit: bool = False  # a [tree] section was written
    unknown: tuple = ()  # keys of [tree] this sampan does not know (ignored)
    problems: tuple = ()  # loose keys that had a wrong value and fell back to the default


@dataclass(frozen=True)
class NotifyCfg:
    """[notify.<owner>]: the command that reaches one owner. A wrong shape never raises: it goes into `problems`
    (the doctor says so, `notify test` refuses)."""
    owner: str
    command: tuple = ()  # argv, command[0] an absolute path; () when missing or wrong
    timeout_s: int = NOTIFY_TIMEOUT_DEFAULT
    unknown: tuple = ()
    problems: tuple = ()


WAKE_KEYS = ("idle_stop_min",)
UPDATE_KEYS = ("repo",)
WAKE_IDLE_DEFAULT = 120
WAKE_IDLE_MIN = 30


@dataclass(frozen=True)
class WakeCfg:
    """[wake] (0.38): how long a session with the wake switch on may sit idle before sampan connect stops it."""
    idle_stop_min: int = WAKE_IDLE_DEFAULT
    unknown: tuple = ()
    problems: tuple = ()  # a wrong value falls back to the default; doctor says so


CTX_MODES = ("warn", "block")
CTX_KEYS = ("mode", "limit", "roles")
CTX_LIMIT_DEFAULT = 250_000
CTX_ROLES_DEFAULT = (("pm", 400_000),)
CTX_LIMIT_MIN, CTX_LIMIT_MAX = 10_000, 2_000_000


@dataclass(frozen=True)
class CtxCfg:
    """[ctx] (0.39): what `sampan send` does when the target's context is over the limit. roles is a tuple of
    (label, limit) (dict(cfg.ctx.roles) to look one up); a [ctx.roles] that is written replaces the default whole."""
    mode: str = "warn"
    limit: int = CTX_LIMIT_DEFAULT
    roles: tuple = CTX_ROLES_DEFAULT
    explicit: bool = False  # [ctx] was written in the file
    unknown: tuple = ()
    problems: tuple = ()  # a wrong value falls back to the default; doctor says so


@dataclass(frozen=True)
class Config:
    version: int
    marketplaces: dict
    profiles: dict  # enabled Claude profiles only
    codex: CodexConfig
    recent_days: int
    start_dir_setting: Path | None  # [ui] start_dir as written, None when absent
    home: Path
    state_dir: Path
    path: Path
    all_profiles: dict  # every profile in config-file order, disabled and Codex ones included
    implicit_codex: bool  # the Codex profile was filled in from [codex] / defaults, not written in the file
    codex_auto_start: bool = True  # [ui] codex_auto_start: start the Codex daemon when the UI opens
    detach_key: str = "C-q"  # [ui] detach_key: the tmux key that jumps out of a sampan session ("" = none)
    keep_days: int = 90  # [dispatches] keep_days: a finished message older than this loses its text and reply (the row stays)
    mcp_confirm: bool = True  # [mcp] confirm: the MCP tools that act are marked, so the agent's own permission prompt asks the user
    limits: Limits = Limits()
    resource_bar: bool = True  # [ui] resource_bar: the memory / load / count line at the bottom right of the main list
    heal_subagent: bool = HEAL_SUBAGENT_DEFAULT  # [save] heal_subagent: `sampan save` puts a Codex conversation registered as a review subagent back on its parent
    tree: TreeCfg = TreeCfg()
    notify: dict = field(default_factory=dict)  # {owner: NotifyCfg}
    wake: WakeCfg = WakeCfg()
    ctx: CtxCfg = CtxCfg()
    update_repo: str | None = None  # [update] repo in its normal form; None when the file does not set one (the default source)

    @property
    def codex_profiles(self):
        """Enabled Codex profiles, in config-file order."""
        return {n: p for n, p in self.all_profiles.items() if p.agent == "codex" and not p.disabled}

    def owner(self, agent, profile):
        """The profile (disabled ones included) a registry row of agent/profile belongs to, or None. An old Codex row
        has profile "": it belongs to the Codex profile when there is only one."""
        if agent == "codex" and not profile:
            codex = [p for p in self.all_profiles.values() if p.agent == "codex"]
            return codex[0] if len(codex) == 1 else None
        p = self.all_profiles.get(profile)
        return p if p is not None and p.agent == agent else None

    @property
    def start_dir(self):
        """Where the `n` directory picker starts: [ui] start_dir; by default ~/Projects if it exists, else ~."""
        if self.start_dir_setting is not None:
            return self.start_dir_setting
        projects = self.home / "Projects"
        return projects if projects.is_dir() else self.home

    @property
    def default_profile(self):
        """The profile chosen when none is named (`default = true`)."""
        return next(p for p in self.profiles.values() if p.default)

    @property
    def home_profile(self):
        """The enabled Claude profile whose config_dir is ~/.claude (what a claude with no CLAUDE_CONFIG_DIR uses), or None."""
        return next((p for p in self.profiles.values() if p.uses_home), None)

    @property
    def registry_path(self):
        return self.state_dir / "registry.json"

    @property
    def history_dir(self):
        return self.state_dir / "history"

    @property
    def save_log(self):
        return self.state_dir / "save.log"

    @property
    def hooks_dir(self):
        return self.state_dir / "hooks"


def load_config(path, *, home=None, state_dir=None):
    path = Path(path)
    home = Path(home) if home else Path.home()

    def expand(p):
        return home / p[2:] if p.startswith("~/") else Path(p)

    if not path.exists():
        raise ConfigError(f"找不到設定檔 {path}；先執行 sampan init")
    try:
        data = tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ConfigError(f"{path} 讀取失敗：{e}") from e

    if data.get("version") != 1:
        raise ConfigError(f"{path}：version 要是 1，目前是 {data.get('version')!r}")

    def table(value, what):
        if not isinstance(value, dict):
            raise ConfigError(f"{what} 要是 table，目前是 {value!r}")
        return value

    marketplaces = dict(table(data.get("marketplaces", {}), "[marketplaces]"))
    for name, src in marketplaces.items():
        if not valid_source(src):
            raise ConfigError(f"marketplace {name}：來源要寫成 {SOURCE_RULE}，目前是 {src!r}")
        if strip_credentials(src) != src:
            raise ConfigError(f"marketplace {name}：網址裡有帳號或 token，請改成 {strip_credentials(src)}"
                              "（認證交給 git 的 credential helper，不要寫在設定檔）")

    all_profiles = {}
    for name, p in table(data.get("profiles", {}), "[profiles]").items():
        p = table(p, f"[profiles.{name}]")
        if not isinstance(p.get("config_dir"), str) or not p["config_dir"]:
            raise ConfigError(f"profile {name}：缺少 config_dir（要寫成字串路徑）")
        agent = p.get("agent", "claude")
        if agent not in ("claude", "codex"):
            raise ConfigError(f"profile {name}：agent 要是 \"claude\" 或 \"codex\"，目前是 {agent!r}")
        disabled = p.get("disabled", False)
        if not isinstance(disabled, bool):
            raise ConfigError(f"profile {name}：disabled 要是 true 或 false，目前是 {disabled!r}")
        config_dir = expand(p["config_dir"])
        label = p.get("label", "")
        if agent == "codex":
            for key in ("default", "plugins"):
                if key in p:
                    raise ConfigError(f"profile {name}：Codex profile 不能設 {key}")
            all_profiles[name] = Profile(name, config_dir, label, (), False, config_dir / ".claude.json", "codex", disabled)
            continue
        raw_plugins = p.get("plugins", [])
        if not isinstance(raw_plugins, list) or not all(isinstance(x, str) for x in raw_plugins):
            raise ConfigError(f"profile {name}：plugins 要是字串清單")
        plugins = tuple(raw_plugins)
        for pid in plugins:
            if "@" not in pid or pid.split("@", 1)[1] not in marketplaces:
                raise ConfigError(f"profile {name}：{pid} 的 marketplace 不在 [marketplaces]")
        default = bool(p.get("default", False))
        if default and disabled:
            raise ConfigError(f"profile {name}：default 的 profile 不能停用（先把別的 profile 設成 default）")
        # Whether Claude runs without CLAUDE_CONFIG_DIR depends on where the profile lives, not on which one is the
        # default: only ~/.claude is what Claude uses when the variable is unset (and then its login state is
        # ~/.claude.json, not ~/.claude/.claude.json)
        uses_home = os.path.realpath(config_dir) == os.path.realpath(home / ".claude")
        claude_json = home / ".claude.json" if uses_home else config_dir / ".claude.json"
        all_profiles[name] = Profile(name, config_dir, label, plugins, default, claude_json, "claude", disabled,
                                     uses_home)

    if sum(p.default for p in all_profiles.values() if p.agent == "claude") != 1:
        raise ConfigError("Claude 的 profiles 裡要剛好一個設 default = true")

    codex = table(data.get("codex", {}), "[codex]")
    codex_home = codex.get("home") or os.environ.get("CODEX_HOME") or "~/.codex"
    if not isinstance(codex_home, str):
        raise ConfigError(f"[codex] home 要是字串路徑，目前是 {codex_home!r}")
    codex_home = expand(codex_home)
    # Old configs have no Codex profile: fill one in from [codex] (no table at all = on, as before),
    # unless [codex] enabled = false. Once a Codex profile is written in the file, [codex] is ignored.
    implicit_codex = (not any(p.agent == "codex" for p in all_profiles.values())
                      and bool(codex.get("enabled", True)))
    if implicit_codex:
        cname, n = "codex", 0
        while cname in all_profiles:
            n += 1
            cname = f"codex-{n}"
        all_profiles[cname] = Profile(cname, codex_home, "", (), False, codex_home / ".claude.json", "codex")
    profiles = {n: p for n, p in all_profiles.items() if p.agent == "claude" and not p.disabled}
    active_codex = next((p for p in all_profiles.values() if p.agent == "codex" and not p.disabled), None)
    codex_cfg = (CodexConfig(True, active_codex.config_dir, active_codex.name) if active_codex
                 else CodexConfig(False, codex_home))
    restore = table(data.get("restore", {}), "[restore]")
    recent_days = restore.get("recent_days", 7)
    if isinstance(recent_days, bool) or not isinstance(recent_days, int) or recent_days < 0:
        raise ConfigError(f"[restore] recent_days 要是非負整數，目前是 {recent_days!r}")
    save_tbl = table(data.get("save", {}), "[save]")
    heal_subagent = save_tbl.get("heal_subagent", HEAL_SUBAGENT_DEFAULT)
    if not isinstance(heal_subagent, bool):
        raise ConfigError(f"[save] heal_subagent 要是 true 或 false，目前是 {heal_subagent!r}")
    disp = table(data.get("dispatches", {}), "[dispatches]")
    keep_days = disp.get("keep_days", 90)
    if isinstance(keep_days, bool) or not isinstance(keep_days, int) or keep_days < 0:
        raise ConfigError(f"[dispatches] keep_days 要是非負整數，目前是 {keep_days!r}")
    ui = table(data.get("ui", {}), "[ui]")
    start_dir = ui.get("start_dir")
    if start_dir is None:
        start = None
    elif isinstance(start_dir, str) and start_dir:
        start = expand(start_dir)
    else:
        raise ConfigError(f"[ui] start_dir 要是字串路徑，目前是 {start_dir!r}")
    codex_auto_start = ui.get("codex_auto_start", True)
    if not isinstance(codex_auto_start, bool):
        raise ConfigError(f"[ui] codex_auto_start 要是 true 或 false，目前是 {codex_auto_start!r}")
    detach_key = ui.get("detach_key", "C-q")
    if not isinstance(detach_key, str) or (detach_key and not KEY_RE.match(detach_key)):
        raise ConfigError(f"[ui] detach_key 要是 tmux 的按鍵名稱（例如 \"C-q\"，空字串＝不綁），目前是 {detach_key!r}")
    resource_bar = ui.get("resource_bar", True)
    if not isinstance(resource_bar, bool):
        raise ConfigError(f"[ui] resource_bar 要是 true 或 false，目前是 {resource_bar!r}")
    limits = _load_limits(data.get("limits"), table)
    mcp = table(data.get("mcp", {}), "[mcp]")
    mcp_confirm = mcp.get("confirm", True)
    if not isinstance(mcp_confirm, bool):
        raise ConfigError(f"[mcp] confirm 要是 true 或 false，目前是 {mcp_confirm!r}")
    return Config(
        version=1,
        marketplaces=marketplaces,
        profiles=profiles,
        codex=codex_cfg,
        recent_days=recent_days,
        start_dir_setting=start,
        home=home,
        state_dir=Path(state_dir) if state_dir else path.parent / "state",
        path=path,
        all_profiles=all_profiles,
        implicit_codex=implicit_codex,
        codex_auto_start=codex_auto_start,
        detach_key=detach_key,
        keep_days=keep_days,
        mcp_confirm=mcp_confirm,
        limits=limits,
        resource_bar=resource_bar,
        heal_subagent=heal_subagent,
        tree=_load_tree(data.get("tree"), table),
        notify=_load_notify(data.get("notify"), table),
        wake=_load_wake(data.get("wake"), table),
        ctx=_load_ctx(data.get("ctx"), table),
        update_repo=_load_update(data.get("update"), table),
    )


def bare_config(path, *, home=None, state_dir=None):
    """The configuration of a machine that never ran `sampan init` (a hub host): no profiles, no Codex; the agent gate ([mcp] confirm) stays on, as its default. Only for
    the commands that read nothing from it (see cli.HUB_HOST_ACTIONS)."""
    path = Path(path)
    home = Path(home) if home else Path.home()
    return Config(version=1, marketplaces={}, profiles={}, codex=CodexConfig(False, home / ".codex"), recent_days=7,
                  start_dir_setting=None, home=home, state_dir=Path(state_dir) if state_dir else path.parent / "state",
                  path=path, all_profiles={}, implicit_codex=False)


def _load_limits(raw, table):
    if raw is None:
        return Limits()
    raw = dict(table(raw, "[limits]"))
    owners_raw = raw.pop("owners", {})
    if "enforce" in raw:
        raise ConfigError("[limits] enforce 已改名：數量要不要擋用 count_mode = \"warn\" 或 \"block\"，"
                          "記憶體紅燈要不要擋用 pressure_guard = true 或 false")
    if "min_sessions" in raw:
        raise ConfigError("[limits] min_sessions 已拆成 min_auto（auto 的下限）與 red_floor（記憶體紅燈下全機至少可開幾個）")
    unknown = tuple(k for k in raw if k not in LIMIT_KEYS)  # kept, not an error: a newer sampan's key must not make an older one unreadable

    def num(key, kind, default, minimum=0):
        v = raw.get(key, default)
        if (isinstance(v, bool) or not isinstance(v, (int, float) if kind is float else int) or v < minimum
                or (kind is float and not math.isfinite(v))):
            raise ConfigError(f"[limits] {key} 要是{'非負數' if kind is float else '非負整數'}，目前是 {v!r}")
        return v

    mx = raw.get("max_sessions", "auto")
    if mx != "auto" and (isinstance(mx, bool) or not isinstance(mx, int) or mx < 0):
        raise ConfigError(f"[limits] max_sessions 要是 \"auto\" 或非負整數（0＝不限數量），目前是 {mx!r}")
    mode = raw.get("count_mode", "warn")
    if mode not in ("warn", "block"):
        raise ConfigError(f"[limits] count_mode 要是 \"warn\" 或 \"block\"，目前是 {mode!r}")
    guard = raw.get("pressure_guard", True)
    if not isinstance(guard, bool):
        raise ConfigError(f"[limits] pressure_guard 要是 true 或 false，目前是 {guard!r}")
    protect = raw.get("protect", ["*-pm"])
    if not isinstance(protect, list) or not all(isinstance(x, str) for x in protect):
        raise ConfigError("[limits] protect 要是字串清單")
    owners_raw = table(owners_raw, "[limits.owners]")
    owners, seen = [], {}
    for name, profiles in owners_raw.items():
        if not isinstance(profiles, list) or not all(isinstance(x, str) for x in profiles):
            raise ConfigError(f"[limits.owners] {name}：要是 profile 名稱的清單"
                              "（保底數量放在 [limits] 的 reserve_per_owner，不是這裡）")
        for prof in profiles:
            if prof in seen:
                raise ConfigError(f"[limits.owners] profile {prof} 同時在 {seen[prof]} 和 {name}")
            seen[prof] = name
        owners.append((name, tuple(profiles)))
    return Limits(
        max_sessions=mx, count_mode=mode, pressure_guard=guard,
        swapout_per_min=num("swapout_per_min", int, 1000, 1), reserve_gb=num("reserve_gb", float, 8),
        per_session_gb=num("per_session_gb", float, 0.5, 0.01), min_auto=num("min_auto", int, 4, 1),
        red_floor=num("red_floor", int, 4), reserve_per_owner=num("reserve_per_owner", int, 3),
        protect=tuple(protect), owners=tuple(owners), explicit=True, unknown=unknown)


def _load_tree(raw, table):
    if raw is None:
        return TreeCfg()
    raw = dict(table(raw, "[tree]"))
    unknown = tuple(k for k in raw if k not in TREE_KEYS)
    problems = []
    mode = raw.get("mode", "single")
    if mode not in ("single", "multi"):
        raise ConfigError(f"[tree] mode 要是 \"single\" 或 \"multi\"，目前是 {mode!r}")
    owner = raw.get("owner", "")
    if not isinstance(owner, str) or (owner and not OWNER_NAME_RE.match(owner)):
        raise ConfigError(f"[tree] owner 要是名稱（英數、_、-，1 到 32 字）或空字串，目前是 {owner!r}")
    root = raw.get("root", "")
    if not isinstance(root, str):
        raise ConfigError(f"[tree] root 要是字串（session 的 id），目前是 {root!r}")

    def boolean(key):
        v = raw.get(key, False)
        if isinstance(v, bool):
            return v
        problems.append(f"[tree] {key} 要是 true 或 false，目前是 {v!r}，用預設 false")
        return False

    def integer(key, default, minimum):
        v = raw.get(key, default)
        if isinstance(v, bool) or not isinstance(v, int) or v < minimum:
            problems.append(f"[tree] {key} 要是{'正' if minimum else '非負'}整數，目前是 {v!r}，用預設 {default}")
            return default
        return v

    def names(key, pattern_ok):
        v = raw.get(key, [])
        bad = (not isinstance(v, list) or not all(isinstance(x, str) and x for x in v) or len(set(v)) != len(v)
               or not all((_PATTERN_RE if pattern_ok else OWNER_NAME_RE).match(x) for x in v))
        if bad:
            problems.append(f"[tree] {key} 要是不重複的字串清單，目前是 {v!r}，用預設（空）")
            return ()
        return tuple(v)

    soft, hard = integer("soft_ctx", 250000, 1), integer("hard_ctx", 400000, 1)
    if soft > hard:
        problems.append(f"[tree] soft_ctx（{soft}）不能大於 hard_ctx（{hard}），兩個都用預設")
        soft, hard = 250000, 400000
    return TreeCfg(
        enabled=boolean("enabled"), mode=mode, owner=owner, root=root, owner_priority=names("owner_priority", False),
        y10_checked=boolean("y10_checked"), soft_ctx=soft, hard_ctx=hard, idle_min=integer("idle_min", 30, 0),
        regrace_min=integer("regrace_min", 30, 0), cooldown_min=integer("cooldown_min", 30, 0),
        root_rate=integer("root_rate", 12, 1), parent_rate=integer("parent_rate", 6, 1),
        floor_per_owner=integer("floor_per_owner", 3, 0), never_stop=names("never_stop", True),
        codex_restore=boolean("codex_restore"), rc_checked=boolean("rc_checked"),
        cross_owner_stop=boolean("cross_owner_stop"), explicit=True, unknown=unknown, problems=tuple(problems))


def _load_update(raw, table):
    """[update] repo: the source sampan updates from. Wrong → ConfigError; the message never contains the value (it could carry a token)."""
    if raw is None:
        return None
    from .update import RepoError, validate_repo  # update imports paths and tmux; config stays importable without it
    raw = dict(table(raw, "[update]"))
    unknown = [k for k in raw if k not in UPDATE_KEYS]
    if unknown:
        raise ConfigError(f"[update] 不認得的設定：{', '.join(sorted(map(str, unknown)))}（只有 repo）")
    if "repo" not in raw:
        return None
    try:
        return validate_repo(raw["repo"])
    except RepoError as e:
        raise ConfigError(f"[update] repo 不能用：{e}") from None


def _load_wake(raw, table):
    """[wake]. Never raises for a value: a wrong one is a problem and the default is used (the idle stop must not be
    turned into something shorter than a person meant by a typo)."""
    if raw is None:
        return WakeCfg()
    raw = dict(table(raw, "[wake]"))
    unknown = tuple(k for k in raw if k not in WAKE_KEYS)
    v = raw.get("idle_stop_min", WAKE_IDLE_DEFAULT)
    if isinstance(v, bool) or not isinstance(v, int) or v < WAKE_IDLE_MIN:
        return WakeCfg(WAKE_IDLE_DEFAULT, unknown, (f"[wake] idle_stop_min 要是 {WAKE_IDLE_MIN} 以上的整數（分鐘），"
                                                    f"目前是 {v!r}，用預設 {WAKE_IDLE_DEFAULT}",))
    return WakeCfg(v, unknown)


def _load_ctx(raw, table):
    """[ctx]. Never raises for a value: a wrong one is a problem and the default is used (a typo in the config must not
    break `sampan send`)."""
    if raw is None:
        return CtxCfg()
    raw = dict(table(raw, "[ctx]"))
    unknown = tuple(k for k in raw if k not in CTX_KEYS)
    problems = []
    mode = raw.get("mode", "warn")
    if mode not in CTX_MODES:
        problems.append(f"[ctx] mode 要是 \"warn\" 或 \"block\"，目前是 {mode!r}，用預設 warn")
        mode = "warn"
    limit = raw.get("limit", CTX_LIMIT_DEFAULT)
    if isinstance(limit, bool) or not isinstance(limit, int) or not CTX_LIMIT_MIN <= limit <= CTX_LIMIT_MAX:
        problems.append(f"[ctx] limit 要是 {CTX_LIMIT_MIN} 到 {CTX_LIMIT_MAX} 的整數（tokens），目前是 {limit!r}，用預設 {CTX_LIMIT_DEFAULT}")
        limit = CTX_LIMIT_DEFAULT
    roles = CTX_ROLES_DEFAULT
    if "roles" in raw:
        r = raw["roles"]
        good = isinstance(r, dict) and all(isinstance(k, str) and k and not isinstance(v, bool) and isinstance(v, int)
                                           and CTX_LIMIT_MIN <= v <= CTX_LIMIT_MAX for k, v in r.items())
        if good:
            roles = tuple(r.items())
        else:
            problems.append(f"[ctx.roles] 要是「標籤 = 門檻」（{CTX_LIMIT_MIN} 到 {CTX_LIMIT_MAX} 的整數），目前是 {r!r}，用預設")
    return CtxCfg(mode, limit, roles, True, unknown, tuple(problems))


def _load_notify(raw, table):
    """{owner: NotifyCfg}. Never raises: a wrong shape is a problem on the entry (a non-table [notify] itself is one on owner "")."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        return {"": NotifyCfg("", problems=(f"[notify] 要是 table（每個 owner 一個 [notify.<owner>]），目前是 {raw!r}",))}
    out = {}
    for owner, body in raw.items():
        problems = []
        if not OWNER_NAME_RE.match(owner):
            problems.append(f"[notify.{owner}] owner 名稱要是英數、_、-，1 到 32 字")
        if not isinstance(body, dict):
            out[owner] = NotifyCfg(owner, problems=(*problems, f"[notify.{owner}] 要是 table，目前是 {body!r}"))
            continue
        command = body.get("command")
        if (not isinstance(command, list) or not command or not all(isinstance(x, str) and x for x in command)):
            problems.append(f"[notify.{owner}] command 要是非空字串清單（argv），目前是 {command!r}")
            command = ()
        elif not command[0].startswith("/"):
            problems.append(f"[notify.{owner}] command 的第一個元素要是絕對路徑，目前是 {command[0]!r}")
            command = ()
        timeout = body.get("timeout_s", NOTIFY_TIMEOUT_DEFAULT)
        if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 120:
            problems.append(f"[notify.{owner}] timeout_s 要是 1 到 120 的整數，目前是 {timeout!r}，用預設 {NOTIFY_TIMEOUT_DEFAULT}")
            timeout = NOTIFY_TIMEOUT_DEFAULT
        out[owner] = NotifyCfg(owner, tuple(command), timeout, tuple(k for k in body if k not in NOTIFY_KEYS), tuple(problems))
    return out


# ---------- 0.38: a running daemon (sampan connect, mcp serve) picks up a changed config.toml ----------

RELOADED = ("profiles", "all_profiles", "implicit_codex", "codex", "notify", "limits", "wake", "tree", "ctx")
SETTLE_S = 2  # a file changed less than this long ago may still be being written: it is read on a later call
RELOAD_STATE = "connect-config.json"


class Reloader:
    """Reads config.toml again when it changed, and puts the parts a running daemon may take in place in cfg itself
    (RELOADED; the hub address, the account and the rest still need a restart). In place, because cfg was handed to
    every hook and closure when the daemon started: one swap here reaches all of them. A file that cannot be read, that
    is still being written (SETTLE_S) or that would leave no profile at all keeps the old values; it is tried again on
    the next call. maybe() never raises."""

    def __init__(self, cfg, *, load=None, clock=None, record=False):
        import threading
        import time as _time
        self.cfg = cfg
        self._mutex = threading.Lock()  # mcp serve calls it from its watcher thread and its tool calls
        self._load = load or (lambda path: load_config(path, home=cfg.home, state_dir=cfg.state_dir))
        self._clock = clock or _time.time
        self.seen = _stamp(cfg.path)
        self.loaded_at = self._clock()
        self.error = ""
        self.failing_since = None
        self.record = record  # sampan connect writes what it last read (connect status / doctor compare it)
        if record:
            self._write()

    def maybe(self):
        """True when new values were put in place."""
        with self._mutex:
            return self._maybe()

    def _maybe(self):
        st = _stamp(self.cfg.path)
        if st is None or st == self.seen or st == getattr(self, "_failed", None):
            return False  # unchanged, or the same file that could not be read last time
        if self._clock() - st[0] / 1e9 < SETTLE_S:
            return False
        try:
            new = self._load(self.cfg.path)
            if not new.all_profiles:
                raise ConfigError("新的設定檔裡沒有任何 profile")
        except Exception as e:  # noqa: BLE001  ConfigError, OSError, a half-written file…: the old values stand
            self.error = f"{type(e).__name__}: {e}"
            if self.failing_since is None:
                self.failing_since = self._clock()
            self._failed = st
            if self.record:
                self._write()
            return False
        for name in RELOADED:
            object.__setattr__(self.cfg, name, getattr(new, name))
        self.seen, self.loaded_at, self.error, self.failing_since = st, self._clock(), "", None
        if self.record:
            self._write()
        return True

    def _write(self):
        import json

        from .fsutil import PRIVATE_FILE, atomic_write
        data = {"loaded_mtime_ns": self.seen[0] if self.seen else None, "loaded_at": self.loaded_at,
                "error": self.error, "failing_since": self.failing_since}
        try:
            atomic_write(Path(self.cfg.state_dir) / RELOAD_STATE, json.dumps(data) + "\n", mode=PRIVATE_FILE)
        except OSError:
            pass


def _stamp(path):
    try:
        st = Path(path).stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def reload_lag(cfg, now):
    """What connect status and doctor say about sampan connect's copy of config.toml: None (fine, or no record), or
    (level, text). A change it has not taken for 2 minutes, or 10 minutes of failing reads, is a warning."""
    import json
    try:
        data = json.loads((Path(cfg.state_dir) / RELOAD_STATE).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    failing = data.get("failing_since")
    if isinstance(failing, (int, float)) and now - failing > 600:
        return ("warn", f"sampan connect 讀不進新的 config.toml 已超過 10 分鐘（{data.get('error') or '?'}），還在用舊設定")
    st = _stamp(cfg.path)
    loaded = data.get("loaded_mtime_ns")
    if st is not None and isinstance(loaded, int) and st[0] > loaded and now - st[0] / 1e9 > 120:
        return ("warn", "config.toml 改過，sampan connect 超過 2 分鐘還沒讀到新的設定")
    return None
