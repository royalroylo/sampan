"""What the tree tools (0.37) judge from: the data helpers shared by stop_child, restore_child and the key points.

This module grows with the tools; it starts with the things the stopping marks and the switch need:

  switch_on         whether the tools may act at all: [tree] enabled AND a valid enable stamp (`sampan tree enable`)

  pending_for       the unfinished dispatches that involve a session (rule 7: a session with any is not stopped)
  stop_record_valid whether a `stopped_by` record still describes the session (rule 17: an agent may only reattach what an
                    agent stopped, and only if nothing has started it again since)

Pure functions of what they are given where they can be; the conversation file is the one thing read from disk.
"""
import hashlib
import os

from . import clock, send, tree, update
from .claude_state import find_transcript
from .codex_state import find_rollout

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
    version, root / mode / owner, [mcp] confirm, cross_owner_stop, Y10 for Codex, the never_stop list and the install time
    (an upgrade or a downgrade after it means a new `tree enable`). Config alone never switches anything on."""
    stamp = tree.stamp_of(tr)
    if stamp is None:
        return "沒有 enable 戳記（sampan tree enable）"
    t = cfg.tree
    if stamp.get("by") != "human":
        return "enable 戳記不是人寫的"
    version = update.base_version(str(stamp.get("version", "")))
    if version is None or version < MIN_VERSION:
        return f"enable 戳記是舊版寫的（{stamp.get('version') or '不明'}），要重新 sampan tree enable"
    for key, now in (("root", t.root), ("mode", t.mode), ("owner", t.owner)):
        if stamp.get(key) != now:
            return f"[tree] {key} 和 enable 當時不同（{stamp.get(key)!r} → {now!r}），要重新 sampan tree enable"
    if not cfg.mcp_confirm:
        return "[mcp] confirm 不是 true"
    if t.cross_owner_stop:
        return "[tree] cross_owner_stop 要是 false（0.38 才有跨人）"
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
    if installed is not None and installed > at.timestamp() + INSTALL_SLACK_S:
        return "sampan 在 enable 之後升過版或重裝過，要重新 sampan tree enable"
    return ""


def switch_on(cfg, tr, installed_at=update.installed_at):
    """(on, why not): the tools act only when [tree] enabled is true AND the stamp holds."""
    if not cfg.tree.enabled:
        return False, "總開關未開（[tree] enabled 不是 true）"
    why = stamp_problem(cfg, tr, installed_at)
    return (False, why) if why else (True, "")
