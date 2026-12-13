"""state/tree.json: who a session's owner and parent are (0.36). Keyed by Row.id (stable across renames, saves and /clear).

Nothing here touches the registry. A machine with no tree.json behaves as before: the owner is worked out when read (effective_owner), the parent is empty,
and a read never creates the file. Only a person (`sampan tree …`) or `new_session` writes it, always through edit(), which holds tree.lock.

tree.lock is the innermost lock: while it is held nothing else is locked and nothing is logged (actionlog.append waits on its own lock without limit).
Callers check their request once before taking the lock (and ask the person, which can take long) and again inside edit(), with the same function.
"""
import fcntl
import json
import os
import shutil
import time
from dataclasses import dataclass, field, fields
from pathlib import Path

from . import clock, fsutil

VERSION = 1
FILE = "tree.json"
LOCK_FILE = "tree.lock"
TREE_LOCK_WAIT_S = 10  # the same as limits.LOCK_WAIT_S: a write is a few milliseconds, so more means a stuck process and refusing beats waiting
HISTORY_KEEP = 20
HISTORY_PREFIX = "tree-"


NEWER_NOTICE = "tree.json 是較新版本寫的，只讀、不能改，請升級 sampan"


class TreeError(Exception):
    pass


@dataclass
class Entry:
    owner: str = ""  # "" = not set explicitly: the effective owner rules apply
    parent: str = ""  # Row.id of the parent, "" = none
    set_at: str = ""
    set_by: str = ""  # "human" or "new_session:<Row.id>"
    confirmed_at: str = ""  # when a person confirmed a parent that new_session recorded (0.37; until then it grants nothing)
    extra: dict = field(default_factory=dict)  # keys this version does not know, written back as found

    def is_empty(self):
        return self == Entry()


_ENTRY_FIELDS = tuple(f.name for f in fields(Entry) if f.name != "extra")
_V036_EMPTY = {"stopped_by": None, "stopped_by_root_at": None, "stopping": None, "events": []}  # 0.36 wrote these into every entry


def _extra_of(raw):
    """The keys of an entry this version does not know; the four 0.36 wrote with their empty defaults are dropped (they
    would keep an otherwise empty entry on disk for ever)."""
    return {k: v for k, v in raw.items() if k not in _ENTRY_FIELDS and not (k in _V036_EMPTY and v == _V036_EMPTY[k])}


@dataclass
class Tree:
    entries: dict = field(default_factory=dict)  # {Row.id: Entry}
    extra: dict = field(default_factory=dict)  # top-level keys this version does not know
    newer: bool = False  # written by a later version: readable, not writable

    def get(self, id_):
        return self.entries.get(id_) or Entry()

    def ensure(self, id_):
        return self.entries.setdefault(id_, Entry())

    def children(self, id_):
        return sorted(k for k, e in self.entries.items() if e.parent == id_)

    def parent_chain(self, id_):
        """The ancestors of id_, nearest first. Stops at the first id seen twice (it is in the list once more), so a loop in the file never hangs."""
        chain, seen, cur = [], {id_}, id_
        while True:
            parent = self.get(cur).parent
            if not parent:
                return chain
            chain.append(parent)
            if parent in seen:
                return chain
            seen.add(parent)
            cur = parent

    def descends_from(self, a, b):
        """True when b is an ancestor of a."""
        return b in self.parent_chain(a)

    def would_cycle(self, child, new_parent):
        """True when making new_parent the parent of child would close a loop."""
        return new_parent == child or self.descends_from(new_parent, child)


def effective_parent(tree, id_):
    """The parent that grants anything (0.37): one a person set or confirmed (`confirmed_at` is written by 0.37's `tree parent`,
    by `tree confirm` and by `tree enable`). A parent without it grants nothing, whoever it says set it: a `new_session` one
    is only what the session claims, and one written by 0.36 has no record of who meant it. The displays and doctor keep
    reading the raw parent; "is there still something running under it" counts the raw children (the cautious side)."""
    e = tree.get(id_)
    if not e.parent or not e.confirmed_at:
        return ""
    if e.set_by == "human" or e.set_by.startswith("new_session:"):
        return e.parent
    return ""


