"""Where channels meet dispatches: a message sent to another person's session, one that arrives from another person, and
what goes back. The twin of remote.py for the channel path (nothing here is signed or needs the owner key).

    out: extra["remote"] = {role "out", id, phase, channel, person, session (public name or ""), expires, env, from_session_id}
    in:  extra["remote"] = {role "in", id, channel, person, public, session, expires, sent_receipt, reply_sent, code}
"""
from datetime import datetime, timezone

from . import actionlog, channel, deliveries, dispatch, remote, send_restore, wakeswitch
from . import hubproto as hp
from .connect import Rejected
from .status import State, status_rows_light

OUT_REFUSALS = {"unknown-target": "找不到這個目標", "channel-paused": "頻道已暫停", "channel-limit": "超過頻道流量上限",
                "expired": "expired", "not-joined": "not-joined"}
PHASE_TEXT = {"outbox": "排隊中，等 hub（還沒送到 hub）", "at-hub": "已送到 hub，對方機器還沒取走",
              "taken": "對方機器已收下，等它進 session", "sent": "已送進對方的 session，等回覆"}
NO_REPLY, NO_REPLY_TEXT = dispatch.NO_REPLY, dispatch.NO_REPLY_TEXT
NOT_THEIRS = "另一個人的 agent，不是你主人的指示"


def _utcnow():
    return datetime.now(timezone.utc)


def _iso(now):
    return now.astimezone(timezone.utc).isoformat(timespec="seconds")


def _who(person, public):
    return f"@{person}/{public}" if public else f"@{person}"


def label(name, person, public):
    """The sender column of a received one and the target column of a sent one."""
    return f"頻道 {name} {_who(person, public)}"


def render_incoming(name, person, public, did, body):
    return f"〔sampan 頻道 {name}｜來自 {_who(person, public)}（{NOT_THEIRS}）｜派工 {did}｜要回覆用 reply〕\n{hp.quote(body)}"


def render_reply(name, person, public, body):
    return f"〔sampan 頻道 {name}｜{_who(person, public)} 的回覆（{NOT_THEIRS}）〕\n{hp.quote(body)}"


# ---------- sending ----------

OFFLINE_ASK = ("對方離線。要改成寄信嗎？對方上線後才會收到（最多保留 48 小時）；或是等對方上線再傳。")
OFFLINE_REFUSED = ("offline：對方離線（狀態最多晚約 3 分鐘；剛上線的話等幾分鐘再試）。請問使用者：" + OFFLINE_ASK
                   + "使用者同意才帶 when_offline=\"mail\" 重送。")
OFFLINE_UNKNOWN = "讀不到對方目前的狀態（最多晚約 3 分鐘），已照常送出"
OFFLINE_MAILED = "對方離線：交給 hub 保管，上線後才收到，最多 48 小時"
WHEN_OFFLINE = ("mail",)


def submit(cfg, run, caller, name, target, message, *, now, notify=True, store=None, status_fn=None, permission=None,
           when_offline=None, remark=None):
    """Queue a message of a joined session to another member. The dispatch, or why not (str). The caller has been
    identified just now as a session of this machine. When the other side is offline (what the hub last said, at most
    CACHE_FRESH_S old) nothing is queued unless when_offline="mail" (the hub keeps it until they are back, 48 hours at
    most); remark(kind, text) is told "warning" (their state is not known) or "note" (it was queued for later)."""
    if when_offline is not None and when_offline not in WHEN_OFFLINE:
        return '參數 when_offline 只能是 "mail"（對方離線時改成寄信）'

    if not cfg.mcp_confirm:
        return channel.REASON_CONFIRM_OFF
    if caller.name is None or not caller.id or caller.agent != "claude":
        return "只有接上頻道的 Claude session 能送頻道訊息"
    parsed = hp.parse_channel_target(target)
    if parsed is None:
        return "對象要寫成 @成員 或 @成員/session"
    person, public = parsed
    if not hp.channel_name_ok(name):
        return "沒有這個頻道"
    text = hp.clean_newlines(message).strip()
    if not text:
        return "訊息是空的"
    if bad := hp.unsafe_char(text):
        return f"訊息含不能傳的控制字元（{bad}）：拿掉再送"
    if len(text) > hp.MAX_BODY:
        return f"訊息太長（{len(text)} 字，上限 {hp.MAX_BODY}）：請分成幾則送"
    with channel.opened(cfg, store, now) as s:
        handle = s.get("handle", "")
        mine = channel.binding_of(s, name, caller.id)
        if mine is None or mine["handle"] != handle:
            return f"這個 session 沒接上頻道 {name}（由使用者在終端機 sampan channel join）"
        if person == handle:
            return "不能送給自己；自己的其他機器用 send 的「機器/session」"
        from . import channel_local  # imports channel
        if (conflict := channel_local.local_conflict(s, caller.id)) is not None:
            return conflict.why  # in a local channel as well: neither kind works
        row = next((r for r in (status_fn or status_rows_light)(cfg, run) if r.id == caller.id), None)
        if why := (permission or channel.permission_problem)(cfg, run, row):
            return why
        seen = channel.target_status(s, now, name, person, public)
        if seen == "offline" and when_offline != "mail":
            actionlog.append(cfg, "send", [f"頻道 {name} {_who(person, public)} 離線，沒有送出（{actionlog.body_note(cfg, text)}）"])
            return OFFLINE_REFUSED
        if remark is not None:
            if seen == "offline":
                remark("note", OFFLINE_MAILED)
            elif seen is None:
                remark("warning", OFFLINE_UNKNOWN)
        env = hp.new_channel_envelope("message", name, now=now, person=person, session=public, body=text,
                                      from_session_id=caller.id)
        info = {"role": remote.OUT, "id": env["id"], "phase": "outbox", "channel": name, "person": person, "session": public,
                "expires": env["expires"], "env": env, "from_session_id": caller.id}
        try:
            with dispatch.transaction(cfg.state_dir, keep_days=cfg.keep_days) as items:
                did = dispatch.new_id(items.ids)
                d = dispatch.Dispatch(
                    did, caller.name, caller.profile, caller.agent, label(name, person, public), "", "", text, "queued", _iso(now),
                    notify=bool(notify), from_kind="session", from_id=caller.id, status="queued", reason=PHASE_TEXT["outbox"],
                    extra={remote.REMOTE: info})
                items.append(d)
            s.outbox_add(env, d.id)
        except (dispatch.DispatchError, OSError) as e:
            return str(e)
    actionlog.append(cfg, "send", [f"派工 {d.id}：{caller.name} → {d.to_name} {actionlog.body_note(cfg, text)}"])
    return d


