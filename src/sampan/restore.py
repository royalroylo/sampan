"""`sampan restore`: explicitly, selectably, one by one, reattach the conversations in the registry (replaces session start).

Reattaches only the original conversation (claude --resume <id> / codex resume <id>); if it cannot be found it is skipped, never turned into a new conversation;
nothing is sent after reattaching; when it stops at a trust or other prompt, without on_prompt no key is pressed, and with on_prompt (ui, interactive terminal) the prompt is
relayed to the user to choose (prompts.Relay) and only the option the user chose is sent. The schedule must not call this (save does not import this module).
"""
import os
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import actionlog, codex_daemon, limits, steps, treemarks
from .claude_state import NO_TRANSCRIPT, transcript_problem
from .codex_state import _is_codex, codex_pid_in_pane, find_rollout
from .observe import agent_sessions, live_by_pane
from .procs import codex_resume_id, descendant_claude, list_procs
from .prompts import ATTACH, SKIP, Relay
from .registry import RegistryError, Row, id_problem, load_rows
from .screens import at_trust_prompt
from .status import _activity, _fmt_time, _fmt_tokens
from .tmux import SHELLS, Tmux, TmuxUnreadable


@dataclass(frozen=True)
class Candidate:
    row: Row
    last: datetime | None
    tokens: int | None
    selected: bool
    skip: str | None
    why: str = ""  # why a resumable row is not pre-checked (shown on its card)
    rule: str = ""  # what the default [x] means this time, e.g. "7 天內有活動" ("" when names or --all picked them)


def _is_agent(p):
    return (p.comm == "claude" and not p.zombie) or _is_codex(p)


def _old_agent_alive(procs, kill, pid):
    """Whether the registered agent pid is still a claude/codex process.

    pids get reused (common after a reboot), so only check whether that pid in ps is an agent; only when ps is unreadable fall back to
    os.kill(pid, 0) (another user's process → PermissionError, so it cannot be our agent)."""
    if not pid:
        return False
    if procs:
        p = procs.get(pid)
        return p is not None and _is_agent(p)
    try:
        kill(pid, 0)
    except OSError:  # ProcessLookupError, PermissionError
        return False
    return True


@dataclass
class _Live:
    panes: list
    running: set  # tmux sessions with an agent running
    by_id: dict  # running conversation id → tmux session
    found: dict  # pane id → LiveAgent
    procs: dict  # pid → Proc (empty when ps cannot be read)


def _observe(cfg, run):
    tmux = Tmux(run)
    panes = tmux.require_panes()  # no server → [] (restore creates the session itself); unreadable → TmuxUnreadable
    procs = list_procs(run)
    found, _w = live_by_pane(cfg, run, panes, procs)
    by_pane = {p.pane_id: p for p in panes}
    by_id = {la.session_id: by_pane[pid].session for pid, la in found.items() if la.session_id}
    return _Live(panes, agent_sessions(procs, panes), by_id, found, procs)


def _blocker(cfg, row, live, alive):
    """Why this row cannot be resumed now (None = it can). Rows whose session already runs an agent are filtered earlier."""
    bad_id = id_problem(row.session_id)
    if bad_id:
        return bad_id
    where = live.by_id.get(row.session_id)
    if where is not None:
        return f"這個對話已在 {where} 執行，不重複開"
    if _old_agent_alive(live.procs, alive, row.pid):
        return f"上次記錄的 {row.agent}（pid {row.pid}）還在執行，不重複開"
    session_panes = [p for p in live.panes if p.session == row.tmux]
    if session_panes and not any(p.command in SHELLS for p in session_panes):
        return f"tmux session 存在但沒有 shell pane（{', '.join(p.command for p in session_panes)}），不動"
    if not Path(row.cwd).is_dir():
        return f"目錄不存在 {row.cwd}"
    owner = cfg.owner(row.agent, row.profile)
    if owner is not None and owner.disabled:
        return f"profile {owner.name} 已停用（sampan profile enable {owner.name} 後可接回）"
    if row.agent == "codex":
        if not cfg.codex.enabled:
            return "設定檔停用了 Codex"
        if find_rollout(cfg.codex.home, row.session_id) is None:
            return f"找不到 rollout {row.session_id[:8]}，不改開新對話"
        return None
    if row.profile not in cfg.profiles:
        return f"profile {row.profile} 不在設定檔"
    why = transcript_problem(cfg.profiles.values(), row.profile, row.session_id)
    return why + TRANSCRIPT_GONE_HINT if why and why.startswith(NO_TRANSCRIPT) else why


