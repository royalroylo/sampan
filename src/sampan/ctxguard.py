"""Before a message is sent: how big is the target's context, and is it over the limit (0.39 A2).

Stage 1 holds the limit lookup; the judgement and the notices come in later stages."""
import re
from dataclasses import dataclass, replace

from . import actionlog, ctxalerts, ctxcheck, ctxstore, dispatch, heartbeat, procs, tree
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
    hint: str = ""  # who to turn to: the upstream session, or the owner when there is none (empty when the rows were not given)

    def warn_extra(self):
        return {"tokens": self.tokens, "limit": self.limit, "source": self.source, **({"hint": self.hint} if self.hint else {})}

    def text(self):
        """The sentence for the sender (warn: sent anyway; block: not sent)."""
        why = {"session": "這個 session 自己的門檻", "default": "[ctx] limit"}.get(self.source) or f"標籤 {self.source.split(':', 1)[-1]}"
        fmt = WARN_TEXT if self.action == "warn" else BLOCK_TEXT
        out = fmt.format(name=self.name, need=ctxcheck.need_k(self.tokens), limit=ctxcheck._k(self.limit), why=why)
        return f"{out}（{self.hint}）" if self.hint else out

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


def judge(cfg, kind, row, *, sender_id="", raw_text=None, tokens_fn=None, rows=None):
    """Is a send to row (a StatusRow) over the target's context limit? kind: send.caller_kind of the sender ("terminal"
    is never checked; a remote sender is never "terminal"). Rules in order: Codex target; terminal sender; raw
    /clear and /compact; target not running; size unknown; under the limit; the sender's own confirmed parent (warn
    only); [ctx] mode. rows (the status rows): given, a warn or block names who to turn to (the upstream, else the owner). Never raises: a check that cannot run lets the send through."""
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
        hint = _hint(cfg, rows, row, sender_id) if rows is not None else ""
        if cfg.ctx.mode == "warn" or _from_child_to_confirmed_parent(cfg, sender_id, row.id):
            return Verdict("warn", tokens, limit, source, name, hint)
        return Verdict("block", tokens, limit, source, name, hint)
    except Exception:  # noqa: BLE001  a broken check must never stop a send
        return OK


def warning_of(d):
    """The warning sentence recorded on a dispatch that went out over the limit (extra[WARN_KEY]), or "" when it has none."""
    w = d.extra.get(WARN_KEY) if isinstance(getattr(d, "extra", None), dict) else None
    if not isinstance(w, dict) or not isinstance(w.get("tokens"), int) or not isinstance(w.get("limit"), int):
        return ""
    return Verdict("warn", w["tokens"], w["limit"], str(w.get("source") or ""), d.to_name, str(w.get("hint") or "")[:100]).text()


# ---------- telling the upstream (stage 5) ----------
NOTIFY_TIMEOUT_MAX_S = 5  # a send must not wait longer than this for a person's notify command
ALERT_TEXT = "「{sender}」要送訊息給「{target}」，對象 context 約 {need}k（門檻 {limit}k），{what}"


@dataclass(frozen=True)
class Upstream:
    kind: str  # "session" (a running upstream session), "owner" (a person: its [notify.<owner>]) or "none"
    row: object = None
    owner: str = ""


@dataclass(frozen=True)
class Alert:
    upstream: Upstream
    sender: str
    sender_id: str
    target: str
    target_id: str
    tokens: int
    limit: int
    kind: str  # "warn" (sent anyway) or "block"

    def text(self):
        c = ctxalerts.clean_name
        return ALERT_TEXT.format(sender=c(self.sender), target=c(self.target), need=ctxcheck.need_k(self.tokens),
                                 limit=ctxcheck._k(self.limit), what="已擋下" if self.kind == "block" else "已照送")


def manager_of(row):
    """The channel manager of a session (P4): there is none yet."""
    return None


def upstream_for(cfg, rows, row, *, sender_id=""):
    """Who is told about a send to row: the nearest running session above it in the confirmed tree, else (a person) its
    owner, else nobody. A tree that cannot be read counts as no tree. rows: the status rows."""
    try:
        tr = tree.load(cfg.state_dir)
    except tree.TreeError:
        tr = tree.Tree()
    by_id = {r.id: r for r in rows if getattr(r, "id", "")}
    up, cur, seen = None, row.id, {row.id}
    while up is None:
        parent = tree.effective_parent(tr, cur)
        if not parent or parent in seen:
            break
        seen.add(parent)
        cand = by_id.get(parent)
        if cand is not None and cand.state == State.RUNNING:
            up = cand
        cur = parent
    manager = manager_of(row)
    if up is None and manager is not None:
        up = manager
    owner = tree.effective_owner(cfg, tr, up or row)[0] or tree.effective_owner(cfg, tr, row)[0]
    if up is not None:
        return Upstream("session", up, owner)
    return Upstream("owner" if owner else "none", None, owner)


