"""state/ctx-alerts.json (0.39): what a send over a context limit tells the sender's upstream, kept until the upstream's
next inbox_take (shown, then gone) or two hours. No dispatch, no doorbell: the alert is late on purpose.

    {"version": 1,
     "alerts":   {"<upstream session id>": [{"at", "sender", "target", "tokens", "limit", "kind", "count"}]},
     "unrouted": [{"at", "sender", "target", "tokens", "limit", "kind"}],     (nobody could be told; doctor shows them)
     "seen":     {"<target id>:<owner>": "<iso>"}}                              (30 minutes between two notices to a person)

An older sampan never reads it. ctx-alerts.lock is a LEAF lock: inside it nothing else is locked, nothing is forked,
no transcript is read and nothing is logged (the caller logs after the lock is gone); what it needs (the ids the
registry knows, the time) is passed in. A file a later version wrote is read, never written. Stores raise Skipped (the
caller drops the alert and logs a line); a send never fails because of this file."""
import fcntl
import json
import os
import time
from contextlib import contextmanager
from datetime import timedelta

from .clock import parse_iso
from .fsutil import PRIVATE_FILE, atomic_write, private_dir, try_chmod

VERSION = 1
FILE = "ctx-alerts.json"
LOCK = "ctx-alerts.lock"
TTL = timedelta(hours=2)  # an alert nobody took
PER_UPSTREAM = 10
UNROUTED_KEEP, UNROUTED_MAX = timedelta(hours=24), 20
SEEN_KEEP = timedelta(days=1)
DEDUP = timedelta(minutes=30)
LOCK_WAIT_S = 1.0
NAME_MAX = 64
NEWER = "ctx-alerts.json 是較新版本寫的，只讀、不改，請升級 sampan"


class Skipped(Exception):
    """Nothing was written (the lock was busy for a second, the file is a later version's or cannot be read)."""


def clean_name(name):
    """A session name as it may stand in an alert: no control characters or line breaks, a leading 〔 escaped, at most 64 chars."""
    s = "".join(c if c.isprintable() else " " for c in str(name or "?")).strip() or "?"
    if s.startswith("〔"):
        s = "〔 " + s[1:]
    return s if len(s) <= NAME_MAX else s[:NAME_MAX - 1] + "…"


def _iso(t):
    return t.isoformat(timespec="seconds")


def _blank():
    return {"alerts": {}, "unrouted": [], "seen": {}}


def read(state_dir):
    """(data, problem, newer): data always has alerts / unrouted / seen (empty when there is no file or it cannot be read);
    problem is "" or why the file cannot be used; newer: a later version wrote it. Reads only."""
    try:
        raw = (state_dir / FILE).read_text(encoding="utf-8")
    except FileNotFoundError:
        return _blank(), "", False
    except (OSError, UnicodeDecodeError) as e:
        return _blank(), f"讀不出（{type(e).__name__}）", False
    try:
        data = json.loads(raw)
    except ValueError:
        return _blank(), "不是預期的格式", False
    if (not isinstance(data, dict) or isinstance(data.get("version"), bool) or not isinstance(data.get("version"), int)
            or data["version"] < 1):
        return _blank(), "不是預期的格式", False
    out = _blank()
    if isinstance(data.get("alerts"), dict):
        out["alerts"] = {k: [e for e in v if isinstance(e, dict)] for k, v in data["alerts"].items() if isinstance(v, list)}
    if isinstance(data.get("unrouted"), list):
        out["unrouted"] = [e for e in data["unrouted"] if isinstance(e, dict)]
    if isinstance(data.get("seen"), dict):
        out["seen"] = {k: v for k, v in data["seen"].items() if isinstance(v, str)}
    return out, "", data["version"] > VERSION


@contextmanager
def _locked(state_dir, wait=None):
    try:
        d = private_dir(state_dir)
        fh = os.fdopen(os.open(d / LOCK, os.O_WRONLY | os.O_CREAT, PRIVATE_FILE), "w")
    except OSError as e:
        raise Skipped(f"鎖檔開不了（{type(e).__name__}）") from e
    with fh:
        try_chmod(fh.fileno(), PRIVATE_FILE)
        end = time.monotonic() + (LOCK_WAIT_S if wait is None else wait)
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= end:
                    raise Skipped("ctx-alerts.json 正被另一個行程寫入") from None
                time.sleep(0.02)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _at(entry):
    return parse_iso(entry.get("at")) if isinstance(entry.get("at"), str) else None


def _prune(data, now, known_ids):
    """Drop what is old or orphaned, in place. Returns the alerts that expired unseen (they go to unrouted, kind "expired")."""
    expired = []
    for sid in list(data["alerts"]):
        if known_ids is not None and sid not in known_ids:
            del data["alerts"][sid]
            continue
        keep = []
        for e in data["alerts"][sid]:
            at = _at(e)
            if at is not None and now - at <= TTL:
                keep.append(e)
            else:
                expired.append(e)
        keep.sort(key=lambda e: e.get("at", ""))
        data["alerts"][sid] = keep[-PER_UPSTREAM:]
        if not data["alerts"][sid]:
            del data["alerts"][sid]
    for e in expired:
        data["unrouted"].append({**{k: v for k, v in e.items() if k != "count"}, "kind": "expired"})
    data["unrouted"] = [e for e in data["unrouted"] if (a := _at(e)) is not None and now - a <= UNROUTED_KEEP][-UNROUTED_MAX:]
    data["seen"] = {k: v for k, v in data["seen"].items() if (a := parse_iso(v)) is not None and now - a <= SEEN_KEEP}
    return expired


