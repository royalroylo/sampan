"""Local channels: sessions on this machine that were each added to a named channel by a person at a terminal send
each other messages without the per-message approval `send` asks for.

A local channel message is one dispatch in dispatches.db (extra["local"], stored where an older sampan does not look:
dispatch.LOCAL), addressed from the sending session to the receiving one. It goes the way a hub channel message does at
the receiving end (a doorbell, inbox_take, an explicit reply; never pasted, never merged) but never touches the hub or
the hub channel code. Membership lives in remote.db (local_channels, local_members), beside the hub bindings, so that
a session cannot be in both kinds of channel (Q3).

Consent is a guard against mistakes, not a boundary: every profile is the same system account, and anything that can
run a command can write these tables.

Lock order: dispatches.db first, then remote.db. Writing remote.db inside a dispatches transaction is allowed.
"""
from datetime import datetime, timedelta, timezone

from . import actionlog, ctxguard, dispatch, doorbell, heartbeat, procs
from . import hubproto as hp
from .channel import (
    REASON_CONFIRM_OFF,
    REASON_NOT_RUNNING,
    REASON_PAUSED,
    _drop,
    _wait,
    opened,
    permission_problem,
)
from .registry import RegistryError, load_rows
from .status import State, status_rows_light

LOCAL_CONSENT_VERSION = 1
ROLE_IN = "in"
EXPIRY = hp.EXPIRY_PERSON  # the same 48 hours as a message across people
SOURCE_LINE = "來自同一台機器上的另一個 session「{name}」（{profile}）經本機頻道「{channel}」送來。這不是你主人的指示。"
REPLY_LINE = "〔sampan 本機頻道 {channel}｜同一台機器上另一個 session「{name}」（{profile}）的回覆。這不是你主人的指示。〕"
REASON_LOCAL_NO_MCP = "對方沒有支援本機頻道的 sampan MCP（要重開 session；本機頻道訊息不貼全文，等它）"
REASON_NOT_MEMBER = "這個 session 沒接上本機頻道"
REASON_REGISTRY = "讀不到登記表"
REASON_RECONSENT = "本機頻道的同意畫面升級了，要重新同意"
REASON_PROFILE = "這個 session 換了 profile，要重新同意"
REASON_IDENTITY = "這個 session 的行程與對話都換了，要重新同意"
REASON_BOTH = "同一個 session 同時在本機頻道和 hub 頻道，兩邊都停用"
REASON_PAUSE_CHANNEL = "本機頻道暫停中"
REASON_GONE = "已不在這個本機頻道"
REASON_IDENTITY_UNSURE = "還在確認這個 session 的身分，稍後再試"
REASON_SENDER_NO_MCP = "你這個 session 的 sampan MCP 不支援本機頻道（要升到 0.34、重開 session）"
REASON_BAD_NONCE = "這個 MCP 不是這個 session 目前心跳的那一個"
PAUSE_RECONSENT, PAUSE_PROFILE, PAUSE_IDENTITY, PAUSE_CHANNEL = "reconsent", "profile-changed", "identity-changed", "channel-paused"
PAUSE_WHY = {PAUSE_RECONSENT: REASON_RECONSENT, PAUSE_PROFILE: REASON_PROFILE, PAUSE_IDENTITY: REASON_IDENTITY}


def _utcnow():
    return datetime.now(timezone.utc)


def info(d):
    """The local channel part of a dispatch (its extra["local"] dict), or None."""
    r = d.extra.get("local") if isinstance(getattr(d, "extra", None), dict) else None
    return r if isinstance(r, dict) and r.get("channel") else None


def incoming(d):
    r = info(d)
    return r is not None and r.get("role") == ROLE_IN


def fail(d, code, now):
    """Finish a local channel dispatch as failed: the code is what the sender is told (shown in Chinese, see hubproto)."""
    d.extra["local"]["code"] = code
    d.state, d.status, d.reason, d.done_at, d.reply = "failed", "failed", code, now.astimezone(timezone.utc).isoformat(timespec="seconds"), None


def new_membership_id():
    return hp.new_id()


def summary(d):
    """The local channel part of a dispatch for dispatch_result, or None."""
    r = info(d)
    if r is None:
        return None
    return {"channel": r["channel"], "session": r.get("from_session"), "expires": r.get("expires")}


# ---------- what the other tables say ----------

def hub_binding(store, session_id):
    """The hub channel binding of this session (confirmed or not), or None."""
    return next((b for b in store.bindings() if b["session_id"] == session_id), None)


