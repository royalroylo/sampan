"""The dispatch-shaped record of a tree tool's action (stop_child, restore_child) and the helper that does the stop.

A stop takes longer than a tool call may, and the parent that asked can end before it is over. So stop_child writes a
dispatch (extra["tree_op"]) that dispatch_result, cancel and the completion notice already know, and starts `sampan
tree-op run <id>` in a process of its own (it survives the parent). The record is not a message: nothing is pasted anywhere,
no watcher judges a reply for it (send.advance hands it to advance_op, which only asks whether the helper is alive).

The helper obeys the same rules again under the dispatches lock (nothing that was true at the call is trusted), marks the
target `stopping` in the same transaction that makes the record `committed` (from then on it cannot be cancelled), and
then runs the ordinary stop (session_run.cmd_stop: the same idle, worktree and several-agents checks a person's stop makes).
"""
import os
import subprocess
import sys
import time
from dataclasses import replace
from datetime import timezone

from . import actionlog, clock, dispatch, procs, tree
from .screens import claude_input_state
from .tmux import Tmux

TREE_OP = "tree_op"
STATE = "tree_op_state"  # "committed": the stop is under way, the record cannot be cancelled any more
HELPER = "tree_helper"  # {"pid", "start"} of the helper that claimed it
GRACE_S = 30  # a record with no helper pid yet is given this long (from its creation) before it counts as lost
START_S = 60  # a helper only claims a record this young (an old one is not run by a late `tree-op run`)
LOG_FILE = "tree-op.log"


def is_tree_op(d):
    return bool(d.extra.get(TREE_OP))


def _iso(now):
    return now.isoformat(timespec="seconds")


class Conflict(Exception):
    """A second stop or reattach of a session that already has one open."""


def _text(kind, target):
    return f"{'停止' if kind == 'stop' else '接回'} {target.tmux}"


def create(cfg, caller, target, kind, now):
    """Record the op (state sent, nothing queued for delivery). `caller` is the registry Row of the parent. A copy of it."""
    with dispatch.transaction(cfg.state_dir, keep_days=cfg.keep_days) as items:
        open_ = next((x for x in items if x.to_id == target.id and x.state in ("queued", "sent") and is_tree_op(x)), None)
        if open_ is not None:  # checked in the transaction that writes: two calls at once cannot both pass
            raise Conflict(f"{target.tmux} 已經有一個停止在進行（派工 {open_.id}），等它結束")
        did = dispatch.new_id(items.ids)
        text = _text(kind, target)
        dispatch.write_outbox(cfg.state_dir, did, text)
        d = dispatch.Dispatch(did, caller.tmux, caller.profile, caller.agent, target.tmux, target.agent, target.profile, text,
                              "sent", _iso(now), sent_at=_iso(now), notify=True, from_kind="session", to_id=target.id,
                              from_id=caller.id, raw=True, status="pasted", extra={TREE_OP: kind})
        items.append(d)
        return replace(d)


def _set_helper(cfg, did, pid, start):
    with dispatch.transaction(cfg.state_dir, keep_days=cfg.keep_days, ids=[did]) as items:
        d = next((x for x in items if x.id == did), None)
        if d is not None and not d.extra.get(HELPER):
            d.extra = {**d.extra, HELPER: {"pid": pid, "start": start}}


def helper_env(cfg):
    keep = ("PATH", "HOME", "TMUX_TMPDIR", "TMPDIR", "LANG", "LC_ALL", "USER", "SAMPAN_CONFIG", "SAMPAN_STATE_DIR", "XDG_STATE_HOME")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env["SAMPAN_STATE_DIR"] = str(cfg.state_dir)
    return env


def spawn_helper(cfg, run, did, *, popen=subprocess.Popen):
    """Start `sampan tree-op run <did>` detached from this process (and the agent above it), and write its pid and start
    time into the record at once: a record with no pid is only trusted for GRACE_S. Returns the pid, or None when it
    could not be started (the record then fails by itself after GRACE_S)."""
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    try:
        with open(cfg.state_dir / LOG_FILE, "ab") as log:
            os.chmod(cfg.state_dir / LOG_FILE, 0o600)
            argv = [sys.executable, "-m", "sampan", "tree-op", "run", did]
            proc = popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True, env=helper_env(cfg),
                         close_fds=True)
    except OSError:
        return None
    try:
        _set_helper(cfg, did, proc.pid, procs.start_time(proc.pid, run))
    except Exception:  # noqa: BLE001  the helper claims it itself in that case
        pass
    return proc.pid


