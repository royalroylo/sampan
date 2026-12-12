"""Info card: per-row data (gather_cards), card contents (card_lines, restore_card, adopt_card, preview_header) and the style decisions. Pure data, never touches curses."""
from .. import claude_state, codex_state, tree
from .. import folders as F
from ..adopt import GUESSED, _ago, _short
from ..registry import RegistryError, load_rows
from ..restart import BUSY
from ..status import State, _fmt_time, _fmt_tokens, display_transcript
from ..tmux import TMUX, Tmux
from .state import show_state
from .text import pad


class Wrap(str):
    """A line of the info card that wraps (at most QUOTE_LINES lines, ending with … if it does not fit); other lines are truncated when they do not fit."""


def _label(name, value):
    return f"{pad(name, 9)}{value}"


class Keys(Wrap):
    """The "keys available for this row" line of the info card (used for colouring)."""


class StateLine(str):
    """The "state" line of the info card; it carries the State so colouring need not parse the display text."""

    def __new__(cls, text, state):
        line = super().__new__(cls, text)
        line.state = state
        return line


_STATE_STYLE = {
    State.RUNNING: "ok",
    State.STOPPED: "muted", State.RETIRED: "muted", State.NO_AGENT: "muted",
    State.AWAIT_TRUST: "warn", State.UNREGISTERED: "warn",
    State.AGENT_MISMATCH: "err", State.PROFILE_MISMATCH: "err", State.MULTI: "err", State.UNKNOWN: "err",
}


PARKED_RUNNING = "retired_running"  # a StateLine's state for a retired session that still runs: shown in warning colour
_STATE_STYLE[PARKED_RUNNING] = "warn"


def card_state(row):
    """The state text of a card (without the agent's activity) and the key state_style colours it by."""
    if row.state is State.RETIRED and row.anomaly:
        return f"retired・{row.anomaly}", PARKED_RUNNING
    if row.state is State.RETIRED and row.live == "running":
        return "retired・執行中", PARKED_RUNNING  # parked on purpose but still up: not a state to leave it in
    return show_state(row), row.state


def state_style(state):
    """Colour of the state text: running green; stopped / retired / no agent grey; waiting for trust yellow; mismatch or several agents red."""
    return _STATE_STYLE.get(state, "")


def agent_style(status):
    """claude/codex status: idle green, busy/working/shell yellow, waiting magenta (waiting for you), error red, others grey."""
    return {"idle": "ok", "busy": "warn", "working": "warn", "shell": "warn", "waiting": "attn", "error": "err"}.get(status, "muted")


def message_style(line):
    s = line.lstrip()
    for prefix, style in (("✔", "ok"), ("·", "ok"), ("⚠", "warn"), ("⌛", "warn"), ("⏸", "warn"), ("❌", "err"),
                          ("▶", "info"), ("…", "muted"), ("↷", "muted")):
        if s.startswith(prefix):
            return style
    return ""


_QUOTES = {}  # transcript path → ((mtime_ns, size), quote): read again only when the file changed


def _claude_quote(path):
    try:
        st = path.stat()
    except OSError:
        return ""
    stamp = (st.st_mtime_ns, st.st_size)
    hit = _QUOTES.get(path)
    if hit is not None and hit[0] == stamp:
        return hit[1]
    text = claude_state.last_user_text(path)
    if len(_QUOTES) >= 1024:
        _QUOTES.clear()
    _QUOTES[path] = (stamp, text)
    return text


def _quote_of(cfg, agent, profile, sid):
    """The last user message of the conversation (whitespace collapsed to one space); "" when unreadable."""
    if not sid:
        return ""
    try:
        if agent == "codex":
            path = codex_state.find_rollout(cfg.codex.home, sid)
            text = codex_state.last_user_text(path) if path is not None else ""
        elif agent == "claude":
            path = display_transcript(cfg.profiles.values(), sid, prefer=profile)
            text = _claude_quote(path) if path is not None else ""
        else:
            text = ""
    except OSError:
        text = ""
    return " ".join(text.split())[:300]


