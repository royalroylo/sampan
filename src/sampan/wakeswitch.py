"""The wake switch (0.38): a session a person switched on at a terminal (`sampan wake on`) is brought back by the connect
daemon when a hub channel message comes for it while it is stopped, and is stopped by that daemon after it has been idle
for a while ([wake] idle_stop_min).

The switch lives in state/wake.json, keyed by the registry id (a rename, switch or move keeps it), never in the registry:
an older sampan that still runs rejects a registry with a field it does not know, and every save rebuilds the rows. An
older sampan does not read this file, which is the same as every switch off. A file that cannot be read is also read as
every switch off (nothing is woken, nothing is stopped); an edit refuses to write over it.

    {"version": 1, "sessions": {"<id>": {"on": true, "set_at": iso, "set_by_tty": "/dev/ttys001",
        "suspended": null | {"at": iso, "why": text}, "fails": 0, "last_wake_at": null | iso,
        "notified": {"<kind>": iso}, "stop_blocked": 0}}}

Writes take their own lock (wake.lock), never the registry lock, so `sampan forget` can clear an entry while it holds
the registry lock."""
import fcntl
import json
import os
from contextlib import contextmanager
from datetime import datetime, timezone

from .fsutil import PRIVATE_FILE, atomic_write, private_dir, try_chmod
from .status import State

VERSION = 1
FILE = "wake.json"
SUSPEND_AFTER = 3  # failed wakes in a row (whatever the message) before the switch is suspended
SUSPEND_WHY = "連續 {n} 次叫醒失敗"
CHANNEL_MARK = "wake_channel"  # dispatch extra: a received channel message to a session with the switch on (with send_restore.RESTORE)
ROOM_AT = "wake_room_at"  # dispatch extra: when the last look found no room for its wake (looked at again after ROOM_RETRY_S)
ROOM_WHY = "wake_room_why"  # dispatch extra: why there was no room then (for the owner's notice)
ROOM_RETRY_S = 5 * 60
NOTIFY_EVERY_S = 30 * 60
ROOM_TEXT = "叫不醒（{why}），{minutes} 分鐘後再試；訊息照樣排著"
NO_TMUX = "tmux server 沒在跑"
FAIL_TEXT = "叫醒失敗：{why}"  # a channel message's own failure text: never "resend" (a channel message cannot be resent)


class WakeError(Exception):
    """wake.json exists but cannot be read (or is not what this version writes)."""


def path(state_dir):
    return state_dir / FILE


def _iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load(state_dir):
    """{id: entry}. {} when there is no file; WakeError when there is one that cannot be read."""
    p = path(state_dir)
    try:
        raw = p.read_text()
    except FileNotFoundError:
        return {}
    except OSError as e:
        raise WakeError(f"讀不到 {p}：{e}") from e
    try:
        data = json.loads(raw)
    except ValueError as e:
        raise WakeError(f"{p} 不是正確的 JSON：{e}") from e
    if not isinstance(data, dict) or data.get("version") != VERSION or not isinstance(data.get("sessions"), dict):
        raise WakeError(f"{p} 的格式不對（version {data.get('version') if isinstance(data, dict) else '?'}）")
    return {k: v for k, v in data["sessions"].items() if isinstance(k, str) and isinstance(v, dict)}


def entries(state_dir):
    """load(), but a file that cannot be read is every switch off (fail closed); `doctor` reports it."""
    try:
        return load(state_dir)
    except WakeError:
        return {}


@contextmanager
def _lock(state_dir):
    d = private_dir(state_dir)
    with os.fdopen(os.open(d / "wake.lock", os.O_WRONLY | os.O_CREAT, PRIVATE_FILE), "w") as fh:
        try_chmod(fh.fileno(), PRIVATE_FILE)
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def edit(state_dir, fn):
    """Read, change and write wake.json under its lock. fn(sessions) changes the dict in place and returns a value,
    which edit returns. Nothing is written when fn returns and the dict did not change; WakeError (nothing written)
    when the file there cannot be read."""
    with _lock(state_dir):
        sessions = load(state_dir)
        before = json.dumps(sessions, sort_keys=True)
        result = fn(sessions)
        if json.dumps(sessions, sort_keys=True) != before:
            atomic_write(path(state_dir), json.dumps({"version": VERSION, "sessions": sessions}, ensure_ascii=False,
                                                     indent=1) + "\n", mode=PRIVATE_FILE)
        return result


