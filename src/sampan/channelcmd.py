"""`sampan channel join / leave / list`: a person, at this machine, puts one of their sessions into a channel. Nobody else
can: not the hub's administrator, not another member, not an agent."""
import os
import time
from datetime import datetime, timezone

from . import actionlog, channel, dispatch, heartbeat, procs, remote, send
from . import hubproto as hp
from .connect import BINDINGS_CHANGED, BINDINGS_HEARD
from .status import State, status_rows_light

AGREE = ("yes", "同意")
CONFIRM_S = 30  # how long join waits for the hub's word (sampan connect polls every 10 seconds when idle)
RISKS = (
    "接上之後：",
    "- 其他成員的 agent 可以把文字送進這個 session，不用你核准。",
    "- auto 模式下，這些文字引發的動作不會逐一經過你。",
    "- 你的 agent 可以不經核准把內容傳給其他成員，包括對方要求它傳的東西。",
    "- hub 管理者讀得到明文。",
    "- 這個 agent 讀得到這台機器上的東西（其他 session 的名稱與工作目錄、它有權讀的檔案），它寫給對方的內容 sampan 不檢查。",
    "建議接一個專門的 session，工作目錄裡不要放機密。",
)


def _utcnow():
    return datetime.now(timezone.utc)


def _refuse(out, why):
    out(f"❌ {why}")
    return 2


def cmd_join(cfg, run, out, ask, name, session, *, public=None, primary=False, stdin_tty, status_fn=None, now_fn=_utcnow,
             alive=os.kill, sleep=time.sleep):
    if not cfg.mcp_confirm:
        return _refuse(out, f"{channel.REASON_CONFIRM_OFF}（關掉之後本機的 send 也不問人，別人的訊息可能一路傳到沒接上的 session）")
    if not stdin_tty:
        return _refuse(out, "channel join 要你本人在終端機執行並回答")
    if not hp.channel_name_ok(name):
        return _refuse(out, f"沒有頻道 {name!r}")
    found = send._find_session(cfg, session)
    if isinstance(found, str):
        return _refuse(out, found)
    if found.agent != "claude":
        return _refuse(out, "頻道只支援 Claude session")
    now = now_fn()
    store = remote.open_store(cfg)
    try:
        cache = channel.cached(store, now)
        handle = store.get("handle", "")
        if cache is None or not handle:
            return _refuse(out, f"{channel.REASON_STALE}；要用人的帳號登入（sampan connect login）並讓 sampan connect 在跑")
        entry = cache["channels"].get(name)
        if entry is None:
            return _refuse(out, f"你不在頻道 {name}（請管理者加你進去，加完最多一分鐘）")
        row = next((r for r in (status_fn or status_rows_light)(cfg, run) if r.id == found.id), None)
        if row is None or row.state != State.RUNNING:
            return _refuse(out, f"{found.tmux} 沒在執行")
        with dispatch.transaction(cfg.state_dir, keep_days=cfg.keep_days) as items:
            beat = heartbeat.valid(items.conn, session_id=row.id, conversation=row.sid, now=now, alive=alive,
                                   start_of=lambda pid: procs.start_time(pid, run), channel=True)
        if beat is None:
            return _refuse(out, f"{found.tmux} 沒有支援頻道的 sampan MCP：sampan mcp install，再重開那個 session")
        if why := channel.permission_problem(cfg, run, row):
            return _refuse(out, why)
        if store.local_member(found.id) is not None:
            return _refuse(out, f"{found.tmux} 已在本機頻道（一個 session 不能同時在本機頻道和 hub 頻道）：先 sampan local-channel leave")
        shown = public or found.tmux
        if not hp.channel_name_ok(shown):
            return _refuse(out, f"「{shown}」不能當別人看到的名字（只收英數、點、底線、減號，最多 32 字）：用 --as 給一個")
        if any(b["channel"] == name and b["public"] == shown and b["session_id"] != found.id for b in store.bindings()):
            return _refuse(out, f"這台機器已經有另一個 session 在 {name} 用 {shown}")
        mine = next((m for m in entry["members"] if m["handle"] == handle), None)
        if mine and found.id not in entry["bound"] and any(s["session"] == shown for s in mine["sessions"]):
            return _refuse(out, f"你的另一台機器已經在 {name} 用 {shown}：用 --as 換一個")
        out(f"頻道 {name}　你是 @{handle}　成員：" + "、".join("@" + m["handle"] for m in entry["members"]))
        if entry["charter"]:
            out("頻道公約（hub 管理者寫的）：")
            out(hp.quote(entry["charter"].rstrip("\n")))
        out("")
        for line in RISKS:
            out(line)
        out("")
        same = "（和本機的 session 名稱相同；不想讓對方知道就用 --as 換）" if shown == found.tmux else ""
        out(f"要接上的 session：{found.tmux}　別人看到的名字：{shown}{same}")
        try:
            answer = ask("同意請輸入 yes（或「同意」），其他任何輸入都取消：")
        except EOFError:
            answer = ""
        if (answer or "").strip().lower() not in AGREE:
            out("沒有接上")
            return 1
        if store.bind_exclusive(name, found.id, shown, handle, hp.iso(now_fn()) if primary else "", seat=entry["seat"]):
            return _refuse(out, f"{found.tmux} 剛接上了本機頻道（一個 session 不能同時在本機頻道和 hub 頻道）；沒有接上")
        change = hp.iso(now_fn()) + " " + hp.new_id()
        store.put(BINDINGS_CHANGED, change)
        out("等 hub 確認…")
        confirmed = _confirmed(store, change, name, found.id, entry["seat"], sleep)
    finally:
        store.close()
    if confirmed is False:
        return _refuse(out, f"沒接上：這次接上被取消了（{name} 的成員資格或這台機器的登記剛變動過）。再執行一次 sampan channel join")
    actionlog.append(cfg, "channel", [f"{found.tmux} 接上頻道 {name}（公開名 {shown}{'' if confirmed else '，hub 未確認'}）"])
    if confirmed is None:
        out(f"⚠ 已記在這台機器，但 hub 還沒確認，成員目前不一定送得到。看 sampan connect 有沒有在跑、{shown} 是否被你另一台"
            "機器用了；之後用 sampan channel list 確認")
        return 1
    out("✔ 已接上（hub 已確認）")
    return 0