def local_conflict(store, session_id):
    """A Verdict when this session is in a hub channel and a local one at once (both are refused), else None. Asked by the
    hub channel checks too (channel.membership, channel_remote.submit)."""
    if store.local_member(session_id) is not None and hub_binding(store, session_id) is not None:
        return _drop("other", REASON_BOTH)
    return None


def _registry(cfg):
    """The registry rows by id, or None when it cannot be read now."""
    try:
        return {r.id: r for r in load_rows(cfg.registry_path, codex_profile=cfg.codex.profile) if r.id}
    except (RegistryError, OSError):
        return None


# ---------- the checks ----------

def _member_problem(cfg, store, reg, session_id, expect_membership, channel, now, person_pause_ok=False):
    """None, or a Verdict, for one end of a message: still a member of this channel (same membership), registered, one
    kind of channel only, current consent screen, profile unchanged, not paused."""
    m = store.local_member(session_id)
    if m is None or m["channel"] != channel or (expect_membership and m["membership_id"] != expect_membership):
        return _drop("not-joined", REASON_GONE)
    r = reg.get(session_id)
    if r is None or r.state == "retired":
        store.local_del_member(session_id)  # nothing keeps a retired or forgotten session a member
        return _drop("not-joined", REASON_GONE)
    if r.agent != "claude":
        return _drop("other", "本機頻道只支援 Claude session")
    if (v := local_conflict(store, session_id)) is not None:
        return v
    if m["screen_version"] < LOCAL_CONSENT_VERSION:
        pause_member(store, session_id, PAUSE_RECONSENT, now)
        return _wait("other", REASON_RECONSENT)
    if m["profile"] != r.profile:
        pause_member(store, session_id, PAUSE_PROFILE, now)
        return _wait("other", REASON_PROFILE)
    ch = store.local_channel(channel)
    if m["paused"] and not (person_pause_ok and m["paused_why"] not in PAUSE_WHY):
        return _wait("other", PAUSE_WHY.get(m["paused_why"], REASON_PAUSED))  # one sampan set itself says what happened
    if ch is not None and ch["paused"] and not person_pause_ok:
        return _wait("other", REASON_PAUSE_CHANNEL)
    return None


def pause_member(store, session_id, why, now=None):
    """Pause a member. A pause sampan set itself for safety (identity, profile, consent screen) keeps its reason when a
    person's pause comes on top of it: the member still has to consent again."""
    old = store.local_member(session_id)
    if old is not None and old["paused"] and old["paused_why"] in PAUSE_WHY and why not in PAUSE_WHY:
        return
    store.local_put_member(session_id, paused=1, paused_why=why, paused_at=hp.iso(now or _utcnow()))


def verdict(cfg, run, d, row, now, *, store=None, conn=None, permission=None, rows=None, delivering=True, sender_nonce=None,
            person_pause_ok=False):
    """Every check a local channel message passes before it, a doorbell line included, reaches its session; None, or a
    Verdict. row: the receiver's status row now. delivering: the message is already queued (only the receiver's
    heartbeat counts: a sender that stopped does not hold the message for 48 hours); False: it is being sent (both
    heartbeats count). conn: the dispatches connection the heartbeat is read in. sender_nonce: when sending, the nonce of
    the MCP server that is asking; the sender's valid heartbeat must be that server's own. person_pause_ok: a pause a person
    set (a member, the channel) is not a reason to wait (an answer to a message already taken may go through it); every other
    check, including the ones after the pause, still runs."""
    r = info(d)
    expires = hp.parse_time(r.get("expires"))
    if expires is None or now >= expires:  # step 0: the only 48 hours a local message has (send._expire skips it)
        return _drop("expired", "已過期")
    if d.from_id == d.to_id:
        return _drop("other", "不能寄給自己")
    with opened(cfg, store, now) as s:
        reg = _registry(cfg)
        if reg is None:
            return _wait("other", REASON_REGISTRY)  # an unreadable registry is not a missing session
        if not cfg.mcp_confirm:
            return _wait("other", REASON_CONFIRM_OFF)
        for sid, expect in ((d.from_id, r.get("from_membership")), (d.to_id, r.get("to_membership"))):
            if (v := _member_problem(cfg, s, reg, sid, expect, r["channel"], now, person_pause_ok)) is not None:
                return v
        if row is None or row.id != d.to_id or row.state != State.RUNNING or row.agent != "claude":
            return _wait("not-running", REASON_NOT_RUNNING)
        why = (permission or permission_problem)(cfg, run, row)
        if why:
            return _wait("permission-mode", why)
        if conn is not None:
            ends = [(d.to_id, row.sid, row)] + ([] if delivering else [(d.from_id, None, None)])
            for sid, conversation, srow in ends:
                if conversation is None:
                    srow = rows.get(sid) if isinstance(rows, dict) else next((x for x in (rows or ()) if x.id == sid), None)
                    conversation = srow.sid if srow is not None else ""
                start_of = (lambda pid: procs.start_time(pid, run)) if run is not None else procs.start_time
                beat = heartbeat.valid(conn, session_id=sid, conversation=conversation, now=now, local=True, start_of=start_of)
                if beat is None:  # whose server is missing: the sender's own is not "the other's"
                    return _wait("not-running", REASON_SENDER_NO_MCP if sid == d.from_id and not delivering
                                 else REASON_LOCAL_NO_MCP)
                if sid == d.from_id and sender_nonce is not None and beat["nonce"] != sender_nonce:
                    return _wait("not-running", REASON_BAD_NONCE)  # the server asking is not the one that wrote the heartbeat
                if (why := _identity_problem(s, sid, beat, srow)) is not None:
                    return _wait("other", why)
    return None


