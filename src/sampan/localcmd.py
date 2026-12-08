"""`sampan local-channel create / list / join / leave / remove / pause / resume`: a person, at a terminal on this machine,
puts sessions of this machine into a named channel where they message each other without the approval `send` asks for.

create, join and resume widen trust: a person's own terminal, nobody else (the caller checks that it is not an agent;
no --yes). leave, remove and pause only narrow it: an agent may run them.
"""
import os
from datetime import datetime, timezone

from . import actionlog, channel, channel_local, dispatch, heartbeat, procs, remote, send
from . import hubproto as hp
from .channelcmd import AGREE
from .status import State, status_rows_light

KEEP = ("keep", "保留")
PAUSE_MEMBER = "paused"
HEADLINE = ("同意只是防呆，不是邊界：這台機器上能跑指令的 agent，不用經過這一步也能改成員資料或另開 tmux 完成同意。"
            "這一步只防誤操作。")
RISKS = (
    "接上之後：",
    "- 頻道內其他成員的 agent 可以把文字送進你的 session，不用你核准。",
    "- 你的 agent 可以不經核准把內容傳給其他成員，包括對方要求它傳的東西。",
    "- 其中一個成員被注入惡意內容，就能不經核准影響其他成員；現在的逐則核准正是擋這個。",
    "- 本機上能跑指令的 agent，可以不經同意直接改成員資料或另開 tmux 完成同意；頻道內的訊息沒有簽章，"
    "同一個系統帳號底下能寫 sampan 狀態目錄的行程都能冒充。",
    "- list_sessions 等不用核准的工具，讓接上的 agent 仍讀得到這台機器的內容，sampan 擋不住它自己把內容寫進回覆。",
    "- 換 profile（sampan switch）會暫停該成員，但同一 profile 內「換人用」不會被偵測。",
)
NEEDS_PERSON = "{what} 要你本人在終端機執行並回答"


def _utcnow():
    return datetime.now(timezone.utc)


def _refuse(out, why):
    out(f"❌ {why}")
    return 2


def _gate(cfg, out, what, stdin_tty):
    """The checks before anything that widens trust; an exit code when refused, else None."""
    if not cfg.mcp_confirm:
        return _refuse(out, f"{channel.REASON_CONFIRM_OFF}（關掉之後 send 也不問人，本機頻道一併停用）")
    if not stdin_tty:
        return _refuse(out, NEEDS_PERSON.format(what=what))
    return None


def _label(registry, sid):
    r = registry.get(sid) if registry else None
    return r.tmux if r is not None else f"（已不在登記表：{sid[:8]}）"


def _registry(cfg):
    reg = channel_local._registry(cfg)
    return reg if reg is not None else {}


def _queued(cfg, session_id):
    """How many local channel messages wait to or from this session (not finished, not yet taken)."""
    with dispatch.transaction(cfg.state_dir, keep_days=cfg.keep_days) as items:
        return sum(1 for d in items if dispatch.from_local_channel(d) and session_id in (d.from_id, d.to_id)
                   and d.state == "queued")


def drop_waiting(cfg, session_id, now, code="other"):
    """Fail what waits to or from this session in any local channel (a message already taken stays as it is); the
    number dropped. Runs before a paused member is let back (so nothing old is sent after it)."""
    n = 0
    with dispatch.transaction(cfg.state_dir, keep_days=cfg.keep_days) as items:
        for d in items:
            if dispatch.from_local_channel(d) and session_id in (d.from_id, d.to_id) and d.state == "queued":
                if d.status == "rung":
                    from . import doorbell
                    doorbell.drop_from_ring(items.conn, d.to_id, d.id)
                channel_local.fail(d, code, now)
                n += 1
    return n


def _find_member(cfg, store, name, session):
    """(session_id, label) of the member `session` names in channel `name`: by registered name, alias or id (prefix)."""
    members = store.local_members(name)
    reg = _registry(cfg)
    found = send._find_session(cfg, session)
    sid = None if isinstance(found, str) else found.id
    hit = next((m for m in members if m["session_id"] == sid), None) or next(
        (m for m in members if m["session_id"] == session or (len(session) >= 4 and m["session_id"].startswith(session))), None)
    return (None, None) if hit is None else (hit["session_id"], _label(reg, hit["session_id"]))


# ---------- create / list ----------

def cmd_create(cfg, out, name, *, stdin_tty, now_fn=_utcnow):
    if (rc := _gate(cfg, out, "local-channel create", stdin_tty)) is not None:
        return rc
    if not hp.channel_name_ok(name):
        return _refuse(out, f"「{name}」不能當頻道名稱（只收英數、點、底線、減號，最多 32 字）")
    store = remote.open_store(cfg)
    try:
        if store.local_channel(name) is not None:
            out(f"本機頻道 {name} 已經有了")
            return 1
        store.local_put_channel(name)
    finally:
        store.close()
    actionlog.append(cfg, "local-channel", [f"建立本機頻道 {name}"])
    out(f"✔ 已建立本機頻道 {name}；用 sampan local-channel join {name} <session> 把 session 接上（每個都要本人同意）")
    return 0


