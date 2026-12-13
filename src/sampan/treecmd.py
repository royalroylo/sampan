"""sampan tree show | parent | owner | root, and the parent `new_session` records (0.36). Every write to tree.json is made here, through tree.edit.

Only a person may change anything: `parent` and `owner` look up who runs the command (an agent above it, no terminal and an unreadable process
table all refuse). That is a guard against accidents, not a security boundary (the changelog says so). A request is checked before the lock (and
the person is asked, which can take long) and again under the lock with the same function, so what changed meanwhile is caught. The action log
is written after the lock is released: actionlog.append waits on its own lock without limit.
"""
import json
import os
import re
import sys

from . import actionlog, clock, ids, tree, treeenable, update
from .config import OWNER_NAME_RE
from .registry import RegistryError, load_rows
from .send import CallerUnsure, caller_kind, lookup_caller
from .tree import TreeError, effective_owner, same_owner

NOT_PERSON = "❌ 這個指令只有你自己在一般終端機能用（agent 呼叫、脫離終端機的背景指令不行；在 Claude 的 ! 裡跑不行，請在一般終端機執行）"
USAGE = {
    "show": "sampan tree show [session] [--json]",
    "parent": "sampan tree parent <session> <parent|--none>",
    "owner": "sampan tree owner <session> <owner>",
    "root": "sampan tree root [session]",
    "confirm": "sampan tree confirm <session>",
    "enable": "sampan tree enable",
    "disable": "sampan tree disable",
    "prune": "sampan tree prune [--dry-run] [--runtime]",
}
SET_NOTICE = "設定在你確認的時候被改了，請重新執行"
SET_OWNER_HINT = "先設 [limits.owners] 或 [tree] owner"
OK, NOOP, REFUSE = "ok", "noop", "refuse"


class _Refused(Exception):
    """Raised inside tree.edit's function: the request no longer holds. Nothing is written."""


def _label(row):
    return f"{actionlog.who(row.tmux, row.id)}（{row.profile}）"


_FIELD_MARK = re.compile(r"(結果|caller|tty|owner)=")


def _clean(text):
    return " ".join(str(text).split())


def _typed(text):
    """What a person typed, for the log: one line, and no `結果=`, `caller=`, `tty=` or `owner=` left in it. doctor reads these lines back, so an
    argument that says `結果=ok` must not look like the line's own result field."""
    return _FIELD_MARK.sub(r"\1＝", _clean(text))


def _log(cfg, line):
    actionlog.append(cfg, "tree", [_clean(line)])


# ---- the checks (pure: registry rows, the tree, the config and the request in; a verdict out) -------------------------------------------------

def _by_id(rows):
    return {r.id: r for r in rows if r.id}


def _usable(by_id, sid, what):
    row = by_id.get(sid)
    if row is None:
        return None, f"找不到{what}（不在登記表，或還沒有 id；先跑 sampan save）"
    if row.state == "retired":
        return None, f"{row.tmux} 已是 retired，不能設上下級"
    return row, None


def parent_verdict(cfg, rows, tr, child_id, parent_id):
    """(OK | NOOP | REFUSE, message) for making parent_id the parent of child_id ("" = remove the parent). The same function is used before the
    question and under the lock; new_session uses it too (the caller is the parent)."""
    by_id = _by_id(rows)
    child, problem = _usable(by_id, child_id, " session")
    if problem:
        return REFUSE, problem
    if not parent_id:
        if not tr.get(child_id).parent:
            return NOOP, f"{child.tmux} 本來就沒有上級"
        return OK, None
    parent, problem = _usable(by_id, parent_id, "上級 session")
    if problem:
        return REFUSE, problem
    if parent_id == child_id:
        return REFUSE, f"{child.tmux} 不能是自己的上級"
    if tr.would_cycle(child_id, parent_id):
        return REFUSE, f"{parent.tmux} 是 {child.tmux} 的下級，這樣會變成循環"
    root = cfg.tree.root
    if root and child_id == root:
        return REFUSE, f"{child.tmux} 是 [tree] root，root 不能有上級"
    oc, _ = effective_owner(cfg, tr, child)
    op, _ = effective_owner(cfg, tr, parent)
    if not same_owner(oc, op, cfg.tree.mode) and not (root and parent_id == root):
        if oc == op or not oc or not op:
            return REFUSE, f"{child.tmux} 或 {parent.tmux} 沒有 owner，這個模式下空的 owner 不算同一人；{SET_OWNER_HINT}"
        return REFUSE, f"不同 owner 之間要身分驗證，這版不開放（{child.tmux} 是 {oc}，{parent.tmux} 是 {op}）"
    if tr.get(child_id).parent == parent_id:
        return NOOP, f"{child.tmux} 的上級本來就是 {parent.tmux}"
    return OK, None