def gather_cards(cfg, run, rows):
    """Data each info card needs that status_rows lacks: {name: {cwd, windows, panes, quote}}. Read once each time the list is refreshed."""
    try:
        reg = {r.tmux: r for r in load_rows(cfg.registry_path, codex_profile=cfg.codex.profile)}
    except RegistryError:
        reg = {}
    panes = Tmux(run).panes() or []  # unreadable: treated as no panes, the info card merely lacks the tmux line; state and keys are handled by status_rows' "cannot tell" ("無法判斷")
    r = run([*TMUX, "list-windows", "-a", "-F", "#{session_name}"])
    windows = r.stdout.split("\n") if r.returncode == 0 else []
    view = tree.view(cfg, reg.values())  # a config with a [tree] section only: then the card says owner and parent
    cards = {}
    for row in rows:
        name = row.name
        mine = [p for p in panes if p.session == name]
        cwd = reg[name].cwd if name in reg else (mine[0].path if mine else "")
        cards[name] = {"cwd": cwd, "windows": windows.count(name), "panes": len(mine),
                       "quote": _quote_of(cfg, row.agent, row.profile, row.sid)}
        if view is not None and name in reg:
            owner, source = view.owner(reg[name].id)
            cards[name]["tree"] = {"owner": owner, "owner_from": source, "parent": view.parent(reg[name].id)[0]}
            if view.error or view.newer:  # the owner and parent above are then only what the config says
                cards[name]["tree_notice"] = f"讀不到上下級設定：{view.error}" if view.error else tree.NEWER_NOTICE
    return cards


def row_keys(row, info):
    """The keys available for this row (last line of the info card)."""
    state, live = row.state, (info or {}).get("panes", 0) > 0
    if state is State.RETIRED:
        keys = (["Enter 接上"] if live else []) + (["r 停掉"] if row.live == "running" else []) + ["a activate", "X 移除"]
    elif state is State.STOPPED:
        keys = ["Enter 接回", "S 背景接回"] + (["P 換 profile"] if row.agent == "claude" else []) + ["e 改名", "L 別名", "r retire", "X 移除"]
    elif state is State.RUNNING:
        keys = ["Enter 接上", "s 停掉", "S 重開", "m 搬"] + (["P 換 profile"] if row.agent == "claude" else []) + ["e 改名", "L 別名", "r retire"]
    else:
        keys = ["Enter 接上"] if live else []
    return "　".join(keys)


FOLDER_KEYS = "Enter 收合／展開　g 包成資料夾　f 搬　e 改名　X 刪除資料夾　s 停全部　S 重開全部　n 在這裡開新的"


def folder_card(item, rows, tree):
    """The card of a folder row (ui.tree.FolderItem): its path, how many sessions are under it (every level, collapsed
    or not) and in which state, and the folder keys. No preview."""
    inside = F.sessions_under(tree, item.path) if tree is not None else set()
    under = [r for r in rows if r.name in inside]

    def count(state):
        return sum(r.state is state for r in under)
    busy = sum(r.agent_status in BUSY for r in under)
    return [item.path, "─" * 200, f"session 數 {len(under)}",
            f"執行中 {count(State.RUNNING)}　已停止 {count(State.STOPPED)}　retired {count(State.RETIRED)}　忙 {busy}",
            "", Keys(FOLDER_KEYS)]


def _activity_line(last, now):
    return _label("最後活動", f"{_fmt_time(last)}（{_ago(last, now)}）")


def name_with_alias(row):
    """"name · alias" when the row has an alias that differs from its name, else the name."""
    return f"{row.name} · {row.alias}" if row.alias and row.alias != row.name else row.name