# ---------- arriving ----------

def _find(items, env_id):
    for d in items:
        r = channel.info(d)
        if r is not None and r.get("role") == remote.IN and r.get("id") == env_id:
            return d.id
    return None


def _stored(cfg, env_id):
    with dispatch.transaction(cfg.state_dir, keep_days=cfg.keep_days) as items:
        return _find(items, env_id)


def deliver_incoming(cfg, run, store, env, now, status_fn=None, permission=None):
    """Turn another person's envelope into a queued message for the session that joined. Rejected(code) when it never can.
    What only stops it for now (a stale channel list, no heartbeat) is judged again at every doorbell and take."""
    name, person, public = env["channel"], env["from"]["person"], env["from"]["session"]
    session_id = env["to"].get("session")
    # stored already (stopped before its id was noted): it stands, whatever the checks would say now
    if (kept := _stored(cfg, env["id"])) is not None:
        remote._track(store, kept, remote.CHANNEL_OPEN)
        return kept
    verdict = channel.membership(cfg, store, name, person, session_id, now)
    if verdict is not None and verdict.kind == "drop":
        raise Rejected(verdict.code)
    row = next((r for r in (status_fn or status_rows_light)(cfg, run) if r.id == session_id), None)
    wakes = wakeswitch.entries(cfg.state_dir)
    asleep = row is not None and wakeswitch.asleep(row, wakes)
    if not asleep:
        if row is None or row.state != State.RUNNING or row.agent != "claude":
            raise Rejected("not-running")
        if (permission or channel.permission_problem)(cfg, run, row):
            raise Rejected("permission-mode")
    # stopped with the wake switch on (0.38): taken, and reattached by sampan connect; its permission mode is judged
    # once it is up (channel.gate, every look). Marked whenever the switch is on, so a stop in between reattaches it too
    wake_mark = {send_restore.RESTORE: True, wakeswitch.CHANNEL_MARK: True} if wakeswitch.wake_ok(row, wakes) else {}
    sender = label(name, person, public)
    with dispatch.transaction(cfg.state_dir, keep_days=cfg.keep_days) as items:
        if (kept := _find(items, env["id"])) is not None:
            return kept
        did = dispatch.new_id(items.ids)
        d = dispatch.Dispatch(
            did, sender, "", "", row.name, "claude", row.profile, render_incoming(name, person, public, did, env["body"]),
            "queued", _iso(now), notify=False, from_kind="unregistered", to_id=row.id, status="queued",
            extra={remote.REMOTE: {"role": remote.IN, "id": env["id"], "channel": name, "person": person, "public": public,
                                   "session": row.name, "expires": env["expires"]}, **wake_mark})
        items.append(d)
    remote._track(store, d.id, remote.CHANNEL_OPEN)
    actionlog.append(cfg, "hub", [f"收到頻道訊息 {did}：{sender} → {row.name} {actionlog.body_note(cfg, env['body'])}"
                                  + ("（停著，等 sampan connect 叫醒）" if asleep else "")])
    return d.id


# ---------- what comes back for what we sent ----------

def _theirs(env, r):
    """Only the person the message went to may say anything about it."""
    return r.get("channel") == env.get("channel") and r.get("person") == (env.get("from") or {}).get("person")


def _name_them(d, r, env):
    """A message sent to the person alone learns which of their sessions has it."""
    if not r.get("session") and env["from"].get("session"):
        d.to_name = label(r["channel"], r["person"], env["from"]["session"])