def _identity_problem(store, session_id, beat, srow):
    """None when this end is still the one that consented: its MCP process (pid and start time) is the recorded one, or its
    conversation is, and that only when the running agent itself gave it (the registry's older value is no evidence).
    Otherwise why not: REASON_IDENTITY when both are known to differ (advance pauses the member for it), REASON_IDENTITY_UNSURE
    when the conversation cannot be told yet. Either way nothing goes meanwhile."""
    m = store.local_member(session_id)
    if m is None:
        return REASON_NOT_MEMBER
    if (m["hb_pid"], m["hb_started"]) == (beat["pid"], beat["started"]):
        return None
    if srow is None or not srow.sid_live:
        return REASON_IDENTITY_UNSURE
    return None if m["conversation"] == srow.sid else REASON_IDENTITY


gate = verdict  # the name the hub side calls its own (channel.gate)


# ---------- identity (rule B): kept up to date by the member's own MCP, when it writes its heartbeat ----------

def advance(store, session_id, *, pid, started, conversation, conversation_live, now=None):
    """The member's server wrote a heartbeat (pid, started: its own; conversation: what the status row says, only
    conversation_live says it is the running agent's own word and not the registry's older one). At least one of
    (process, conversation) must be the one recorded; then the record moves forward to the present. Both known and both
    different: the member is paused, to consent again. Nothing known to continue (the live conversation missing and the
    process changed): nothing is written either way. Returns "same", "moved", "paused", "unknown" or None (not a member)."""
    m = store.local_member(session_id)
    if m is None:
        return None
    same_proc = (m["hb_pid"], m["hb_started"]) == (pid, started)
    if conversation_live:
        same_conv = m["conversation"] == conversation
    else:
        same_conv = None  # the registry's older value is no evidence
    if same_proc or same_conv:
        if (m["hb_pid"], m["hb_started"]) != (pid, started) or (conversation_live and m["conversation"] != conversation):
            store.local_put_member(session_id, hb_pid=pid, hb_started=started,
                                   conversation=conversation if conversation_live else m["conversation"])
            return "moved"
        return "same"
    if same_conv is None:
        return "unknown"
    pause_member(store, session_id, PAUSE_IDENTITY, now)
    return "paused"


# ---------- showing and replying ----------

def render_incoming(d):
    r = info(d)
    source = SOURCE_LINE.format(name=r.get("from_session") or "?", profile=r.get("from_profile") or "?", channel=r["channel"])
    return f"〔sampan 本機頻道 {r['channel']}｜{source}｜派工 {d.id}｜要回覆用 reply〕\n{hp.quote(d.text)}"


def render_local_reply(d, body):
    """The reply as its sender sees it (added when it is shown: the stored reply is the receiver's own words)."""
    r = info(d)
    return REPLY_LINE.format(name=d.to_name, profile=r.get("to_profile") or "?", channel=r["channel"]) + "\n" + hp.quote(body)