def owner_verdict(cfg, rows, tr, sid, owner):
    """(OK | NOOP | REFUSE, message) for giving session sid the explicit owner `owner`."""
    row, problem = _usable(_by_id(rows), sid, " session")
    if problem:
        return REFUSE, problem
    if not OWNER_NAME_RE.match(owner or ""):
        return REFUSE, f"owner 要是名稱（英數、_、-，1 到 32 字），目前是 {owner!r}"
    cur, _ = effective_owner(cfg, tr, row)
    if cur == owner:
        return NOOP, f"{row.tmux} 的 owner 已經是 {owner}"
    if cur:
        return REFUSE, f"{row.tmux} 的 owner 是 {cur}，改成別的 owner 要身分驗證，這版不開放"
    root, by_id = cfg.tree.root, _by_id(rows)
    parent_id = tr.get(row.id).parent
    if parent_id and parent_id != root and parent_id in by_id:
        op = effective_owner(cfg, tr, by_id[parent_id])[0]
        if not same_owner(owner, op, cfg.tree.mode):
            return REFUSE, f"{row.tmux} 的上級 {by_id[parent_id].tmux} 的 owner 是 {op or '（沒有）'}，設成 {owner} 會變成跨 owner 的連結；先 sampan tree parent {row.tmux} --none"
    if row.id != root:
        for cid in tr.children(row.id):
            child = by_id.get(cid)
            if child is not None and not same_owner(effective_owner(cfg, tr, child)[0], owner, cfg.tree.mode):
                return REFUSE, f"{child.tmux} 掛在 {row.tmux} 下面，設成 {owner} 會變成跨 owner 的連結；先 sampan tree parent {child.tmux} --none"
    return OK, None


# ---- who may ----------------------------------------------------------------------------------------------------------------------------------

def _guard(cfg, run, pid, lookup, isatty):
    """(caller kind, has a tty, refusal text or None)."""
    tty = bool(isatty())
    try:
        caller = (lookup or lookup_caller)(cfg, run, os.getpid() if pid is None else pid)
    except CallerUnsure as e:
        why = e.args[0] if e.args else e
        return "unsure", tty, f"❌ {why}，無法確認是你本人在執行；稍後再試（在 Claude 的 ! 裡跑不行，請在一般終端機執行）"
    kind = caller_kind(caller)
    if kind != "terminal" or not tty:
        return kind, tty, NOT_PERSON
    return kind, tty, None


def _default_isatty():
    return bool(sys.stdin and sys.stdin.isatty() and sys.stdout.isatty())


def _rows(cfg, out):
    try:
        return load_rows(cfg.registry_path, codex_profile=cfg.codex.profile)
    except RegistryError as e:
        out(f"❌ {e}")
        return None


def _resolve(rows, ref, out):
    r = ids.resolve(rows, ref)
    if isinstance(r, str):
        out(f"❌ {r}")
        return None
    if not r.id:
        out(f"❌ 找不到 session「{ref}」的 id（登記表裡它還沒有 id；先跑 sampan save）")
        return None
    return r


def _yes(ask, prompt):
    try:
        return ask(prompt).strip().lower() in ("y", "yes")
    except EOFError:
        return False


# ---- the commands -----------------------------------------------------------------------------------------------------------------------------