def helper_alive(run, helper):
    """Whether the process the record names is still that process (a reused pid has another start time)."""
    if not isinstance(helper, dict) or not isinstance(helper.get("pid"), int):
        return False
    start = procs.start_time(helper["pid"], run)
    return start is not None and (helper.get("start") is None or start == helper.get("start"))


def advance_op(cfg, run, d, now, finish):
    """send.advance for a tree op: only ask whether the helper is alive. Never judges a reply."""
    if d.state != "sent" or not is_tree_op(d):
        return
    helper = d.extra.get(HELPER)
    if helper:
        if not helper_alive(run, helper):
            finish(d, "failed", now, "helper 已結束，結果不明（sampan status 看那個 session 現在的狀態）")
        return
    made = clock.parse_iso(d.created)
    if made is not None and (now - made).total_seconds() > GRACE_S:
        finish(d, "failed", now, "helper 沒有啟動，沒有動作")


def cancel_refusal(d):
    if is_tree_op(d) and d.extra.get(STATE) == "committed":
        return f"派工 {d.id} 已經在執行，不能取消（停止進行中）"
    return None


# ---- the helper ---------------------------------------------------------------------------------------------------------------------------------

class Stop(Exception):
    """The stop does not go on; the message is the reason the record fails with."""


def _log(cfg, line):
    actionlog.append(cfg, "tree", [" ".join(line.split())])


def _claim(cfg, run, did, now):
    """Mark the record as this process's, or raise Stop. Only a fresh, unfinished, unclaimed tree_op record is taken."""
    me = os.getpid()
    with dispatch.transaction(cfg.state_dir, keep_days=cfg.keep_days, ids=[did]) as items:
        d = next((x for x in items if x.id == did), None)
        if d is None or not is_tree_op(d) or d.extra.get(TREE_OP) != "stop":
            raise Stop("不是停止的派工紀錄")
        if d.state != "sent":
            raise Stop(f"派工 {did} 已經是「{d.state}」")
        made = clock.parse_iso(d.created)
        if made is None or (now - made).total_seconds() > START_S:
            raise Stop("紀錄太舊，不執行")
        mine = {"pid": me, "start": procs.start_time(me, run)}
        have = d.extra.get(HELPER)
        if have and have.get("pid") != me and helper_alive(run, have):
            raise Stop("已經有別的 helper 認領了")
        d.extra = {**d.extra, HELPER: mine}
        return replace(d)


def _fail(cfg, did, now, reason):
    from . import send
    with dispatch.transaction(cfg.state_dir, keep_days=cfg.keep_days, ids=[did]) as items:
        d = next((x for x in items if x.id == did), None)
        if d is not None and d.state == "sent":
            send._finish(d, "failed", now, reason)
            d.status = "failed"


def _done(cfg, did, now, reply):
    from . import send
    with dispatch.transaction(cfg.state_dir, keep_days=cfg.keep_days, ids=[did]) as items:
        d = next((x for x in items if x.id == did), None)
        if d is not None and d.state == "sent":
            send._finish(d, "done", now, "", reply)
            d.status = "replied"


def input_is_empty(cfg, run, st):
    """Whether the Claude in this session's pane has an empty input box (nothing typed that /exit would wipe with C-u).
    False when it cannot be told."""
    tmux = Tmux(run)
    panes = [p for p in (tmux.panes() or []) if p.session == st.name]
    if len(panes) != 1:
        return False
    return claude_input_state(tmux.capture(panes[0].pane_id, escapes=True)) == "empty"


