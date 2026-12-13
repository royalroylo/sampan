"""`sampan tree enable`: what has to be true before the tree tools may act (0.37, spec 3.8 and 10.7).

run_checks() judges; it changes nothing and asks nobody. A hard failure refuses the enable. Two things need the person
instead: parent chains that do not reach the root (the person may skip them) and parents a session recorded when it opened
another one (the person confirms each, or leaves it unconfirmed, which means it grants nothing). The command (treecmd) asks,
then writes the stamp and the confirmations in one tree.edit, after checking items 2 and 3 again under the lock.
"""
from dataclasses import dataclass, field

from . import update
from .tree import effective_owner


@dataclass
class Report:
    failures: list = field(default_factory=list)  # hard: the enable is refused while any is left
    passed: list = field(default_factory=list)  # short labels of the checks that held (kept in the stamp)
    lost: list = field(default_factory=list)  # names of sessions whose parent chain does not reach the root (the person may skip)
    unconfirmed: list = field(default_factory=list)  # (child Row, parent Row or None, opener Row or None): recorded by new_session, not confirmed
    stale: list = field(default_factory=list)  # sampan processes older than the install (update.stale_sampan_processes), or None


def _live(rows):
    return [r for r in rows if r.id and r.state != "retired"]


def structure_failures(cfg, rows, tr):
    """The checks that are decided by the registry, tree.json and config alone: items 2 and 3 (and the owners of 4). Used
    again under the lock, so what changed while the person was asked is caught."""
    t, by_id, out = cfg.tree, {r.id: r for r in rows if r.id}, []
    if t.mode == "multi":
        root = by_id.get(t.root) if t.root else None
        if root is None:
            out.append("[tree] root 要是登記表裡的 session id（sampan tree root <session> 看要寫什麼）")
        elif root.state == "retired":
            out.append(f"[tree] root {root.tmux} 已是 retired")
        elif tr.get(t.root).parent:
            out.append(f"[tree] root {root.tmux} 有上級，root 不能有上級")
    else:
        if not t.owner:
            out.append("single 模式要在 [tree] 寫 owner")
        else:
            odd = sorted(f"{r.tmux}（{effective_owner(cfg, tr, r)[0] or '沒有'}）" for r in _live(rows)
                         if effective_owner(cfg, tr, r)[0] != t.owner)
            if odd:
                out.append(f"single 模式下每個 session 的 owner 都要是 {t.owner}，這些不是：" + "、".join(odd))
    if not t.never_stop:
        out.append("[tree] never_stop 是空的：要列出絕對不能被 agent 停掉的 session 的 id（上級、root、指揮其他 session 的 session…）")
    else:
        bad = [i for i in t.never_stop if i not in by_id]
        if bad:
            out.append("[tree] never_stop 裡的 id 不在登記表：" + "、".join(i[:8] for i in bad) + "（要寫 id，不是名稱；sampan tree root <session> 會印）")
    return out


def run_checks(cfg, rows, tr, run, *, now, installed_at=update.installed_at, ps=update.stale_sampan_processes):
    from . import notify  # notify imports treecmd, which imports this module
    t, rep = cfg.tree, Report()
    by_id = {r.id: r for r in rows if r.id}
    live = _live(rows)

    def hard(label, problem):
        rep.failures.append(problem) if problem else rep.passed.append(label)

    hard("mcp_confirm", "" if cfg.mcp_confirm else "[mcp] confirm 要是 true（agent 的動作要經過核准；tree enable 不接受 confirm = false）")
    structure = structure_failures(cfg, rows, tr)
    rep.failures += structure
    if not structure:
        rep.passed += ["root" if t.mode == "multi" else "owner", "never_stop"]
    if t.mode == "multi":
        empty = sorted(r.tmux for r in live if not effective_owner(cfg, tr, r)[0])
        hard("owners", ("這些 session 沒有 owner（multi 模式下空的 owner 不算同一人）：" + "、".join(empty)) if empty else "")
        if t.root in by_id:
            rep.lost = sorted(by_id[i].tmux for i, e in tr.entries.items()
                              if e.parent and i in by_id and by_id[i].state != "retired"
                              and (tr.parent_chain(i) or [""])[-1] != t.root)
    owners = sorted({effective_owner(cfg, tr, r)[0] for r in live} - {""})
    problems = []
    state, bad = notify.read_state(cfg.state_dir)
    if notify.state_newer(cfg.state_dir):
        problems.append("notify.json 是較新版本寫的，請升級 sampan")
    elif bad:
        problems.append(notify.broken_message(bad))
    else:
        for owner in owners:
            ncfg = cfg.notify.get(owner)
            record = state.get(owner)
            if ncfg is None or ncfg.problems or not ncfg.command:
                problems.append(f"{owner} 沒有可用的 [notify.{owner}]")
            elif not record or not notify.is_current(record, ncfg):
                problems.append(f"{owner} 的通知還沒用現在的設定測過（sampan notify test {owner}）")
            elif notify.stale(record, now):
                problems.append(f"{owner} 的 notify test 超過 {notify.STALE_DAYS} 天（sampan notify test {owner}）")
    hard("notify", "；".join(problems))
    hard("y10_checked", "" if t.y10_checked else "[tree] y10_checked 要由你讀過 docs/tree.md 的「y10_checked 要你確認什麼」後自己設成 true")
    hard("cross_owner_stop", "[tree] cross_owner_stop 要是 false（跨人要到之後的版本）" if t.cross_owner_stop else "")
    hard("codex_restore", "[tree] codex_restore 要搭配 y10_checked = true" if t.codex_restore and not t.y10_checked else "")
    for i, e in sorted(tr.entries.items()):
        if e.parent and not e.confirmed_at and i in by_id:
            opener = by_id.get(e.set_by.split(":", 1)[1]) if e.set_by.startswith("new_session:") else None
            rep.unconfirmed.append((by_id[i], by_id.get(e.parent), opener))
    try:
        rep.stale = ps(run, installed_at=installed_at)
    except Exception as e:  # noqa: BLE001  a process table that cannot be read is "cannot tell", never "all new"
        rep.failures.append(f"讀不到行程表，無法確認有沒有舊版的 sampan 行程（{type(e).__name__}）")
    else:
        if rep.stale is None:
            rep.failures.append("查不出 sampan 套件的安裝時間，無法確認有沒有舊版的 sampan 行程")
        elif rep.stale:
            rep.failures.append("還有舊版的 sampan 行程在跑（升版後每個 claude 的 mcp serve 都要重開，開著舊畫面也算）：" + stale_text(rep.stale))
        else:
            rep.passed.append("no_stale_processes")
    return rep


def stale_text(procs):
    parts = []
    for p in procs:
        where = {"": "不在 tmux（pid %d）" % p["pid"], "codex": "Codex app-server 底下（要重開 Codex daemon，pid %d）" % p["pid"]}.get(p["where"], p["where"])
        parts.append(f"{p['command']} @ {where}")
    return "；".join(parts)


def stamp(cfg, rep, skipped, at):
    """The enable stamp for tree.json (at: ISO time)."""
    from . import treegate
    t = cfg.tree
    return {"at": at, "by": "human", "version": update.current_version(),
            "y10_checked": bool(t.y10_checked), "root": t.root, "mode": t.mode, "owner": t.owner, "never_stop_hash": treegate.never_stop_hash(t.never_stop),
            "checks": list(rep.passed), "skipped": list(skipped)}
