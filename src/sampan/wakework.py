"""sampan connect's wake worker (0.38): a thread beside the connect loop that does what may take a minute, so pull and hello
never wait for it:

- the reattach of a stopped session a channel message wakes (send.advance with restore, the claim under the dispatches
  lock as everywhere else: the loop's own advance never restores);
- the owner's notices: no room to wake (once per 30 minutes per session), the switch suspended after failed wakes (once),
  an idle stop held back three times in a row;
- every IDLE_EVERY_S, when no wake is waiting, the idle stop of one session with the switch on (the same stop as
  `sampan stop <name>`: /exit, the background-work question answered Stay, never forced).

sampan stops no session for anybody except one a person switched wake on for at a terminal; it never stops one to make
room for a wake."""
import os
import threading
import time
from datetime import datetime, timezone

from . import actionlog, dispatch, notify, send, send_restore, tree, wakeswitch
from .registry import RegistryError, load_rows
from .status import State, status_rows

ROUND_S = 15
IDLE_EVERY_S = 5 * 60
BLOCKED_NOTICE_AFTER = 3  # idle stops held back in a row before the owner is told (and every 3 after)
SUSPEND_EVERY_S = 10 * 365 * 86400  # the suspension notice: once, until `wake on` clears it
JOIN_S = 15  # how long the daemon waits for the worker when it ends (launchd kills it after about 20 s)


def _utcnow():
    return datetime.now(timezone.utc)


def _log(cfg, line):
    actionlog.append(cfg, "wake", [line])