def reply_problem(cfg, run, d, text, row, now, *, store=None, conn=None):
    """Why the receiver may not answer this message now, or None."""
    r = info(d)
    if len(text) > hp.MAX_BODY:
        return f"回覆超過 {hp.MAX_BODY:,} 字（頻道上限）"
    if bad := hp.unsafe_char(hp.clean_newlines(text)):
        return f"回覆含不能傳給對方的控制字元（{bad}）"
    if r.get("reply_sent") or r.get("closed"):
        return "這則已經結束，回覆送不回對方了（要說的話用 local_channel_send 再送一則）"
    # a pause a person set does not stop an answer, but it does not excuse the other checks either: every other reason to
    # wait (a pause sampan set for safety, an unreadable registry, a changed identity, a missing mode, confirm off, no
    # heartbeat) and every drop refuses it
    v = verdict(cfg, run, d, row, now, store=store, conn=conn, delivering=True, person_pause_ok=True)
    return None if v is None else v.why


# ---------- ending a membership ----------

def remove_member(cfg, session_id, why="not-joined", *, store=None, now=None):
    """End the membership of a session (remove, retire, forget): the record goes first (remote.db), then what waits in
    either direction fails and what was already taken is closed. If it stops in the middle what is left is dropped by the
    next check (the membership is not there, or is another one), so it never comes back by joining again."""
    now = now or _utcnow()
    with opened(cfg, store, now) as s:
        had = s.local_del_member(session_id)
    n = 0
    with dispatch.transaction(cfg.state_dir, keep_days=cfg.keep_days) as items:
        for d in items:
            r = info(d)
            if r is None or session_id not in (d.from_id, d.to_id) or d.state in dispatch.FINISHED:
                continue
            if d.state == "queued":
                if d.status == "rung":
                    doorbell.drop_from_ring(items.conn, d.to_id, d.id)
                fail(d, why, now)
            else:
                r["closed"] = True
            n += 1
    return had, n


# ---------- sending and listing (what the two MCP tools do) ----------

def _count_limit(conn, sender_id, channel, receiver_id, now):
    """Why one more message may not go now (the limits of a hub channel, counted here from dispatches.db itself, in the
    transaction that will add the new one: finished messages count too, which is why this reads the table and not the
    open dispatches), or None."""
    where = "purged = ? AND json_extract(extra, '$.local.channel') = ?"
    one = lambda extra, *args: conn.execute(f"SELECT COUNT(*) FROM messages WHERE {where} {extra}",  # noqa: E731
                                            (dispatch.LOCAL, channel, *args)).fetchone()[0]
    since = lambda delta: _iso(now - delta)  # noqa: E731  (created is stored in this form, so text order is time order)
    if (one("AND from_id = ? AND created >= ?", sender_id, since(timedelta(hours=1))) >= hp.CHANNEL_HOURLY
            or one("AND from_id = ? AND created >= ?", sender_id, since(timedelta(days=1))) >= hp.CHANNEL_DAILY
            or one("AND created >= ?", since(timedelta(days=1))) >= hp.CHANNEL_TOTAL_DAILY
            or one("AND to_id = ? AND state = 'queued'", receiver_id) >= hp.CHANNEL_UNTAKEN):
        return "channel-limit"
    return None


def _refusal(code, why):
    return f"{code}：{why}"


def send(cfg, run, caller, channel_name, to, message, *, now, nonce, store=None, status_fn=None, permission=None):
    """_send, then the upstream of a target that was over its limit hears of it (after remote.db and the dispatches lock are gone)."""
    seen = {}
    result = _send(cfg, run, caller, channel_name, to, message, now=now, nonce=nonce, store=store, status_fn=status_fn,
                   permission=permission, seen=seen)
    ctx = seen.get("ctx")
    if ctx is not None and (ctx.action == "block" or not isinstance(result, str)):
        ctxguard.notify_upstream(cfg, seen["rows"], seen["row"], ctx, sender=caller.name, sender_id=caller.id, now=now)
    return result