def _mutate(state_dir, fn, now, known_ids=None):
    """Under the lock: read, prune, fn(data), write. Returns (fn's result, the alerts that expired unseen)."""
    with _locked(state_dir):
        data, problem, newer = read(state_dir)
        if newer:
            raise Skipped(NEWER)
        if problem:
            raise Skipped(f"{FILE} {problem}")  # not replaced: doctor says what is wrong
        expired = _prune(data, now, known_ids)
        result = fn(data)
        data["unrouted"] = data["unrouted"][-UNROUTED_MAX:]
        data = {"version": VERSION, **data}
        try:
            atomic_write(state_dir / FILE, json.dumps(data, ensure_ascii=False, indent=1) + "\n", mode=PRIVATE_FILE)
        except OSError as e:
            raise Skipped(f"寫不進 {FILE}（{type(e).__name__}）") from e
        return result, expired


def _entry(sender, target, tokens, limit, kind, now):
    return {"at": _iso(now), "sender": clean_name(sender), "target": clean_name(target), "tokens": tokens, "limit": limit, "kind": kind}


def add(state_dir, upstream_id, sender, target, tokens, limit, kind, now, known_ids=None):
    """An alert for a session upstream: the same (sender, target) is one entry (at, kind updated, count up). Returns the
    alerts that expired unseen meanwhile (for the log, written by the caller). Raises Skipped."""
    e = _entry(sender, target, tokens, limit, kind, now)

    def put(data):
        mine = data["alerts"].setdefault(upstream_id, [])
        old = next((x for x in mine if x.get("sender") == e["sender"] and x.get("target") == e["target"]), None)
        if old is None:
            mine.append({**e, "count": 1})
        else:
            old.update(at=e["at"], kind=kind, tokens=tokens, limit=limit, count=int(old.get("count") or 1) + 1)
        mine.sort(key=lambda x: x.get("at", ""))
        del mine[:-PER_UPSTREAM]
    return _mutate(state_dir, put, now, known_ids)[1]


def add_unrouted(state_dir, sender, target, tokens, limit, kind, now):
    """Nobody could be told: kept for doctor. Raises Skipped."""
    e = _entry(sender, target, tokens, limit, kind, now)
    return _mutate(state_dir, lambda data: data["unrouted"].append(e), now)[1]


def claim(state_dir, key, now):
    """True when a person may be told about key now (nobody was in the last 30 minutes), and records it first; a failure
    to record or a busy lock also says True (better told twice)."""
    def take(data):
        last = parse_iso(data["seen"].get(key, ""))
        if last is not None and now - last < DEDUP:
            return False
        data["seen"][key] = _iso(now)
        return True
    try:
        return _mutate(state_dir, take, now)[0]
    except Skipped:
        return True


def alerts_for(state_dir, session_id, now):
    """The alerts waiting for this session that are not too old (reads only)."""
    data = read(state_dir)[0]
    return [e for e in data["alerts"].get(session_id, []) if (a := _at(e)) is not None and now - a <= TTL]


def consume(state_dir, session_id, now):
    """alerts_for, and they are gone. Never raises: a failure shows them again next time (or loses them)."""
    if not alerts_for(state_dir, session_id, now):
        return []
    try:
        return _mutate(state_dir, lambda data: data["alerts"].pop(session_id, []), now)[0]
    except Skipped:
        return []


def render(entries):
    """The text for an upstream agent (a section at the start of inbox_take's result), "" when there is nothing."""
    if not entries:
        return ""
    lines = ["〔sampan 提醒｜不用回覆〕"]
    for e in entries:
        at = _at(e)
        when = at.astimezone().strftime("%H:%M") if at else "?"
        n = f"，共 {e['count']} 次" if isinstance(e.get("count"), int) and e["count"] > 1 else ""
        lines.append(f"- 「{clean_name(e.get('sender'))}」要送訊息給「{clean_name(e.get('target'))}」，對象 context 約 {_k(e.get('tokens'))}（門檻 {_k(e.get('limit'))}），"
                     f"{'已擋下' if e.get('kind') == 'block' else '已照送'}（{when}{n}）")
    return "\n".join(lines)


def _k(n):
    return f"{round(n / 1000)}k" if isinstance(n, int) else "?"


def as_json(entries):
    return [{k: e.get(k) for k in ("at", "sender", "target", "tokens", "limit", "kind", "count")} for e in entries]


def report(state_dir, now, known_ids):
    """For doctor: (unrouted in the last 24 hours, orphan upstream ids, problem, newer). Reads only."""
    data, problem, newer = read(state_dir)
    recent = [e for e in data["unrouted"] if (a := _at(e)) is not None and now - a <= UNROUTED_KEEP]
    orphans = sorted(sid for sid in data["alerts"] if known_ids is not None and sid not in known_ids)
    return recent, orphans, problem, newer