def run_stop(cfg, run, did, out, *, now_fn=clock.now_dt, sleep=time.sleep, stop_fn=None, world_fn=None, empty_fn=None):
    """The helper's work: returns 0 when the session was stopped, else 2 (the record says why). Never leaves `stopping` set."""
    from . import limits, session_run, treegate
    stop_fn = stop_fn or session_run.cmd_stop
    world_fn = world_fn or treegate.build_world
    empty_fn = empty_fn or input_is_empty
    now = now_fn()
    try:
        d = _claim(cfg, run, did, now)
    except Stop as e:
        out(f"❌ {e}")
        return 2
    caller_id, target_id = d.from_id, d.to_id
    marked = False
    keep_mark = False
    try:
        try:
            with dispatch.transaction(cfg.state_dir, keep_days=cfg.keep_days, ids=[did]) as items:
                cur = next((x for x in items if x.id == did), None)
                if cur is None or cur.state != "sent":
                    raise Stop("這筆派工已經被取消或結束，沒有動作")
                w = world_fn(cfg, run, now, items=list(items))
                v = treegate.gate_common(w, caller_id, target_id)
                if v.ok:
                    v = treegate.gate_stop(w, caller_id, target_id, ignore=(did,))
                if not v.ok:
                    raise Stop(v.text())
                st = w.status[target_id]
                if not empty_fn(cfg, run, st):
                    raise Stop(f"{st.name} 的輸入框有還沒送出的字（或判斷不出來），不停，免得清掉它")
                cur.extra = {**cur.extra, STATE: "committed"}
                mark = {"pid": os.getpid(), "start": procs.start_time(os.getpid(), run), "at": _iso(now_fn()), "op": "stop"}
                tree.edit_runtime(cfg.state_dir, lambda rt: rt.target(target_id).__setitem__("stopping", mark), now=now)
                marked = True
        except (OSError, dispatch.DispatchError, tree.TreeError) as e:
            raise Stop(f"沒有動作：{e}") from e
        name = w.by_id[target_id].tmux
        _log(cfg, f"tree stop_child {name}#{target_id[:8]} 上級={w.by_id[caller_id].tmux}#{caller_id[:8]} 開始 "
                  f"context={st.tokens or '?'} profile={st.profile} caller=session tty=無")
        stopped, left, why, timed = [], [], {}, []
        lines = []
        beat = _Heartbeat(cfg, target_id, now_fn)  # cmd_stop saves first, which has no time limit: the mark must outlast it
        beat.start()
        try:
            stop_fn(cfg, run, lines.append, names=[name], timeout=limits.STOP_WAIT_S, stopped=stopped, left=left, why=why,
                    timed=timed, sleep=sleep)
        finally:
            beat.stop()
        finished = now_fn()
        if name not in stopped:
            reason = why.get(name) or "沒有停成"
            if name in timed or why.get(name) in (session_run.BG_OPEN, session_run.BG_MAYBE):
                keep_mark = True  # the pane may still hold /exit or an open question: the mark runs out by itself, nothing is pasted meanwhile
                if reason not in (session_run.BG_OPEN, session_run.BG_MAYBE, *session_run.BG_LATE.values()):  # those say what is on the screen
                    reason += "；沒結束，畫面停在什麼不明（可能是 /exit 還在輸入框，也可能是選單或問題），sampan 沒有再按鍵，請 sampan status 看看或請人處理"
            raise Stop(f"{name} {reason}")
        note = ""
        try:
            from .registry import load_rows
            row = next((r for r in load_rows(cfg.registry_path, codex_profile=cfg.codex.profile) if r.id == target_id), None)
            record = treegate.stop_record(cfg, row, f"agent:{caller_id}") if row is not None else None

            def fn(rt):
                if record is not None:
                    rt.target(target_id)["stopped_by"] = record
                rt.add_event("target", target_id, "stop", finished)
            tree.edit_runtime(cfg.state_dir, fn, now=finished)
        except Exception as e:  # noqa: BLE001  the session is stopped: say it, and say what was lost
            note = f"（停好了，但沒記下是你停的：{e}；之後 restore_child 接不回，要由人接回）"
        _done(cfg, did, finished, f"已停止 {name}{note}")
        _log(cfg, f"tree stop_child {name}#{target_id[:8]} 結果=ok {note}")
        return 0
    except Stop as e:
        _fail(cfg, did, now_fn(), str(e))
        _log(cfg, f"tree stop_child #{target_id[:8]} 結果=拒絕：{e}")
        out(f"❌ {e}")
        return 2
    except Exception as e:  # noqa: BLE001  whatever it was, the record must not stay `sent` for ever
        _fail(cfg, did, now_fn(), f"停止時出了意外：{type(e).__name__}: {e}")
        _log(cfg, f"tree stop_child #{target_id[:8]} 結果=拒絕：意外 {type(e).__name__}")
        return 2
    finally:
        if marked and not keep_mark:
            _unmark(cfg, target_id, now_fn)


