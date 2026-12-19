"""The inbox a doorbelled Claude uses through MCP: inbox_take hands it every message queued for it at once (one `inbox`
delivery, named by its receipt), and reply records its answer to one of them. Neither presses a key.

Both run inside dispatch.transaction. When the turn after a take ends, and what happens to the messages then, is
judged by send._check (inbox deliveries), like every other delivery.
"""
from . import channel, channel_local, ctxalerts, deliveries, dispatch, doorbell, send
from . import hubproto as hp
from .claude_state import find_transcript
from .clock import fmt_local, parse_iso
from .deliver import body

REPLY_MAX = 100_000
OPEN = ("taken", "partial", "unanswered")  # taken and not answered for good (yet)
NOT_A_SESSION = "只有 sampan session 能取信"
NOT_YOURS = "這則不是寄給你的"
NOT_TAKEN = "這則還沒被取走"
WRONG_RECEIPT = "收據不符"
EMPTY = "回覆是空的"
TOO_LONG = f"回覆超過 {REPLY_MAX:,} 字"
LATE = "已記下；寄件者已取消（或已重送），不會通知對方"
HEADER = "收據 {receipt}；{n} 則，依時間順序；前後衝突時以後面的為準"
CHANNEL_HEADER = "收據 {receipt}；1 則頻道訊息"
CHANNEL_CLOSING = ("要回覆用 mcp__sampan__reply 回一次（dispatch_id、text、receipt={receipt}）。只有 reply 的文字會送給對方；"
                   "沒回，對方只會知道沒有回覆。")
CLOSING = "每則做完用 mcp__sampan__reply 回一次（dispatch_id、text{receipt}），那是最終回覆，不要用來報進度。"


class InboxError(Exception):
    """A refusal, told to the agent as it is."""


def take(cfg, caller, *, rows, now, run=None):
    """Take every message queued for caller (a sampan session; rows: the status rows, for its conversation) up to
    the first direct send, in time order, as one inbox delivery: they become taken, the ring that rang for them taken.
    Never a second active delivery: while one is still active, nothing new is taken. The plain text for the agent:
    the receipt, each message, the ones taken earlier that still have no answer, and how to answer.
    A message from another person (a channel) is always taken alone, after every check again (run: for those)."""
    if caller.name is None or not caller.id:
        raise InboxError(NOT_A_SESSION)
    row = next((r for r in rows if r.id == caller.id), None)
    conversation = (row.sid or None) if row is not None else None
    cursor = _transcript_size(cfg, row)  # before the lock: the take's own result is written after it
    with dispatch.transaction(cfg.state_dir, keep_days=cfg.keep_days) as items, dispatch._sqlite_errors(cfg.state_dir):
        conn = items.conn
        line = sorted((x for x in items if x.to_id == caller.id and x.state == "queued"
                       and not x.extra.get("wake") and not x.extra.get("tree_op")), key=send._created_key)
        ring = doorbell.ringing(conn, caller.id)
        rung = set(doorbell._ids(ring)) if ring is not None else set()
        theirs = [x for x in line if dispatch.from_channel(x)]
        new = []
        for x in (x for x in line if not dispatch.from_channel(x)):
            if x.raw:
                break
            new.append(x)
        called = [x for x in theirs if x.id in rung]
        if called or (not new and ring is None):  # the ring was for a channel message, or there is nothing else
            new = []
            for x in called[:1] or theirs:
                if not send._channel_blocked(cfg, run, items, x, row, now):
                    new = [x]
                    break
        alone = bool(new) and dispatch.from_channel(new[0])
        active = deliveries.active_delivery(conn, caller.id)
        receipt = None
        if new and active is None:
            receipt = deliveries.open_delivery(conn, kind="inbox", to_id=caller.id, to_name=caller.name,
                                               messages=[x.id for x in new], text=None, conversation=conversation,
                                               cursor=cursor, now=now)
            for x in new:
                x.state, x.status, x.sent_at, x.reason = "sent", "taken", send._iso(now), send.REASON_TAKEN
            ring = doorbell.ringing(conn, caller.id)
            if ring is not None:
                conn.execute("UPDATE rings SET result=?, delivery=? WHERE id=?", (doorbell.TAKEN, receipt, ring["id"]))
        items.need(r["id"] for r in conn.execute(  # an unanswered one is finished: not loaded by the transaction
            f"SELECT id FROM messages WHERE purged=0 AND to_id=? AND status IN ({', '.join('?' * len(OPEN))})",
            (caller.id, *OPEN)))
        old = [x for x in items if x.to_id == caller.id and x.status in OPEN and not any(x is y for y in new)
               and not dispatch.from_channel(x) and _still_linked(conn, x)]
        if alone and receipt:
            shown = channel_local.render_incoming(new[0]) if dispatch.from_local_channel(new[0]) else new[0].text
            text = "\n".join([CHANNEL_HEADER.format(receipt=receipt), "", shown, "", CHANNEL_CLOSING.format(receipt=receipt)])
        else:
            text = _take_text(receipt, new, 0 if receipt else len(new), active, old)
        if receipt is not None:
            conn.execute("UPDATE deliveries SET text=? WHERE id=?", (text, receipt))
    if receipt is not None:
        send._log(cfg, "send", f"派工 {'、'.join(x.id for x in new)}：{caller.name} 用 inbox_take 取走"
                               f"（送達 {receipt}，{len(new)} 則）")
    # what a send over a context limit left for this session (0.39): after the transaction (ctx-alerts.lock is a leaf), shown
    # once, not counted in the receipt, nothing to answer; the delivery's own text (stored above) is the take without it
    if alerts := ctxalerts.render(ctxalerts.consume(cfg.state_dir, caller.id, now)):
        text = alerts + "\n\n" + text
    return text


