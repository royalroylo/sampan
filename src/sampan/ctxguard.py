"""Before a message is sent: how big is the target's context, and is it over the limit (0.39 A2).

Stage 1 holds the limit lookup; the judgement and the notices come in later stages."""
import re
from dataclasses import dataclass

from . import ctxcheck, ctxstore, tree
from .status import State


def limit_for(cfg, entries, row):
    """(limit, source) for a registry row: its own limit in ctx.json, else its role label looked up in [ctx.roles], else
    [ctx] limit. source: "session", "role:<label>" or "default". entries: ctxstore.entries(state_dir) (read at every
    check, so a running MCP server sees a changed file)."""
    e = entries.get(getattr(row, "id", "") or "") or {}
    limit = e.get("limit")
    if isinstance(limit, int) and not isinstance(limit, bool) and ctxstore.LIMIT_MIN <= limit <= ctxstore.LIMIT_MAX:
        return limit, "session"
    role = e.get("role")
    if isinstance(role, str) and role:
        v = dict(cfg.ctx.roles).get(role)
        if v is not None:
            return v, f"role:{role}"
    return cfg.ctx.limit, "default"


# ---------- the judgement (stage 3) ----------
WARN_KEY = "ctx_warn"  # dispatch extra of a send that went out over the limit: {"tokens", "limit", "source"}
WARN_TEXT = "⚠ 對方 {name} 的 context 約 {need}k，超過 {limit}k（{why}）：照送。建議先請對方 /compact，或先找上游"
BLOCK_TEXT = "對方 {name} 的 context 約 {need}k，超過 {limit}k（{why}）：先沒送。請找上游，或等對方 /compact 後再送"
REMOTE_BLOCK_TEXT = "對方 context 約 {need}k，超過 {limit}k：請找上游或等對方 /compact"  # at most 100 chars (connect cuts it there)
_FREE_RAW = re.compile(r"^/(clear|compact)(\s|$)")


@dataclass(frozen=True)
class Verdict:
    action: str  # "ok", "warn" or "block"
    tokens: int | None = None
    limit: int | None = None
    source: str = ""
    name: str = ""

    def warn_extra(self):
        return {"tokens": self.tokens, "limit": self.limit, "source": self.source}

    def text(self):
        """The sentence for the sender (warn: sent anyway; block: not sent)."""
        why = {"session": "這個 session 自己的門檻", "default": "[ctx] limit"}.get(self.source) or f"標籤 {self.source.split(':', 1)[-1]}"
        fmt = WARN_TEXT if self.action == "warn" else BLOCK_TEXT
        return fmt.format(name=self.name, need=ctxcheck.need_k(self.tokens), limit=ctxcheck._k(self.limit), why=why)

    def remote_text(self):
        return REMOTE_BLOCK_TEXT.format(need=ctxcheck.need_k(self.tokens), limit=ctxcheck._k(self.limit))


OK = Verdict("ok")


def _from_child_to_confirmed_parent(cfg, sender_id, target_id):
    """Rule 7: the target is the sender's own confirmed (effective) parent. A tree that cannot be read counts as no tree."""
    if not sender_id or not target_id:
        return False
    try:
        return tree.effective_parent(tree.load(cfg.state_dir), sender_id) == target_id
    except tree.TreeError:
        return False


def judge(cfg, kind, row, *, sender_id="", raw_text=None, tokens_fn=None):
    """Is a send to row (a StatusRow) over the target's context limit? kind: send.caller_kind of the sender ("terminal"
    is never checked; a remote sender is never "terminal"). Rules in order: Codex target; terminal sender; raw
    /clear and /compact; target not running; size unknown; under the limit; the sender's own confirmed parent (warn
    only); [ctx] mode. Never raises: a check that cannot run lets the send through."""
    try:
        if row is None or row.agent != "claude" or kind == "terminal":
            return OK
        if raw_text is not None and _FREE_RAW.match(raw_text.strip()):
            return OK
        if row.state != State.RUNNING:
            return OK  # a stopped target is ctxcheck.restore_problem's
        tokens = (tokens_fn or ctxcheck.context_tokens)(cfg, row.agent, row.profile, row.sid)
        if tokens is None:
            return OK
        limit, source = limit_for(cfg, ctxstore.entries(cfg.state_dir), row)
        if tokens <= limit:
            return OK
        name = getattr(row, "name", "") or getattr(row, "tmux", "")
        if cfg.ctx.mode == "warn" or _from_child_to_confirmed_parent(cfg, sender_id, row.id):
            return Verdict("warn", tokens, limit, source, name)
        return Verdict("block", tokens, limit, source, name)
    except Exception:  # noqa: BLE001  a broken check must never stop a send
        return OK


def warning_of(d):
    """The warning sentence recorded on a dispatch that went out over the limit (extra[WARN_KEY]), or "" when it has none."""
    w = d.extra.get(WARN_KEY) if isinstance(getattr(d, "extra", None), dict) else None
    if not isinstance(w, dict) or not isinstance(w.get("tokens"), int) or not isinstance(w.get("limit"), int):
        return ""
    return Verdict("warn", w["tokens"], w["limit"], str(w.get("source") or ""), d.to_name).text()