class _Heartbeat:
    """Renews the `at` of this process's own stopping mark every BEAT_S while a stop runs, so tree.STOPPING_S never runs out
    in the middle of it (a slow save). Stops when the stop ends; a mark that is not this process's is never touched."""
    BEAT_S = 30
    MAX_S = 600  # a stop that has not ended by now is stuck: the mark is left to run out

    def __init__(self, cfg, target_id, now_fn, every=None):
        import threading
        self.cfg, self.target_id, self.now_fn = cfg, target_id, now_fn
        self.every = self.BEAT_S if every is None else every
        self._began = time.monotonic()
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        self._done.set()
        self._thread.join(timeout=5)

    def beat(self):
        me = os.getpid()
        now = self.now_fn()

        def fn(rt):
            mark = (rt.targets.get(self.target_id) or {}).get("stopping")
            if isinstance(mark, dict) and mark.get("pid") == me:
                mark["at"] = _iso(now)
        try:
            tree.edit_runtime(self.cfg.state_dir, fn, now=now)
        except Exception:  # noqa: BLE001  the next beat tries again
            pass

    def _run(self):
        while not self._done.wait(self.every):
            if time.monotonic() - self._began > self.MAX_S:
                return
            self.beat()


def _unmark(cfg, target_id, now_fn):
    """Drop `stopping` (only that: a stopped_by written a moment ago stays)."""
    def fn(rt):
        holder = rt.targets.get(target_id)
        mark = holder.get("stopping") if holder else None
        if isinstance(mark, dict) and mark.get("pid") == os.getpid():  # only the one this process wrote
            holder.pop("stopping", None)
    try:
        tree.edit_runtime(cfg.state_dir, fn, now=now_fn())
    except Exception:  # noqa: BLE001  it expires by itself after tree.STOPPING_S
        pass


# ---- restore_child ------------------------------------------------------------------------------------------------------------------------------
# Not a tree_op: it is an ordinary reattach dispatch (restore + wake + tree flags) that the existing machinery moves, so there is one
# queue, one phase and one count of "reattaching now" for it and for a person's `send --restore`. The helper only keeps pushing it
# along (the parent may end first), for at most RESTORE_HELPER_S, and leaves the record to the watchers after that.

RESTORE_HELPER_S = 300


def create_restore(cfg, caller, target, now):
    """The wake record, written only when no ordinary reattach of the target waits and this caller has none under way (both
    checked in the same transaction that writes it: two calls at once cannot both pass). Raises Conflict."""
    from . import send_restore
    with dispatch.transaction(cfg.state_dir, keep_days=cfg.keep_days) as items:
        for x in items:
            if (x.to_id != target.id or x.state not in ("queued", "sent") or not x.extra.get(send_restore.RESTORE)
                    or x.extra.get("wake_channel")):  # a channel message that may wake it (0.38) is no reattach of anyone's
                continue
            if x.extra.get("wake") and x.from_id == caller.id:
                raise Conflict(f"你已經在接回 {target.tmux}（派工 {x.id}），等它結束")
            if not x.extra.get("wake") and x.state == "queued":
                raise Conflict(f"{target.tmux} 已經有一個接回在排隊（派工 {x.id}），不重複")
        did = dispatch.new_id(items.ids)
        dispatch.write_outbox(cfg.state_dir, did, "喚醒")
        d = dispatch.Dispatch(did, caller.tmux, caller.profile, caller.agent, target.tmux, target.agent, target.profile, "喚醒",
                              "queued", _iso(now), notify=True, from_kind="session", to_id=target.id, from_id=caller.id, raw=True,
                              status="queued", extra={send_restore.RESTORE: True, "tree": True, "wake": True})
        items.append(d)
        return replace(d)


WAKE_MAX_AGE_S = 600  # a wake record that waited longer is never launched (it was asked for a moment, not for later)


