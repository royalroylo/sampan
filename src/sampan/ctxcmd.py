"""`sampan ctx role | limit | show` (0.39). role and limit change what a send checks, so they are for a person at a
terminal (person.ACTION_TABLE keeps an agent out, as `sampan wake on`); show only reads."""
import re

from . import actionlog, ctxguard, ctxstore
from .registry import RegistryError, load_rows
from .send import _find_session

USAGE = "sampan ctx role <session> <標籤|--clear> | limit <session> <數字|--clear> | show [session]"
LABEL = re.compile(r"^[a-z0-9_-]{1,20}$")
SOURCE_TEXT = {"session": "這個 session 自己的", "default": "[ctx] limit"}


def parse_limit(text):
    """tokens from "300000" or "300k"; None when it is not a number in range."""
    m = re.fullmatch(r"(\d+)(k?)", text.strip().lower())
    if not m:
        return None
    n = int(m.group(1)) * (1000 if m.group(2) else 1)
    return n if ctxstore.LIMIT_MIN <= n <= ctxstore.LIMIT_MAX else None


def cmd_ctx(cfg, run, out, action, args, *, clear=False):
    """Exit codes: 0 done / shown, 2 a wrong command line or nothing changed."""
    if action == "show":
        if len(args) > 1 or clear:
            out(f"❌ 用法：{USAGE}")
            return 2
        return _show(cfg, out, args[0] if args else None)
    if action not in ("role", "limit") or not args or (clear and len(args) != 1) or (not clear and len(args) != 2):
        out(f"❌ 用法：{USAGE}")
        return 2
    reg = _find_session(cfg, args[0])
    if isinstance(reg, str):
        out(f"❌ {reg}")
        return 2
    if not reg.id:
        out(f"❌ {reg.tmux} 在登記表裡還沒有 id（先 sampan save）")
        return 2
    value = None
    if not clear:
        if action == "role":
            value = args[1]
            if not LABEL.fullmatch(value):
                out("❌ 標籤要是 1 到 20 個小寫英數、- 或 _")
                return 2
        else:
            value = parse_limit(args[1])
            if value is None:
                out(f"❌ 門檻要是 {ctxstore.LIMIT_MIN} 到 {ctxstore.LIMIT_MAX} 的整數（tokens），可寫 300k")
                return 2
    try:
        ctxstore.set_field(cfg.state_dir, reg.id, action, value)
    except ctxstore.CtxError as e:
        out(f"❌ {e}；什麼都沒改")
        return 2
    what = "清掉" if clear else f"設成 {value}"
    actionlog.append(cfg, "ctx", [f"ctx {action} {reg.tmux}#{reg.id[:8]} {what}"])
    out(f"已把 {reg.tmux} 的 {'標籤' if action == 'role' else '門檻'}{what}")
    if action == "role" and not clear and value not in dict(cfg.ctx.roles):
        out(f"⚠ [ctx.roles] 沒有 {value}：它會用 [ctx] limit（{cfg.ctx.limit}）")
    return 0


def _show(cfg, out, name):
    try:
        rows = [r for r in load_rows(cfg.registry_path, codex_profile=cfg.codex.profile) if r.state != "retired"]
    except RegistryError as e:
        out(f"❌ {e}")
        return 2
    if name is not None:
        reg = _find_session(cfg, name)
        if isinstance(reg, str):
            out(f"❌ {reg}")
            return 2
        rows = [r for r in rows if r.id == reg.id]
    ents = ctxstore.entries(cfg.state_dir)
    out(f"[ctx] mode {cfg.ctx.mode}，一般門檻 {cfg.ctx.limit}，標籤 " + (", ".join(f"{k}={v}" for k, v in cfg.ctx.roles) or "（無）"))
    for r in sorted(rows, key=lambda r: r.tmux):
        limit, source = ctxguard.limit_for(cfg, ents, r)
        label = SOURCE_TEXT.get(source) or f"標籤 {source.split(':', 1)[1]}"
        out(f"{r.tmux}  {limit}（{label}）" + ("" if r.agent == "claude" else "  ※Codex 不檢查"))
    return 0
