"""Before a message is sent: how big is the target's context, and is it over the limit (0.39 A2).

Stage 1 holds the limit lookup; the judgement and the notices come in later stages."""
from . import ctxstore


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