def cmd_tree(cfg, run, out, action, args, *, none=False, as_json=False, ask=input, isatty=None, pid=None, lookup=None, now=clock.now_iso,
             dry_run=False, runtime=False, installed_at=update.installed_at, ps=update.stale_sampan_processes):
    """Exit codes: 0 done / nothing to do / declined, 2 refused or a wrong command line."""
    if action == "show":
        return _show(cfg, out, args, as_json)
    if action == "root":
        return _root(cfg, out, args)
    want = {"parent": 1 if none else 2, "owner": 2, "confirm": 1, "enable": 0, "disable": 0, "prune": 0}[action]
    if len(args) != want:
        out(f"❌ 用法：{USAGE[action]}")
        return 2
    if action == "prune" and dry_run:  # lists only: no person needed
        rows = _rows(cfg, out)
        return 2 if rows is None else _prune(cfg, out, rows, True, runtime, ask, now, "caller=不查 tty=不查")
    kind, tty, problem = _guard(cfg, run, pid, lookup, isatty or _default_isatty)
    context = f"caller={kind} tty={'有' if tty else '無'}"
    if problem:
        _log(cfg, f"tree {action} {_typed(' '.join(args))} 結果=拒絕：不是本人在終端機 {context}")
        out(problem)
        return 2
    rows = _rows(cfg, out)
    if rows is None:
        return 2
    if action == "parent":
        return _parent(cfg, out, rows, args, none, ask, now, context)
    if action == "confirm":
        return _confirm(cfg, out, rows, args, ask, now, context)
    if action == "enable":
        return _enable(cfg, run, out, rows, ask, now, context, installed_at, ps)
    if action == "disable":
        return _disable(cfg, out, ask, context)
    if action == "prune":
        return _prune(cfg, out, rows, dry_run, runtime, ask, now, context)
    return _owner(cfg, out, rows, args, ask, now, context)


def _tree_or_refuse(cfg, out):
    try:
        return tree.load(cfg.state_dir)
    except TreeError as e:
        out(f"❌ {e}")
        return None


def _parent(cfg, out, rows, args, none, ask, now, context):
    child = _resolve(rows, args[0], out)
    parent = None if none else _resolve(rows, args[1], out) if child else None
    if child is None or (not none and parent is None):
        _log(cfg, f"tree parent {_typed(' '.join(args))} 結果=拒絕：找不到 session {context}")
        return 2
    parent_id = parent.id if parent else ""
    where = f"{_label(child)} → {_label(parent) if parent else '（無）'}"
    tr = _tree_or_refuse(cfg, out)
    if tr is None:
        _log(cfg, f"tree parent {where} 結果=拒絕：tree.json 讀不出 {context}")
        return 2
    owner = effective_owner(cfg, tr, child)[0]
    tail = f"{context} owner={owner}"
    verdict, msg = parent_verdict(cfg, rows, tr, child.id, parent_id)
    if verdict != OK:
        out(f"❌ {msg}" if verdict == REFUSE else f"✔ {msg}")
        _log(cfg, f"tree parent {where} 結果={'拒絕：' + msg if verdict == REFUSE else '無變更'} {tail}")
        return 2 if verdict == REFUSE else 0
    question = (f"把 {child.tmux}（{owner or '沒有 owner'}）的上級設成 {parent.tmux}？[y/N] " if parent
                else f"清掉 {child.tmux} 的上級？[y/N] ")
    if not _yes(ask, question):  # before the lock: asking can take as long as the person likes
        out("沒有改")
        _log(cfg, f"tree parent {where} 結果=取消 {tail}")
        return 0
    before = tr.get(child.id).parent
    result = []

    def apply(t):
        fresh = load_rows(cfg.registry_path, codex_profile=cfg.codex.profile)  # no lock: the registry is only read
        if t.get(child.id).parent != before:
            raise _Refused(SET_NOTICE)
        v, m = parent_verdict(cfg, fresh, t, child.id, parent_id)
        if v == REFUSE:
            raise _Refused(m)
        if v == NOOP:
            result.append(m)
            return
        e = t.ensure(child.id)
        e.parent = parent_id
        e.confirmed_at = ""  # a person set it: it needs no confirmation
        if parent_id or e.owner:
            e.set_at, e.set_by = now(), "human"
        else:
            e.set_at, e.set_by = "", ""  # nothing explicit left: the entry becomes empty and is dropped
    return _finish(cfg, out, apply, result, f"tree parent {where}", tail,
                   f"✔ {child.tmux} 的上級是 {parent.tmux}" if parent else f"✔ 已清掉 {child.tmux} 的上級")


