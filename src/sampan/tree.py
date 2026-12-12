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
    stopped_by: object = None  # 0.37 and later write these four; 0.36 only keeps them
    stopped_by_root_at: object = None
    stopping: object = None
    events: list = field(default_factory=list)
    extra: dict = field(default_factory=dict)  # keys this version does not know, written back as found

    def is_empty(self):
        return self == Entry()


_ENTRY_FIELDS = tuple(f.name for f in fields(Entry) if f.name != "extra")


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
            for key in ("owner", "parent", "set_at", "set_by"):
                if key in known and not isinstance(known[key], str):
                    del known[key]
            if "events" in known and not isinstance(known["events"], list):
                del known["events"]
            out.entries[id_] = Entry(**known, extra={k: v for k, v in raw.items() if k not in _ENTRY_FIELDS})
            continue
        if not isinstance(raw, dict):
            raise _bad(f"{id_[:8]} 的項目不是物件")
        for key in ("owner", "parent"):
            if not isinstance(raw.get(key, ""), str):
                raise _bad(f"{id_[:8]} 的 {key} 不是字串")
        if not isinstance(raw.get("events", []), list):
            raise _bad(f"{id_[:8]} 的 events 不是清單")
        known = {k: raw[k] for k in _ENTRY_FIELDS if k in raw}
        out.entries[id_] = Entry(**known, extra={k: v for k, v in raw.items() if k not in _ENTRY_FIELDS})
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
            if old == text or (old is None and not any(not e.is_empty() for e in tree.entries.values())):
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


def view(cfg, rows):
    """A View when the config has a [tree] section, else None."""
    return View(cfg, rows) if cfg.tree.explicit else None