def recheck_restore(cfg, run, d, now, *, world_fn=None):
    """The rules of restore_child again, right before a launch (the helper and the watchers both use it): the switch and the
    stamp, then gate_common and gate_restore on a fresh World that does not count the record itself. "" when it may go, else why not."""
    from . import treegate
    try:
        on, why = treegate.switch_on(cfg, tree.load(cfg.state_dir))
        if not on:
            return why
        if (now - clock.parse_iso(d.created)).total_seconds() > WAKE_MAX_AGE_S:
            return "這個接回的要求已經放太久，不執行（請重新呼叫 restore_child）"
        others = [x for x in dispatch.load(cfg.state_dir) if x.id != d.id]
        w = (world_fn or treegate.build_world)(cfg, run, now, items=others)
        if d.from_id not in w.by_id or d.to_id not in w.by_id:
            return "呼叫者或目標已不在登記表"
        v = treegate.gate_common(w, d.from_id, d.to_id)
        if v.ok:
            v = treegate.gate_restore(w, d.from_id, d.to_id)
        return "" if v.ok else v.text()
    except Exception as e:  # noqa: BLE001  not knowing is a no
        return f"讀不到狀態（{type(e).__name__}），不接回"


def fail_wake(cfg, did, why, now):
    with dispatch.transaction(cfg.state_dir, keep_days=cfg.keep_days, ids=[did]) as items:
        for x in items:
            if x.id == did and x.state == "queued":
                x.state, x.done_at, x.reason, x.reply = "failed", now.astimezone(timezone.utc).isoformat(timespec="seconds"), why, None


def run_restore(cfg, run, did, out, *, now_fn=clock.now_dt, sleep=time.sleep, monotonic=time.monotonic):
    """The helper of a restore_child record: advance it until it is over or RESTORE_HELPER_S has passed. 0 when it ended done."""
    from . import send
    me = os.getpid()
    with dispatch.transaction(cfg.state_dir, keep_days=cfg.keep_days, ids=[did]) as items:
        d = next((x for x in items if x.id == did), None)
        if d is None or not (d.extra.get("wake") and d.extra.get("tree")):
            out("❌ 不是接回的派工紀錄")
            return 2
        made = clock.parse_iso(d.created)
        if d.state != "queued" or made is None or (now_fn() - made).total_seconds() > START_S:
            out("❌ 這筆已經結束或太舊，不執行")
            return 2
        have = d.extra.get(HELPER)
        if have and have.get("pid") != me and helper_alive(run, have):
            out("❌ 已經有別的 helper 認領了")
            return 2
        d.extra = {**d.extra, HELPER: {"pid": me, "start": procs.start_time(me, run)}}
    start = monotonic()
    while True:
        cur = next((x for x in dispatch.load(cfg.state_dir, ids=[did]) if x.id == did), None)
        if cur is not None and cur.state == "queued" and not cur.extra.get("restore_phase"):
            why = recheck_restore(cfg, run, cur, now_fn())
            if why:
                fail_wake(cfg, did, why, now_fn())
                out(f"❌ {why}")
                return 2
        d = send.advance(cfg, run, did, sleep=sleep, now=now_fn())
        if d.state != "queued" and d.state != "sent":
            break
        if monotonic() - start >= RESTORE_HELPER_S:
            out("接回還沒結束，留給 watcher 繼續")
            return 2
        sleep(send.POLL_S)
    if d.state == "done":
        from . import treegate
        try:
            treegate.record_target_event(cfg, d.to_id, "restore", now_fn())  # the regrace counts from here
        except Exception:  # noqa: BLE001  only the regrace is lost
            pass
    _log(cfg, f"tree restore_child {d.to_name}#{d.to_id[:8]} 結果={'ok' if d.state == 'done' else '失敗：' + (d.reason or d.state)}")
    return 0 if d.state == "done" else 2


def run(cfg, run_, did, out, **kw):
    """`sampan tree-op run <id>`: whichever op the record is."""
    rec = next((x for x in dispatch.load(cfg.state_dir, ids=[did]) if x.id == did), None)
    if rec is not None and rec.extra.get("wake") and rec.extra.get("tree"):
        return run_restore(cfg, run_, did, out, **kw)
    return run_stop(cfg, run_, did, out, **kw)
