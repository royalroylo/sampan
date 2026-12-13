"""What the tree tools (0.37) judge from: the data helpers shared by stop_child, restore_child and the key points.

This module grows with the tools; it starts with the things the stopping marks and the switch need:

  charge_call       the per-caller rate limit (in the same hold of tree.lock that records the call)
  gate_common / gate_stop / gate_restore   the rules of stop_child and restore_child, as pure functions of a World
  switch_on         whether the tools may act at all: [tree] enabled AND a valid enable stamp (`sampan tree enable`)

  pending_for       the unfinished dispatches that involve a session (a session with any is not stopped)
  stop_record_valid whether a `stopped_by` record still describes the session (an agent may only reattach what an
                    agent stopped, and only if nothing has started it again since)

Pure functions of what they are given where they can be; the conversation file is the one thing read from disk.
"""
import hashlib
import os
from dataclasses import dataclass
from datetime import timedelta

from . import clock, ctxcheck, lights, send, tree, update, usage
from .claude_state import find_transcript
from .codex_state import find_rollout
from .status import State
from .tmux import Tmux
from .tree import TreeError, effective_children, effective_owner, effective_parent, same_owner

OPS = ("tree_op", "wake")  # extra keys of sampan's own records (a stop or a wake-up): never somebody's pending work


def is_op(d):
    """Whether dispatch d is a tree tool's own record (stop_child / restore_child), not a message between sessions."""
    return any(d.extra.get(k) for k in OPS)


def pending_for(items, target_id, ignore=()):
    """The unfinished dispatches that involve target_id, as a list. Sent by it or to it, and not finished (queued,
    which includes a local-channel message nobody has taken, and sent, which is waiting for a reply); or finished but the
    notice that tells the target (as the sender) is still owed, because that notice is pasted into its pane.
    The tree tools' own records (tree_op, wake) and the ids in ignore never count."""
    ignore = set(ignore)
    out = []
    for d in items:
        if d.id in ignore or is_op(d):
            continue
        mine = d.from_id == target_id or d.to_id == target_id
        if not mine:
            continue
        if d.state in ("queued", "sent"):
            out.append(d)
        elif d.from_id == target_id and send._owes_notice(d, items):
            out.append(d)
    return out


def conversation_stat(cfg, row):
    """(size, mtime_ns) of the conversation file of a registry Row (Claude's transcript, Codex's rollout), or None."""
    try:
        if row.agent == "codex":
            path = find_rollout(cfg.codex.home, row.session_id)
        else:
            path = find_transcript(cfg.profiles.values(), row.session_id, prefer=row.profile)
        if path is None:
            return None
        st = os.stat(path)
        return st.st_size, st.st_mtime_ns
    except OSError:
        return None


def stop_record(cfg, row, by, at=None, agent=None):
    """The `stopped_by` record stop_child writes after the session has ended: who, when, which conversation and how the
    conversation file looked. agent: (pid, start) of the process that ended (kept for the record; it is not what makes the
    record valid, the process is gone by then)."""
    stat = conversation_stat(cfg, row)
    rec = {"by": by, "at": at or clock.now_iso(), "session_id": row.session_id,
           "transcript": {"size": stat[0], "mtime_ns": stat[1]} if stat else None}
    if agent:
        rec["agent"] = {"pid": agent[0], "start": agent[1]}
    return rec


def stop_record_valid(cfg, row, record, live_agent=None):
    """Whether `record` (a stopped_by value) still describes the session `row` (a registry Row), judged from the
    conversation itself: valid only when the conversation id is the same and the conversation file has not grown or been
    touched since. Anything else (another id, a file that changed, a record that is not ours) means it was started again
    since, and the stop counts as a person's. live_agent: (pid, start) of an agent process running in the session now;
    only then are pid and start compared (a process that is running has no need to be reattached, so this is a consistency
    check for the moment of a stop; a stopped session has no process, and the old pid never matches)."""
    if not isinstance(record, dict) or not str(record.get("by", "")).startswith("agent:"):
        return False
    if record.get("session_id") != row.session_id:
        return False
    want = record.get("transcript")
    have = conversation_stat(cfg, row)
    if want is None:  # nothing to compare then: whether a person resumed it in between cannot be told
        return False
    if not isinstance(want, dict) or have is None or (want.get("size"), want.get("mtime_ns")) != have:
        return False
    agent = record.get("agent")
    if live_agent is not None and isinstance(agent, dict) and (agent.get("pid"), agent.get("start")) != tuple(live_agent):
        return False
    return True