def confirm_verdict(cfg, rows, tr, child_id):
    """(OK | NOOP | REFUSE, message) for confirming the parent `new_session` recorded for child_id."""
    by_id = _by_id(rows)
    child, problem = _usable(by_id, child_id, " session")
    if problem:
        return REFUSE, problem
    e = tr.get(child_id)
    if not e.parent:
        return REFUSE, f"{child.tmux} 沒有上級，沒有東西要確認"
    if not e.set_by.startswith("new_session:"):
        return NOOP, f"{child.tmux} 的上級是你自己設的，不用確認"
    if e.confirmed_at:
        return NOOP, f"{child.tmux} 的上級已經確認過了（{e.confirmed_at}）"
    parent, problem = _usable(by_id, e.parent, "上級 session")
    if problem:
        return REFUSE, problem
    root = cfg.tree.root
    oc, _ = effective_owner(cfg, tr, child)
    op, _ = effective_owner(cfg, tr, parent)
    if not same_owner(oc, op, cfg.tree.mode) and not (root and e.parent == root):
        return REFUSE, f"{child.tmux} 和上級 {parent.tmux} 現在不是同一個 owner（{oc or '沒有'}／{op or '沒有'}），不確認；先 sampan tree parent {child.tmux} --none"
    return OK, None


def _confirm(cfg, out, rows, args, ask, now, context):
    row = _resolve(rows, args[0], out)
    if row is None:
        _log(cfg, f"tree confirm {_typed(args[0])} 結果=拒絕：找不到 session {context}")
        return 2
    tr = _tree_or_refuse(cfg, out)
    if tr is None:
        _log(cfg, f"tree confirm {_label(row)} 結果=拒絕：tree.json 讀不出 {context}")
        return 2
    by_id = _by_id(rows)
    e = tr.get(row.id)
    parent = by_id.get(e.parent)
    opener = by_id.get(e.set_by.split(":", 1)[1]) if e.set_by.startswith("new_session:") else None
    head = f"tree confirm {_label(row)} → {_label(parent) if parent else (e.parent[:8] or '（無）')}"
    tail = f"{context} owner={effective_owner(cfg, tr, row)[0]}"
    verdict, msg = confirm_verdict(cfg, rows, tr, row.id)
    if verdict != OK:
        out(f"❌ {msg}" if verdict == REFUSE else f"✔ {msg}")
        _log(cfg, f"{head} 結果={'拒絕：' + msg if verdict == REFUSE else '無變更'} {tail}")
        return 2 if verdict == REFUSE else 0
    by = f"，是 {opener.tmux} 開 session 時記下的" if opener else ""
    if not _yes(ask, f"確認 {parent.tmux} 是 {row.tmux} 的上級{by}？確認後它可以對 {row.tmux} 下指令 [y/N] "):
        out("沒有確認")
        _log(cfg, f"{head} 結果=取消 {tail}")
        return 0
    before = (e.parent, e.set_by)
    result = []

    def apply(t):
        fresh = load_rows(cfg.registry_path, codex_profile=cfg.codex.profile)
        cur = t.get(row.id)
        if (cur.parent, cur.set_by) != before:
            raise _Refused(SET_NOTICE)
        v, m = confirm_verdict(cfg, fresh, t, row.id)
        if v == REFUSE:
            raise _Refused(m)
        if v == NOOP:
            result.append(m)
            return
        cur.confirmed_at = now()
    return _finish(cfg, out, apply, result, head, tail, f"✔ 已確認 {parent.tmux} 是 {row.tmux} 的上級")