def _confirmed(store, change, name, session_id, seat, sleep):
    """Wait for a channel list asked for after the hub heard of this join (`change`): True when it has the session as
    joined; False when the join was dropped meanwhile; None when it was not taken, or the hub has not said in CONFIRM_S."""
    for _ in range(CONFIRM_S):
        sleep(1)
        heard = store.get(BINDINGS_HEARD) == change  # read before the binding: the list is saved before this is
        if channel.binding_of(store, name, session_id) is None:
            return False
        if heard:
            taken = any(c["name"] == name and c.get("seat") == seat and session_id in c["bound"]
                        for c in (store.get(channel.CACHE) or {}).get("items") or ())
            return True if taken else None
    return None


def cmd_leave(cfg, out, name, session, *, now_fn=_utcnow):
    found = send._find_session(cfg, session)
    store = remote.open_store(cfg)
    try:
        # a session no longer registered can still be taken out, by the public name it joined with
        sid = None if isinstance(found, str) else found.id
        here = [b for b in store.bindings() if b["channel"] == name]
        # the session's own binding first: another session's public name may be spelled like this one's name
        b = next((b for b in here if b["session_id"] == sid), None) or next((b for b in here if b["public"] == session), None)
        if b is None:
            out(found if isinstance(found, str) else f"{found.tmux} 沒有接上頻道 {name}")
            return 1
        store.unbind(name, b["session_id"])
        store.put(BINDINGS_CHANGED, hp.iso(now_fn()) + " " + hp.new_id())
        channel.drop_queued(cfg, now_fn(), channel=name, session_id=b["session_id"], store=store)
    finally:
        store.close()
    gone = f"{session}（公開名 {b['public']}）"
    actionlog.append(cfg, "channel", [f"{gone} 離開頻道 {name}"])
    out(f"✔ {gone} 已離開頻道 {name}：排隊中的訊息已取消")
    return 0


def cmd_list(cfg, out, *, now_fn=_utcnow):
    from .registry import RegistryError, load_rows
    try:
        names = {r.id: r.tmux for r in load_rows(cfg.registry_path, codex_profile=cfg.codex.profile)}
    except RegistryError:
        names = {}
    store = remote.open_store(cfg)
    try:
        data = store.get(channel.CACHE) or {}
        fresh = channel.cached(store, now_fn()) is not None
        bound = store.bindings()
    finally:
        store.close()
    p = hp.printable
    if not data.get("items"):
        out("沒有頻道（sampan connect 沒在跑、還沒用人的帳號登入，或管理者還沒把你加進任何頻道）")
        return 0
    if not fresh:
        out(f"⚠ {channel.REASON_STALE}：下面是上次拿到的")
    handle = data.get("handle") or "?"
    for c in data["items"]:
        out(f"{p(c['name'])}" + ("（暫停中）" if c["paused"] else "") + f"　你是 @{p(handle)}")
        for b in (b for b in bound if b["channel"] == c["name"]):
            state = "已接上" if b["session_id"] in c["bound"] else "hub 還沒收下（剛接上，或這個公開名被你另一台機器用了）"
            primary = "　primary" if b["primary_at"] else ""
            out(f"  本機 {p(names.get(b['session_id'], '（已不在登記表）'))} 以 {p(b['public'])} {state}{primary}")
        for m in c["members"]:
            sessions = "、".join(f"{p(s['session'])}（{s['status'] or '?'}{'，primary' if s['primary'] else ''}）" for s in m["sessions"])
            out(f"  @{p(m['handle'])}　{sessions or '還沒接上'}")
    return 0