def _seen(row):
    try:
        t = datetime.fromisoformat(row.seen_at)
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo is not None else None


def last_running(rows):
    """What the last save saw running: (tmux names, when, tmux server id), or (None, None, "") with no such save on record.
    Every save stamps all the agents it sees with the same seen_at and server, so they are the rows with the latest seen_at
    (compared as times: old rows mix +08:00 and +00:00)."""
    seen = [(t, r) for r in rows if r.server and (t := _seen(r)) is not None]
    if not seen:
        return None, None, ""
    when = max(t for t, _r in seen)
    last = [r for t, r in seen if t == when]
    return {r.tmux for r in last}, when, last[0].server


def default_rule(cfg, run, rows):
    """How restore picks its default [x]: (names running at the last save, when) once that save's tmux server is gone
    (a reboot, or a killed server), else (None, None) for the recent_days rule."""
    names, when, server = last_running(rows)
    if names is None or server == Tmux(run).server_id():
        return None, None
    return names, when


def candidates(cfg, run, rows, now, *, alive=os.kill, rule=None):
    """Active rows whose tmux session has no agent running, with last activity, default selection and skip reason.
    rule: default_rule's result (worked out here when None)."""
    live = _observe(cfg, run)
    running, when = rule if rule is not None else default_rule(cfg, run, rows)
    label = rule_label(cfg, (running, when))
    recent = timedelta(days=cfg.recent_days)
    result = []
    for row in rows:
        if row.state != "active" or row.tmux in live.running:
            continue
        skip = _blocker(cfg, row, live, alive)
        last, tokens, _window = _activity(cfg, row.agent, row.profile, row.session_id)
        if running is not None:
            selected = skip is None and row.tmux in running
            why = "" if selected or skip else "最後一次存檔時它沒在跑，所以沒預設勾"
        else:
            selected = skip is None and last is not None and now - last <= recent
            why = ("" if selected or skip else "沒有活動紀錄，所以沒預設勾" if last is None
                   else f"超過 {cfg.recent_days} 天沒動，所以沒預設勾")
        result.append(Candidate(row, last, tokens, selected, skip, why, label))
    return result


def rule_label(cfg, rule):
    """What the default [x] means for default_rule's result."""
    running, when = rule
    if running is not None:
        return f"關機前在跑的，最後存檔 {_fmt_time(when)}"
    return f"{cfg.recent_days} 天內有活動"


def _show(out, cands):
    for i, c in enumerate(cands, 1):
        r = c.row
        mark = "x" if c.selected else (" " if c.skip is None else "-")
        out(f"  [{mark}] {i:>2}) {r.tmux}  {r.agent}  {r.profile or '-'}  {r.cwd}  "
            f"最後活動 {_fmt_time(c.last)}  context {_fmt_tokens(c.tokens)}")
        if c.skip:
            out(f"         ↷ 跳過：{c.skip}")


TRANSCRIPT_GONE_HINT = ("。可能已被 Claude Code 依 cleanupPeriodDays 清掉（預設 30 天；sampan doctor 可檢查設定）。"
                        "接不回來的話：在同一個資料夾用 sampan new <名稱> 開新對話，或 sampan retire <名稱>")
NO_TERMINAL = "沒有終端機可以確認；指定名稱（sampan restore <名稱…>）或用 sampan restart <名稱…>"
RESTORE_PROMPT = "Enter（或 y）接回勾選的 [x]；輸入編號改選（例如 1 3）；q 取消："


def _row_key(c):
    return c.row.tmux