def effective_children(tree, id_):
    """Ids whose effective parent is id_."""
    return sorted(k for k in tree.entries if effective_parent(tree, k) == id_)


def same_owner(a, b, mode):
    """The one test for "the same person". Two empty owners count as the same only in single mode (one person's machine)."""
    return a == b and (a != "" or mode == "single")


def effective_owner(cfg, tree, row):
    """(owner, source) of a registry row; source is "set" (tree.json), "single" ([tree] owner), "profile" ([limits.owners]) or "" (nobody). Reads only."""
    own = tree.get(row.id).owner
    if own:
        return own, "set"
    if cfg.tree.mode == "single" and cfg.tree.owner:
        return cfg.tree.owner, "single"
    owner = cfg.limits.owner_of(row.profile)
    return owner, ("profile" if owner else "")


def _bad(why):
    return TreeError(f"tree.json 讀不出：{why}；不要手改，請從 state/history/ 的 tree-*.json 備份還原，或刪掉重設（會失去上下級設定）")


def _parse(text):
    try:
        data = json.loads(text)
    except ValueError as e:
        raise _bad(e) from e
    if not isinstance(data, dict):
        raise _bad("最上層不是物件")
    version = data.get("version", VERSION)
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise _bad(f"version 不對（{version!r}）")
    sessions = data.get("sessions", {})
    newer = version > VERSION
    if not isinstance(sessions, dict):
        if not newer:
            raise _bad("sessions 不是物件")
        sessions = {}  # a later version may have changed the shape: read what is known, write nothing
    out = Tree(extra={k: v for k, v in data.items() if k not in ("version", "sessions")}, newer=newer)
    for id_, raw in sessions.items():
        if newer:  # only the fields of a known type are read; the file is not called broken (it is never written either)
            if not isinstance(raw, dict):
                continue
            known = {k: raw[k] for k in _ENTRY_FIELDS if k in raw}
            for key in ("owner", "parent", "set_at", "set_by", "confirmed_at"):
                if key in known and not isinstance(known[key], str):
                    del known[key]
            out.entries[id_] = Entry(**known, extra=_extra_of(raw))
            continue
        if not isinstance(raw, dict):
            raise _bad(f"{id_[:8]} 的項目不是物件")
        for key in ("owner", "parent", "confirmed_at"):
            if not isinstance(raw.get(key, ""), str):
                raise _bad(f"{id_[:8]} 的 {key} 不是字串")
        known = {k: raw[k] for k in _ENTRY_FIELDS if k in raw}
        out.entries[id_] = Entry(**known, extra=_extra_of(raw))
    return out


def _dump(tree):
    sessions = {}
    for id_, e in tree.entries.items():
        if e.is_empty():
            continue
        item = {k: getattr(e, k) for k in _ENTRY_FIELDS}
        item.update(e.extra)
        sessions[id_] = item
    body = {**tree.extra, "version": VERSION, "sessions": sessions}
    return json.dumps(body, ensure_ascii=False, indent=2) + "\n"


def load(state_dir):
    """The tree on disk, read without a lock. No file = empty (and none is created). A broken file raises TreeError."""
    path = Path(state_dir) / FILE
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return Tree()
    except (OSError, UnicodeDecodeError) as e:
        raise _bad(e) from e
    return _parse(text)


class TreeLock:
    """state/tree.lock. Unlike limits' lock this one is what makes the write correct: a lock that cannot be opened or taken raises TreeError."""

    def __init__(self, state_dir, wait=TREE_LOCK_WAIT_S, sleep=time.sleep, clock=time.monotonic):
        self.path, self.wait, self.sleep, self.clock = Path(state_dir) / LOCK_FILE, wait, sleep, clock
        self.fh = None

    def __enter__(self):
        try:
            fsutil.private_dir(self.path.parent)
            self.fh = os.fdopen(os.open(self.path, os.O_WRONLY | os.O_CREAT, fsutil.PRIVATE_FILE), "w")
        except OSError as e:
            raise TreeError(f"無法建立或開啟 {self.path}（{e}），tree.json 沒有改") from e
        end = self.clock() + self.wait
        while True:
            try:
                fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except OSError:
                if self.clock() >= end:
                    self.fh.close()
                    self.fh = None
                    raise TreeError("tree.json 正被另一個指令寫入，稍後再試") from None
                self.sleep(0.05)

    def __exit__(self, *exc):
        if self.fh is not None:
            try:
                fcntl.flock(self.fh.fileno(), fcntl.LOCK_UN)
            finally:
                self.fh.close()
                self.fh = None