def cmd_list(cfg, out):
    reg = _registry(cfg)
    store = remote.open_store(cfg)
    try:
        channels, members = store.local_channels(), store.local_members()
    finally:
        store.close()
    if not channels:
        out("沒有本機頻道（sampan local-channel create <名稱> 建一個）")
        return 0
    p = hp.printable
    for c in channels:
        out(f"{p(c['name'])}" + ("（暫停中）" if c["paused"] else ""))
        for m in (m for m in members if m["channel"] == c["name"]):
            state = "" if not m["paused"] else f"　暫停中（{hp.reason_text(m['paused_why']) if m['paused_why'] else '?'}）"
            out(f"  {p(_label(reg, m['session_id']))}（{p(m['profile'])}）{state}")
        if not any(m["channel"] == c["name"] for m in members):
            out("  還沒有成員")
    return 0


# ---------- join / resume ----------

def cmd_join(cfg, run, out, ask, name, session, *, stdin_tty, resume=False, status_fn=None, now_fn=_utcnow, alive=os.kill,
             _between=None, _after_select=None):
    what = "local-channel join --resume" if resume else "local-channel join"
    if (rc := _gate(cfg, out, what, stdin_tty)) is not None:
        return rc
    found = send._find_session(cfg, session)
    if isinstance(found, str):
        return _refuse(out, found)
    if found.agent != "claude":
        return _refuse(out, "本機頻道只支援 Claude session")
    now = now_fn()
    store = remote.open_store(cfg)
    try:
        ch = store.local_channel(name)
        if ch is None:
            return _refuse(out, f"沒有本機頻道 {name}（先 sampan local-channel create {name}）")
        mine = store.local_member(found.id)
        if mine is not None and mine["channel"] != name:
            return _refuse(out, f"{found.tmux} 已在本機頻道 {mine['channel']}（一個 session 只能在一個本機頻道）")
        if resume and mine is None:
            return _refuse(out, f"{found.tmux} 不是 {name} 的成員（不用 --resume，直接 join）")
        if not resume and mine is not None:
            if not mine["paused"]:
                out(f"{found.tmux} 已經在 {name}")
                return 1
            return _refuse(out, f"{found.tmux} 在 {name} 暫停中：用 sampan local-channel join {name} {session} --resume 恢復")
        if resume and ch["paused"]:
            return _refuse(out, f"頻道 {name} 還在暫停：先 sampan local-channel resume {name}")
        if resume and not mine["paused"]:
            out(f"{found.tmux} 沒有暫停")
            return 1
        if channel_local.hub_binding(store, found.id) is not None:
            return _refuse(out, f"{found.tmux} 已接上 hub 頻道（一個 session 不能同時在 hub 頻道和本機頻道）：先 sampan channel leave")
        row = next((r for r in (status_fn or status_rows_light)(cfg, run) if r.id == found.id), None)
        if row is None or row.state != State.RUNNING:
            return _refuse(out, f"{found.tmux} 沒在執行")
        if not row.sid_live:  # only what the running agent says counts as its conversation, not the registry's older value
            return _refuse(out, f"讀不到 {found.tmux} 現場的對話 id（先在它裡面打一則訊息，再試一次）")
        with dispatch.transaction(cfg.state_dir, keep_days=cfg.keep_days) as items:
            beat = heartbeat.valid(items.conn, session_id=row.id, conversation=row.sid, now=now, alive=alive,
                                   start_of=lambda pid: procs.start_time(pid, run), local=True)
        if beat is None:
            return _refuse(out, f"{found.tmux} 沒有支援本機頻道的 sampan MCP：sampan mcp install（要升到 0.34），再重開那個 session")
        if why := channel.permission_problem(cfg, run, row):
            return _refuse(out, why)
        out(HEADLINE)
        out("")
        out(f"本機頻道 {name}　成員：" + ("、".join(_label(_registry(cfg), m["session_id"]) for m in store.local_members(name)) or "（還沒有）"))
        out(f"要接上的 session：{found.tmux}　profile：{found.profile}")
        out("")
        for line in RISKS:
            out(line)
        out("")
        waiting = _queued(cfg, found.id) if resume else 0
        try:
            answer = ask("同意請輸入 yes（或「同意」），其他任何輸入都取消：")
        except EOFError:
            answer = ""
        if (answer or "").strip().lower() not in AGREE:
            out("沒有接上")
            return 1
        if resume and waiting:
            try:
                keep = ask(f"暫停期間排了 {waiting} 則訊息（收與送合計）。預設全部丟棄；要保留請輸入 keep（或「保留」）：")
            except EOFError:
                keep = ""
            if (keep or "").strip().lower() not in KEEP:
                dropped = drop_waiting(cfg, found.id, now_fn())  # first: the pause is lifted only after this is done
                out(f"已丟棄 {dropped} 則排隊中的訊息")
        if _between is not None:
            _between()
        problem = store.local_join_exclusive(
            found.id, _after_select=_after_select, expect_membership=mine["membership_id"] if resume else None, channel=name, profile=found.profile,
            membership_id=mine["membership_id"] if resume else channel_local.new_membership_id(),
            consented_at=hp.iso(now_fn()), screen_version=channel_local.LOCAL_CONSENT_VERSION, hb_pid=beat["pid"],
            hb_started=beat["started"], conversation=row.sid, paused=0, paused_why=None, paused_at=None)
    finally:
        store.close()
    if problem is not None:
        return _refuse(out, {"hub": f"{found.tmux} 剛接上了 hub 頻道（一個 session 不能同時在兩種頻道）",
                             "other-channel": f"{found.tmux} 剛接上了另一個本機頻道",
                             "no-channel": f"本機頻道 {name} 已不存在",
                             "gone": f"{found.tmux} 在你回答的時候已被移出 {name}（或被移出又加入）：沒有恢復，要重新 join"}[problem])
    actionlog.append(cfg, "local-channel", [f"{found.tmux} {'恢復' if resume else '接上'}本機頻道 {name}（{found.profile}）"])
    out(f"✔ {found.tmux} 已{'恢復' if resume else '接上'}本機頻道 {name}")
    return 0