def text_picker(out, ask, cands, *, key=_row_key, label=None, prompt=RESTORE_PROMPT, verb="接回"):
    """Enter (or y) accepts the default selection, typing numbers (separated by spaces or commas) changes it, q cancels; returns the list of key(c), None = cancelled.
    adopt uses this too (with its own key, label, prompt, verb)."""
    label = label or key
    try:
        raw = ask(prompt)
    except (EOFError, KeyboardInterrupt):
        return None
    if raw is None or raw.strip().lower() == "q":
        return None
    if raw.strip().lower() in ("y", "yes"):
        raw = ""
    raw = raw.replace(",", " ").split()
    if not raw:
        return [key(c) for c in cands if c.selected]
    if not all(x.isdigit() and 1 <= int(x) <= len(cands) for x in raw):
        out(f"❌ 無法辨識的選擇：{' '.join(raw)}（只能輸入 1-{len(cands)}）")
        return None
    picked = []
    for x in raw:
        c = cands[int(x) - 1]
        if c.skip:
            out(f"⚠ {label(c)} 無法{verb}（{c.skip}），略過")
        elif key(c) not in picked:
            picked.append(key(c))
    return picked


def _launch(cfg, tmux, row, live, out, sleep, dry_run):
    """Start one row. Returns the pane id it was sent to; None on dry-run or when tmux new-session fails."""
    pane = next((p for p in live.panes if p.session == row.tmux and p.command in SHELLS), None)
    cwd = row.cwd if pane else None  # a new session starts in row.cwd (new-session -c)
    if dry_run:
        cmd = steps.launch_cmd(cfg, row, cwd=cwd)
        out(f"[dry-run] {row.tmux}：{'送進既有 shell pane' if pane else '建立 tmux session'} → {cmd}")
        return None
    if pane is not None:
        target = pane.pane_id
    else:
        target = tmux.new_session(row.tmux, row.cwd)
        if target is None:
            return None
    if row.id:
        tmux.set_session_id(row.tmux, row.id)
    steps.launch(cfg, tmux, target, row, cwd=cwd, sleep=sleep, clear=pane is not None)
    treemarks.clear(cfg, rows=[row])  # it runs again: whoever stopped it, that record is over
    out(f"▶ {row.tmux}（{row.agent}{'：' + row.profile if row.profile else ''}，{row.session_id[:8]}）")
    return target


def _back(la, row, procs):
    """Whether a launched row is back: its agent is in this conversation and not at a prompt. A Codex resumed without a
    turn yet has no readable thread (no rollout in lsof, nothing new in the threads table, and the daemon lists it only
    after a while), so it also counts by its `codex resume <id>` command line once its screen is idle."""
    if la is None or la.status == "unknown":
        return False
    if la.session_id == row.session_id:
        return True
    p = procs.get(la.pid) if row.agent == "codex" and la.session_id is None else None
    return p is not None and codex_resume_id(p.args) == row.session_id


def _watch(cfg, run, launched, timeout, sleep, out=lambda _l: None, relay=None):
    """Watch launched panes for up to `timeout` seconds. Without a relay nothing is pressed; with one, a startup
    menu at the bottom of a pane is handed to relay.check (the user picks; answering does not use up the timeout).

    Returns (resumed, at_trust, unconfirmed) as lists of row names; sessions the user skipped or went into are in
    relay.skipped/relay.attach (not in unconfirmed). After an attach the others are no longer watched."""
    tmux = Tmux(run)
    pending = dict(launched)  # pane id → Row
    resumed, at_trust = [], []
    memo, i = {}, 0

    def snapshot(*a, **k):  # the daemon is read at most every 5th round (rounds are ~1 s apart)
        if i % 5 == 0 or "snap" not in memo:
            memo["snap"] = codex_daemon.snapshot(*a, **k)
        return memo["snap"]
    for i in range(timeout + 1):
        panes = tmux.panes()  # unreadable only affects the "reattached" judgement (counted as unconfirmed) and causes nothing extra to be done
        procs = list_procs(run)
        found, _w = live_by_pane(cfg, run, panes if panes is not None else [], procs, snapshot_fn=snapshot)
        for pane_id, row in list(pending.items()):
            screen = tmux.capture(pane_id)
            if relay is not None:
                res = relay.check(row.tmux, row.agent, pane_id, screen)
                if res in (SKIP, ATTACH):
                    del pending[pane_id]
                    if res == ATTACH:
                        if pending:
                            out(f"  → 進去 {row.tmux}；其他 session 已送出接回指令，不再等待")
                        return resumed, at_trust, [r.tmux for r in pending.values()]
                    continue
                if res is not None:
                    continue  # just answered: check next round whether it reattached
            elif at_trust_prompt(screen, row.agent):
                at_trust.append(row.tmux)
                del pending[pane_id]
                out(f"  · {row.tmux} 停在信任提示")
                continue
            if _back(found.get(pane_id), row, procs):
                resumed.append(row.tmux)
                del pending[pane_id]
                out(f"  · {row.tmux} 已接回")
        if not pending or i == timeout:
            break
        sleep(1)
    return resumed, at_trust, [row.tmux for row in pending.values()]