def _owner(cfg, out, rows, args, ask, now, context):
    row = _resolve(rows, args[0], out)
    if row is None:
        _log(cfg, f"tree owner {_typed(args[0])} 結果=拒絕：找不到 session {context}")
        return 2
    owner = args[1]
    tr = _tree_or_refuse(cfg, out)
    if tr is None:
        _log(cfg, f"tree owner {_label(row)} = {_typed(owner)} 結果=拒絕：tree.json 讀不出 {context}")
        return 2
    cur = effective_owner(cfg, tr, row)[0]
    head, tail = f"tree owner {_label(row)} = {_typed(owner)}", f"{context} owner={cur}"
    verdict, msg = owner_verdict(cfg, rows, tr, row.id, owner)
    if verdict != OK:
        out(f"❌ {msg}" if verdict == REFUSE else f"✔ {msg}")
        _log(cfg, f"{head} 結果={'拒絕：' + msg if verdict == REFUSE else '無變更'} {tail}")
        return 2 if verdict == REFUSE else 0
    known = {n for n, _ in cfg.limits.owners} | set(cfg.notify)
    if owner not in known:
        out(f"⚠ {owner} 不在 [limits.owners]，也沒有 [notify.{owner}]；owner 這版只用於顯示")
    if not _yes(ask, f"把 {row.tmux} 的 owner 設成 {owner}？[y/N] "):
        out("沒有改")
        _log(cfg, f"{head} 結果=取消 {tail}")
        return 0
    result = []

    def apply(t):
        fresh = load_rows(cfg.registry_path, codex_profile=cfg.codex.profile)
        v, m = owner_verdict(cfg, fresh, t, row.id, owner)
        if v == REFUSE:
            raise _Refused(m)
        if v == NOOP:
            result.append(m)
            return
        e = t.ensure(row.id)
        e.owner = owner
        e.set_at = now()
        if not (e.parent and e.set_by.startswith("new_session:") and not e.confirmed_at):  # an unconfirmed parent stays unconfirmed
            e.set_by = "human"
    return _finish(cfg, out, apply, result, head, tail, f"✔ {row.tmux} 的 owner 是 {owner}")


# ---- enable / disable / prune (0.37) -----------------------------------------------------------------------------------------------------------

def _enable(cfg, run, out, rows, ask, now, context, installed_at, ps):
    head = "tree enable"
    tr = _tree_or_refuse(cfg, out)
    if tr is None:
        _log(cfg, f"{head} 結果=拒絕：tree.json 讀不出 {context}")
        return 2
    if tr.newer:
        out(f"❌ {tree.NEWER_NOTICE}")
        _log(cfg, f"{head} 結果=拒絕：tree.json 較新 {context}")
        return 2
    rep = treeenable.run_checks(cfg, rows, tr, run, now=clock.parse_iso(now()), installed_at=installed_at, ps=ps)
    if rep.failures:
        out("❌ 還不能啟用：")
        for f in rep.failures:
            out(f"  - {f}")
        _log(cfg, f"{head} 結果=拒絕：{len(rep.failures)} 項檢查沒過：" + _clean("；".join(rep.failures)) + f" {context}")
        return 2
    skipped = []
    if rep.lost:
        out("這些 session 有上級，但上級鏈走不到 root：" + "、".join(rep.lost))
        if not _yes(ask, "知道了、略過它們繼續？[y/N] "):
            out("沒有啟用")
            _log(cfg, f"{head} 結果=取消：上級鏈走不到 root {context}")
            return 0
        skipped = list(rep.lost)
    confirm = []
    for child, parent, opener in rep.unconfirmed:
        by = f"（{opener.tmux} 開 session 時記下的）" if opener else ""
        pname = parent.tmux if parent else "（不在登記表）"
        if parent is not None and _yes(ask, f"確認 {pname} 是 {child.tmux} 的上級{by}？確認後它可以停掉和接回 {child.tmux} [y/N] "):
            confirm.append((child.id, tr.get(child.id).parent, tr.get(child.id).set_by))
    left = len(rep.unconfirmed) - len(confirm)
    out(f"檢查都過了（{len(rep.passed)} 項）。啟用後，這台機器上 [tree] 設定的上級可以用 stop_child／restore_child 停掉和接回自己的下級"
        f"（不是 never_stop 的、閒著的、同 owner 的）。" + (f"還有 {left} 個 new_session 記下的上級沒確認，它們不生效。" if left else ""))
    try:
        said = ask("確定要啟用就輸入 yes：").strip().lower()
    except EOFError:
        said = ""
    if said != "yes":
        out("沒有啟用")
        _log(cfg, f"{head} 結果=取消 {context}")
        return 0
    result, at = [], now()
    st = treeenable.stamp(cfg, rep, skipped, at)

    def apply(t):
        fresh = load_rows(cfg.registry_path, codex_profile=cfg.codex.profile)
        again = treeenable.structure_failures(cfg, fresh, t)
        if again:
            raise _Refused("確認的時候設定變了：" + "；".join(again))
        for child_id, parent_id, set_by in confirm:
            cur = t.get(child_id)
            if (cur.parent, cur.set_by) != (parent_id, set_by):
                raise _Refused(SET_NOTICE)
            v, m = confirm_verdict(cfg, fresh, t, child_id)
            if v == REFUSE:
                raise _Refused(m)
            if v == OK:
                cur.confirmed_at = at
        t.extra[tree.STAMP_KEY] = st
    extra = f"確認 {len(confirm)} 個上級" + (f"，略過 {len(skipped)} 個" if skipped else "")
    tail = f"{context} {extra}"
    done = ("✔ 戳記已寫" + ("，[tree] enabled 已是 true，現在生效。" if cfg.tree.enabled
                           else "，還差一步：把 config.toml 的 [tree] enabled 改成 true（sampan 不會改設定檔）。")
            + " config 或戳記任何一邊不成立都不生效。")
    return _finish(cfg, out, apply, result, head, tail, done)