# ---- the switch --------------------------------------------------------------------------------------------------------------------------------

MIN_VERSION = (0, 37, 0)  # the first version that has the tools: a stamp written by anything older is no stamp
INSTALL_SLACK_S = 2  # the package's mtime and the stamp's time are both whole seconds


def never_stop_hash(ids):
    """A short digest of the never_stop ids (order does not matter), kept in the stamp so a change of the list needs a new
    `tree enable`."""
    return hashlib.sha256("\n".join(sorted(ids)).encode()).hexdigest()[:16]


def stamp_problem(cfg, tr, installed_at=update.installed_at):
    """Why the enable stamp in tree.json does not hold now ("" when it does). The stamp is bound to what it checked: the
    version, root / mode / owner, [mcp] confirm, cross_owner_stop, y10_checked for Codex, the never_stop list and the install time
    (an upgrade or a downgrade after it means a new `tree enable`). Config alone never switches anything on."""
    stamp = tree.stamp_of(tr)
    if stamp is None:
        return "沒有 enable 戳記（sampan tree enable）"
    t = cfg.tree
    if stamp.get("by") != "human":
        return "enable 戳記不是人寫的"
    version = update.base_version(str(stamp.get("version", "")))
    if version is None or version < MIN_VERSION or str(stamp.get("version", "")) != update.current_version():
        return f"enable 戳記是舊版寫的（{stamp.get('version') or '不明'}），要重新 sampan tree enable"
    if stamp.get("y10_checked") is not True or not t.y10_checked:
        return "[tree] y10_checked 要是 true，而且要和 enable 當時一樣，要重新 sampan tree enable"
    for key, now in (("root", t.root), ("mode", t.mode), ("owner", t.owner)):
        if stamp.get(key) != now:
            return f"[tree] {key} 和 enable 當時不同（{stamp.get(key)!r} → {now!r}），要重新 sampan tree enable"
    if not cfg.mcp_confirm:
        return "[mcp] confirm 不是 true"
    if t.cross_owner_stop:
        return "[tree] cross_owner_stop 要是 false（跨人要到之後的版本）"
    if t.codex_restore and not t.y10_checked:
        return "[tree] codex_restore 要搭配 y10_checked = true"
    if not t.never_stop:
        return "[tree] never_stop 是空的"
    if stamp.get("never_stop_hash") != never_stop_hash(t.never_stop):
        return "[tree] never_stop 和 enable 當時不同，要重新 sampan tree enable"
    at = clock.parse_iso(stamp.get("at"))
    if at is None:
        return "enable 戳記的時間讀不出來"
    installed = installed_at() if callable(installed_at) else installed_at
    if installed is None:
        return "查不出 sampan 的安裝時間，無法確認 enable 之後沒有升版"
    if installed > at.timestamp() + INSTALL_SLACK_S:
        return "sampan 在 enable 之後升過版或重裝過，要重新 sampan tree enable"
    return ""


def switch_on(cfg, tr, installed_at=update.installed_at):
    """(on, why not): the tools act only when [tree] enabled is true AND the stamp holds."""
    if not cfg.tree.enabled:
        return False, "總開關未開（[tree] enabled 不是 true）"
    why = stamp_problem(cfg, tr, installed_at)
    return (False, why) if why else (True, "")


# ---- the verdicts ------------------------------------------------------------------------------------------------------------------------------

HARD, TRANSIENT = "hard", "transient"  # transient: the machine is full or the target is busy; it does not use up the caller's hourly quota
HOUR_S = 3600


@dataclass(frozen=True)
class Verdict:
    ok: bool
    reason: str = ""
    kind: str = HARD
    retry_at: object = None  # a datetime: when it is worth asking again
    charged: str = ""  # charge_call: the `at` of the event this call was recorded as (for refund_call)

    def text(self):
        if self.ok or self.retry_at is None:
            return self.reason
        return f"{self.reason}（約 {self.retry_at.astimezone().strftime('%H:%M')} 之後再試）"


OK = Verdict(True)


def deny(reason, kind=HARD, retry_at=None):
    return Verdict(False, reason, kind, retry_at)