def _wait_up(run, pane_id, sleep, limit=60):
    """Until the agent just launched in the pane shows up in the process table (or limit seconds): under a memory red
    light a restart brings sessions back one at a time."""
    tmux = Tmux(run)
    for _ in range(limit):
        panes = tmux.panes()
        pane = next((p for p in panes or () if p.pane_id == pane_id), None)
        if pane is not None:
            procs = list_procs(run)
            if descendant_claude(procs, pane.pane_pid) is not None or codex_pid_in_pane(procs, pane.pane_pid) is not None:
                return True
        sleep(1)
    return False


def start_one(cfg, run, name, *, sleep, out=lambda _l: None, alive=os.kill, target_id="", profile=""):
    """Reattach one stopped session for a send that asked for it (`send --restore`): the same checks and the same launch
    line as `sampan restore <name>`, but it only starts the agent: it neither waits for it nor does the Remote Control
    reset (the caller looks again later, and steps.rc_step runs when it is up). Never a key beyond the launch line.
    target_id: the registry id the sender addressed; the row is found by it (a rename since the claim does not matter,
    and a name that now belongs to another session is never launched). Returns None when the agent was started (or
    is already running), else why it was not (a plain reason).
    profile: reattach under this profile instead of the registered one: the registry row is first changed to it the way
    `sampan switch` does for a stopped session (transcript moved where it can see it), permanently; a failure of that
    is the reason returned and nothing is started."""
    try:
        rows = load_rows(cfg.registry_path, codex_profile=cfg.codex.profile)
    except RegistryError as e:
        return str(e)
    row = next((r for r in rows if (r.id == target_id if target_id else r.tmux == name)), None)
    if row is None:
        return f"找不到 session：{name}（登記表沒有）"
    name = row.tmux
    if row.state == "retired":
        return f"{name} 是 retired（已停止）；先 sampan activate {name}"
    try:
        live = _observe(cfg, run)
    except TmuxUnreadable as e:
        return f"{e}；不知道 {name} 是否已在執行，沒有開"
    if name in live.running:
        if profile and profile != row.profile:  # somebody started it meanwhile: it runs as it is, so the switch is lost
            return f"{name} 已在執行（{row.profile}），沒換成 {profile}；要換用 sampan switch {name} {profile}"
        return None
    if profile and profile != row.profile:
        if profile not in cfg.profiles or row.profile not in cfg.profiles:
            return f"profile {profile if profile not in cfg.profiles else row.profile} 不在設定檔，不換"
        from . import session_run
        said = []
        rc = session_run.rehome_stopped(cfg, run, said.append, name, row, profile)
        if rc is not None:
            return "；".join(str(x).removeprefix("❌ ") for x in said if str(x).strip()) or f"換 profile 失敗（rc {rc}）"
        logged = actionlog.tee(cfg, "接回", out)
        for line in said:
            logged(line)
        logged(f"{name}：登記表改成 {profile}（送訊息時指定 --profile）")
        try:
            row = next(r for r in load_rows(cfg.registry_path, codex_profile=cfg.codex.profile) if r.tmux == name)
        except (RegistryError, StopIteration) as e:
            return f"換 profile 後讀不到登記表：{e}"
    why = _blocker(cfg, row, live, alive)
    if why:
        return why
    out = actionlog.tee(cfg, "接回", out)
    out(f"接回：{name}（送訊息時指定 --restore）")
    return None if _launch(cfg, Tmux(run), row, live, out, sleep, False) is not None else "tmux new-session 失敗"


