"""`sampan wake on | off | list` (0.38). Switching is for a person at a terminal only (caller is the terminal and stdin /
stdout are ttys, as `sampan notify test`); no MCP tool changes it. Listing is for anyone."""
from datetime import datetime, timezone

from . import actionlog, channel, wakeswitch
from .send import _find_session
from .status import State, status_rows_light
from .treecmd import _default_isatty, _guard

USAGE = "sampan wake on <session> | off <session> | list"
EXPLAIN = ("開了之後：{name} 加入的 hub 頻道裡，任何成員傳訊息來，sampan connect 都會在它停著時把它接回來；"
           "從現在起閒置超過 {minutes} 分鐘（[wake] idle_stop_min）會由 sampan connect 自動停（跟 sampan stop 一樣，背景有工作就不停）。"
           "叫不醒（數量滿、記憶體紅燈）時訊息照樣排隊，並通知 owner（[notify.<owner>]）。關掉：sampan wake off {name}")


def _now():
    return datetime.now(timezone.utc)


def cmd_wake(cfg, run, out, action, names, *, isatty=None, pid=None, lookup=None, now_fn=_now, status_fn=None,
             permission=None):
    """Exit codes: 0 done / listed, 2 refused or a wrong command line."""
    if action == "list":
        if names:
            out(f"❌ 用法：{USAGE}")
            return 2
        return _list(cfg, run, out, status_fn)
    if action not in ("on", "off") or len(names) != 1:
        out(f"❌ 用法：{USAGE}")
        return 2
    name = names[0]
    kind, tty, problem = _guard(cfg, run, pid, lookup, isatty or _default_isatty)
    if problem:
        actionlog.append(cfg, "wake", [f"wake {action} {name} 拒絕：不是本人在終端機 caller={kind} tty={'有' if tty else '無'}"])
        out(problem)
        return 2
    reg = _find_session(cfg, name)
    if isinstance(reg, str):
        out(f"❌ {reg}")
        return 2
    if not reg.id:
        out(f"❌ {reg.tmux} 在登記表裡還沒有 id（先 sampan save）")
        return 2
    try:
        if action == "off":
            had = wakeswitch.set_off(cfg.state_dir, reg.id)
            _bindings_changed(cfg)
            actionlog.append(cfg, "wake", [f"wake off {reg.tmux}#{reg.id[:8]}"])
            out(f"已關閉 {reg.tmux} 的叫醒與閒置停" if had else f"{reg.tmux} 本來就沒開叫醒")
            return 0
        if reg.agent != "claude":
            out(f"❌ {reg.tmux} 是 {reg.agent}：0.38 只有 Claude session 能開叫醒")
            return 2
        if reg.state == "retired":
            out(f"❌ {reg.tmux} 已 retired，不能開叫醒（要的話先 sampan activate {reg.tmux}）")
            return 2
        row = next((r for r in (status_fn or status_rows_light)(cfg, run) if r.id == reg.id), None)
        if row is not None and row.state == State.RUNNING:
            why = (permission or channel.permission_problem)(cfg, run, row)
            if why:
                out(f"❌ {reg.tmux} 不能開叫醒：{why}")
                return 2
        wakeswitch.set_on(cfg.state_dir, reg.id, now_fn(), tty=_tty_name())
    except wakeswitch.WakeError as e:
        out(f"❌ {e}；什麼都沒改")
        return 2
    _bindings_changed(cfg)
    actionlog.append(cfg, "wake", [f"wake on {reg.tmux}#{reg.id[:8]}"])
    owner = cfg.limits.owner_of(reg.profile)
    mine = cfg.limits.owner_of(_default_profile(cfg))
    out(f"已開啟 {reg.tmux} 的叫醒")
    if owner != mine:
        out(f"⚠ 這是 {owner or '（未分 owner）'} 的 session，開了之後它的頻道訊息會叫醒它")
    out(EXPLAIN.format(name=reg.tmux, minutes=cfg.wake.idle_stop_min))
    told = wakeswitch.notice_owner(cfg, reg.profile)
    if not told or told not in cfg.notify:
        out(f"⚠ 沒有 [notify.{told or '<owner>'}]：叫不醒或叫醒失敗時只會寫 actions.log，不會通知"
            "（設好後用 sampan notify test 確認）")
    return 0


def _bindings_changed(cfg):
    """The hub hears the new idle/offline at the next pass, not up to a minute later (as channel join/leave do)."""
    from pathlib import Path

    from .remote_store import DB_FILE
    if not (Path(cfg.state_dir) / DB_FILE).exists():
        return  # never connected: nothing to tell, and nothing to create
    try:
        from . import hubproto as hp
        from . import remote
        from .connect import BINDINGS_CHANGED
        store = remote.open_store(cfg)
        try:
            store.put(BINDINGS_CHANGED, hp.iso(_now()) + " " + hp.new_id())
        finally:
            store.close()
    except Exception:  # noqa: BLE001  the next minute's hello says it anyway
        pass


def _default_profile(cfg):
    try:
        return cfg.default_profile.name
    except (AttributeError, StopIteration):
        return ""


def _tty_name():
    import os
    import sys
    try:
        return os.ttyname(sys.stdin.fileno())
    except (OSError, AttributeError, ValueError):
        return ""


def _list(cfg, run, out, status_fn):
    try:
        ents = wakeswitch.load(cfg.state_dir)
    except wakeswitch.WakeError as e:
        out(f"❌ {e}（讀不到時一律當成全部關閉）")
        return 2
    if not ents:
        out("沒有 session 開了叫醒")
        return 0
    from .registry import RegistryError, load_rows
    try:
        regs = {r.id: r for r in load_rows(cfg.registry_path, codex_profile=cfg.codex.profile)}
    except RegistryError as e:
        out(f"❌ {e}")
        return 2
    for sid, e in sorted(ents.items(), key=lambda kv: (regs[kv[0]].tmux if kv[0] in regs else "~" + kv[0])):
        reg = regs.get(sid)
        name = reg.tmux if reg else f"（已不在登記表：{sid[:8]}）"
        owner = cfg.limits.owner_of(reg.profile) if reg else ""
        bits = [f"owner {owner or '-'}", f"開啟 {e.get('set_at') or '?'}"]
        if e.get("last_wake_at"):
            bits.append(f"最近叫醒 {e['last_wake_at']}")
        if reg is not None and reg.state == "retired":
            bits.append("retired，不會叫醒")
        if e.get("suspended"):
            bits.append(f"暫停：{(e['suspended'] or {}).get('why') or '連續失敗'}（sampan wake on {name} 解除）")
        elif e.get("fails"):
            bits.append(f"連續失敗 {e['fails']} 次")
        out(f"{name}：" + "，".join(bits))
    return 0