def _backup(state_dir, path):
    history = Path(state_dir) / "history"
    fsutil.private_dir(history)
    stamp, n = clock.now_stamp(), 0
    while True:  # two writes in the same second must not overwrite each other's backup: -1, -2, … after the stamp
        snap = history / f"{HISTORY_PREFIX}{stamp}{f'-{n}' if n else ''}.json"
        try:
            fd = os.open(snap, os.O_WRONLY | os.O_CREAT | os.O_EXCL, fsutil.PRIVATE_FILE)
            break
        except FileExistsError:
            n += 1
    with open(path, "rb") as src, os.fdopen(fd, "wb") as dst:
        shutil.copyfileobj(src, dst)
    fsutil.private_file(snap)
    snaps = sorted(history.glob(f"{HISTORY_PREFIX}*.json"), key=lambda p: (p.stat().st_mtime_ns, p.name))
    for old in snaps[:-HISTORY_KEEP]:
        old.unlink(missing_ok=True)


def edit(state_dir, fn, *, wait=TREE_LOCK_WAIT_S):
    """Under tree.lock: read the file, run fn(tree) (it may change the tree, or raise to cancel: nothing is written then), back up the old file, write.
    No change = no write, no backup, and a missing file stays missing. Returns the tree as written. Never logs; do that after this returns."""
    state_dir = Path(state_dir)
    path = state_dir / FILE
    with TreeLock(state_dir, wait):
        tree = load(state_dir)
        if tree.newer:
            raise TreeError("tree.json 是較新版本的 sampan 寫的，請升級 sampan 再改")
        fn(tree)
        text = _dump(tree)
        try:
            old = path.read_text(encoding="utf-8") if path.exists() else None
            if old == text or (old is None and not tree.extra and not any(not e.is_empty() for e in tree.entries.values())):
                return tree
            if old is not None:
                _backup(state_dir, path)
            fsutil.atomic_write(path, text, mode=fsutil.PRIVATE_FILE, encoding="utf-8")
        except OSError as e:
            raise TreeError(f"tree.json 寫不進去（{e}），沒有改") from e
    return tree


class View:
    """What the displays (list_sessions, status, the info card) show of the tree. Only for a config with a [tree] section: view() is None otherwise, and
    then nothing about owners or parents is shown at all (a tree.json that new_session wrote does not change what a machine shows). Reads only.
    A tree.json that cannot be read shows as empty plus `error`."""

    def __init__(self, cfg, rows):
        self.cfg = cfg
        self.by_id = {r.id: r for r in rows if r.id}
        self.error = ""
        try:
            self.tree = load(cfg.state_dir)
        except TreeError as e:
            self.tree, self.error = Tree(), str(e)
        self.newer = self.tree.newer

    def owner(self, id_):
        """(owner, source) of the registry row with this id, ("", "") when there is none."""
        row = self.by_id.get(id_)
        return effective_owner(self.cfg, self.tree, row) if row is not None else ("", "")

    def parent(self, id_):
        """(name, id) of the parent; the name is "" when the parent is not in the registry."""
        pid = self.tree.get(id_).parent
        row = self.by_id.get(pid)
        return (row.tmux if row is not None else ""), pid

    def root_name(self):
        row = self.by_id.get(self.cfg.tree.root)
        return row.tmux if row is not None else ""


STAMP_KEY = "enable"  # top-level key of tree.json: what `tree enable` checked and when (0.37; treegate.switch_on reads it)


def stamp_of(tree):
    """The enable stamp (a dict) or None."""
    s = tree.extra.get(STAMP_KEY)
    return s if isinstance(s, dict) else None


def view(cfg, rows):
    """A View when the config has a [tree] section, else None."""
    return View(cfg, rows) if cfg.tree.explicit else None


