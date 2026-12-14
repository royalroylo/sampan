"""Channels on this machine: which sessions joined, what the hub last said about the channels, and the checks another
person's text passes every time before it can reach a session (on arrival, at every doorbell, at inbox_take).

A channel dispatch is a remote dispatch (extra["remote"]) that also names a channel. A received one is stored where a
sampan from before channels does not look (dispatch.HIDDEN).
"""
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone

from . import dispatch, doorbell, send_restore, wakeswitch
from . import hubproto as hp
from .claude_state import find_transcript, last_permission_mode
from .clock import parse_iso
from .procs import is_descendant, list_procs
from .remote_store import RemoteStore
from .status import State
from .tmux import Tmux

CACHE = "channels"  # remote.db state: what the hub last said, and when
CACHE_FRESH_S = 120
BYPASS = "bypassPermissions"
SKIP_FLAG = "--dangerously-skip-permissions"
REASON_BYPASS = "這個 session 完全略過權限（bypassPermissions）"
REASON_NO_MODE = "讀不到這個 session 的權限模式（先在它裡面打一則訊息）"
WAKE_MODE_WAIT_S = 120  # after a wake (send_restore.START_LIMIT_S): how long an unreadable permission mode may wait
REASON_CONFIRM_OFF = "[mcp] confirm 關著：頻道停用"
REASON_STALE = "頻道清單過舊（sampan connect 沒在跑，或升級後還沒重啟它）"
REASON_PAUSED = "頻道暫停中"
REASON_NOT_RUNNING = "對方 session 沒在執行"


def info(d):
    """The channel part of a dispatch (its extra["remote"] dict), or None."""
    r = d.extra.get("remote") if isinstance(getattr(d, "extra", None), dict) else None
    return r if isinstance(r, dict) and r.get("channel") else None


def incoming(d):
    r = info(d)
    return r is not None and r.get("role") == "in"


@contextmanager
def opened(cfg, store=None, now=None):
    """`store`, or this machine's remote.db opened for as long as the block (now: the time what it writes is stamped with)."""
    if store is not None:
        yield store
        return
    own = RemoteStore.at(cfg.state_dir, clock=_utcnow if now is None else lambda: now)
    try:
        yield own
    finally:
        own.close()


def _utcnow():
    return datetime.now(timezone.utc)


def _iso(now):
    return now.astimezone(timezone.utc).isoformat(timespec="seconds")


# ---------- permission mode ----------

def skips_permissions(args):
    """Whether a claude command line turns permissions off altogether."""
    words = args.split()
    return any(w == SKIP_FLAG or w.startswith(SKIP_FLAG + "=") or w == f"--permission-mode={BYPASS}" for w in words) \
        or ("--permission-mode", BYPASS) in zip(words, words[1:])


def permission_problem(cfg, run, row):
    """Why the session of status row may not take or send channel messages, or None: it was started with permissions off,
    or the last mode its transcript recorded is bypassPermissions, or either cannot be read. (A mode switched while it
    runs shows only once the next prompt is written down.)"""
    if row is None or not row.pane or not row.sid:
        return REASON_NO_MODE
    pane = next((p for p in Tmux(run).panes() or () if p.pane_id == row.pane), None)
    if pane is None:
        return REASON_NO_MODE
    procs = list_procs(run)
    claudes = [p for p in procs.values() if p.comm == "claude" and not p.zombie and is_descendant(procs, p.pid, pane.pane_pid)]
    if not claudes:
        return REASON_NO_MODE
    if any(skips_permissions(p.args) for p in claudes):
        return REASON_BYPASS
    path = find_transcript(cfg.profiles.values(), row.sid, prefer=row.profile)
    mode = last_permission_mode(path) if path else None
    if mode is None:
        return REASON_NO_MODE
    return REASON_BYPASS if mode == BYPASS else None


# ---------- what the hub said ----------

def _clean_channel(c):
    """One channel of the hub's list with only what is in order: these names are shown without any quoting."""
    if not isinstance(c, dict) or not hp.channel_name_ok(c.get("name")):
        return None
    charter = c.get("charter") or ""
    try:
        charter = hp.load_notice(charter.encode("utf-8")) if charter else ""
    except (ValueError, AttributeError, UnicodeError):
        charter = ""
    members = []
    for m in c.get("members") or ():
        if isinstance(m, dict) and hp.channel_name_ok(m.get("handle")):
            members.append({"handle": m["handle"], "sessions": [
                {"session": s["session"], "status": s.get("status") if s.get("status") in ("idle", "busy", "offline") else "",
                 "primary": bool(s.get("primary"))}
                for s in m.get("sessions") or () if isinstance(s, dict) and hp.channel_name_ok(s.get("session"))]})
    seat = c.get("seat") if isinstance(c.get("seat"), str) else ""
    return {"name": c["name"], "paused": bool(c.get("paused")), "charter": charter, "members": members, "seat": seat,
            "bound": [s for s in c.get("bound") or () if isinstance(s, str)]}