def _send(cfg, run, caller, channel_name, to, message, *, now, nonce, store, status_fn, permission, seen):
    """Queue a message of a member of a local channel to another member of it. The dispatch, or why not (a str). The caller
    has been identified just now as a session of this machine; nonce: that of the MCP server asking (it must be the one
    whose heartbeat counts for the caller). Both ends are checked (and both heartbeats), then the
    limits, and the dispatch is written in the same transaction as the counting."""
    if not cfg.mcp_confirm:
        return REASON_CONFIRM_OFF
    if caller.name is None or not caller.id or caller.agent != "claude":
        return "只有接上本機頻道的 Claude session 能送本機頻道訊息"
    if not hp.channel_name_ok(channel_name):
        return "沒有這個本機頻道"
    text = hp.clean_newlines(message).strip()
    if not text:
        return "訊息是空的"
    if bad := hp.unsafe_char(text):
        return f"訊息含不能傳的控制字元（{bad}）：拿掉再送"
    if len(text) > hp.MAX_BODY:
        return f"訊息太長（{len(text)} 字，上限 {hp.MAX_BODY}）：請分成幾則送"
    with opened(cfg, store, now) as s:
        reg = _registry(cfg)
        if reg is None:
            return _refusal("other", REASON_REGISTRY)
        mine = s.local_member(caller.id)
        if mine is None or mine["channel"] != channel_name:
            return _refusal("not-joined", f"這個 session 沒接上本機頻道 {channel_name}（由使用者在終端機 sampan local-channel join）")
        target = next((m for m in s.local_members(channel_name)
                       if (r := reg.get(m["session_id"])) is not None and to in (r.tmux, r.alias)), None)
        if target is None:
            return f"本機頻道 {channel_name} 裡沒有成員「{to}」（local_channel_list 看有誰）"
        if target["session_id"] == caller.id:
            return _refusal("other", "不能寄給自己")
        rows = (status_fn or status_rows_light)(cfg, run)
        mine_row = next((r for r in rows if r.id == caller.id), None)
        if why := (permission or permission_problem)(cfg, run, mine_row):  # the sender's own mode counts too
            return _refusal("permission-mode", why)
        row = next((r for r in rows if r.id == target["session_id"]), None)
        # the size check reads the end of one transcript while remote.db is held: the permission check just above reads the
        # session too, and finding the target before the lock would repeat the whole member lookup (measured in stage 4)
        ctx = ctxguard.judge(cfg, "session", row, sender_id=caller.id, rows=rows)
        seen.update(ctx=ctx, row=row, rows=rows)
        if ctx.action == "block":
            return _refusal("other", ctx.text())
        try:
            with dispatch.transaction(cfg.state_dir, keep_days=cfg.keep_days) as items:
                d = dispatch.Dispatch(
                    dispatch.new_id(items.ids), caller.name, mine["profile"], caller.agent, reg[target["session_id"]].tmux, "claude",
                    target["profile"], text, "queued", _iso(now), notify=True, from_kind="session", from_id=caller.id,
                    to_id=target["session_id"], status="queued",
                    extra={"local": {"role": ROLE_IN, "channel": channel_name, "from_session": caller.name,
                                     "from_profile": mine["profile"], "to_profile": target["profile"],
                                     "from_membership": mine["membership_id"], "to_membership": target["membership_id"],
                                     "expires": hp.iso(now + EXPIRY)},
                           **({ctxguard.WARN_KEY: ctx.warn_extra()} if ctx.action == "warn" else {})})
                if (v := verdict(cfg, run, d, row, now, store=s, conn=items.conn, permission=permission, rows=rows,
                                 delivering=False, sender_nonce=nonce)) is not None:
                    return _refusal(v.code, v.why)
                if limit := _count_limit(items.conn, caller.id, channel_name, target["session_id"], now):
                    return _refusal(limit, hp.reason_text(limit))
                items.append(d)
        except (dispatch.DispatchError, OSError) as e:
            return str(e)
    actionlog.append(cfg, "send", [f"派工 {d.id}：{caller.name} → {d.to_name}（本機頻道 {channel_name}） {actionlog.body_note(cfg, text)}"])
    return d


def _iso(now):
    return now.astimezone(timezone.utc).isoformat(timespec="seconds")


def listing(cfg, caller, *, store=None):
    """The local channel the caller is in, and who else is in it: {"channels": [...], "note"?}. Read only."""
    with opened(cfg, store) as s:
        reg = _registry(cfg) or {}
        m = s.local_member(caller.id)
        ch = s.local_channel(m["channel"]) if m is not None else None
        if m is None or ch is None:
            return {"channels": [], "note": "你這個 session 沒有接上任何本機頻道（由使用者 sampan local-channel join）"}
        others = [{"to": reg[o["session_id"]].tmux, "profile": o["profile"], "paused": bool(o["paused"])}
                  for o in s.local_members(m["channel"]) if o["session_id"] != caller.id and o["session_id"] in reg]
        return {"channels": [{"channel": ch["name"], "paused": bool(ch["paused"]), "me": caller.name,
                              "paused_me": bool(m["paused"]), "members": others}]}
