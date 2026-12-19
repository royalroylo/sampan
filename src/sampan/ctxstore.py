"""state/ctx.json (0.39): a person's per-session context limit and role label, keyed by the registry id.

    {"version": 1, "sessions": {"<id>": {"role": "pm", "limit": 300000}}}     (both keys optional)

Written only by `sampan ctx role|limit` (a person at a terminal). An older sampan does not read this file. Reads never
raise for the send path: entries() treats a file that cannot be read as "no overrides" (fail open: a broken file must not
stop `sampan send`); doctor reports it through load(). Writes take their own lock (ctx.lock)."""
import fcntl
import json
import os
from contextlib import contextmanager

from .fsutil import PRIVATE_FILE, atomic_write, private_dir, try_chmod

VERSION = 1
FILE = "ctx.json"
LIMIT_MIN, LIMIT_MAX = 10_000, 2_000_000


class CtxError(Exception):
    """ctx.json exists but cannot be read (or is not what this version writes)."""


def path(state_dir):
    return state_dir / FILE


def load(state_dir):
    """{id: {"role"?, "limit"?}}. {} when there is no file; CtxError when there is one that cannot be read."""
    p = path(state_dir)
    try:
        raw = p.read_text()
    except FileNotFoundError:
        return {}
    except OSError as e:
        raise CtxError(f"讀不到 {p}：{e}") from e
    try:
        data = json.loads(raw)
    except ValueError as e:
        raise CtxError(f"{p} 不是正確的 JSON：{e}") from e
    if not isinstance(data, dict) or data.get("version") != VERSION or not isinstance(data.get("sessions"), dict):
        raise CtxError(f"{p} 的格式不對（version {data.get('version') if isinstance(data, dict) else '?'}）")
    return {k: v for k, v in data["sessions"].items() if isinstance(k, str) and isinstance(v, dict)}


def entries(state_dir):
    """load(), but a file that cannot be read is no overrides (fail open); `doctor` reports it. Read again at every call."""
    try:
        return load(state_dir)
    except CtxError:
        return {}


@contextmanager
def _lock(state_dir):
    d = private_dir(state_dir)
    with os.fdopen(os.open(d / "ctx.lock", os.O_WRONLY | os.O_CREAT, PRIVATE_FILE), "w") as fh:
        try_chmod(fh.fileno(), PRIVATE_FILE)
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def edit(state_dir, fn):
    """Read, change and write ctx.json under its lock; fn(sessions) changes the dict in place. Nothing is written when it
    did not change; CtxError (nothing written) when the file there cannot be read."""
    with _lock(state_dir):
        sessions = load(state_dir)
        before = json.dumps(sessions, sort_keys=True)
        result = fn(sessions)
        if json.dumps(sessions, sort_keys=True) != before:
            atomic_write(path(state_dir), json.dumps({"version": VERSION, "sessions": sessions}, ensure_ascii=False,
                                                     indent=1) + "\n", mode=PRIVATE_FILE)
        return result


def set_field(state_dir, sid, key, value):
    """Set role or limit of a session; value None removes it (and the entry when it is empty)."""
    def change(s):
        e = s.setdefault(sid, {})
        if value is None:
            e.pop(key, None)
        else:
            e[key] = value
        if not e:
            s.pop(sid, None)
    edit(state_dir, change)


def forget(state_dir, sid):
    """The session itself was forgotten: its entry goes. An unreadable file is left as it is."""
    try:
        edit(state_dir, lambda s: s.pop(sid, None))
    except CtxError:
        pass