def cmd_restore(cfg, run, out, ask, *, names=(), select_all=False, dry_run=False, interval=3, sleep=time.sleep,
                picker_fn=None, now_fn=lambda: datetime.now(timezone.utc), timeout=10, alive=os.kill,
                confirm=True, opened=None, on_prompt=None, wait=True, interactive=True, replacing=frozenset(),
                over_limit=False, ask_limit=None, refused=None):
    """confirm=False: do not ask, reattach the default-selected ones directly (used when the ui presses Enter on a single stopped session).
    wait=False: finish once the reattach command is sent, without waiting or looking at the screen (when the ui reattaches one with Enter, it then goes straight into tmux and the user handles any menu).
    Unless a launched row gets the Remote Control reset (steps.rc_wanted): then it waits as with wait=True, so the ui
    goes in only after the reset.
    interactive=False (no terminal to confirm at): with names they are reattached without asking; without names
    nothing is done and it says why (2).
    replacing: names this very call (a restart) stopped a moment ago: they add nothing to the count and a memory red
    light does not stop them (but under a red light they come back one at a time). Every other name goes through
    limits.gate (over_limit / ask_limit: the person's override); one that is refused is skipped with the reason.
    refused: given a list, the names the limit check turned away are appended (the ui's Enter then does not go on to
    "go in anyway").
    opened: given a list, append the names of tmux sessions created / sent the reattach command, in order (the ui then attaches to the first).
    on_prompt(name, agent, prompt): asked when an agent stops at a startup menu during the wait (see prompts.Relay); None = press no keys."""
    if confirm and not interactive and not dry_run:
        if not names:
            out(f"❌ {NO_TERMINAL}")
            return 2
        confirm = False  # the names say which: nothing left to ask
    try:
        rows = load_rows(cfg.registry_path, codex_profile=cfg.codex.profile)
    except RegistryError as e:
        out(f"❌ {e}")
        return 2
    all_rows = rows
    known = {r.tmux for r in rows}
    missing = [n for n in names if n not in known]
    for n in missing:
        out(f"❌ 找不到 session：{n}（登記表沒有）")
    if names and len(missing) == len(set(names)):
        return 2
    retired = []
    if names:
        rows = [r for r in rows if r.tmux in names]
        retired = [r.tmux for r in rows if r.state == "retired"]
        for n in retired:
            out(f"{n} 是 retired（已停止）；先 sampan activate {n}")
    try:
        rule = default_rule(cfg, run, all_rows)
        cands = candidates(cfg, run, rows, now_fn(), alive=alive, rule=rule)
    except TmuxUnreadable as e:
        out(f"❌ {e}；不知道哪些 session 還在，什麼都沒建、沒接回")
        return 1
    if names or select_all:
        cands = [Candidate(c.row, c.last, c.tokens, c.skip is None, c.skip) for c in cands]  # all checked: no rule
    if not cands:
        if not retired:
            out("沒有要接回的 session（登記表裡 active 的都已在執行）")
        return 0
    out(f"可接回的 session（[x] = 預設勾選：{rule_label(cfg, rule)}）：")
    _show(out, cands)
    if dry_run or not confirm or all(c.skip for c in cands):
        picked = [c.row.tmux for c in cands if c.selected]  # no reattachable rows, nothing to ask
    else:
        picked = picker_fn(cands) if picker_fn is not None else text_picker(out, ask, cands)
        if picked is None:
            out("已取消，什麼都沒做")
            return 0
        if not picked:
            out("沒有勾選任何 session，沒有接回（在要接回的那一列按空白勾起來，再按 Enter）")
            return 0
    if not dry_run and picked:  # from here on what happens is logged (a restart's own label stays when it runs this)
        out = actionlog.tee(cfg, "接回", out)
        on_prompt = actionlog.logged_prompt(cfg, "接回", on_prompt)
        out(f"接回：{'、'.join(dict.fromkeys(picked))}")
    by_name = {c.row.tmux: c for c in cands}
    tmux = Tmux(run)
    skipped = [(c.row.tmux, c.skip) for c in cands if c.skip]
    launched, serialnote = {}, []
    # an agent just launched has no process/session file yet, so re-observing cannot see it: ids started in this run are tracked separately
    started_ids = {}
    # the most recently active first: when the limit leaves room for only some, those are the ones that come back
    order = sorted(dict.fromkeys(picked), key=lambda n: by_name[n].last.timestamp() if n in by_name and by_name[n].last
                   else float("-inf"), reverse=True)
    for name in order:  # the result of picker_fn may contain duplicates
        c = by_name.get(name)
        if c is None or c.skip:
            continue  # not a candidate, or already listed in skipped
        if c.row.session_id in started_ids:
            skipped.append((name, f"同一個對話 {c.row.session_id[:8]} 本次已在 {started_ids[c.row.session_id]} 接回，不重複開"))
            continue
        if launched and not dry_run:
            sleep(interval)
        # check once more before starting (after the wait): if the user opened it themselves during confirmation, it must not be opened twice
        try:
            live = _observe(cfg, run)
        except TmuxUnreadable as e:  # cannot tell whether it is already running: skip it, press nothing
            skipped.append((name, f"{e}；沒有開"))
            continue
        if name in live.running:
            skipped.append((name, "tmux session 裡已有 agent 在跑"))
            continue
        why = _blocker(cfg, c.row, live, alive)
        if why:
            skipped.append((name, why))
            continue
        gate = limits.Gate(cfg, run, out if not dry_run else (lambda _l: None), name,
                           c.row.profile or cfg.codex.profile, replacing=name in replacing, over_limit=over_limit,
                           ask=ask_limit, dry_run=dry_run, probe=name not in replacing)
        if not gate.passed:
            skipped.append((name, "超過上限，略過"))
            if refused is not None:
                refused.append(name)
            continue
        serial = gate.outcome is not None and gate.outcome.red and name in replacing
        if serial and not serialnote and not dry_run:
            out("記憶體紅燈：重開會一個一個來")
            serialnote.append(1)
        pane = _launch(cfg, tmux, c.row, live, out, sleep, dry_run)
        if serial and pane is not None:
            _wait_up(run, pane, sleep)
        if pane is None and not dry_run:
            gate.give_back()
        if pane is not None:
            launched[pane] = c.row
            if opened is not None:
                opened.append(name)
        if pane is not None or dry_run:
            started_ids[c.row.session_id] = name
        elif not dry_run:
            skipped.append((name, "tmux new-session 失敗"))
    if dry_run:
        return 0
    if launched and not wait and not any(steps.rc_wanted(cfg, r) for r in launched.values()):
        out(f"sampan restore：已送出接回指令 {len(launched)}、跳過 {len(skipped)}")
        for name, why in skipped:
            out(f"  ↷ {name}：{why}")
        return 1 if skipped else 0
    if launched:
        out(f"… 等待接回（最多 {timeout} 秒）")
    relay = Relay(on_prompt, tmux, out, sleep) if on_prompt is not None and launched else None
    resumed, at_trust, unconfirmed = (_watch(cfg, run, launched, timeout, sleep, out, relay) if launched
                                      else ([], [], []))
    at_prompt = (relay.skipped + ([relay.attach] if relay.attach else [])) if relay is not None else []
    out(f"sampan restore：接回 {len(resumed)}、跳過 {len(skipped)}、停在信任提示 {len(at_trust)}、"
        f"未確認 {len(unconfirmed)}" + (f"、停在提示 {len(at_prompt)}" if at_prompt else ""))
    for name in resumed:
        out(f"  ✔ {name}")
    for name, why in skipped:
        out(f"  ↷ {name}：{why}")
    for name in at_trust:
        out(f"  ⚠ {name}：停在信任提示，請到視窗確認（sampan 不會替你按）")
    for name in unconfirmed:
        out(f"  ⚠ {name}：停在提示或尚未接回，請到視窗確認")
    for name in at_prompt:
        out(f"  ⚠ {name} 停在提示，進去處理")
    # one after another, after the watch: a slow reset must not use up the other sessions' watch time
    pane_of = {row.tmux: pane for pane, row in launched.items()}
    rows_of = {row.tmux: row for row in launched.values()}
    for name in resumed:
        steps.rc_step(cfg, tmux, rows_of[name], pane_of[name], out, sleep=sleep)
    return 1 if skipped or at_trust or unconfirmed or at_prompt else 0