def _transcript_size(cfg, row):
    if row is None or not row.sid:
        return None
    path = find_transcript(cfg.profiles.values(), row.sid, prefer=row.profile)
    try:
        return path.stat().st_size if path else None
    except OSError:
        return None


def _still_linked(conn, x):
    """x still waits for the inbox delivery it was taken in (not cancelled or resent since)."""
    delivery = deliveries.delivery_of(conn, x.id)
    return delivery is not None and delivery["kind"] == "inbox" and not delivery["archived"]


def _take_text(receipt, new, held, active, old):
    if receipt is not None:
        n = len(new)
        lines = [HEADER.format(receipt=receipt, n=n)]
        for i, x in enumerate(new, 1):
            lines += ["", f"【{i}／{n}｜派工 {x.id}｜來自 {send._who(x)}｜{_when(x)}】\n{body(x.text)}"]
    elif held:
        lines = [f"沒有新訊息可以取：送達 {active['id']} 還沒結束，排隊中的 {held} 則等它結束後再送來。"]
    else:
        lines = ["沒有新訊息。"]
    if old:
        lines += ["", "已取走、還沒回：" + "、".join(f"{x.id}（來自 {send._who(x)}，{_when(x)}）" for x in old)]
    lines += ["", CLOSING.format(receipt=f"、receipt={receipt}" if receipt else "")]
    return "\n".join(lines)


def _when(x):
    return fmt_local(parse_iso(x.created))


def _channel_reply_problem(cfg, run, d, text, row, now):
    """Why caller may not send this to the other person now, or None."""
    r = channel.info(d)
    if len(text) > hp.MAX_BODY:
        return f"回覆超過 {hp.MAX_BODY:,} 字（頻道上限）"
    if bad := hp.unsafe_char(hp.clean_newlines(text)):
        return f"回覆含不能傳給對方的控制字元（{bad}）"
    if r.get("reply_sent") or r.get("closed"):
        return "這則已經結束，回覆送不回對方了（要說的話用 channel_send 再送一則）"
    with channel.opened(cfg) as store:
        verdict = channel.membership(cfg, store, r["channel"], r.get("person"), d.to_id, now)
    if verdict is not None and (verdict.kind == "drop" or verdict.why == channel.REASON_CONFIRM_OFF):  # a pause lets answers go
        return verdict.why
    return channel.permission_problem(cfg, run, row) if run is not None else channel.REASON_NO_MODE