def _handles(entry):
    return {m["handle"] for m in entry["members"]}


def save_directory(cfg, store, channels, handle, now):
    """Keep the hub's channel list. A binding whose channel is no longer in it (removed), whose seat is not the one it
    was joined under (removed and added again), or that another account made, is dropped for good: coming back takes another `sampan channel join`."""
    items = [x for x in (_clean_channel(c) for c in channels) if x is not None]
    handle = handle if hp.channel_name_ok(handle) else ""
    old = (store.get(CACHE) or {}).get("items") or ()
    before = {c["name"]: _handles(c) for c in old}
    seats = {c["name"]: c["seat"] for c in items}
    for c in items:  # someone who was a member and is not any more: what of theirs still waits here never goes in
        for gone in before.get(c["name"], set()) - _handles(c):
            drop_queued(cfg, now, channel=c["name"], sender=gone, store=store, ended=True)
    if handle:
        for c in old:  # our own membership of then is over, joined or not
            if seats.get(c["name"]) != c.get("seat"):
                drop_queued(cfg, now, channel=c["name"], store=store, ended=True)
    store.put(CACHE, {"at": _iso(now), "handle": handle, "items": items})
    if not handle:
        return
    for b in store.bindings():
        if b["handle"] != handle or seats.get(b["channel"]) != b["seat"]:
            store.unbind(b["channel"], b["session_id"])
            drop_queued(cfg, now, channel=b["channel"], session_id=b["session_id"], store=store, ended=True)


def cached(store, now):
    """{handle, channels: {name: entry}} when the hub's list is at most CACHE_FRESH_S old, else None."""
    data = store.get(CACHE)
    at = hp.parse_time(data.get("at")) if isinstance(data, dict) else None
    if at is None or not -CACHE_FRESH_S <= (now - at).total_seconds() <= CACHE_FRESH_S:
        return None
    return {"handle": data.get("handle") or "", "channels": {c["name"]: c for c in data.get("items") or ()}}


def target_status(store, now, name, person, public):
    """What the hub last said about whom a channel message is for: "offline" (every session it could reach is
    offline), "online" (one of them is idle or busy), or None when it is not known (the list is older than
    CACHE_FRESH_S, no such channel or member, no session of theirs is joined, or the state is blank).
    public names one session; "" means the member's primary, or (without a primary) all of their sessions."""
    data = cached(store, now)
    entry = data["channels"].get(name) if data else None
    member = next((m for m in entry["members"] if m["handle"] == person), None) if entry else None
    if member is None or not member["sessions"]:
        return None
    if public:
        sessions = [x for x in member["sessions"] if x["session"] == public]
    else:
        sessions = [x for x in member["sessions"] if x["primary"]] or member["sessions"]
    if not sessions or any(not x["status"] for x in sessions):
        return None
    return "offline" if all(x["status"] == "offline" for x in sessions) else "online"


def binding_of(store, channel, session_id):
    return next((b for b in store.bindings() if b["channel"] == channel and b["session_id"] == session_id), None)


# ---------- the checks ----------

@dataclass(frozen=True)
class Verdict:
    """Why a received channel message does not go into its session now. kind: "drop" (it never will; code is what the
    sender is told) or "wait" (later maybe, until it expires)."""
    kind: str
    code: str
    why: str


def _drop(code, why):
    return Verdict("drop", code, why)


def _wait(code, why):
    return Verdict("wait", code, why)


def membership(cfg, store, channel, person, session_id, now):
    """The part of the checks that only needs this machine's records: None, or a Verdict."""
    if not cfg.mcp_confirm:
        return _wait("other", REASON_CONFIRM_OFF)
    handle = store.get("handle", "")
    if handle and person == handle:
        return _drop("other", "寄件人是自己")  # one's own devices only ever use the signed way
    from . import channel_local  # imports this module
    if (conflict := channel_local.local_conflict(store, session_id)) is not None:  # in a local channel too: neither works
        return conflict
    b = binding_of(store, channel, session_id)
    if b is None or (handle and b["handle"] != handle):
        return _drop("not-joined", "這個 session 沒接上頻道")
    cache = cached(store, now)
    if not handle or cache is None:
        return _wait("other", REASON_STALE)
    entry = cache["channels"].get(channel)
    if entry is None or cache["handle"] != handle:
        return _drop("not-joined", "已經不在這個頻道")
    if b["seat"] != entry["seat"]:  # the charter changed (or removed and added): joined under another consent. The list that
        return _drop("not-joined", "公約或成員資格變了，要重新 join")  # says so also drops the binding; this is for the instant between
    if person not in _handles(entry):  # removed, or added since the list was taken: not before the list shows them
        return _wait("other", "寄件人不在頻道成員名單")
    if entry["paused"]:
        return _wait("other", REASON_PAUSED)
    return None