# ---- the rate limit and what a target remembers ------------------------------------------------------------------------------------------------

def _recent(events, kind, now, seconds):
    """The events of this kind within `seconds` before now, as [(time, event)] oldest first."""
    cutoff = now.timestamp() - seconds
    out = []
    for e in events:
        at = tree._event_time(e)
        if e.get("kind") == kind and at is not None and at >= cutoff:
            out.append((at, e))
    return sorted(out, key=lambda x: x[0])


def rate_of(cfg, caller_id):
    """Calls per hour: the root gets root_rate, anyone else parent_rate (stop_child and restore_child together)."""
    t = cfg.tree
    return t.root_rate if t.root and caller_id == t.root else t.parent_rate


def charge_call(cfg, caller_id, now):
    """Record one call of stop_child / restore_child under the caller and check the hourly limit, in one hold of tree.lock
    (two calls at once cannot both see room). Every call counts, a refused one too: probing with invalid targets is not
    free. A call the limit itself refuses is not recorded (or the limit would never lift). Returns the Verdict (charged =
    the event's time, for refund_call)."""
    limit, state = rate_of(cfg, caller_id), {}

    def fn(rt):
        recent = _recent(rt.events_of("caller", caller_id), "call", now, HOUR_S)
        if len(recent) >= limit:
            state["why"] = deny(f"每小時最多 {limit} 次停止／接回，這一小時已用完", HARD,
                                datetime_from(recent[0][0] + HOUR_S))
            return
        rt.add_event("caller", caller_id, "call", now)
        state["at"] = now.isoformat(timespec="seconds")
    try:
        tree.edit_runtime(cfg.state_dir, fn, now=now)
    except TreeError as e:
        return deny(f"記不了頻率（{e}），不執行")
    return state.get("why") or Verdict(True, charged=state["at"])


def datetime_from(ts):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ts, timezone.utc)


def refund_call(cfg, caller_id, charged, now):
    """A call that came to nothing but a transient refusal (machine full, target busy) does not use up the quota: its event
    becomes a `transient` one. Never raises; a failed refund only costs the caller one call of its hour."""
    def fn(rt):
        for e in rt.events_of("caller", caller_id, "call"):
            if e.get("at") == charged:
                e["kind"] = "transient"
                return
    try:
        tree.edit_runtime(cfg.state_dir, fn, now=now)
    except (TreeError, OSError):
        return False
    return True


def record_target_event(cfg, target_id, kind, now):
    """A `stop` or `restore` that happened to a target: the cooldown and the regrace count these. Raises TreeError."""
    tree.edit_runtime(cfg.state_dir, lambda rt: rt.add_event("target", target_id, kind, now), now=now)


# ---- the world a verdict is judged from --------------------------------------------------------------------------------------------------------

class World:
    """What the rules look at, read once: the config, tree.json, tree-runtime.json, the registry rows, a StatusRow per
    session (with activity), the dispatches, tmux attach times and the lights' own sources. Plain data: the rules are
    functions of it and the tests build it by hand."""

    def __init__(self, cfg, tr, rt, rows, status, items, attach, seen, now):
        self.cfg, self.tree, self.rt, self.rows, self.items = cfg, tr, rt, rows, items
        self.attach, self.seen, self.now = attach or {}, seen or {}, now
        self.by_id = {r.id: r for r in rows if r.id}
        self.status = {s.id: s for s in status if s.id}
        self.replied = lights.replied_at(items)


def build_world(cfg, run, now, *, status_fn=None, items=None):
    """Read the machine for the rules. Raises on what cannot be read (the tool then refuses): registry, tree.json, the
    dispatches. A runtime file that cannot be read raises TreeError too (the rate limit would be blind)."""
    from . import dispatch
    from . import status as status_mod
    from .registry import load_rows
    rows = load_rows(cfg.registry_path, codex_profile=cfg.codex.profile)
    tr = tree.load(cfg.state_dir)
    rt = tree.load_runtime(cfg.state_dir)
    status = (status_fn or status_mod.status_rows)(cfg, run)
    items = dispatch.load(cfg.state_dir) if items is None else items
    attach = Tmux(run).attach_times()
    if attach is None:
        raise OSError("讀不到 tmux，無法確認有沒有人接在上面")
    return World(cfg, tr, rt, rows, status, items, attach, lights.load_seen(cfg.state_dir), now)