def reply(cfg, caller, dispatch_id, text, receipt=None, *, now, run=None, rows=()):
    """Record caller's answer to a message it took (a tool part of that delivery's reply). While the delivery is
    active the message is partial; after its turn ended it is replied again and its sender owed a notice. When the
    sender cancelled or resent it the part is kept as late history only. The text for the agent."""
    if not isinstance(text, str) or not text.strip():
        raise InboxError(EMPTY)
    if len(text) > REPLY_MAX:
        raise InboxError(TOO_LONG)
    if caller.name is None or not caller.id:
        raise InboxError(NOT_YOURS)
    with dispatch.transaction(cfg.state_dir, keep_days=cfg.keep_days, ids=[dispatch_id]) as items, \
            dispatch._sqlite_errors(cfg.state_dir):
        conn = items.conn
        d = next((x for x in items if x.id == dispatch_id), None)
        if d is None or d.to_id != caller.id:
            raise InboxError(NOT_YOURS)
        delivery = _taken_in(conn, d.id, receipt)
        if delivery is None:
            raise InboxError(WRONG_RECEIPT if receipt and _taken_in(conn, d.id, None) else NOT_TAKEN)
        if dispatch.from_channel(d):
            row = next((r for r in rows if r.id == caller.id), None)
            local = dispatch.from_local_channel(d)
            if problem := (channel_local.reply_problem(cfg, run, d, text, row, now, conn=conn) if local
                           else _channel_reply_problem(cfg, run, d, text, row, now)):
                raise InboxError(problem)
            text = hp.clean_newlines(text)
        late = bool(delivery["archived"] or delivery["link_archived"]) or d.state == "cancelled"
        unannounced = _first_notice_pending(conn, d, delivery["id"])
        deliveries.add_part(conn, delivery_id=delivery["id"], message=d.id, text=text, how="tool", now=now, late=late)
        if late:
            return LATE
        k = conn.execute("SELECT COUNT(*) FROM reply_parts WHERE message=? AND late=0 AND reply IN "
                         "(SELECT id FROM replies WHERE delivery=?)", (d.id, delivery["id"])).fetchone()[0]
        d.reply = text  # add_part wrote it; the record is written back whole
        if dispatch.from_local_channel(d):
            d.extra["local"]["reply_sent"] = True  # one answer only: more would start the sender's next round for free
        if delivery["state"] == deliveries.ACTIVE:
            d.status, d.reason = "partial", send.REASON_PARTIAL
        else:  # its turn already ended (replied or unanswered): one more part, and one more notice
            if unannounced or not d.done_at:  # the notice of the turn's end is still owed: it tells this reply
                d.done_at = send._iso(now)
            d.state, d.status, d.reason = "done", "replied", ""
            if d.from_kind == "session" and d.batch is None:
                d.notify, d.notified = True, False
    send._log(cfg, "send", f"派工 {d.id}：{caller.name} 回覆（第 {k} 段，送達 {delivery['id']}）")
    return f"已記下，派工 {d.id} 的回覆（第 {k} 段）"


def _first_notice_pending(conn, d, delivery_id):
    """d's turn ended and the notice of that end is still owed: no reply part came after done_at yet (one would mean
    that notice was sent, and the parts since are told as 又多了一段回覆), and the notice was not sent."""
    if d.state not in dispatch.FINISHED or not d.notify or d.notified:
        return False
    latest, end = deliveries.latest_part(conn, d.id, delivery=delivery_id), parse_iso(d.done_at)
    at = parse_iso(latest["at"]) if latest is not None else None
    return at is None or end is None or at <= end


def _taken_in(conn, message, receipt):
    """The latest inbox delivery message was taken in (receipt: that one only), archived links included; its row
    plus link_archived, or None."""
    sql = ("SELECT d.*, dm.archived AS link_archived FROM deliveries d JOIN delivery_messages dm ON dm.delivery=d.id "
           "WHERE dm.message=? AND d.kind='inbox'")
    args = (message,)
    if receipt:
        sql, args = sql + " AND d.id=?", (message, receipt)
    return conn.execute(sql + " ORDER BY d.rowid DESC LIMIT 1", args).fetchone()