def _disable(cfg, out, ask, context):
    head = "tree disable"
    result = []

    def apply(t):
        if tree.STAMP_KEY not in t.extra:
            result.append("本來就沒有 enable 戳記")
            return
        del t.extra[tree.STAMP_KEY]
    note = " config.toml 的 [tree] enabled 也請改回 false（戳記沒了就不生效，但留著 true 會讓 doctor 一直警告）。" if cfg.tree.enabled else ""
    r = _finish(cfg, out, apply, result, head, context, "✔ 已清掉 enable 戳記，stop_child／restore_child 不會再動作。" + note)
    if r == 0:
        n = _fail_open_tree_records(cfg)
        if n:
            out(f"  另外把 {n} 筆還沒結束的 stop_child／restore_child 紀錄標成失敗（降版或關掉之後不再有人推進它們）；要確認那些 session 現在的狀況。")
    return r


def _fail_open_tree_records(cfg):
    """tree disable (the way back to an older version): the tree_op and wake records still open are failed with a reason, so an older
    version's watchers never treat them as mail. Returns how many. A read or write that fails is said in the log, not raised."""
    from . import dispatch
    why = "tree disable 時還沒結束，不再推進；結果不明，請看那個 session 現在的狀況"
    n = 0
    try:
        with dispatch.transaction(cfg.state_dir, keep_days=cfg.keep_days) as items:
            for d in items:
                if d.state in ("queued", "sent") and (d.extra.get("tree_op") or (d.extra.get("wake") and d.extra.get("tree"))):
                    d.state, d.reason, d.reply, d.done_at = "failed", why, None, clock.now_iso()
                    n += 1
    except (dispatch.DispatchError, OSError) as e:
        _log(cfg, f"tree disable 沒能標記進行中的紀錄：{e}")
    return n


def prune_plan(cfg, rows, tr):
    """(orphans, dangling): ids in tree.json that are not in the registry, and the sessions whose parent is not."""
    by_id = {r.id for r in rows if r.id}
    orphans = sorted(i for i, e in tr.entries.items() if not e.is_empty() and i not in by_id)
    dangling = sorted(i for i, e in tr.entries.items() if i in by_id and e.parent and e.parent not in by_id)
    return orphans, dangling