def plan_alert(cfg, rows, row, verdict, *, sender, sender_id=""):
    """The Alert for a send that judge said warn or block, or None (nothing to tell, or the upstream is the sender)."""
    if verdict.action not in ("warn", "block") or row is None:
        return None
    up = upstream_for(cfg, rows, row, sender_id=sender_id)
    if up.kind == "session" and sender_id and up.row.id == sender_id:
        return None
    return Alert(up, sender, sender_id, getattr(row, "name", "") or getattr(row, "tmux", ""), row.id, verdict.tokens,
                 verdict.limit, verdict.action)


def _beat(cfg, row, now):
    """Does the upstream session have a live MCP heartbeat (it will take its inbox)? Read outside every lock."""
    try:
        conn = dispatch._open(cfg.state_dir, fresh_ok=False)
    except dispatch.DispatchError:
        return False
    if conn is None:
        return False
    try:
        return heartbeat.valid(conn, session_id=row.id, conversation=row.sid, now=now, local=True,
                               start_of=lambda pid: procs.start_time(pid)) is not None
    except Exception:  # noqa: BLE001
        return False
    finally:
        conn.close()


def deliver_alert(cfg, alert, now, *, known_ids=None, run_command=None):
    """Tell the upstream (no dispatch, no ring). A session with a live heartbeat: an entry in ctx-alerts.json, shown at
    its next inbox_take / list_sessions / dispatch_result. Otherwise a person whose [notify.<owner>] passed `notify test`
    and is not stale: its command (30 minutes apart per target and owner, at most 5 seconds). Otherwise nobody: unrouted
    (doctor shows it). Everything is logged after the locks are gone. Never raises."""
    log = []
    try:
        _deliver(cfg, alert, now, known_ids, run_command, log)
    except Exception as e:  # noqa: BLE001  telling the upstream must never stop a send
        log.append(f"通知上游失敗（{type(e).__name__}）")
    if log:
        actionlog.append(cfg, "ctx", log)


def _unrouted(cfg, alert, now, log, why):
    log.append(f"ctx 警告沒有人收到（{why}）：{alert.sender} → {alert.target}，約 {ctxcheck.need_k(alert.tokens)}k")
    try:
        log += _expired_lines(ctxalerts.add_unrouted(cfg.state_dir, alert.sender, alert.target, alert.tokens, alert.limit, alert.kind, now))
    except ctxalerts.Skipped as e:
        log.append(f"ctx 警告記不下來：{e}")


def _expired_lines(expired):
    return [f"ctx 提醒過期沒被看到：{e.get('sender')} → {e.get('target')}" for e in expired]


def _deliver(cfg, alert, now, known_ids, run_command, log):
    from . import notify  # lazy: notify -> treecmd -> send -> ctxguard
    up = alert.upstream
    if up.kind == "session" and _beat(cfg, up.row, now):
        try:
            log += _expired_lines(ctxalerts.add(cfg.state_dir, up.row.id, alert.sender, alert.target, alert.tokens, alert.limit,
                                                alert.kind, now, known_ids))
            return
        except ctxalerts.Skipped as e:
            log.append(f"ctx 提醒丟掉了（{e}）：{alert.sender} → {alert.target}")
            return
    ncfg = cfg.notify.get(up.owner) if up.owner else None
    record = notify.load(cfg.state_dir).get(up.owner) if ncfg is not None else None
    if (ncfg is None or ncfg.problems or not ncfg.command or not record or not notify.is_current(record, ncfg)
            or notify.stale(record, now)):
        return _unrouted(cfg, alert, now, log, "沒有上游 session 收得到，也沒有通過 notify test 的通知")
    if not ctxalerts.claim(cfg.state_dir, f"{alert.target_id}:{up.owner}", now):
        return  # told 30 minutes ago
    res = (run_command or notify.run_command)(replace(ncfg, timeout_s=min(ncfg.timeout_s, NOTIFY_TIMEOUT_MAX_S)), alert.text())
    if not res.ok:
        _unrouted(cfg, alert, now, log, "通知指令失敗或逾時")


def notify_upstream(cfg, rows, row, verdict, *, sender, sender_id="", now=None):
    """plan_alert and deliver_alert in one: call it after every transaction is closed. Never raises."""
    try:
        from .clock import now_dt
        rows = list(rows)
        alert = plan_alert(cfg, rows, row, verdict, sender=sender, sender_id=sender_id)
        if alert is not None:
            deliver_alert(cfg, alert, now or now_dt(), known_ids={r.id for r in rows if getattr(r, "id", "")} or None)
    except Exception:  # noqa: BLE001
        pass


def _hint(cfg, rows, row, sender_id):
    """"請找上游 X", or "沒有上游 session，請找 <owner>", or "" (nobody is known). Never raises."""
    try:
        up = upstream_for(cfg, list(rows), row, sender_id=sender_id)
        if up.kind == "session" and up.row.id != sender_id:
            return f"請找上游 {ctxalerts.clean_name(up.row.name)}"
        if up.owner:
            return f"沒有上游 session，請找 {ctxalerts.clean_name(up.owner)}"
    except Exception:  # noqa: BLE001
        pass
    return ""