def card_lines(cfg, row, info, now):
    info = info or {}
    state, style_key = card_state(row)
    if row.agent_status not in ("-", "", None):
        state += f"（{row.agent_status}）"
    lines = [name_with_alias(row), "─" * 200, StateLine(_label("狀態", state), style_key)]
    if row.agent == "codex":
        lines.append(_label("agent", "codex"))
    elif row.agent not in ("-", ""):
        lines.append(_label("agent", f"{row.agent} ・ {row.profile or '-'}"))
    if row.model:
        lines.append(_label("模型", row.model))
    if info.get("cwd"):
        lines.append(_label("目錄", _short(cfg, info["cwd"])))
    if info.get("tree"):
        t = info["tree"]
        lines.append(_label("負責人", f"{t['owner']}（{t['owner_from']}）" if t["owner"] else "-"))
        lines.append(_label("上級", t["parent"] or "-"))
        if info.get("tree_notice"):
            lines.append(_label("⚠", info["tree_notice"]))
    if row.sid:
        lines.append(_label("對話", row.sid[:8]))
    if row.last:
        lines.append(_activity_line(row.last, now))
    if row.tokens is not None:
        lines.append(_label("context", _fmt_tokens(row.tokens, row.context_window)))
    if info.get("panes"):
        lines.append(_label("tmux", f"{info.get('windows') or 1} 個視窗、{info['panes']} 個 pane"))
    if info.get("quote"):
        lines += ["", "最後一句話", Wrap(f"「{info['quote']}」")]
    keys = row_keys(row, info)
    if keys:
        lines += ["", Keys(keys)]
    return lines


def restore_card(cfg, c, now, quote=""):
    r = c.row
    lines = [r.tmux, "─" * 200, StateLine(_label("狀態", "已停止"), State.STOPPED),
             _label("agent", "codex" if r.agent == "codex" else f"{r.agent} ・ {r.profile or '-'}")]
    if getattr(r, "model", ""):
        lines.append(_label("模型", r.model))
    lines.append(_label("目錄", _short(cfg, r.cwd) if cfg is not None else r.cwd))
    lines.append(_label("對話", r.session_id[:8]))
    if c.last:
        lines.append(_activity_line(c.last, now))
    if c.tokens is not None:
        lines.append(_label("context", _fmt_tokens(c.tokens)))
    if quote:
        lines += ["", "最後一句話", Wrap(f"「{quote}」")]
    if c.skip:
        lines += ["", Wrap(f"↷ 不能接回：{c.skip}")]
    elif getattr(c, "why", ""):
        lines += ["", Wrap(f"[ ] {c.why}；要接回就按空白勾起來，再按 Enter")]
    return lines


def adopt_card(c):
    lines = [c.where, "─" * 200,
             _label("agent", "codex" if c.agent == "codex" else f"{c.agent} ・ {c.profile or '-'}"),
             _label("目錄", c.where)]
    if c.session_id:
        lines.append(_label("對話", c.session_id[:8]))
    if c.last:
        lines.append(_label("最後活動", f"{_fmt_time(c.last)}（{c.ago}）"))
    if c.quote:
        lines += ["", "最後一句話", Wrap(c.quote)]
    if c.skip:
        lines += ["", Wrap(f"↷ 不能接手：{c.skip}")]
    elif c.guessed:
        lines += ["", Wrap(f"? {GUESSED}")]
    return lines


def preview_header(cfg, row, info):
    """For a row with a tmux session: the right side holds only a compact header (state, agent, profile, context, directory, available keys), the rest goes to the preview."""
    info = info or {}
    state, style_key = card_state(row)
    if row.agent_status not in ("-", "", None):
        state += f"（{row.agent_status}）"
    parts = [state]
    if row.agent not in ("-", ""):
        parts.append(row.agent)
        if row.agent != "codex" and row.profile not in ("-", "", None):
            parts.append(row.profile)
    if row.tokens is not None:
        parts.append(f"context {_fmt_tokens(row.tokens, row.context_window)}")
    rest = "・".join(parts[1:])
    lines = [f"{row.name}（預覽）", "─" * 200,
             ((parts[0], state_style(style_key)), ("・" + rest if rest else "", ""))]
    if info.get("cwd"):
        lines.append(_short(cfg, info["cwd"]))
    keys = row_keys(row, info)
    if keys:
        lines.append(Keys(keys))
    return lines