def gate(cfg, run, d, row, now, store=None, permission=None, wake_pass=False):
    """Every check a received channel message passes before any of it, a doorbell line included, reaches its session.
    None, or a Verdict. row: the target's status row now. wake_pass: the delivery's own first look (send._deliver),
    the only one where a stopped target with the wake switch on passes, to be reattached; a take, a ring or a line
    built for a stopped row still waits."""
    r = info(d)
    expires = hp.parse_time(r.get("expires"))
    if expires is None or now >= expires:
        return _drop("expired", "已過期")
    with opened(cfg, store) as s:
        verdict = membership(cfg, s, r["channel"], r.get("person"), d.to_id, now)
    if verdict is not None:
        return verdict
    if (wake_pass and row is not None and row.id == d.to_id and row.state != State.RUNNING
            and d.extra.get(wakeswitch.CHANNEL_MARK)):
        if d.extra.get(send_restore.PHASE) in send_restore.ACTIVE or row.state == State.RETIRED:
            return None  # a wake under way (or retired meanwhile): send._restoring judges it (trust prompt, died, …); nothing is pasted
        if row.state == State.STOPPED and wakeswitch.asleep(row, wakeswitch.entries(cfg.state_dir)):
            return None  # stopped with the wake switch on (0.38): send._restoring reattaches it; the permission mode is judged once it is up
    if row is None or row.id != d.to_id or row.state != State.RUNNING or row.agent != "claude":
        return _wait("not-running", REASON_NOT_RUNNING)
    why = (permission or permission_problem)(cfg, run, row)
    phase = d.extra.get(send_restore.PHASE)
    if why and d.extra.get(wakeswitch.CHANNEL_MARK) and phase in (*send_restore.ACTIVE, send_restore.READY_PHASE):
        # reattached by a wake: a mode that is plainly off fails it (it would hold its place and keep the session from
        # its idle stop for 48 hours); one that cannot be read yet, while it is coming up, gets the start's own time
        if why != REASON_NO_MODE:
            return _drop("permission-mode", why)
        at = parse_iso(d.extra.get(send_restore.PHASE_AT))
        if phase in send_restore.ACTIVE and (at is None or (now - at).total_seconds() > WAKE_MODE_WAIT_S):
            return _drop("permission-mode", why)
    return _wait("permission-mode", why) if why else None


# ---------- giving up ----------

def fail(d, code, now):
    """Finish a channel dispatch as failed: the code is what the other side is told."""
    d.extra["remote"]["code"] = code
    d.state, d.status, d.reason, d.done_at, d.reply = "failed", "failed", code, _iso(now), None


def drop_queued(cfg, now, *, channel=None, session_id=None, sender=None, code="not-joined", store=None, ended=False,
                envelope=None):
    """What still waits, of this channel and session (None: of all): received messages not yet taken fail, and our own
    that have not reached the other machine are taken back. sender: only what that member sent us.
    ended: a membership is over (not a mere leave). What was already taken is closed too, so no words of it leave even
    after joining again (the sender gets a failure without text), and our own still unanswered fail: the hub takes no
    reply for them. envelope: only the received message of that envelope."""
    with opened(cfg, store) as s:
        withdraw = []
        with dispatch.transaction(cfg.state_dir, keep_days=cfg.keep_days) as items:
            if ended:
                items.need(s.get("channel_open", []))  # remote.CHANNEL_OPEN: finished ones may still owe their answer
            for d in items:
                r = info(d)
                if r is None or (channel is not None and r["channel"] != channel):
                    continue
                if envelope is not None and (r.get("role") != "in" or r.get("id") != envelope):
                    continue
                finished = d.state in dispatch.FINISHED
                if r.get("role") == "in":
                    if (session_id is not None and d.to_id != session_id) or (sender is not None and r.get("person") != sender):
                        continue
                    if not finished and d.state == "queued":
                        if d.status == "rung":
                            doorbell.drop_from_ring(items.conn, d.to_id, d.id)
                        fail(d, code, now)
                    elif ended and not r.get("reply_sent"):
                        r.update(closed=True, sent_receipt=True, code=code)  # only that it failed is still owed (pump_one)
                    continue
                if finished or sender is not None or (session_id is not None and r.get("from_session_id") != session_id):
                    continue
                if r.get("phase") in ("outbox", "at-hub"):
                    withdraw.append((r["id"], r.get("phase")))
                elif not ended:
                    continue
                r["phase"] = "failed"
                fail(d, code, now)
        for env_id, phase in withdraw:
            if not (phase == "outbox" and s.outbox_withdraw(env_id)):
                s.put("cancel_wanted", s.get("cancel_wanted", []) + [env_id])  # remote.CANCELS: the daemon asks the hub


def forget_all(cfg, now=None, store=None):
    """Sign-out, or the hub revoked this machine: no session is in any channel any more."""
    now = now or _utcnow()
    with opened(cfg, store) as s:
        for b in s.bindings():
            s.unbind(b["channel"], b["session_id"])
        s.put(CACHE, {})
        s.put("handle", "")
        drop_queued(cfg, now, store=s, ended=True)