# ---- the rules --------------------------------------------------------------------------------------------------------------------------------

def gate_common(w, caller_id, target_id):
    """The switch and the common rules: the tool may act, the caller is a registered session of this machine, the target is its
    effective direct child of the same owner, and it is not on never_stop. (0.37: no root privilege, nothing across owners.)"""
    on, why = switch_on(w.cfg, w.tree)
    if not on:
        return deny(why)
    caller = w.by_id.get(caller_id) if caller_id else None
    if caller is None:
        return deny("呼叫的不是登記過的 session")
    if caller.state == "retired":
        return deny("呼叫的 session 已是 retired")
    if caller.agent == "codex":
        return deny("0.37 不開放 Codex session 當上級用這個工具")
    target = w.by_id.get(target_id) if target_id else None
    if target is None:
        return deny("找不到這個 session（登記表裡沒有）")
    if target.state == "retired":
        return deny(f"{target.tmux} 已是 retired")
    if target_id == caller_id or effective_parent(w.tree, target_id) != caller_id:
        return deny(f"{target.tmux} 不是你的直屬下級（上下級要由人用 sampan tree parent 設定，new_session 記的要人確認）")
    oc, op = effective_owner(w.cfg, w.tree, target)[0], effective_owner(w.cfg, w.tree, caller)[0]
    if not same_owner(oc, op, w.cfg.tree.mode):
        return deny(f"{target.tmux} 和你不是同一個 owner（0.37 不能跨 owner）")
    if target_id in w.cfg.tree.never_stop:
        return deny(f"{target.tmux} 在 [tree] never_stop 裡，不能由 agent 停或接回")
    return OK


def _stopped_within(w, target_id, kind, minutes):
    """The time of the latest `kind` event of the target that is within `minutes`, or None."""
    if minutes <= 0:
        return None
    recent = _recent(w.rt.events_of("target", target_id), kind, w.now, minutes * 60)
    return datetime_from(recent[-1][0]) if recent else None


def gate_stop(w, caller_id, target_id, ignore=()):
    """The rules of a stop (and the regrace): only an idle, unwatched session with nothing pending and nothing running under it.
    ignore: dispatch ids that are not somebody else's work (the call's own record)."""
    target, cfg = w.by_id[target_id], w.cfg
    st = w.status.get(target_id)
    if st is None or st.state is not State.RUNNING:
        return deny(f"{target.tmux} 現在沒有在跑")
    if target.agent == "codex":
        return deny("0.37 不開放停 Codex session（判斷不出它的輸入框有沒有字）")
    if st.agent_status in ("busy", "working", "shell"):
        return deny(f"{target.tmux} 忙碌中（{st.agent_status}），不停", TRANSIENT)
    if st.agent_status != "idle":
        return deny(f"{target.tmux} 的狀態不是閒置（{st.agent_status}，可能在等權限或信任提示），不停")
    from .session_run import in_worktree
    if in_worktree(target.agent, target.cwd):
        return deny(f"{target.tmux} 是 worktree session，停的時候會問要不要刪 worktree，不由 agent 停")
    if tree.stopping_of(w.rt, target_id, w.now) is not None:
        return deny(f"{target.tmux} 正在被停止，等它結束", TRANSIENT)
    busy_op = next((d for d in w.items if is_op(d) and d.id not in ignore and d.to_id == target_id and d.state in ("queued", "sent")), None)
    if busy_op is not None:
        return deny(f"{target.tmux} 已經有一個 stop_child／restore_child 在進行（派工 {busy_op.id}），等它結束", TRANSIENT)
    pending = pending_for(w.items, target_id, ignore)
    if pending:
        return deny(f"{target.tmux} 還有未完成的派工（{'、'.join(d.id for d in pending[:3])}），不停")
    running = [by.tmux for k in w.tree.children(target_id) if (by := w.by_id.get(k)) is not None
               and (s := w.status.get(k)) is not None and s.state is State.RUNNING]
    if running:
        return deny(f"{target.tmux} 底下還有在跑的 session（{'、'.join(running[:3])}），先處理它們")
    if (w.attach.get(st.name) or (0, None))[0] > 0:
        return deny(f"有人接在 {target.tmux} 的 tmux 上，不停")
    attached, last = (w.attach.get(st.name) or (0, None))
    answered = [clock.parse_iso(d.done_at) for d in w.items
                if d.state == "done" and d.from_id == target_id and d.to_id == caller_id and not is_op(d)]
    replied = max([t for t in answered + [w.replied.get(st.name)] if t is not None], default=None)
    if lights.light(st, attached=attached, last_attached=last, seen=w.seen.get(st.name), replied=replied) == lights.UNSEEN:
        return deny(f"{target.tmux} 剛做完一件事，還沒有人看過（待看），不停")
    if cfg.tree.idle_min > 0:
        if st.last is None:
            return deny(f"讀不到 {target.tmux} 最後一次活動的時間，不停")
        ready = st.last + timedelta(minutes=cfg.tree.idle_min)
        if w.now < ready:
            return deny(f"{target.tmux} 最近 {cfg.tree.idle_min} 分鐘內還有活動，不停", HARD, ready)
    again = _stopped_within(w, target_id, "restore", cfg.tree.regrace_min)
    if again is not None:
        return deny(f"{target.tmux} 剛被接回，{cfg.tree.regrace_min} 分鐘內不再停",
                    HARD, again + timedelta(minutes=cfg.tree.regrace_min))
    return OK