# ---------- narrowing: leave / remove / pause ----------

def cmd_leave(cfg, out, name, session, *, now_fn=_utcnow):
    """Take one session out of the channel (an agent may run it): its record goes first, then what waits to or from it."""
    store = remote.open_store(cfg)
    try:
        sid, label = _find_member(cfg, store, name, session)
    finally:
        store.close()
    if sid is None:
        out(f"沒有成員「{session}」在本機頻道 {name}")
        return 1
    _had, n = channel_local.remove_member(cfg, sid, "not-joined", now=now_fn())
    actionlog.append(cfg, "local-channel", [f"{label} 離開本機頻道 {name}"])
    out(f"✔ {label} 已離開本機頻道 {name}：排隊中的 {n} 則訊息已丟棄")
    return 0


def cmd_remove(cfg, out, name, session=None, *, now_fn=_utcnow):
    """With a session: leave. Without: the whole channel goes, every member with it."""
    if session is not None:
        return cmd_leave(cfg, out, name, session, now_fn=now_fn)
    store = remote.open_store(cfg)
    try:
        if store.local_channel(name) is None:
            out(f"沒有本機頻道 {name}")
            return 1
        ids = [m["session_id"] for m in store.local_members(name)]
    finally:
        store.close()
    n = 0
    for sid in ids:
        n += channel_local.remove_member(cfg, sid, "not-joined", now=now_fn())[1]
    store = remote.open_store(cfg)
    try:
        store.local_del_channel(name)
    finally:
        store.close()
    actionlog.append(cfg, "local-channel", [f"移除本機頻道 {name}（{len(ids)} 個成員）"])
    out(f"✔ 本機頻道 {name} 已移除：{len(ids)} 個成員、排隊中的 {n} 則訊息已丟棄")
    return 0


def cmd_pause(cfg, out, name, session=None, *, now_fn=_utcnow):
    """Pause one member, or the whole channel (and every member of it, in one transaction). Queued messages wait."""
    now = now_fn()
    store = remote.open_store(cfg)
    try:
        if store.local_channel(name) is None:
            out(f"沒有本機頻道 {name}")
            return 1
        if session is None:
            store.local_pause_channel(name, True, hp.iso(now))
            out(f"✔ 本機頻道 {name} 已暫停（所有成員一併暫停）；恢復要先 resume，再各成員各自 join --resume")
            actionlog.append(cfg, "local-channel", [f"暫停本機頻道 {name}"])
            return 0
        sid, label = _find_member(cfg, store, name, session)
        if sid is None:
            out(f"沒有成員「{session}」在本機頻道 {name}")
            return 1
        channel_local.pause_member(store, sid, PAUSE_MEMBER, now)
    finally:
        store.close()
    actionlog.append(cfg, "local-channel", [f"暫停 {label} 在本機頻道 {name}"])
    out(f"✔ {label} 在 {name} 已暫停；恢復用 sampan local-channel join {name} {session} --resume")
    return 0


def cmd_resume(cfg, out, name, *, stdin_tty, now_fn=_utcnow):
    """Lift the channel's own pause only. Every member stays paused until its own `join --resume` (consent again)."""
    if (rc := _gate(cfg, out, "local-channel resume", stdin_tty)) is not None:
        return rc
    store = remote.open_store(cfg)
    try:
        ch = store.local_channel(name)
        if ch is None:
            return _refuse(out, f"沒有本機頻道 {name}")
        if not ch["paused"]:
            out(f"頻道 {name} 沒有暫停")
            return 1
        store.local_put_channel(name, paused=0, paused_at=None)
        waiting = [m for m in store.local_members(name) if m["paused"]]
        reg = _registry(cfg)
    finally:
        store.close()
    actionlog.append(cfg, "local-channel", [f"恢復本機頻道 {name}（頻道旗標；成員要各自恢復）"])
    out(f"✔ 頻道 {name} 的暫停已解除。成員仍是暫停的，要各自重新同意：")
    for m in waiting:
        out(f"  sampan local-channel join {name} {_label(reg, m['session_id'])} --resume")
    return 0