def _prune(cfg, out, rows, dry_run, runtime, ask, now, context):
    head = "tree prune" + (" --dry-run" if dry_run else "") + (" --runtime" if runtime else "")
    if not rows:
        out("❌ 登記表是空的，不清（會把所有上下級設定當成孤兒）")
        return 2
    tr = _tree_or_refuse(cfg, out)
    if tr is None:
        _log(cfg, f"{head} 結果=拒絕：tree.json 讀不出 {context}")
        return 2
    orphans, dangling = prune_plan(cfg, rows, tr)
    by_id = {r.id for r in rows if r.id}
    rt_orphans, rt_broken = [], ""
    if runtime:
        rt, rt_broken = tree.read_runtime(cfg.state_dir)
        rt_orphans = sorted({i for g in (rt.targets, rt.callers) for i in g if i not in by_id})
    if not (orphans or dangling or rt_orphans or rt_broken):
        out("✔ 沒有要清的")
        return 0
    for i in orphans:
        out(f"  tree.json：{i[:8]} 不在登記表，整筆移除")
    for i in dangling:
        out(f"  tree.json：{i[:8]} 的上級不在登記表，清掉上級")
    for i in rt_orphans:
        out(f"  tree-runtime.json：{i[:8]} 不在登記表，移除")
    if rt_broken:
        out(f"  tree-runtime.json 讀不出來（{rt_broken}），整個刪掉重來")
    if dry_run:
        return 0
    if not _yes(ask, "照上面清掉？[y/N] "):
        out("沒有改")
        _log(cfg, f"{head} 結果=取消 {context}")
        return 0

    def apply(t):
        fresh = load_rows(cfg.registry_path, codex_profile=cfg.codex.profile)
        if not fresh:
            raise _Refused("登記表是空的，不清")
        now_orphans, now_dangling = prune_plan(cfg, fresh, t)
        for i in now_orphans:
            del t.entries[i]
        for i in now_dangling:
            e = t.entries[i]
            e.parent, e.confirmed_at = "", ""
            if not e.owner:
                e.set_at, e.set_by = "", ""
    result = []
    if orphans or dangling:
        if _finish(cfg, out, apply, result, head, context, "✔ tree.json 清好了") != 0:
            return 2
    try:
        if rt_broken:
            tree.reset_runtime(cfg.state_dir)
        elif rt_orphans:
            def fn(rt):
                for g in (rt.targets, rt.callers):
                    for i in [i for i in g if i not in by_id]:
                        del g[i]
            tree.edit_runtime(cfg.state_dir, fn, now=clock.now_dt())
    except (TreeError, OSError) as e:
        out(f"❌ {e}")
        _log(cfg, f"{head} 結果=拒絕：{e} {context}")
        return 2
    if runtime:
        out("✔ tree-runtime.json 清好了")
        _log(cfg, f"{head} 結果=ok（runtime） {context}")
    return 0


def _finish(cfg, out, apply, result, head, tail, done):
    """Run apply under tree.lock, then say and log what happened (after the lock is released)."""
    try:
        tree.edit(cfg.state_dir, apply)
    except (_Refused, TreeError, RegistryError, OSError) as e:
        out(f"❌ {e}")
        _log(cfg, f"{head} 結果=拒絕：{e} {tail}")
        return 2
    if result:
        out(f"✔ {result[0]}")
        _log(cfg, f"{head} 結果=無變更 {tail}")
        return 0
    out(done)
    _log(cfg, f"{head} 結果=ok {tail}")
    return 0


# ---- show / root (read only: no tty, nobody is asked who they are) ----------------------------------------------------------------------------

def _entries(cfg, rows, tr):
    """One dict per session that has an entry or a child (the ones `show` lists)."""
    by_id = _by_id(rows)
    out = []
    for r in rows:
        if not r.id:
            continue
        e = tr.get(r.id)
        kids = tr.children(r.id)
        if e.is_empty() and not kids:
            continue
        owner, src = effective_owner(cfg, tr, r)
        out.append({"name": r.tmux, "id": r.id, "owner": owner, "owner_from": src,
                    "parent": by_id[e.parent].tmux if e.parent in by_id else "", "parent_id": e.parent,
                    "children": [by_id[k].tmux for k in kids if k in by_id], "set_at": e.set_at, "set_by": e.set_by,
                    "confirmed_at": e.confirmed_at,
                    "pending": bool(e.parent) and e.set_by.startswith("new_session:") and not e.confirmed_at})
    return out


def _show(cfg, out, args, as_json):
    if len(args) > 1:
        out(f"❌ 用法：{USAGE['show']}")
        return 2
    rows = _rows(cfg, out)
    if rows is None:
        return 2
    try:
        tr = tree.load(cfg.state_dir)
    except TreeError as e:
        out(f"⚠ 讀不到上下級設定：{e}")
        return 2
    items = _entries(cfg, rows, tr)
    if tr.newer and not as_json:
        out(f"⚠ {tree.NEWER_NOTICE}")
    if args:
        r = _resolve(rows, args[0], out)
        if r is None:
            return 2
        items = [x for x in items if x["id"] == r.id or x["parent_id"] == r.id]
    if as_json:
        out(json.dumps({"mode": cfg.tree.mode, "root": cfg.tree.root, "sessions": items}, ensure_ascii=False, indent=2))
        return 0
    if not items:
        out("（沒有上下級設定）")
        return 0
    for x in items:
        owner = f"{x['owner']}（{x['owner_from']}）" if x["owner"] else "（沒有 owner）"
        parent = x["parent"] or (f"{x['parent_id'][:8]}（登記表裡沒有）" if x["parent_id"] else "（無）")
        marks = f"  {x['set_at']} {x['set_by']}".rstrip() if x["set_at"] or x["set_by"] else ""
        pending = "（待確認）" if x["pending"] else ""
        out(f"{x['name']}  owner {owner}  上級 {parent}{pending}{marks}")
    return 0