def usage_hot(cfg, row, now):
    """The usage windows of the target's profile that are at 80% or more: [] when fine or unknown."""
    p = cfg.all_profiles.get(row.profile)
    if row.agent == "codex":
        u = usage.codex_profile_usage(cfg, p) if p is not None else None
    else:
        u = usage.saved_usage(cfg, row.profile)
    return usage.near_limit(u, now)


def gate_restore(w, caller_id, target_id, *, tokens_fn=ctxcheck.context_tokens, hot_fn=usage_hot):
    """The rules of a reattach and the cooldown: reattach only what this caller stopped itself and nobody started again, while the
    profile has quota and the conversation is small. The full-machine rule is the limits check the tool makes."""
    target, cfg = w.by_id[target_id], w.cfg
    st = w.status.get(target_id)
    if st is None:
        return deny(f"讀不到 {target.tmux} 現在的狀態，不接回")
    if st.state is State.RUNNING:
        return deny(f"{target.tmux} 已經在跑")
    if st.state not in (State.STOPPED,):
        return deny(f"{target.tmux} 的狀態是 {st.display}，不接回")
    if target.agent == "codex":
        return deny("0.37 的 agent 不接回 Codex session")
    record = (w.rt.targets.get(target_id) or {}).get("stopped_by")
    if not isinstance(record, dict) or record.get("by") != f"agent:{caller_id}":
        return deny(f"{target.tmux} 不是你用 stop_child 停的（人停的、別人停的、或記錄遺失），只有人能接回")
    if not stop_record_valid(cfg, target, record):
        return deny(f"{target.tmux} 停了之後又被啟動或動過，當作人停的，只有人能接回")
    since = _stopped_within(w, target_id, "stop", cfg.tree.cooldown_min)
    if since is not None:
        return deny(f"{target.tmux} 剛被停，{cfg.tree.cooldown_min} 分鐘內不接回", HARD,
                    since + timedelta(minutes=cfg.tree.cooldown_min))
    hot = hot_fn(cfg, target, w.now)
    if hot:
        return deny(f"{target.tmux} 所在 profile 的額度已用到八成以上（{'、'.join(hot)}），不接回")
    tokens = tokens_fn(cfg, target.agent, target.profile, target.session_id)
    if tokens is None:
        return deny(f"量不到 {target.tmux} 的 context，不接回")
    if tokens > cfg.tree.soft_ctx:
        return deny(f"{target.tmux} 的 context 約 {ctxcheck.need_k(tokens)}k，超過 {ctxcheck._k(cfg.tree.soft_ctx)}k：要由它的負責人決定，不能由 agent 接回")
    return OK


def stoppable(w, caller_id):
    """The names of the caller's direct children it could stop right now (the list a refused restore gives back)."""
    out = []
    for cid in effective_children(w.tree, caller_id):
        if cid in w.by_id and gate_common(w, caller_id, cid).ok and gate_stop(w, caller_id, cid).ok:
            out.append(w.by_id[cid].tmux)
    return out