class WakeWorker:
    def __init__(self, cfg, run, stop, *, sleep=time.sleep, now_fn=_utcnow, notifier=notify.run_command, stop_fn=None,
                 status_fn=None, round_s=ROUND_S, idle_every_s=IDLE_EVERY_S, own_pane=None, monotonic=time.monotonic):
        self.cfg, self.run_fn, self.stop, self.sleep, self.now_fn = cfg, run, stop, sleep, now_fn
        self.notifier = notifier
        self.stop_fn = stop_fn
        self.status_fn = status_fn or status_rows
        self.round_s, self.idle_every_s = round_s, idle_every_s
        self.own_pane = os.environ.get("TMUX_PANE") if own_pane is None else own_pane
        self.monotonic = monotonic
        self._last_idle = None
        self._thread = None

    # ---------- the thread ----------

    def start(self):
        self._thread = threading.Thread(target=self._loop, name="sampan-wake", daemon=True)
        self._thread.start()

    def join(self, timeout=JOIN_S):
        if self._thread is not None:
            self._thread.join(timeout)

    def _loop(self):
        while not self.stop.is_set():
            try:
                self.round()
            except Exception as e:  # noqa: BLE001  one bad round must not end the worker
                _log(self.cfg, f"叫醒工作這一輪出錯：{type(e).__name__}: {e}")
            if self.stop.wait(self.round_s):
                return

    # ---------- one round ----------

    def round(self):
        """Wakes first (also for a wake under way after its switch went off); then, for switched-on sessions, the
        notices and, when no launch is in progress and its time has come, the idle stop."""
        waiting = self.wakes()
        if not wakeswitch.entries(self.cfg.state_dir):
            return  # nobody has the switch: no notice, no idle stop
        self.notices(self.now_fn())
        if waiting or self.stop.is_set():
            return
        t = self.monotonic()
        if self._last_idle is not None and t - self._last_idle < self.idle_every_s:
            return
        self._last_idle = t
        self.idle_stop(self.now_fn())

    def _live(self):
        try:
            return dispatch.load(self.cfg.state_dir, ids=())
        except (dispatch.DispatchError, OSError) as e:
            _log(self.cfg, f"讀不到派工：{e}")
            return None

    def wakes(self):
        """Advance every queued channel message that may wake its session; how many have a launch in progress (one
        waiting for room is not counted: the idle stops of other sessions are what may make room)."""
        items = self._live()
        if not items:
            return 0
        waiting = 0
        for d in items:
            if self.stop.is_set():
                break
            if d.state != "queued" or not d.extra.get(wakeswitch.CHANNEL_MARK):
                continue
            try:
                d = send.advance(self.cfg, self.run_fn, d.id, sleep=self.sleep, now=self.now_fn(), restore=True)
            except (dispatch.DispatchError, RegistryError, OSError) as e:
                _log(self.cfg, f"派工 {d.id}：{e}")
                continue
            if d.state == "queued" and d.extra.get(send_restore.PHASE) in send_restore.ACTIVE:
                waiting += 1
        return waiting

    # ---------- notices ----------

    def _registry(self):
        try:
            return {r.id: r for r in load_rows(self.cfg.registry_path, codex_profile=self.cfg.codex.profile)}
        except RegistryError:
            return {}

    def _tell(self, reg, text):
        """The owner's [notify.<owner>] command, or only actions.log when there is none (doctor warns about that)."""
        owner = wakeswitch.notice_owner(self.cfg, reg.profile if reg is not None else "")
        _log(self.cfg, f"通知 {owner or '-'}：{text}")
        n = self.cfg.notify.get(owner)
        if n is None or n.problems or not n.command:
            return
        res = self.notifier(n, text)
        if not res.ok:
            _log(self.cfg, f"通知 {owner} 沒送成：{res.error or ('逾時' if res.timed_out else f'結束碼 {res.code}')}")

    def notices(self, now):
        ents = wakeswitch.entries(self.cfg.state_dir)
        regs = None
        items = self._live() or []
        rooms = {}
        for d in items:
            if (d.state == "queued" and d.extra.get(wakeswitch.CHANNEL_MARK) and d.extra.get(wakeswitch.ROOM_AT) and d.to_id
                    and not d.extra.get(send_restore.PHASE)):
                rooms.setdefault(d.to_id, []).append(d)
        for sid, ds in rooms.items():
            if sid in ents and wakeswitch.notify_due(self.cfg.state_dir, sid, "room", now, wakeswitch.NOTIFY_EVERY_S):
                regs = regs if regs is not None else self._registry()
                reg = regs.get(sid)
                why = next((x.extra.get(wakeswitch.ROOM_WHY) for x in ds if x.extra.get(wakeswitch.ROOM_WHY)), "沒有位置")
                self._tell(reg, f"sampan：{reg.tmux if reg else sid[:8]} 叫不醒（{why}），排著 {len(ds)} 則頻道訊息；"
                                f"有位置時會自動再試（每 5 分鐘）。sampan 不會為了它停別的 session。")
        for sid, e in ents.items():
            if wakeswitch.mark(e) == "suspended" and wakeswitch.notify_due(self.cfg.state_dir, sid, "suspend", now, SUSPEND_EVERY_S):
                regs = regs if regs is not None else self._registry()
                reg = regs.get(sid)
                self._tell(reg, f"sampan：{reg.tmux if reg else sid[:8]} {(e.get('suspended') or {}).get('why') or '連續叫醒失敗'}，"
                                f"已暫停叫醒；它停著時頻道訊息會被拒收。看過後在終端機跑 sampan wake on {reg.tmux if reg else sid[:8]} 恢復。")

    # ---------- the idle stop ----------

    def candidates(self, now, rows, ents, items):
        """The sessions the idle stop may stop now, longest idle first: switch on, running, idle by its own light, nothing
        on its way to or from it, not in never_stop, quiet (transcript, last wake) for [wake] idle_stop_min."""
        limit = self.cfg.wake.idle_stop_min * 60
        never = set(getattr(self.cfg.tree, "never_stop", ()) or ())
        busy_ids = {i for d in items if d.state not in dispatch.FINISHED for i in (d.to_id, d.from_id) if i}
        out = []
        for r in rows:
            if r.state != State.RUNNING or not wakeswitch.wake_ok(r, ents) or r.agent_status != "idle":
                continue
            if r.name in never or r.id in busy_ids or (self.own_pane and r.pane == self.own_pane):
                continue
            since = wakeswitch.quiet_since(r.last, ents.get(r.id))
            if since is None:
                continue  # never seen active: not judged idle
            quiet = (now - since).total_seconds()
            if quiet >= limit:
                held = int((ents.get(r.id) or {}).get("stop_blocked") or 0)
                out.append((held > 0, -quiet, r))
        return [r for _h, _q, r in sorted(out, key=lambda x: (x[0], x[1]))]  # one that keeps being held back goes last

    def idle_stop(self, now):
        try:
            rows = self.status_fn(self.cfg, self.run_fn)
        except RegistryError as e:
            _log(self.cfg, f"閒置停：讀不到登記表：{e}")
            return None
        items = self._live()
        if items is None:
            return None
        ents = wakeswitch.entries(self.cfg.state_dir)
        result = None
        for r in self.candidates(now, rows, ents, items):  # one stop per round; one held back does not starve the others
            if self.stop.is_set():
                break
            result = self.stop_one(r, now)
            if result == "stopped":
                break
        return result

    def stop_one(self, row, now):
        """Stop row's session as `sampan stop <name>` does. The last look (no message on its way, the switch still on, the
        name the registry has for its id) and the stopping mark are one hold of the dispatches lock, so a message that
        comes after it waits for the stop to end and then wakes it again. Returns "stopped", "held" or "skipped"."""
        from .treeop import _Heartbeat, _iso
        mark = {"pid": os.getpid(), "start": "", "at": _iso(now), "op": "idle-stop"}
        name = None
        try:
            with dispatch.transaction(self.cfg.state_dir, keep_days=self.cfg.keep_days) as items:
                if any(d.state not in dispatch.FINISHED and row.id in (d.to_id, d.from_id) for d in items):
                    return "skipped"
                ents = wakeswitch.entries(self.cfg.state_dir)  # read again here: a `wake on` since the round began restarts the clock
                if not wakeswitch.wake_ok(row, ents):
                    return "skipped"
                since = wakeswitch.quiet_since(row.last, ents.get(row.id))
                if since is None or (self.now_fn() - since).total_seconds() < self.cfg.wake.idle_stop_min * 60:
                    return "skipped"
                reg = self._registry().get(row.id)
                name = reg.tmux if reg is not None else ""
                if not name or name != row.name:
                    return "skipped"  # renamed or gone meanwhile: never a stop by an empty or another name
                tree.edit_runtime(self.cfg.state_dir, lambda rt: rt.target(row.id).__setitem__("stopping", mark), now=now)
        except Exception as e:  # noqa: BLE001  no stop without the last look
            self._unmark(row.id)  # the mark may have been written before the transaction failed
            _log(self.cfg, f"閒置停 {row.name}：停之前的檢查失敗，沒停：{type(e).__name__}: {e}")
            return "skipped"
        since = wakeswitch.quiet_since(row.last, wakeswitch.entries(self.cfg.state_dir).get(row.id))
        quiet = int((now - since).total_seconds() // 60) if since is not None and row.last else 0
        stopped, left, why, timed, lines = [], [], {}, [], []
        keep = False
        beat = _Heartbeat(self.cfg, row.id, self.now_fn)
        beat.start()
        try:
            from . import session_run
            stop_fn = self.stop_fn or session_run.cmd_stop
            stop_fn(self.cfg, self.run_fn, lines.append, names=(name,), timeout=90, own_pane=self.own_pane or None,
                    sleep=self.sleep, stopped=stopped, left=left, why=why, timed=timed)
            keep = name in timed or why.get(name) in (session_run.BG_OPEN, session_run.BG_MAYBE)
        except Exception as e:  # noqa: BLE001  whatever went wrong, the mark and the heartbeat end here
            why[name] = f"{type(e).__name__}: {e}"
        finally:
            beat.stop()
            if not keep:
                self._unmark(row.id)
        if name in stopped:
            wakeswitch.stop_blocked(self.cfg.state_dir, row.id, reset=True)
            _log(self.cfg, f"閒置停 {name}#{row.id[:8]}：閒置 {quiet} 分鐘，已停止（下一則頻道訊息會叫醒它）")
            return "stopped"
        n = wakeswitch.stop_blocked(self.cfg.state_dir, row.id)
        reason = why.get(name) or "沒有停成"
        _log(self.cfg, f"閒置停 {name}#{row.id[:8]}：沒停（{reason}），下一輪再看（連續 {n} 次）")
        if n >= BLOCKED_NOTICE_AFTER and wakeswitch.notify_due(self.cfg.state_dir, row.id, "stop_blocked", self.now_fn(),
                                                              wakeswitch.NOTIFY_EVERY_S):
            self._tell(self._registry().get(row.id), f"sampan：{name} 閒置 {quiet} 分鐘，自動停已連續 {n} 次沒停成（{reason}）；"
                                                    f"sampan 不會強制停它，請看一下（sampan status）。")
        return "held"

    def _unmark(self, target_id):
        def fn(rt):
            holder = rt.targets.get(target_id)
            m = holder.get("stopping") if holder else None
            if isinstance(m, dict) and m.get("pid") == os.getpid() and m.get("op") == "idle-stop":
                holder.pop("stopping", None)
        try:
            tree.edit_runtime(self.cfg.state_dir, fn, now=self.now_fn())
        except Exception:  # noqa: BLE001  it runs out by itself after tree.STOPPING_S
            pass