def _root(cfg, out, args):
    if len(args) > 1:
        out(f"❌ 用法：{USAGE['root']}")
        return 2
    rows = _rows(cfg, out)
    if rows is None:
        return 2
    if args:
        r = _resolve(rows, args[0], out)
        if r is None:
            return 2
        out(f"要把 {r.tmux} 當 root，把這兩行寫進 config.toml（sampan 不會改設定檔）：")
        out("[tree]")
        out(f'root = "{r.id}"')
        out(f'# [tree] never_stop 也是寫 id（不是名稱）：never_stop = ["{r.id}"]')
        return 0
    root = cfg.tree.root
    if not root:
        out("（沒有設定 [tree] root）")
        return 0
    row = _by_id(rows).get(root)
    if row is None:
        out(f"⚠ [tree] root 指的 id（{ids.short(root)}）在登記表裡沒有")
        return 0
    out(f"root：{row.tmux}（{ids.short(root)}，{row.state}）")
    try:
        parent = tree.load(cfg.state_dir).get(root).parent
    except TreeError as e:
        out(f"⚠ 讀不到上下級設定：{e}")
        return 0
    if parent:
        out("⚠ 它有上級，root 不能有上級")
    return 0


# ---- new_session ------------------------------------------------------------------------------------------------------------------------------

def record_new_session(cfg, child_id, caller_id, *, skip="", kind="session", now=clock.now_iso):
    """Make the caller the parent of the session new_session just opened. Returns (status, reason): "ok", "skip" (not applicable: the reason is in the
    log only) or "fail" (an attempt that did not work: new_session tells the agent only when its answer is an error). Never raises. skip: why the
    caller could not be used (an unsure lookup, not a registered session)."""
    stamp = f"caller={kind} tty=無"
    try:
        rows = load_rows(cfg.registry_path, codex_profile=cfg.codex.profile)
    except RegistryError as e:
        return "skip", f"登記表讀不到：{e}"
    by_id = _by_id(rows)
    child = by_id.get(child_id)
    caller = by_id.get(caller_id)
    where = f"{_label(child) if child else child_id[:8]} → {_label(caller) if caller else (caller_id[:8] or '（不明）')}"
    if skip:
        _log(cfg, f"tree new_session {where} 結果=拒絕：{skip} {stamp}")
        return "skip", skip
    try:
        tr = tree.load(cfg.state_dir)
        verdict, msg = parent_verdict(cfg, rows, tr, child_id, caller_id)
        owner = effective_owner(cfg, tr, child)[0] if child else ""
        stamp += f" owner={owner}"
        if verdict == NOOP:
            return "ok", ""
        if verdict == REFUSE:
            _log(cfg, f"tree new_session {where} 結果=拒絕：{msg} {stamp}")
            return "skip", msg

        def apply(t):
            fresh = load_rows(cfg.registry_path, codex_profile=cfg.codex.profile)
            v, m = parent_verdict(cfg, fresh, t, child_id, caller_id)
            if v == REFUSE:
                raise _Refused(m)
            if v == NOOP:
                return
            e = t.ensure(child_id)  # only the parent: an owner written here would pin it and block a later `switch`
            e.parent, e.set_at, e.set_by = caller_id, now(), f"new_session:{caller_id}"
            e.confirmed_at = ""  # what the session claims grants nothing until a person confirms it (tree confirm)
        tree.edit(cfg.state_dir, apply)
    except _Refused as e:
        _log(cfg, f"tree new_session {where} 結果=拒絕：{e} {stamp}")
        return "skip", str(e)
    except Exception as e:  # noqa: BLE001  opening a session never fails because of this; the reason goes back to the caller
        _log(cfg, f"tree new_session {where} 結果=拒絕：{e} {stamp}")
        return "fail", str(e)
    _log(cfg, f"tree new_session {where} 結果=ok {stamp}")
    return "ok", ""