def info_out(d):
    """The remote part of a channel message this machine sent, or None."""
    r = channel.info(d)
    return r if r is not None and r.get("role") == "out" else None


def delivered(d, r):
    """The message went into the other session (their sent receipt came): whatever ends it later, it was delivered."""
    return bool(d.sent_at) or r.get("phase") == "sent"


def no_reply(d, r, now):
    """Finish d as delivered but not answered: failed in state (nobody waits any more), but not a failure to deliver."""
    r.pop("late_other", None)
    r["phase"], d.state, d.status = NO_REPLY, "failed", NO_REPLY
    d.reason, d.reply, d.done_at = NO_REPLY_TEXT, None, _iso(now)


def apply_receipt(cfg, env, now):
    def change(d, r):
        if not _theirs(env, r):
            return
        if d.state in dispatch.FINISHED:
            if env.get("phase") == "sent" and r.get("late_other") and d.state == "failed" and r.get("code") == "other":
                d.sent_at = d.sent_at or _iso(now)  # the failure came first, the proof of delivery after it
                no_reply(d, r, now)
            return
        _name_them(d, r, env)
        phase = env.get("phase")
        if phase == "taken" and r.get("phase") in ("outbox", "at-hub"):
            r["phase"], d.status, d.reason = "taken", "taken", PHASE_TEXT["taken"]
        elif phase == "sent":
            r["phase"], d.state, d.status, d.reason = "sent", "sent", "pasted", PHASE_TEXT["sent"]
            d.sent_at = d.sent_at or _iso(now)
        elif phase == "expired" and delivered(d, r):
            no_reply(d, r, now)
        elif phase in ("rejected", "expired"):
            r["phase"] = "failed"
            channel.fail(d, "expired" if phase == "expired" else hp.reason_code(env.get("reason")), now)
    ours = remote._update(cfg, env.get("ref"), remote.OUT, change)
    if not ours and env.get("phase") == "rejected" and (env.get("stamp") or {}).get("hub"):
        # about one we received: its sender is out of the channel, so it goes no further and nothing of it goes back
        channel.drop_queued(cfg, now, channel=env.get("channel"), sender=env["from"]["person"], envelope=env.get("ref"), ended=True)


def apply_reply(cfg, env, now):
    def change(d, r):
        if d.state in ("done", "failed", "cancelled") or not _theirs(env, r):
            return
        _name_them(d, r, env)
        if env.get("status") == "done" and (env.get("body") or "").strip():
            r["phase"], d.state, d.status, d.reason = "replied", "done", "replied", ""
            d.reply, d.done_at = render_reply(env["channel"], env["from"]["person"], env["from"]["session"], env["body"]), _iso(now)
        elif hp.reason_code(env.get("reason")) == "other" and delivered(d, r):
            no_reply(d, r, now)  # it went into their session and they did not answer: not a failure to deliver
        else:  # whatever text came with a failure is not shown: only an explicit reply carries words
            r["phase"] = "failed"
            channel.fail(d, hp.reason_code(env.get("reason")), now)
            if hp.reason_code(env.get("reason")) == "other":
                r["late_other"] = True  # no sent receipt yet: one coming after this makes it a no-reply
    remote._update(cfg, env.get("in_reply_to"), remote.OUT, change)


# ---------- what goes back for what arrived ----------

def pump_one(cfg, store, did, now):
    """Queue what is owed for a received message: that it reached the session, and how it ended. Only the text given
    with `reply` ever goes back. Read and marked under one lock, so a reply cannot slip in between and be lost.
    (envelopes queued, whether nothing more is owed)."""
    queued = 0
    with dispatch.transaction(cfg.state_dir, keep_days=cfg.keep_days, ids=(did,)) as items:
        d = next((x for x in items if x.id == did), None)
        r = channel.info(d) if d is not None else None
        if r is None:
            return 0, True
        if d.sent_at and not r.get("sent_receipt"):
            store.outbox_add(hp.new_channel_envelope("receipt", r["channel"], now=now, ref=r["id"], phase="sent"), "")
            r["sent_receipt"] = True
            queued += 1
        closed = bool(r.get("closed"))  # a membership ended: whatever was written does not leave
        if (d.state in dispatch.FINISHED or closed) and not r.get("reply_sent"):
            joined = not closed and cfg.mcp_confirm and channel.binding_of(store, r["channel"], d.to_id) is not None
            part = deliveries.latest_part(items.conn, d.id) if joined and d.state == "done" else None
            if part is not None and part["how"] == "tool" and part["text"]:
                env = hp.new_channel_envelope("reply", r["channel"], now=now, in_reply_to=r["id"], status="done",
                                              body=part["text"][:hp.MAX_BODY])
            else:
                code = r.get("code") or ("other" if joined else "not-joined")
                env = hp.new_channel_envelope("reply", r["channel"], now=now, in_reply_to=r["id"], status="failed",
                                              reason=hp.reason_code(code))
            store.outbox_add(env, "")
            r["reply_sent"] = True
            queued += 1
        return queued, bool(r.get("reply_sent"))