# ---- tree-runtime.json (0.37) -----------------------------------------------------------------------------------------------------------------
# What changes while the tree is in use: a stop in progress, who stopped a session, and the recent actions the rate limit
# and the cooldowns count. Not a setting, so it is not backed up and a person may delete it (`sampan tree prune --runtime`).
# It shares tree.lock with tree.json (the same innermost lock). It is only written by the tools of a tree that was switched
# on, and only read by what has to look (the key points, the displays): a missing file is never created by a read.

RUNTIME_FILE = "tree-runtime.json"
RUNTIME_VERSION = 1
EVENT_KEEP_S = 24 * 3600  # events older than this are dropped on every write
STOPPING_S = 120  # a `stopping` mark older than this is as good as none (the helper died)


@dataclass
class Runtime:
    """targets: {Row.id: {"stopping": {...}, "stopped_by": {...}, "events": [{"kind", "at"}]}} (about the session acted on);
    callers: {Row.id: {"events": [{"kind", "at"}]}} (what a parent session did; the rate limit counts these).
    stopped_by_root_at is a field of a later version: its format is reserved, this version neither writes nor reads it (it survives in extra)."""
    targets: dict = field(default_factory=dict)
    callers: dict = field(default_factory=dict)
    extra: dict = field(default_factory=dict)
    newer: bool = False

    def target(self, id_):
        return self.targets.setdefault(id_, {})

    def caller(self, id_):
        return self.callers.setdefault(id_, {})

    def events_of(self, kind_of, id_, kind=None):
        """The events of a target ("target") or caller ("caller"), optionally of one kind."""
        src = self.targets if kind_of == "target" else self.callers
        return [e for e in (src.get(id_) or {}).get("events", []) if kind is None or e.get("kind") == kind]

    def add_event(self, kind_of, id_, kind, now, **more):
        holder = self.target(id_) if kind_of == "target" else self.caller(id_)
        holder.setdefault("events", []).append({"kind": kind, "at": now.isoformat(timespec="seconds"), **more})

    def prune(self, now):
        """Drop events older than EVENT_KEEP_S and every empty holder."""
        cutoff = now.timestamp() - EVENT_KEEP_S
        for group in (self.targets, self.callers):
            for id_ in list(group):
                holder = group[id_]
                kept = [e for e in holder.get("events", []) if _event_time(e) is None or _event_time(e) >= cutoff]
                if kept:
                    holder["events"] = kept
                else:
                    holder.pop("events", None)
                if not holder:
                    del group[id_]


def _event_time(e):
    at = clock.parse_iso(e.get("at")) if isinstance(e, dict) else None
    return at.timestamp() if at is not None else None


def _runtime_bad(why):
    return TreeError(f"{RUNTIME_FILE} 讀不出：{why}；它只放運作中的記錄（停止中、誰停的、頻率），可以用 sampan tree prune --runtime 清掉重來")


def _parse_runtime(text):
    try:
        data = json.loads(text)
    except ValueError as e:
        raise _runtime_bad(e) from e
    if not isinstance(data, dict):
        raise _runtime_bad("最上層不是物件")
    version = data.get("version", RUNTIME_VERSION)
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise _runtime_bad(f"version 不對（{version!r}）")
    newer = version > RUNTIME_VERSION
    out = Runtime(extra={k: v for k, v in data.items() if k not in ("version", "targets", "callers")}, newer=newer)
    for key, dest in (("targets", out.targets), ("callers", out.callers)):
        raw = data.get(key, {})
        if not isinstance(raw, dict):
            if newer:
                continue
            raise _runtime_bad(f"{key} 不是物件")
        for id_, holder in raw.items():
            if not isinstance(holder, dict):
                if newer:
                    continue
                raise _runtime_bad(f"{key} 的 {id_[:8]} 不是物件")
            if not isinstance(holder.get("events", []), list) and not newer:
                raise _runtime_bad(f"{id_[:8]} 的 events 不是清單")
            dest[id_] = holder
    return out


def _runtime_text(rt):
    return json.dumps({**rt.extra, "version": RUNTIME_VERSION, "targets": rt.targets, "callers": rt.callers},
                      ensure_ascii=False, indent=2) + "\n"


def runtime_exists(state_dir):
    """Whether tree-runtime.json is there (a stat, nothing is read or parsed)."""
    try:
        return (Path(state_dir) / RUNTIME_FILE).exists()
    except OSError:
        return False