def set_on(state_dir, sid, now, tty=""):
    """Switch it on (again): a suspension and the failure count are cleared."""
    def change(s):
        old = s.get(sid) or {}
        s[sid] = {"on": True, "set_at": _iso(now), "set_by_tty": tty, "suspended": None, "fails": 0,
                  "last_wake_at": old.get("last_wake_at"), "notified": {}, "stop_blocked": 0}
    edit(state_dir, change)


def set_off(state_dir, sid):
    """Switch it off (the entry is removed). Whether it was there."""
    return edit(state_dir, lambda s: s.pop(sid, None) is not None)


def forget(state_dir, sid):
    """The session itself was forgotten: its entry goes. An unreadable file is left as it is."""
    try:
        set_off(state_dir, sid)
    except WakeError:
        pass


def record_fail(state_dir, sid, now):
    """A wake of this session failed: (failures in a row, whether this one suspended it). (0, False) when the session
    has no switch."""
    def change(s):
        e = s.get(sid)
        if e is None:
            return 0, False
        e["fails"] = int(e.get("fails") or 0) + 1
        if e["fails"] >= SUSPEND_AFTER and not e.get("suspended"):
            e["suspended"] = {"at": _iso(now), "why": SUSPEND_WHY.format(n=e["fails"])}
            return e["fails"], True
        return e["fails"], False
    return edit(state_dir, change)


def record_ok(state_dir, sid, now):
    """It woke and is ready: the failure count starts again, and the time is kept (it is not idle right after)."""
    def change(s):
        e = s.get(sid)
        if e is not None:
            e["fails"], e["last_wake_at"] = 0, _iso(now)
    edit(state_dir, change)


def notify_due(state_dir, sid, kind, now, every_s):
    """Whether a notice of this kind about this session may go out now (none in the last every_s seconds); if so, the
    time is written first, so two looks never both send it. False for a session with no switch."""
    def change(s):
        e = s.get(sid)
        if e is None:
            return False
        seen = (e.get("notified") or {}).get(kind)
        at = _parse(seen)
        if at is not None and (now - at).total_seconds() < every_s:
            return False
        e["notified"] = {**(e.get("notified") or {}), kind: _iso(now)}
        return True
    return edit(state_dir, change)


def stop_blocked(state_dir, sid, reset=False):
    """The idle stop of this session was held back (count in a row, returned) or went through (reset)."""
    def change(s):
        e = s.get(sid)
        if e is None:
            return 0
        e["stop_blocked"] = 0 if reset else int(e.get("stop_blocked") or 0) + 1
        return e["stop_blocked"]
    return edit(state_dir, change)


def _parse(s):
    if not isinstance(s, str):
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def last_wake(entry):
    return _parse((entry or {}).get("last_wake_at"))


def quiet_since(row_last, entry):
    """When the session was last known to be active, as the idle stop sees it: the latest of its transcript time, its last
    wake and the moment the switch was turned on (0.39: turning it on starts the idle clock again, so a long idle session
    is not stopped by the very `wake on`). None when none of the first two is known (never seen active: not judged idle);
    set_at alone never makes it judgeable. A set_at in the future (clock jump) can only delay a stop."""
    seen = [t for t in (row_last, last_wake(entry)) if t is not None]
    if not seen:
        return None
    armed = _parse((entry or {}).get("set_at"))
    return max(seen + ([armed] if armed is not None else []))


def mark(entry):
    """"on", "suspended" or "" (no switch): what list_sessions and status show."""
    if not entry or not entry.get("on"):
        return ""
    return "suspended" if entry.get("suspended") else "on"


def notice_owner(cfg, profile):
    """Whose [notify.<owner>] hears about this session: its owner in [limits.owners]; else [tree] owner (the machine's
    own); else the one [notify.*] there is, when there is exactly one. "" = nobody (actions.log only; doctor warns)."""
    owner = cfg.limits.owner_of(profile) or getattr(cfg.tree, "owner", "") or ""
    if owner:
        return owner
    named = [k for k in cfg.notify if k]
    return named[0] if len(named) == 1 else ""


def wake_ok(row, ents):
    """Whether row's session is one sampan may wake and idle-stop: a registered Claude session, not retired, switched on
    and not suspended. ents: entries()."""
    if not row.id or row.agent != "claude" or row.state == State.RETIRED or row.registry == "retired":
        return False
    return mark(ents.get(row.id)) == "on"


def asleep(row, ents):
    """Stopped but wakeable: what the hub is told is "idle", and what a channel message may wake."""
    return row.state == State.STOPPED and wake_ok(row, ents)