def load_runtime(state_dir):
    """The runtime file as it is on disk, read without a lock; no file = empty (none is created). A broken file raises
    TreeError: what writes, and the rate limit, refuse then."""
    path = Path(state_dir) / RUNTIME_FILE
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return Runtime()
    except (OSError, UnicodeDecodeError) as e:
        raise _runtime_bad(e) from e
    return _parse_runtime(text)


def read_runtime(state_dir):
    """(Runtime, error): load_runtime for what only looks (displays, key points): a file that cannot be read is empty
    here, and the reason comes back as the second value."""
    try:
        return load_runtime(state_dir), ""
    except TreeError as e:
        return Runtime(), str(e)


def edit_runtime(state_dir, fn, *, now, wait=TREE_LOCK_WAIT_S):
    """Under tree.lock: read tree-runtime.json (a broken or later-version file refuses), run fn(runtime) (raise to cancel),
    drop old events and write it (private, no backup). No change = no write, and a missing file stays missing. Returns
    the runtime as written. fn may read the state it needs and decide in the same hold of the lock (the rate limit does)."""
    state_dir = Path(state_dir)
    path = state_dir / RUNTIME_FILE
    with TreeLock(state_dir, wait):
        rt = load_runtime(state_dir)
        if rt.newer:
            raise TreeError(f"{RUNTIME_FILE} 是較新版本的 sampan 寫的，請升級 sampan 再改")
        fn(rt)
        rt.prune(now)
        text = _runtime_text(rt)
        try:
            old = path.read_text(encoding="utf-8") if path.exists() else None
            if old == text or (old is None and not rt.targets and not rt.callers):
                return rt
            fsutil.atomic_write(path, text, mode=fsutil.PRIVATE_FILE, encoding="utf-8")
        except OSError as e:
            raise TreeError(f"{RUNTIME_FILE} 寫不進去（{e}），沒有改") from e
    return rt


def reset_runtime(state_dir):
    """Remove tree-runtime.json (a person's `tree prune --runtime`: the file only holds what is in progress and the recent
    actions). Under tree.lock. Returns True when a file was removed."""
    path = Path(state_dir) / RUNTIME_FILE
    with TreeLock(state_dir):
        try:
            path.unlink()
        except FileNotFoundError:
            return False
        except OSError as e:
            raise TreeError(f"{RUNTIME_FILE} 刪不掉（{e}）") from e
    return True


STOPPING_SKEW_S = 10


def stopping_of(rt, target_id, now):
    """The live `stopping` mark of a target (a dict) or None: absent, unreadable, or older than STOPPING_S is none."""
    mark = (rt.targets.get(target_id) or {}).get("stopping")
    if not isinstance(mark, dict):
        return None
    at = clock.parse_iso(mark.get("at"))
    if at is None or not -STOPPING_SKEW_S <= now.timestamp() - at.timestamp() <= STOPPING_S:  # a round's `now` may predate a mark written while it waited for a lock
        return None
    return mark


def is_stopping(state_dir, target_id, now):
    """Whether a stop of this session is in progress, for the places that would press a key in its pane. A missing file
    is answered by a stat alone (nothing is parsed, [tree] enabled is not asked: a mark written before the switch was
    turned off still counts); a file that cannot be read counts as none (spec 3.1)."""
    if not runtime_exists(state_dir):
        return False
    rt, _err = read_runtime(state_dir)
    return stopping_of(rt, target_id, now) is not None


def clear_target(state_dir, target_id, *, now):
    """Forget `stopping` and `stopped_by` of a session that is no longer stopped by a tree action (it was stopped by
    hand, or started again). Does nothing when the file is not there (no file is created). The events stay: the rate
    limit and the cooldowns count them. Returns the reason when it could not be cleared, else "" - the caller logs it
    and goes on: a stop or a restore never fails because of this."""
    if not runtime_exists(state_dir):
        return ""
    def fn(rt):
        holder = rt.targets.get(target_id)
        if holder:
            holder.pop("stopping", None)
            holder.pop("stopped_by", None)
    try:
        edit_runtime(state_dir, fn, now=clock.now_dt())
    except (TreeError, OSError) as e:
        return str(e)
    return ""
