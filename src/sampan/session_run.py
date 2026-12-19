import dataclasses
import os
import re
import signal
import sqlite3
import time
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import actionlog, folder_cmd, folders, ids, limits, steps, treemarks
from .claude_state import move_transcript, transcript_carry, transcript_problem
from .clock import now_iso
from .codex_state import _is_codex, codex_pid_in_pane, find_rollout
from .dispatch import outbox_path
from .launch import disabled_problem, launch_line, send_line
from .machine import registry_machine
from .observe import PROC_ROOT, SPLIT_HINT, agent_panes, live_by_pane, multi_agent_sessions
from .procs import codex_resume_id, descendant_claude, is_descendant, list_procs
from .prompts import ANSWERED, ATTACH, SKIP, Relay
from .registry import STATES, RegistryError, Row, display_name, id_problem, load_rows, lock, set_state, write_rows
from .screens import (
    ANSI_RE,
    CLAUDE_TRUST_OPTION,
    CODEX_TRUST_YES,
    bottom_trust_path,
    claude_input_state,
    codex_activity,
)
from .send import TERMINAL, TERMINAL_NAME, UNREGISTERED_NAME, abort_new, submit_new
from .tmux import SHELLS, Tmux, TmuxUnreadable

WORKTREE_MARK = "/.claude/worktrees/"
EXIT_TEXT = {"claude": "/exit", "codex": "/quit"}
BG_STAYED = "有 /loop 預約或背景工作（Claude 問「Background work is running」）；sampan 已選 Stay，沒停，預約還在"
BG_OPEN = "Claude 問「Background work is running」，sampan 沒能選 Stay（問題還開著，或按完讀不到畫面）；請進去看，不要按 1 或 2"
BG_BLIND = "送 /exit 之前讀不到畫面，沒送 /exit、沒 SIGTERM（看不到它是不是在問預約問題）；請進去看"
BG_MAYBE = "畫面下方有「Background work is running」但 sampan 認不出完整的問題，沒送 /exit、沒 SIGTERM；請進去看，不要按 1 或 2"
BG_WHY = {"stayed": BG_STAYED, "open": BG_OPEN, "maybe": BG_MAYBE, "blind": BG_BLIND}
# after /exit went out: the agent did not end in time and the last look could not be read, or showed only the title
BG_BLIND_LATE = "已送 /exit，時限內沒結束，最後一次讀不到畫面（看不到它是不是在問預約問題）；沒有再按鍵，請進去看"
BG_MAYBE_LATE = ("已送 /exit，時限內沒結束，畫面下方有「Background work is running」但 sampan 認不出完整的問題；"
                 "沒有再按鍵，請進去看，不要按 1 或 2")
BG_LATE = {"blind": BG_BLIND_LATE, "maybe": BG_MAYBE_LATE}
# a dry run presses nothing and sends nothing: it says what the real run would meet
BG_DRY = "dry-run：Claude 正在問「Background work is running」；真的執行時 sampan 會選 Stay，然後失敗"
BG_DRY_BLIND = "dry-run：讀不到畫面；真的執行時不會送 /exit，會失敗"
BG_DRY_MAYBE = "dry-run：畫面下方有「Background work is running」但認不出完整的問題；真的執行時不會送 /exit，會失敗"
BG_DRY_WHY = {"question": BG_DRY, "blind": BG_DRY_BLIND, "maybe": BG_DRY_MAYBE}
BG_SURE = (BG_STAYED, BG_OPEN, BG_DRY)  # the question was read: a schedule or background work is there
BG_UNSURE = (BG_MAYBE, BG_BLIND, BG_BLIND_LATE, BG_MAYBE_LATE, BG_DRY_BLIND, BG_DRY_MAYBE)  # the screen did not say
DRAFT_WHY = "輸入框有還沒送出的字，沒送 /exit（免得清掉它，或連它一起送出）"


def _agents(cfg, run, panes, procs, proc_root=PROC_ROOT):
    """(found, multi): agents new/stop/move can act on, by pane id, and sessions with more than one agent.

    A claude without a session file (status unknown) is left out of found: it cannot be told idle or busy."""
    found, _w = live_by_pane(cfg, run, panes, procs, proc_root)
    multi = multi_agent_sessions(procs, panes, found)
    return _actionable(found), multi


def _actionable(found):
    return {k: v for k, v in found.items() if v.agent == "codex" or v.status != "unknown"}


def _alive(procs, pid, agent):
    """Is pid still a process of that agent (claude/codex)?"""
    p = procs.get(pid)
    if p is None:
        return False
    return _is_codex(p) if agent == "codex" else (p.comm == "claude" and not p.zombie)


def _quit(tmux, pane_id, agent, sleep):
    tmux.send_keys(pane_id, "C-u")
    send_line(tmux, pane_id, agent, EXIT_TEXT[agent], sleep)


_BG_TITLE_RE = re.compile(r"^\W*Background work is running\s*$")
_BG_TITLE_AT_START = re.compile(r"^\W*Background work is running")
_BG_OPTIONS = (re.compile(r"^\W*(\d+)\.\s+Exit and stop tasks"), re.compile(r"^\W*(\d+)\.\s+Move to background"),
               re.compile(r"^\W*(\d+)\.\s+Stay\b"))
_BG_TAIL = 20  # non-empty lines the strict reading looks at (a list of tasks makes the question tall)
_BG_FOOTER = 4  # lines that may follow the last option (a hint line and a status line of a few rows); the 4 comes from a
# synthetic fixture (tests/fixtures/claude_background_dialog_status.txt), not from a capture of a real session
_BG_NEAR = 30  # non-empty lines the loose reading looks at
# Known limits: the reading is of the text on the screen, so a very narrow pane (wrapped lines), a very long task list, a
# changed wording, or a draft that is typed to look like the question defeat it. The loose reading catches the first two
# when the title is still within _BG_NEAR lines; text quoted at the start of a line within those lines also trips it (the
# stop then does not go ahead and says why).


def _screen_lines(screen, n):
    lines = [ANSI_RE.sub("", ln).strip() for ln in screen.splitlines()]
    return [ln for ln in lines if ln][-n:]


def background_dialog(screen):
    """Strict reading, the only one that makes sampan press a key. Claude's /exit question when a /loop schedule or other
    background work would stop with it ("Background work is running": 1 Exit and stop tasks, 2 Move to background and
    exit, 3 Stay): the key of its Stay option when the question is what the bottom of the pane shows now, else None.
    Anchored like _worktree_question: only the last non-empty lines count, the title and the three numbered options must
    each start a line, in that order, and (almost) nothing may follow them, so the same words quoted in the conversation,
    a diff or a document above the prompt do not count."""
    if claude_input_state(screen) != "blocked":  # the question replaces the input box: an ordinary box means quoted text
        return None
    lines = _screen_lines(screen, _BG_TAIL)
    title = max((i for i, ln in enumerate(lines) if _BG_TITLE_RE.match(ln)), default=None)
    if title is None:
        return None
    at, keys = title, []
    for rx in _BG_OPTIONS:
        hit = next((i for i in range(at + 1, len(lines)) if rx.match(lines[i])), None)
        if hit is None:
            return None
        keys.append(rx.match(lines[hit]).group(1))
        at = hit
    if len(lines) - 1 - at > _BG_FOOTER:
        return None
    return keys[2]


def background_maybe(screen):
    """Loose reading, never a reason to press a key: the question's title starts a line within the bottom _BG_NEAR lines
    and the input box is not an ordinary one (the screen needs its colour codes for that), so the question may be open although the strict reading does not recognise it (a long task list, a changed layout).
    It only keeps sampan from sending /exit or SIGTERM and says why."""
    if not any(_BG_TITLE_AT_START.match(ln) for ln in _screen_lines(screen, _BG_NEAR)):
        return False
    # the question replaces the input box: the same words above a box that reads as an ordinary prompt are quoted text
    return claude_input_state(screen) == "blocked"


def _look(screen):
    """(kind, key) of what the bottom of a pane shows: "blind" (nothing could be read), "question" (the strict reading,
    key = its Stay option), "maybe" (the loose reading) or None. Pure: nothing is pressed."""
    if not screen.strip():
        return "blind", None
    key = background_dialog(screen)
    if key is not None:
        return "question", key
    return ("maybe", None) if background_maybe(screen) else (None, None)


def _stay_out(tmux, pane_id, sleep, alive=None, dry=False):
    """If the pane shows the background-work question, answer Stay (the only answer that loses nothing) and look
    again. None: nothing to report (also when `alive`, asked after the screen was read, says the agent has exited: the
    screen may then be the shell's, so its reading counts for nothing and no key goes into it; asking only after the
    read also covers an agent that exited before it). "stayed": answered, and the next screen is readable and shows no question.
    "open": the key did not close it, or the next screen could not be read. "maybe": the title is near the bottom but the
    strict reading does not know the question. "blind": the screen could not be read (nobody can tell whether the
    question is open). "question": the question is open and dry=True (nothing is pressed). For "maybe" and "blind" no
    key is pressed either: before /exit the caller sends no /exit, after it the caller keeps waiting (the screen may
    come back, the agent may still exit), and SIGTERM never follows either."""
    screen = tmux.capture(pane_id, escapes=True)
    kind, key = _look(screen)
    if kind is None or (alive is not None and not alive()):
        return None
    if kind != "question" or dry:
        return kind
    tmux.send_keys(pane_id, key)
    sleep(1)
    after, _k = _look(tmux.capture(pane_id, escapes=True))
    return "open" if after is not None else "stayed"


def has_draft(tmux, pane_id):
    """Whether Claude's input box in this pane holds typed text. Only a box that is surely a draft counts: a screen
    that cannot be read is not called a draft (the idle check of the stop has already vouched for the session)."""
    return claude_input_state(tmux.capture(pane_id, escapes=True)) == "draft"


def _load(cfg, out):
    try:
        return load_rows(cfg.registry_path, codex_profile=cfg.codex.profile)
    except RegistryError as e:
        out(f"❌ {e}")
        return None


def _who(cfg, name):
    """name#<short id> for the log label of an action on the registered session name (the bare name when it is not
    registered, has no id yet or the registry cannot be read: a log label never fails the action)."""
    try:
        row = next((r for r in load_rows(cfg.registry_path, codex_profile=cfg.codex.profile) if r.tmux == name), None)
    except RegistryError:
        row = None
    return actionlog.who(name, row.id if row else "")


def _register(cfg, out, row):
    with lock(cfg.state_dir):
        rows = _load(cfg, out)
        if rows is None:
            return False
        rows = [r for r in rows if r.tmux != row.tmux] + [row]
        write_rows(cfg.registry_path, sorted(rows, key=lambda r: r.tmux), now_iso(), cfg.history_dir, machine=registry_machine(cfg))
    return True


def _relay_stop(out, name, res):
    """Message for when Relay's outcome is "go in and handle it myself" or "leave it"; returns whether to end the wait."""
    if res == ATTACH:
        out(f"→ {name}：進去處理提示")
        return True
    if res == SKIP:
        out(f"⚠ {name} 停在提示，進去處理")
        return True
    return False


def has_control(text):
    """Whether text has a control, format or line/paragraph separator character (newline, ESC, U+2028, RLO…)."""
    return any(unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in text)


def name_problem(name):
    """Why a session name cannot be used (new, rename, adopt), or None: empty, control characters, . or : (tmux
    takes them as window / pane separators), or a label sampan writes for callers that are not sessions."""
    if not name or has_control(name):
        return f"名稱不能是空的，也不能含換行或控制字元：{name!r}"
    if "." in name or ":" in name:
        return f"名稱不能含 . 或 :（tmux 會當成 window／pane 分隔）：{name}"
    if name == TERMINAL_NAME or name.startswith(UNREGISTERED_NAME):
        return f"「{name}」是 sampan 保留給派工來源的字，換一個名稱"
    return None


def check_new(cfg, run, name, target, cwd, *, limit=False):
    """The checks `sampan new` (and the MCP new_session tool, first thing once it is called: the client's own
    permission prompt came before the call, so nothing here can come before it) runs before it creates anything.
    (agent, profile, resolved cwd) — profile "" for Codex — or why not (str, without ❌).
    limit: also the session limit (a read-only look, no place is kept): the MCP tool asks it first, and cmd_new asks
    again, with the place, right before it creates anything."""
    problem = name_problem(name)
    if problem:
        return problem
    if has_control(target):
        return f"target 不能含換行或控制字元：{target!r}"
    if target == "codex":
        agent, profile = "codex", ""
        if not cfg.codex.enabled:
            return "設定檔停用了 Codex（[codex] enabled = false）"
    else:
        agent, _, profile = target.rpartition(":") if ":" in target else ("claude", "", target)
        if agent != "claude":
            return f"未知的 agent：{agent}（用 claude:<profile> 或 codex）"
        if disabled_problem(cfg, profile):
            return disabled_problem(cfg, profile).removeprefix("❌ ")
        if profile not in cfg.profiles:
            return f"未知的 profile：{profile}（可用：{', '.join(cfg.profiles)}）"
    if has_control(cwd):
        return f"目錄不能含換行或控制字元：{cwd!r}"
    if Tmux(run).has_session(name):
        return f"tmux session {name} 已存在"
    try:
        taken = next((r for r in load_rows(cfg.registry_path, codex_profile=cfg.codex.profile) if r.tmux == name), None)
    except RegistryError:
        taken = None  # an unreadable registry is reported where it is written, not here
    if taken is not None:
        return f"登記表已有 {name}（{taken.state}）：sampan forget {name} 移除它，或換一個名字（直接蓋掉會讓它的對話不再被 sampan 認得）"
    resolved = str(Path(cwd).expanduser().resolve())
    if has_control(resolved):  # a clean symlink may point at a directory whose name is not
        return f"目錄（解析後）不能含換行或控制字元：{resolved!r}"
    if not Path(resolved).is_dir():
        return f"目錄不存在：{resolved}"
    if limit:
        try:
            o = limits.check(cfg, run, name=name, profile=profile or cfg.codex.profile, write=False, probe=False)
        except Exception:  # noqa: BLE001  a reading that fails never refuses
            o = None
        if o is not None and not o.ok:
            return o.lines(name)[0] + "；請使用者在終端機加 --over-limit，或到畫面上處理"
    return agent, profile, resolved


def cmd_new(cfg, run, out, name, target, cwd, *, folder=None, **kw):
    """cmd_new_session, then (only when it was not a dry run and returned 0, or returned 1 with the tmux session up:
    Codex is ready but not registered yet) put the session in the folder `folder` of folders.json, creating it.
    A failed write is only a warning; the return code is the session's. Logged in actions.log (not a dry run)."""
    if not kw.get("dry_run"):
        out = actionlog.tee(cfg, f"new {name}", out)
        kw["on_prompt"] = actionlog.logged_prompt(cfg, f"new {name}", kw.get("on_prompt"))
    if folder is not None:
        folder = folder.strip().strip("/")
        try:
            folders.add(folders.Tree(), folder)
        except folders.FoldersError as e:
            out(f"❌ {e}")
            return 2
    rc = _cmd_new(cfg, run, out, name, target, cwd, **kw)
    if folder and not kw.get("dry_run") and (rc == 0 or (rc == 1 and Tmux(run).has_session(name))):
        try:
            folders.edit(cfg.state_dir, lambda t: folders.place_session(t, name, folder))
        except Exception as e:
            out(f"⚠ 資料夾設定沒同步：{e}")
    return rc


def _cmd_new(cfg, run, out, name, target, cwd, *, dry_run=False, sleep=time.sleep, timeout=15, uuid4=uuid.uuid4,
             on_prompt=None, wait=True, message=None, caller=None, notify=None, trust=False, model=None,
             over_limit=False, ask_limit=None):
    """target: claude:<profile>, <profile> (taken as claude) or codex.

    model: start the Claude with `--model <model>` and record it on the row (Claude only).

    wait=False: return as soon as the launch command is sent (the ui's n then goes straight into tmux and the user answers the startup menu there). A Claude row is
    registered before launching; Codex only has a conversation once the first prompt is sent, and sampan save registers it afterwards.

    on_prompt(name, agent, prompt): asked when the agent stops at a menu on startup (trust, update, hooks review) (prompts.Relay);
    None (plain non-interactive CLI, tests) = do not look at the screen, press no keys. Time spent answering prompts does not count toward timeout.
    trust: answer by itself, once, a trust prompt that shows exactly cwd (MCP new_session, whose cwd the user approved in
    the tool's permission prompt); any other prompt still goes to on_prompt.

    message: the first message, given to the agent as its startup prompt (`claude "$(cat <outbox>)"`), recorded as a
    `sent` dispatch (notify only when caller is a sampan session; notify None = when a caller is given, False for the
    `sampan new` command, whose caller reads the reply with `sampan dispatches show`). Without it nothing changes."""
    if message is not None and not message.strip():
        out("❌ 訊息是空的")
        return 2
    checked = check_new(cfg, run, name, target, cwd)
    if isinstance(checked, str):
        out(f"❌ {checked}")
        return 2
    agent, profile, cwd = checked
    if model is not None:
        model = model.strip()
        if agent != "claude":
            out("❌ 只有 Claude session 能設模型")
            return 2
        if problem := model_problem(model):
            out(f"❌ {problem}")
            return 2
    tmux = Tmux(run)
    if _load(cfg, out) is None:  # registry broken: stop first, so no unregistered empty session is left behind
        return 2
    gate = limits.Gate(cfg, run, out, name, profile or cfg.codex.profile, over_limit=over_limit, ask=ask_limit,
                       dry_run=dry_run)
    if not gate.passed:
        return 2
    session_id = str(uuid4()) if agent == "claude" else None
    cmd = launch_line(cfg, agent, profile, session_id=session_id, name=name, model=model,
                      prompt_file=outbox_path(cfg.state_dir, "<派工編號>") if message is not None else None)
    if dry_run:
        out(f"[dry-run] 建立 tmux session {name}（{cwd}）→ {cmd}")
        return 0
    did = None
    if message is not None:  # record first: if that fails nothing has been created yet
        d = submit_new(cfg, caller or TERMINAL, name, agent, profile or cfg.codex.profile, message,
                       notify=caller is not None if notify is None else notify, now=datetime.now(timezone.utc))
        if isinstance(d, str):
            gate.give_back()
            out(f"❌ {d}")
            return 2
        did = d.id
        cmd = launch_line(cfg, agent, profile, session_id=session_id, name=name, model=model,
                          prompt_file=outbox_path(cfg.state_dir, did))

    def abort(reason):
        gate.give_back()
        if did is not None:
            abort_new(cfg, did, reason, now=datetime.now(timezone.utc))

    pane = tmux.new_session(name, cwd)
    if pane is None:
        abort("tmux session 沒開起來，開場訊息沒送")
        out(f"❌ tmux new-session 失敗：{name}")
        return 1
    if agent == "claude":
        row = Row(name, "claude", profile, session_id, cwd, "active", now_iso(), tmux.server_id() or "", None, ids.new_id(),
                  model=model or "")
        if not _register(cfg, out, row):
            abort("session 沒登記成功，開場訊息沒送")
            return 2
        tmux.set_session_id(name, row.id)
        send_line(tmux, pane, agent, cmd, sleep)
        out(f"▶ {name}（{profile}，{session_id[:8]}）已登記")
    else:
        send_line(tmux, pane, agent, cmd, sleep)
        out(f"▶ {name}（codex）已開啟，等 Codex 建立對話…")
    if not wait:
        return 0
    trusted, waiting = [], []  # waiting: auto answered SKIP for a slow redraw, which is not a refusal

    def auto(p):
        if trusted:
            if _shows(p, cwd):
                waiting.append(1)
                return SKIP
            return None
        yes = _trust_yes(p, cwd)
        if yes is not None:
            trusted.append(1)  # said only once the prompt has gone (the keys may not land)
        return yes
    relay = Relay(on_prompt, tmux, out, sleep, auto=auto if trust else None) if on_prompt is not None else None
    idle_ticks = 0
    for _ in range(timeout):
        sleep(1)
        waiting.clear()
        panes = tmux.panes()
        if panes is None:  # unreadable this round: make no judgement, look again next round
            continue
        la = _agents(cfg, run, panes, list_procs(run))[0].get(pane)
        if agent == "claude" and la is not None and la.agent == "claude":
            if trusted == [1]:
                out(f"  已信任 {cwd}")
            return 0
        if agent == "codex" and la is not None and la.agent == "codex" and la.session_id:
            row = Row(name, "codex", cfg.codex.profile, la.session_id, cwd, "active", now_iso(), tmux.server_id() or "", la.pid, ids.new_id())
            if not _register(cfg, out, row):
                return 2
            tmux.set_session_id(name, row.id)
            out(f"▶ {name}（codex，{la.session_id[:8]}）已登記")
            return 0
        screen = tmux.capture(pane) if relay is not None or agent == "codex" else None
        res = relay.check(name, agent, pane, screen) if relay is not None else None
        if res in (ANSWERED, None) and trusted == [1]:  # pressed, and the prompt is gone
            trusted.append(1)
            out(f"  已信任 {cwd}")
        if res == SKIP and waiting:
            relay.skipped.clear()  # our keys are sent and the screen has not caught up: keep watching
            continue
        if _relay_stop(out, name, res):
            return 1
        # Codex only creates the conversation once the first prompt is sent: if it is already at the input box, stop waiting; sampan save registers it later
        idle_ticks = idle_ticks + 1 if agent == "codex" and la is not None and la.agent == "codex" \
            and codex_activity(screen or "") == "idle" else 0
        if idle_ticks >= 2:
            out(f"▶ {name}（codex）已就緒；送出第一個 prompt 後 sampan save 會登記這段對話")
            return 1
    if agent == "claude":
        out(f"⚠ {name} 已開啟並登記，但 {timeout} 秒內沒看到 session 檔（可能停在信任資料夾的提示，到視窗裡確認）")
    else:
        out(f"⚠ {name} 已開啟，但 {timeout} 秒內沒認出 Codex 的對話（可能停在信任資料夾等提示，或要送出第一個 prompt"
            f" 才會建立）；認出後 sampan save 會補登")
    return 1


def cmd_set_state(cfg, out, name, state):
    if state not in STATES:
        out(f"❌ state 只能是 {'、'.join(STATES)}，不是 {state!r}")
        return 2
    with lock(cfg.state_dir):
        rows = _load(cfg, out)
        if rows is None:
            return 2
        if not set_state(rows, name, state):
            out(f"❌ 登記表沒有 {name}")
            return 2
        sid = next((r.id for r in rows if r.tmux == name), "")
        write_rows(cfg.registry_path, rows, now_iso(), cfg.history_dir, machine=registry_machine(cfg))
    out(f"{name} → {state}")
    if state == "retired":
        _end_local_membership(cfg, out, sid)  # after the registry lock: it is not reentrant
    return 0


def _end_local_membership(cfg, out, session_id):
    """A retired or forgotten session is no member of a local channel any more: the record goes (activating it again does
    not bring it back), what waits to or from it fails. If this stops half way the next check drops what is left."""
    if not session_id:
        return
    from . import channel_local, dispatch
    try:
        had, n = channel_local.remove_member(cfg, session_id)
    except (sqlite3.Error, OSError, dispatch.DispatchError) as e:
        out(f"⚠ 本機頻道的成員紀錄沒清乾淨（{e}）；下次檢查會處理")
        return
    if had:
        out(f"  已退出本機頻道（排隊中的 {n} 則訊息已丟棄）")


def _agent_in(cfg, run, name, proc_root=PROC_ROOT):
    """Whether the tmux session `name` holds an agent now: a live one sampan can read, one that has no session file yet
    (a claude at a trust prompt), or several. A session with only a shell is False; tmux unreadable raises TmuxUnreadable."""
    panes = Tmux(run).require_panes()
    procs = list_procs(run)
    found, _w = live_by_pane(cfg, run, panes, procs, proc_root)
    return name in agent_panes(procs, panes, found)


def cmd_retire(cfg, run, out, name, *, no_stop=False, dry_run=False, force=False, timeout=90, own_pane=None,
               sleep=time.sleep, proc_root=PROC_ROOT, kill=os.kill):
    """Take a session out of the work list: stop it first, and mark it retired only when the stop worked (the other way
    round, a stop that fails would leave a retired session that still runs). Only an idle session is stopped; a busy
    one, one at a worktree question, several agents, or sampan's own pane is refused with nothing changed. A session
    with no agent in it is only marked (a tmux session with only a shell is not closed). no_stop: only mark.
    force: a stop that times out gets SIGTERM (as `stop --force`) and, once the agent is gone, the session is marked.
    Running it again on a retired session that still runs finishes the stop. Exit codes: 0 done, 1 refused or the stop
    did not finish, 2 nothing changed because the name is unknown or tmux cannot be read."""
    if not dry_run:
        out = actionlog.tee(cfg, f"retire {_who(cfg, name)}", out)
    rows = _load(cfg, out)
    if rows is None:
        return 2
    row = next((r for r in rows if r.tmux == name), None)
    if row is None:
        out(f"❌ 登記表沒有 {name}")
        return 2
    try:
        running = _agent_in(cfg, run, name, proc_root)
    except TmuxUnreadable as e:
        if not no_stop:
            out(f"❌ {e}；不知道 {name} 有沒有在跑，什麼都沒改（要只標記就加 --no-stop）")
            return 2
        running = None  # unknown
    if no_stop or not running:
        if row.state == "retired" and not running:
            out(f"{name} 已經是 retired")
            return 0
        if dry_run:
            out(f"（dry-run）會把 {name} 標成 retired{'（--no-stop：不停它）' if running else ''}，什麼都沒改")
            return 0
        rc = cmd_set_state(cfg, out, name, "retired")
        if rc == 0 and running:
            out(f"⚠ {name} 仍在執行：retired 但還在跑；sampan stop {name} 下線，或 sampan activate {name} 還原")
        elif rc == 0 and running is None:
            out(f"⚠ tmux 讀不到，不知道 {name} 有沒有在跑；若還在跑，它就是 retired 但還在跑：sampan stop {name} 下線，"
                f"或 sampan activate {name} 還原")
        return rc
    stopped, left, lines, why, timed, sigtermed = [], [], [], {}, [], []
    rc = cmd_stop(cfg, run, lines.append, names=(name,), force=force, dry_run=dry_run, timeout=timeout,
                  own_pane=own_pane, sleep=sleep, proc_root=proc_root, kill=kill, stopped=stopped, left=left, why=why,
                  timed=timed, sigtermed=sigtermed)
    for line in lines:
        out(line)
    if rc == 2:
        return 2
    if force and not dry_run and name in timed:
        # the stop timed out (and SIGTERM went out, unless the pane was a worktree, an unreadable screen or a question, or
        # the pid was no longer its agent): give the agent a few seconds to leave, then close its tmux session
        termed = name in sigtermed
        try:
            for _ in range(5):
                sleep(2)
                if not _agent_in(cfg, run, name, proc_root):
                    break
            gone = not _agent_in(cfg, run, name, proc_root)
        except TmuxUnreadable as e:
            out(f"❌ {e}；{'SIGTERM 已送給' if termed else '已送 /exit 給'} {name}，但不知道它結束了沒有，沒標成 retired；稍後 sampan status 確認，"
                f"結束了再 sampan retire {name}")
            return 1
        if gone:
            from .save import cmd_save
            closed, _kept = _close_sessions(Tmux(run), [name])
            cmd_save(cfg, run, lambda _line: None, quiet=True, proc_root=proc_root)
            out(f"  · {name} {'收到 SIGTERM 後' if termed else ''}已結束" + ("，tmux session 已關閉" if closed else ""))
            left.remove(name)
            stopped.append(name)
    if name in left or (name not in stopped and not dry_run and rc != 0):
        if why.get(name) == "無法判斷是否閒置":  # a claude with no session file yet: usually at the trust prompt
            out(f"❌ {name} 沒有停下來，沒標成 retired：它可能停在信任提示（sampan 不替你回答）：tmux attach -t {name} 進去選 No, exit，"
                f"再 sampan retire {name}；或 sampan retire {name} --no-stop 只標記（之後它還在跑，要自己停）")
        elif why.get(name) == DRAFT_WHY:
            out(f"❌ {name} 沒有停下來，沒標成 retired：輸入框有還沒送出的字（sampan 不清掉它）；進去送出或清掉，再 sampan retire {name}")
        elif why.get(name) in BG_SURE:
            out(f"❌ {name} 沒有停下來，沒標成 retired：它有 /loop 預約或背景工作（等它閒了也一樣），要先取消預約或進去自己回答那個問題，"
                f"再 sampan retire {name}；或 sampan retire {name} --no-stop 只標記（之後它還在跑，預約也還在）")
        elif why.get(name) in BG_UNSURE:
            out(f"❌ {name} 沒有停下來，沒標成 retired：sampan 看不清它的畫面（{why[name]}）；進去看，若在問預約問題就先取消預約或自己回答，"
                f"再 sampan retire {name}；或 sampan retire {name} --no-stop 只標記（之後它還在跑）")
        else:
            out(f"❌ {name} 沒有停下來，沒標成 retired：等它閒了再 retire；或 sampan retire {name} --no-stop 只標記"
                f"（之後它還在跑，sampan doctor 會提醒，要自己 sampan stop {name}）")
        return 1
    if dry_run:
        out(f"（dry-run）會停掉 {name}，成功後標成 retired，什麼都沒改")
        return 0
    return cmd_set_state(cfg, out, name, "retired")


def cmd_activate(cfg, run, out, name):
    """Put a retired session back on the work list (only the flag), then say what is left to do: a stopped one is not
    reattached here (that needs memory and a usable profile), a running one is back as it was."""
    rc = cmd_set_state(cfg, out, name, "active")
    if rc != 0:
        return rc
    from .status import status_rows_light
    try:
        row = next((r for r in status_rows_light(cfg, run) if r.name == name), None)
    except RegistryError:
        return 0
    if row is None or row.live == "unknown":
        return 0
    if row.live == "running":
        out(f"  {name} 在執行中，已恢復，不需其他動作")
        return 0
    out(f"  {name} 是已停止的：sampan restore {name} 接回")
    prof = cfg.all_profiles.get(row.profile)
    if prof is not None and prof.disabled:
        out(f"  ⚠ 它的 profile {row.profile} 已停用：接回前要先 sampan profile enable {row.profile}")
    return 0


ALIAS_MAX = 50


def alias_problem(alias):
    """Why an alias cannot be used, or None: empty, control characters, or longer than ALIAS_MAX characters."""
    if not alias or has_control(alias):
        return f"別名不能是空的，也不能含換行或控制字元：{alias!r}"
    if len(alias) > ALIAS_MAX:
        return f"別名最多 {ALIAS_MAX} 個字，這個有 {len(alias)} 個"
    return None


MODEL_MAX = 100


def model_problem(model):
    """Why a model string cannot be used, or None. Only what is clearly a typo is refused (empty, a space or any
    control character, too long, a leading dash that Claude would take for another option); whether Claude knows the
    model is Claude's business, it is passed on as given."""
    if not model:
        return "模型不能是空的"
    if model.startswith("-"):
        return f"模型不能以 - 開頭：{model!r}（會被當成別的選項）"
    if len(model) > MODEL_MAX:
        return f"模型最多 {MODEL_MAX} 個字，這個有 {len(model)} 個"
    if any(c.isspace() or unicodedata.category(c) == "Cc" for c in model):
        return f"模型不能含空白或控制字元：{model!r}（例如 opus[1m]、sonnet、claude-sonnet-5-5）"
    return None


def cmd_model(cfg, out, name=None, model=None, *, clear=False):
    """Set (or with clear, remove) the model a Claude session is started with. Touches neither tmux nor the running
    agent: it applies at the next launch (`sampan restart`, restore, switch, move). Without a model, list: one row, or
    every row that has one."""
    if model is None and not clear:  # read only
        rows = _load(cfg, out)
        if rows is None:
            return 2
        if name is not None:
            row = next((r for r in rows if r.tmux == name), None)
            if row is None:
                out(f"❌ 登記表沒有 {name}")
                return 2
            out(f"{name}：{row.model or '（沒設，用 profile 的預設）'}" if row.agent == "claude" else f"{name}：Codex 沒有模型設定")
            return 0
        shown = [r for r in rows if r.model]
        for r in shown:
            out(f"{r.tmux}  {r.model}")
        if not shown:
            out("沒有 session 設了模型（都用各自 profile 的預設）")
        return 0
    if name is None:
        out("❌ 要指定 session 名稱")
        return 2
    out = actionlog.tee(cfg, f"model {_who(cfg, name)}", out)
    model = "" if clear else (model or "").strip()
    if not clear:
        problem = model_problem(model)
        if problem:
            out(f"❌ {problem}")
            return 2
    with lock(cfg.state_dir):
        rows = _load(cfg, out)
        if rows is None:
            return 2
        row = next((r for r in rows if r.tmux == name), None)
        if row is None:
            out(f"❌ 登記表沒有 {name}")
            return 2
        if row.agent != "claude":
            out(f"❌ {name} 是 {row.agent}，只有 Claude session 能設模型")
            return 2
        row.model = model
        write_rows(cfg.registry_path, rows, now_iso(), cfg.history_dir, machine=registry_machine(cfg))
    if clear:
        out(f"✔ {name} 的模型清掉了；下次啟動（sampan restart {name}、接回、換 profile）起用 profile 的預設")
    else:
        out(f"✔ {name} 的模型設成 {model}；正在跑的不變，下次啟動（sampan restart {name}、接回、換 profile）套用（只影響這個 session，不改 profile 的設定）")
    return 0


def cmd_alias(cfg, out, name, alias, *, clear=False):
    """Set (or with clear, remove) the alias of a registry row. Touches neither tmux nor the id; it applies at the next launch."""
    out = actionlog.tee(cfg, f"alias {_who(cfg, name)}", out)
    alias = "" if clear else (alias or "").strip()
    if not clear:
        problem = alias_problem(alias)
        if problem:
            out(f"❌ {problem}")
            return 2
    with lock(cfg.state_dir):
        rows = _load(cfg, out)
        if rows is None:
            return 2
        row = next((r for r in rows if r.tmux == name), None)
        if row is None:
            out(f"❌ 登記表沒有 {name}")
            return 2
        row.alias = alias
        write_rows(cfg.registry_path, rows, now_iso(), cfg.history_dir, machine=registry_machine(cfg))
    if clear:
        out(f"✔ {name} 的別名清掉了；下次啟動（S、接回、換 profile）套用到 Claude 與 Remote Control")
    else:
        out(f"✔ {name} 的別名改成「{alias}」；下次啟動（S、接回、換 profile）套用到 Claude 與 Remote Control")
    return 0


def cmd_rename(cfg, run, out, old, new):
    """Rename a tmux session and sync the registry; the agent keeps running and no keys are sent. Only the name of the registry row changes, other fields are untouched."""
    new = (new or "").strip()
    problem = name_problem(new)
    if problem:
        out(f"❌ {problem}")
        return 2
    out = actionlog.tee(cfg, f"rename {_who(cfg, old)} → {new}", out)
    tmux = Tmux(run)
    with lock(cfg.state_dir):
        rows = _load(cfg, out)
        if rows is None:
            return 2
        row = next((r for r in rows if r.tmux == old), None)
        live = tmux.has_session(old)
        if row is None and not live:
            out(f"❌ 沒有叫 {old} 的 tmux session，登記表也沒有")
            return 2
        if new == old or any(r.tmux == new for r in rows) or tmux.has_session(new):
            out(f"❌ {new} 已有 tmux session 或已在登記表裡，換一個")
            return 2
        if live and not tmux.rename_session(old, new):
            out("❌ tmux rename-session 失敗，什麼都沒改")
            return 1
        if row is not None:
            row.tmux = new
            write_rows(cfg.registry_path, sorted(rows, key=lambda r: r.tmux), now_iso(), cfg.history_dir, machine=registry_machine(cfg))
    out(f"{old} → {new}" + ("" if live else "（tmux session 沒在執行，只改登記表）"))
    if row is not None:
        folder_cmd.sync_session(cfg, out, "rename", old, new)  # after the lock: the registry lock is not reentrant
    return 0


def cmd_forget(cfg, run, out, name, *, dry_run=False):
    """Remove a row from the registry. Only for a session that is not in tmux; the transcript, the rollout and
    the tmux server are never touched, and the previous registry stays in history/."""
    if not dry_run:
        out = actionlog.tee(cfg, f"forget {_who(cfg, name)}", out)
    with lock(cfg.state_dir):
        rows = _load(cfg, out)
        if rows is None:
            return 2
        row = next((r for r in rows if r.tmux == name), None)
        if row is None:
            out(f"❌ 登記表沒有 {name}")
            return 2
        tmux = Tmux(run)
        try:
            tmux.require_panes()
        except TmuxUnreadable as e:
            out(f"❌ {e}；不知道 {name} 還在不在 tmux 裡，什麼都沒移除")
            return 2
        if tmux.has_session(name):
            out(f"❌ {name} 還在 tmux 裡；先 sampan stop {name}（只剩 shell 的話：tmux kill-session -t ={name}）")
            return 1
        if dry_run:
            out(f"（dry-run）會從登記表移除 {name}，什麼都沒改")
        else:
            write_rows(cfg.registry_path, [r for r in rows if r is not row], now_iso(), cfg.history_dir, machine=registry_machine(cfg))
            out(f"✔ 已從登記表移除 {name}")
    if not dry_run:
        _end_local_membership(cfg, out, row.id)
        if row.id:
            from . import wakeswitch
            wakeswitch.forget(cfg.state_dir, row.id)  # its own lock, not the registry's
            from . import ctxstore
            ctxstore.forget(cfg.state_dir, row.id)  # also its own lock
        folder_cmd.sync_session(cfg, out, "forget", name)  # after the lock: the registry lock is not reentrant
    try:
        out(f"  對話還在：{launch_line(cfg, row.agent, row.profile, resume=row.session_id, cwd=row.cwd, name=display_name(row), model=row.model or None)}")
    except (ValueError, KeyError):
        out(f"  對話 id {row.session_id}")
    return 0


def cmd_stop(cfg, run, out, *, names=(), profile=None, force=False, dry_run=False, keep_tmux=False,
             sleep=time.sleep, timeout=90, own_pane=None, kill=os.kill, proc_root=Path("/proc"),
             stopped=None, left=None, why=None, timed=None, verbose=False, sigtermed=None):
    """stopped / left: when given lists, receive the names of sessions that ended, and of wanted sessions that were not stopped.
    why: when given a dict, receives {name: reason} for each one in left (shown next to the name by a restart).
    timed: when given a list, receives the names of the ones that were sent /exit and did not end in time.
    sigtermed: when given a list, receives the names of the timed-out ones that --force sent SIGTERM.
    verbose: the save before stopping lists every stopped session (otherwise just their count; warnings always)."""
    from .save import cmd_save
    if not dry_run:
        out = actionlog.tee(cfg, "stop", out)

    # save's lines are held back until we know tmux is readable: when it is not, save has said so already and
    # the stop message below says it again, so only that one is shown
    save_lines = []
    save_rc = 0 if dry_run else cmd_save(cfg, run, save_lines.append, quiet=not verbose,
                                         brief=not verbose, proc_root=proc_root)
    if save_rc == 2:
        for line in save_lines:
            out(line)
        return 2
    tmux = Tmux(run)
    try:
        panes = tmux.require_panes()
    except TmuxUnreadable as e:
        if save_rc == 0:  # save could read tmux and may have warnings worth keeping; never the unreadable line twice
            for line in save_lines:
                if str(e) not in line:
                    out(line)
        out(f"❌ {e}；不知道哪些 session 在跑，什麼都沒停")
        return 2
    for line in save_lines:
        out(line)
    missing = [n for n in dict.fromkeys(names) if n not in {p.session for p in panes}]
    for n in missing:
        out(f"❌ 找不到 session：{n}（tmux 裡沒有：沒在跑，或名稱打錯）")
    if names and len(missing) == len(set(names)):
        return 2
    procs = list_procs(run)
    found, multi = _agents(cfg, run, panes, procs, proc_root)

    def wanted(session, prof):
        return (not names or session in names) and (not profile or prof is None or prof == profile)

    busy, busy_names, sent, skipped_self, unknown, worktrees, blind = [], [], [], [], [], [], []
    drafts, stayed, dialog_open, dialog_maybe, unreadable, dialog_dry = [], [], [], [], [], []

    bg_text = {}  # session -> what its line says

    def _hold(session, res):
        {"stayed": stayed, "open": dialog_open, "maybe": dialog_maybe, "blind": unreadable, "question": dialog_dry}[res].append(session)
        bg_text[session] = BG_DRY_WHY[res] if dry_run else BG_WHY[res]
    multi_hit = sorted(s for s in multi if wanted(s, None))
    for pane in panes:
        if pane.session in multi:
            continue
        lc = found.get(pane.pane_id)
        if lc is None:
            if descendant_claude(procs, pane.pane_pid) is not None and wanted(pane.session, None):
                unknown.append(pane.session)
            continue
        if not wanted(pane.session, lc.profile):
            continue
        if own_pane and pane.pane_id == own_pane:
            skipped_self.append(pane.session)
            continue
        if lc.status != "idle":  # Codex's unknown (approval, trust or other menus, or an unrecognised screen) also counts as busy
            busy.append(f"{pane.session}（{lc.status}）")
            busy_names.append(pane.session)
            continue
        if _in_worktree(lc):
            # already at the question (an earlier stop): /exit + Enter would confirm the highlighted option, and
            # "Remove worktree" deletes the branch's commits; a screen we can't read gets no keys either
            screen = tmux.capture(pane.pane_id)
            if not screen.strip():
                blind.append(pane.session)
                continue
            if _worktree_question(screen):
                worktrees.append(pane.session)
                continue
        if lc.agent == "claude":
            if has_draft(tmux, pane.pane_id):
                drafts.append(pane.session)  # C-u would wipe it, or (folded long text) /exit would be sent with it
                continue
            # the question may already be open (Enter would confirm its default, Exit), or the screen unreadable
            res = _stay_out(tmux, pane.pane_id, sleep, dry=dry_run)
            if res is not None:
                _hold(pane.session, res)
                continue
        if dry_run:
            out(f"[dry-run] {pane.session}：送 {EXIT_TEXT[lc.agent]}")
            continue
        _quit(tmux, pane.pane_id, lc.agent, sleep)
        out(f"▶ {pane.session}：已送出 {EXIT_TEXT[lc.agent]}，等待結束…")
        sent.append((pane, lc))
    waiting = {lc.pid: (pane, lc) for pane, lc in sent}
    done, waited, late = [], 0, {}  # late: pid -> "blind" / "maybe", what the last look after /exit saw

    def _answer_dialog(pid, pane, lc):  # /exit met a schedule or background work: Claude asks, sampan answers Stay and says so
        res = _stay_out(tmux, pane.pane_id, sleep, alive=lambda: _alive(list_procs(run), lc.pid, lc.agent))
        if res in ("blind", "maybe"):  # /exit is out: keep waiting (it may still exit), no key, and say so if it does not
            late[pid] = res
        elif res is not None:
            waiting.pop(pid)
            late.pop(pid, None)
            _hold(pane.session, res)
        else:
            late.pop(pid, None)

    while waiting and waited < timeout:
        sleep(2)
        waited += 2
        procs = list_procs(run)
        for pid in [p for p, (_pane, lc) in waiting.items() if not _alive(procs, lc.pid, lc.agent)]:
            done.append(waiting.pop(pid)[0].session)
            out(f"  · {done[-1]} 已結束（{waited} 秒）")
        for pid, (pane, lc) in list(waiting.items()):
            # a session that created its worktree in this run asks Keep / Remove worktree on /exit, and a wrong
            # choice deletes the branch's commits: never answer it, leave it at the question for the user
            if _in_worktree(lc) and _worktree_question(tmux.capture(pane.pane_id)):
                worktrees.append(waiting.pop(pid)[0].session)
            elif lc.agent == "claude":
                _answer_dialog(pid, pane, lc)
        if waiting and waited % 10 == 0:
            still = "、".join(sorted(p.session for p, _lc in waiting.values()))
            out(f"  … 還在等 {still}（{waited}／{timeout} 秒）")
    for pid, (pane, lc) in list(waiting.items()):  # the question may have come up after the last look
        if _in_worktree(lc) and _worktree_question(tmux.capture(pane.pane_id)):
            worktrees.append(waiting.pop(pid)[0].session)
        elif lc.agent == "claude":
            _answer_dialog(pid, pane, lc)
    timed_out = list(waiting.values())
    if stopped is not None:
        stopped.extend(done)
    if left is not None:
        left.extend(busy_names + worktrees + blind + multi_hit + unknown + skipped_self + drafts + stayed + dialog_open + dialog_maybe
                    + unreadable + dialog_dry
                    + [p.session for p, _lc in timed_out])
    if timed is not None:
        timed.extend(p.session for p, _lc in timed_out)
    if why is not None:
        why.update({s: "忙碌中" for s in busy_names} | {s: "在問要不要保留 worktree" for s in worktrees}
                   | {s: "同一個 tmux session 有多個 agent" for s in multi_hit} | {s: "無法判斷是否閒置" for s in unknown}
                   | {s: "sampan 自己所在的 pane" for s in skipped_self} | {s: "worktree，讀不到畫面" for s in blind}
                   | {s: DRAFT_WHY for s in drafts} | bg_text
                   | {p.session: BG_LATE.get(late.get(lc.pid), f"{timeout} 秒內沒結束") for p, lc in timed_out})
    closed, kept = _close_sessions(tmux, done) if done and not keep_tmux else ([], [])
    if done:
        treemarks.clear(cfg, names=done)  # a person stopped it: no agent's stop record is true of it any more
        # save again, so the ones just stopped are not among those the last save saw running (restore's default
        # after a reboot); with nothing left running this save sees no agent and changes no seen_at
        cmd_save(cfg, run, lambda _line: None, quiet=True, proc_root=proc_root)
    if force and timed_out:
        procs = list_procs(run)
        for pane, lc in timed_out:
            if _in_worktree(lc):  # it may be at the worktree question by now; what SIGTERM does there is unknown
                out(f"  ↷ {pane.session}：worktree session，不送 SIGTERM；請進去看看")
            elif not (_alive(procs, lc.pid, lc.agent) and is_descendant(procs, lc.pid, pane.pane_pid)):
                out(f"  ↷ {pane.session}：pid {lc.pid} 已不是這個 pane 的 {lc.agent}，不送 SIGTERM")
            elif lc.agent == "claude" and (seen := _look(tmux.capture(pane.pane_id, escapes=True))[0]) is not None:
                # SIGTERM only after a readable screen with no question on it: it would end the schedule like "Exit"
                out(f"  ↷ {pane.session}：" + ("畫面讀不到" if seen == "blind" else "畫面上像是在問預約問題")
                    + "，不送 SIGTERM；請進去看")
            else:
                kill(lc.pid, signal.SIGTERM)
                out(f"  SIGTERM → {pane.session}（pid {lc.pid}）")
                if late.pop(lc.pid, None) is not None and why is not None:  # the last look read a clean screen after all
                    why[pane.session] = f"{timeout} 秒內沒結束"
                if sigtermed is not None:
                    sigtermed.append(pane.session)
    out(f"sampan stop：已結束 {len(done)}、忙碌中略過 {len(busy)}、worktree {len(worktrees) + len(blind)}、"
        f"多個 agent {len(multi_hit)}、無法判斷 {len(unknown)}、逾時 {len(timed_out)}"
        f"{f'、輸入框有字 {len(drafts)}' if drafts else ''}{f'、預約問題已選 Stay {len(stayed)}' if stayed else ''}"
        f"{f'、預約問題還開著 {len(dialog_open)}' if dialog_open else ''}"
        f"{f'、疑似預約問題 {len(dialog_maybe)}' if dialog_maybe else ''}{f'、讀不到畫面 {len(unreadable)}' if unreadable else ''}"
        f"{f'、預約問題開著（dry-run）{len(dialog_dry)}' if dialog_dry else ''}")
    for s in closed:
        out(f"  ✔ {s}：已結束，tmux session 已關閉（sampan restore {s} 可接回）")
    for s in kept:
        out(f"  ⧉ {s}：已結束；tmux 裡還有其他視窗或 pane，保留 session")
    for s in worktrees:
        out(f"  ⎇ {s}：在問要不要保留 worktree，sampan 沒有替你選；請進去選「Keep worktree」，再 sampan restore {s}")
    for s in blind:
        out(f"  ⎇ {s}：worktree session，讀不到畫面，沒送 /exit；請自己進去 /exit")
    for b in busy:
        out(f"  ⏸ {b}：忙碌中，沒動它，請自己處理或稍後再跑一次")
    for s in multi_hit:
        out(f"  ✂ {s}：同一個 tmux session 有多個 agent，沒動它；{SPLIT_HINT}")
    for s in unknown:
        out(f"  ? {s}：有 claude 但沒有 session 檔，無法判斷是否閒置，沒動它")
    for s in drafts:
        out(f"  ✎ {s}：輸入框有還沒送出的字，沒送 /exit；先送出或清掉它再停")
    for s in stayed:
        out(f"  ⏸ {s}：{BG_STAYED}。要停請先取消預約（或進去自己選）")
    for s in dialog_open:
        out(f"  ⚠ {s}：{BG_OPEN}")
    for s in dialog_maybe + unreadable + dialog_dry:
        out(f"  {'?' if s in unreadable else '⚠'} {s}：{bg_text[s]}")
    for pane, lc in timed_out:
        if lc.pid in late:  # still unreadable or a title at --force's own last look (a clean one sent SIGTERM and left late)
            out(f"  ⌛ {pane.session}：{BG_LATE[late[lc.pid]]}（{timeout} 秒）")
        else:
            out(f"  ⌛ {pane.session}：{timeout} 秒內沒結束{'' if force else '，可加 --force'}")
    for s in skipped_self:
        out(f"  ↷ {s}：這是執行 sampan 的 pane（自己），跳過；完整關機請在一般終端機執行")
    return 1 if busy or unknown or timed_out or worktrees or blind or multi_hit or drafts or stayed or dialog_open or dialog_maybe or unreadable or dialog_dry else 0


def in_worktree(agent, cwd):
    """A Claude session started inside a worktree it made: /exit asks Keep / Remove, and a wrong answer deletes commits."""
    return agent == "claude" and WORKTREE_MARK in (cwd or "")


def _in_worktree(lc):
    return in_worktree(lc.agent, lc.cwd)


_KEEP_RE = re.compile(r"^\W*\d+\.\s+Keep worktree")
_REMOVE_RE = re.compile(r"^\W*\d+\.\s+Remove worktree")


def _worktree_question(screen):
    """Whether the bottom of the pane shows Claude's Keep / Remove worktree menu (asked on /exit of a worktree that
    run created). Only numbered option lines near the bottom count, so the words in the scrollback don't."""
    tail = [line.strip() for line in screen.splitlines() if line.strip()][-12:]
    return any(_KEEP_RE.match(x) for x in tail) and any(_REMOVE_RE.match(x) for x in tail)


def _close_sessions(tmux, sessions):
    """Sessions whose agent has ended: close only if that one pane is all that is left (panes are listed again, so ones opened during the wait count); returns (closed, kept)."""
    panes = tmux.panes()
    if panes is None:  # if unreadable, close no session
        return [], list(sessions)
    closed, kept = [], []
    for s in sessions:
        left = sum(p.session == s for p in panes)
        if left == 0 or (left == 1 and tmux.kill_session(s)):  # 0: the agent was the pane's own process, the session closed with it
            closed.append(s)
        else:
            kept.append(s)
    return closed, kept


def _shows(p, target):
    """Whether the trust prompt shows exactly target (only line wrapping is ignored, never a space inside the path)."""
    return p.trust_path is not None and p.trust_path == str(target)


def _trust_yes(p, target):
    """When the trust prompt shows exactly target, the position of the "trust" option; None for other prompts or other directories (left to the user)."""
    if not _shows(p, target):
        return None
    want = CLAUDE_TRUST_OPTION if p.agent == "claude" else CODEX_TRUST_YES
    return next((k for k, o in enumerate(p.options) if (want in o if p.agent == "claude" else o.startswith(want))),
                None)


def _stuck_message(name, agent, p, target, pressed=False):
    """Why move stopped at a prompt it will not answer, and how to get to it (CLI without a ui). pressed: sampan already answered the trust prompt earlier."""
    if p.trust_path is not None:
        want = str(target)
        if want.startswith(p.trust_path) and p.trust_path != want:  # Codex cuts a path wider than the pane, no wrapping
            what = f"信任提示的路徑被畫面寬度截斷（{p.trust_path}），無法確認是 {target}；把視窗拉寬再搬，或到視窗裡確認"
        else:
            what = f"信任提示顯示的是 {p.trust_path}，不是 {target}"
    elif not p.options:
        what = "sampan 認不出選項" + (f"：{p.detail[-1]}" if p.detail else "")
    else:
        what = p.question or "認不出問題"
    return f"❌ {name} 停在 {agent} 的提示（{what}），sampan 不替你回答，{'信任之後沒有再按任何鍵' if pressed else '沒有按任何鍵'}，請進去處理：tmux attach -t {name}"


def _shell_pane(tmux, name, pane_id):
    """pane_id, if it is still in session name and back at a shell; else None."""
    return next((p for p in tmux.panes() or [] if p.session == name and p.pane_id == pane_id and p.command in SHELLS),
                None)  # unreadable → None: the caller treats it as not back at the shell, stops and sends no keys


def cmd_move(cfg, run, out, name, dest, *, dry_run=False, sleep=time.sleep, timeout=60,
             own_pane=None, proc_root=Path("/proc"), on_prompt=None, profile=None, over_limit=False, ask_limit=None):
    """Move a session to another directory and continue the same conversation: end the agent → reattach the original conversation in the new directory → automatically trust the new directory → save.

    Only a trust prompt "whose displayed path is exactly the new directory" is answered automatically, always through prompts.Relay: Claude moves to "Yes, I trust
    this folder" according to where the cursor actually is and then presses Enter, Codex sends the number of "Yes, continue". Other prompts (Codex update, hooks review, trust for another directory,
    an unrecognised menu) sampan does not answer for you: with on_prompt it is relayed to it to ask, without one (command line) no key is pressed and it stops waiting and explains.
    Nothing is touched if the session is busy, a worktree, our own pane, has several agents, or its state cannot be determined.
    profile (Claude only, used by cmd_switch): reattach under this profile instead of the registered one; a transcript the new
    profile cannot see is moved to it (never copied) after the agent has exited."""
    from .save import cmd_save
    if not dry_run:  # switch has already wrapped both under its own label, which then stays
        label = f"move {_who(cfg, name)}"
        out = actionlog.tee(cfg, label, out)
        on_prompt = actionlog.logged_prompt(cfg, label, on_prompt)
    rows = _load(cfg, out)
    if rows is None:
        return 2
    row = next((r for r in rows if r.tmux == name), None)
    if row is None:
        out(f"❌ 登記表沒有 {name}")
        return 2
    agent = row.agent
    if agent == "codex" and not cfg.codex.enabled:
        out(f"❌ {name}：設定檔停用了 Codex")
        return 2
    if agent == "claude" and row.profile not in cfg.profiles:
        out(f"❌ {name}：profile {row.profile} 不在設定檔")
        return 2
    new_prof = profile or row.profile
    switching = new_prof != row.profile
    where_to = f"用 {new_prof} " if switching else "在新目錄"
    # a switch stays in the recorded directory, spelled as recorded: Claude finds the transcript by the cwd's path
    target = Path(dest).expanduser() if switching else Path(dest).expanduser().resolve()
    if target.exists() and not target.is_dir():
        out(f"❌ 不是目錄：{target}")
        return 2
    if Path(row.cwd).resolve() == target and not switching:
        out(f"= {name} 已經在 {target}")
        return 0
    if switching and not target.is_dir():
        out(f"❌ {name}：目錄不存在 {target}，不換")
        return 2
    tmux = Tmux(run)
    try:
        all_panes = tmux.require_panes()
    except TmuxUnreadable as e:
        out(f"❌ {e}；不動 {name}")
        return 2
    panes = [p for p in all_panes if p.session == name]
    if not panes:
        out(f"❌ {name} 目前沒有 tmux session；先 sampan restore {name}")
        return 2
    procs = list_procs(run)
    live, _w = live_by_pane(cfg, run, all_panes, procs, proc_root)
    mine = {p.pane_id for p in panes}
    found = _actionable({k: v for k, v in live.items() if k in mine})
    multi = multi_agent_sessions(procs, panes, found)
    session_of = {p.pane_id: p.session for p in all_panes}
    elsewhere = {la.session_id: session_of[k] for k, la in live.items() if k not in mine and la.session_id}
    if name in multi:
        out(f"❌ {name}：同一個 tmux session 有多個 agent，不動；{SPLIT_HINT}")
        return 1
    pane = next((p for p in panes if p.pane_id in found or descendant_claude(procs, p.pane_pid)
                 or codex_pid_in_pane(procs, p.pane_pid)), None)
    if pane is None:
        pane = next((p for p in panes if p.command in SHELLS), None)
        if pane is None:
            out(f"❌ {name}：沒有 agent 也沒有 shell pane（{', '.join(p.command for p in panes)}），不動")
            return 1
    if own_pane and pane.pane_id == own_pane:
        out(f"❌ {name} 是執行 sampan 的 pane（自己），請在別的視窗執行")
        return 1
    root = procs.get(pane.pane_pid)
    if root is not None and (root.comm == "claude" or _is_codex(root)):
        # started as `tmux new-session … claude`: no shell behind the agent, so the pane closes when it exits
        out(f"❌ {name}：agent 是這個 pane 直接啟動的（後面沒有 shell），結束後 pane 就關了，沒辦法在原地換目錄；"
            f"先 sampan stop {name}、sampan restore {name}（會開一個有 shell 的 session），再搬")
        return 1
    lc = found.get(pane.pane_id)
    proc = descendant_claude(procs, pane.pane_pid)
    exit_pid, escape = None, False
    session_id = row.session_id
    if lc is not None:
        if lc.agent != agent:
            out(f"❌ {name}：登記的是 {agent}，pane 裡跑的是 {lc.agent}；先 sampan save")
            return 1
        if lc.status != "idle":
            out(f"❌ {name} 忙碌中（{lc.status}），等它閒置再{'換' if switching else '搬'}")
            return 1
        if agent == "claude" and WORKTREE_MARK in lc.cwd:
            out(f"❌ {name} 是 worktree session（/exit 可能會問要不要保留 worktree），請手動 /exit 後再處理")
            return 1
        if lc.session_id is None:
            out(f"❌ {name}：Codex 還沒有對話（沒送出第一個 prompt），沒有可接回的，不動")
            return 1
        if agent == "claude" and lc.profile != row.profile:
            out(f"❌ {name}：登記的是 profile {row.profile}，pane 裡的 claude 是 {lc.profile}；先 sampan save")
            return 1
        if agent == "claude" and has_draft(tmux, pane.pane_id):
            out(f"❌ {name}：輸入框有還沒送出的字，不動（結束它會清掉字，或把字連 /exit 一起送出）；先送出或清掉再{'換' if switching else '搬'}")
            return 1
        session_id, exit_pid = lc.session_id, lc.pid
    elif proc is not None:
        # a claude without a session file: its state is only known when it is "stopped at the old directory's trust prompt" (Esc = do not trust and exit; no conversation is running yet)
        shown = bottom_trust_path(tmux.capture(pane.pane_id)) if agent == "claude" else None
        if shown is None or shown not in {str(x) for x in (pane.path, row.cwd)}:
            out(f"❌ {name}：有 claude 但沒有 session 檔，判斷不出狀態，不動")
            return 1
        exit_pid, escape = proc.pid, True
    elif codex_pid_in_pane(procs, pane.pane_pid) is not None:
        out(f"❌ {name}：有 codex 但認不出來（設定檔停用了 Codex？），不動")
        return 1
    bad_id = id_problem(session_id)
    if bad_id:
        out(f"❌ {name}：{bad_id}，不動")
        return 1
    where = elsewhere.get(session_id)
    if where is not None:
        out(f"❌ {name}：這個對話已在 {where} 執行，不重複開")
        return 1
    if agent == "codex":
        if find_rollout(cfg.codex.home, session_id) is None:
            out(f"❌ {name}：找不到 rollout {session_id[:8]}，搬過去會變成新對話，不動")
            return 1
    carry = None
    if agent == "claude":
        if switching:
            carry, why = transcript_carry(cfg.profiles.values(), row.profile, new_prof, session_id)
        else:
            why = transcript_problem(cfg.profiles.values(), row.profile, session_id)
        if why:
            out(f"❌ {name}：{why}，不動")
            return 1
    # an agent that already ended (its tmux session is still there) is a new one; one that is running is replaced:
    # it adds nothing, but its place is held while it ends (and a memory red light does not stop it)
    gate = limits.Gate(cfg, run, out, name, (new_prof if agent == "claude" else cfg.codex.profile),
                       adds=1 if exit_pid is None else 0, replacing=exit_pid is not None, over_limit=over_limit,
                       ask=ask_limit, dry_run=dry_run, probe=exit_pid is None,
                       ttl=(timeout + 120) if exit_pid is not None else None)
    if not gate.passed:
        return 1
    launched = dataclasses.replace(row, session_id=session_id)  # the conversation running now (it may have changed)
    cmd = steps.launch_cmd(cfg, launched, profile=new_prof, cwd=str(target))

    def bg_look(dry=False, check_alive=False):
        """What _stay_out makes of Claude's background-work question (or an unreadable screen) in this pane, None when
        there is nothing to report. check_alive: the agent may just have exited (the screen is then the shell's and
        counts for nothing)."""
        if exit_pid is None or agent != "claude" or escape:
            return None
        alive = (lambda: _alive(list_procs(run), exit_pid, agent)) if check_alive else None
        return _stay_out(tmux, pane.pane_id, sleep, alive=alive, dry=dry)

    def bg_fail(text):
        out(f"❌ {name}：{text}；沒有{where_to}啟動")
        gate.give_back()
        return 1

    if dry_run:
        if (res := bg_look(dry=True)) is not None:  # pure: reports an open question or an unreadable screen, presses nothing
            out(f"[dry-run] {name}：{BG_DRY_WHY[res].removeprefix('dry-run：')}")
            gate.give_back()
            return 1
        made = "" if target.is_dir() else "（目錄不存在，將建立）"
        moved = f"搬逐字稿到 {new_prof} → " if carry else ""
        out(f"[dry-run] {name}：{f'結束 {agent} → ' if exit_pid else ''}{moved}{cmd}{made}")
        return 0
    if (res := bg_look()) is not None:  # already open: C-u + /exit + Enter would confirm its default, Exit (nothing is created before this)
        return bg_fail(BG_WHY[res])
    if not target.is_dir():
        target.mkdir(parents=True)
        out(f"已建立 {target}")
    if exit_pid is not None:
        if escape:
            tmux.send_keys(pane.pane_id, "Escape")
        else:
            _quit(tmux, pane.pane_id, agent, sleep)
        waited, late = 0, None  # late: "blind" / "maybe", what the last look after /exit saw
        out(f"▶ {name}：等待 {agent} 結束…")
        while _alive(list_procs(run), exit_pid, agent):
            if waited >= timeout:
                if late is not None:
                    return bg_fail(f"{BG_LATE[late]}（{timeout} 秒）")
                out(f"❌ {name}：{timeout} 秒內 {agent} 沒結束，沒有{where_to}啟動")
                if switching:
                    out(f"  可能停在額度或其他選單：請進去按 Esc 再打 /exit，claude 結束後再按一次 P（或 sampan switch {name} {new_prof}）")
                gate.give_back()
                return 1
            sleep(1)
            waited += 1
            res = bg_look(check_alive=True)
            if res in ("stayed", "open"):
                return bg_fail(BG_WHY[res])
            late = res  # "blind" / "maybe": /exit is out, keep waiting (no key); None: nothing seen
    if _shell_pane(tmux, name, pane.pane_id) is None:
        out(f"❌ {name}：{agent} 結束後找不到 shell pane，沒有{where_to}啟動")
        gate.give_back()
        return 1
    if carry is not None:
        try:
            move_transcript(carry, cfg.profiles[new_prof].projects_dir)
        except OSError as e:
            out(f"❌ {name}：逐字稿搬不過去（{e}），沒有{where_to}啟動；對話還在 {row.profile}，sampan restore {name} 可接回")
            gate.give_back()
            return 1
        out(f"  已把逐字稿搬到 {new_prof}")
    if switching and not _set_profile(cfg, name, session_id, new_prof):
        # registry and transcript must agree before anything is launched: if the relaunch then fails (e.g. the new
        # account is not logged in), restore and switch still find the conversation under the new profile
        out(f"⚠ {name}：登記表沒能改成 {new_prof}；之後 sampan save 會依實際狀態更新")
    treemarks.clear(cfg, rows=[row])  # started again by a move or a switch
    steps.launch(cfg, tmux, pane.pane_id, launched, profile=new_prof, cwd=str(target), sleep=sleep)
    out(f"▶ {name}：{f'用 {new_prof}' if switching else f'在 {target}'} 接回 {session_id[:8]}")
    trusted, announced, redraw_left = False, False, None
    waiting = []  # filled when auto itself answered SKIP (slow redraw), so a SKIP chosen by the user is never mistaken for it

    def auto(p):  # automatically trust only a trust prompt that "shows exactly the new directory", once
        nonlocal trusted
        if trusted:
            # our keys are already sent: the same prompt still on screen is a slow redraw, never a reason to press again or to ask
            if _shows(p, target):
                waiting.append(1)
                return SKIP
            return None
        yes = _trust_yes(p, target)
        if yes is not None:
            trusted = True  # said only once the prompt has gone (the keys may not land)
        return yes
    stuck = []

    def stop(_name, _agent, p):  # no ui to ask: sampan answers nothing else, and stops waiting for this session
        stuck.append(p)
        return SKIP
    relay = Relay(on_prompt or stop, tmux, out, sleep, auto=auto)
    for _ in range(timeout):
        sleep(1)
        panes_now = tmux.panes()
        if panes_now is None:  # unreadable this round: make no judgement, look again next round
            continue
        procs_now = list_procs(run)
        hit = _agents(cfg, run, panes_now, procs_now, proc_root)[0].get(pane.pane_id)
        if hit is not None and hit.agent == agent and agent == "codex" and hit.session_id is None and \
                hit.status == "idle" and procs_now.get(hit.pid) is not None and \
                codex_resume_id(procs_now[hit.pid].args) == session_id:
            hit = dataclasses.replace(hit, session_id=session_id)  # resumed without a turn: the thread is not readable yet
        if hit is not None and hit.agent == agent and ((agent == "claude" and not switching) or
                                                       hit.session_id == session_id and
                                                       (agent == "claude" or hit.status == "idle")):
            if trusted and not announced:
                out(f"  已信任 {target}")
            cmd_save(cfg, run, lambda _m: None, quiet=True, proc_root=proc_root)  # report only the move result
            now = next((r for r in load_rows(cfg.registry_path, codex_profile=cfg.codex.profile) if r.tmux == name), None)
            steps.rc_step(cfg, tmux, launched, pane.pane_id, out, sleep=sleep, profile=new_prof)
            if switching:
                out(f"✔ {name} 已換到 {now.profile if now else new_prof}（{hit.session_id[:8]}）")
            else:
                out(f"✔ {name} 已搬到 {now.cwd if now else hit.cwd}（{hit.session_id[:8]}）")
            return 0
        waiting.clear()
        res = relay.check(name, agent, pane.pane_id, tmux.capture(pane.pane_id))
        if res in (ANSWERED, None) and trusted and not announced:  # pressed, and the prompt is gone
            announced = True
            out(f"  已信任 {target}")
        if res == SKIP and waiting:
            relay.skipped.clear()  # not a refusal: keep watching (a different prompt is still relayed)
            redraw_left = 4 if redraw_left is None else redraw_left - 1  # about 5 s in all with the settle second
            if redraw_left <= 0:
                out(f"⚠ {name}：已按下信任，但畫面還沒更新，請進去確認：tmux attach -t {name}")
                return 1
            continue
        if res is None:
            redraw_left = None  # the prompt left the screen: the redraw grace starts over
        if res == SKIP and stuck:
            out(_stuck_message(name, agent, stuck[-1], target, pressed=trusted))
            return 1
        if _relay_stop(out, name, res):
            return 1
    out(f"⚠ {name}：{timeout} 秒內沒看到 {agent} 接回，請到視窗裡看；之後 sampan save 會更新登記表")
    return 1


def _set_profile(cfg, name, session_id, profile):
    """Record profile on the registry row of name, only while it still holds session_id; returns whether it did."""
    with lock(cfg.state_dir):
        try:
            rows = load_rows(cfg.registry_path, codex_profile=cfg.codex.profile)
        except RegistryError:
            return False
        row = next((r for r in rows if r.tmux == name and r.session_id == session_id), None)
        if row is None:
            return False
        if row.profile != profile:
            row.profile = profile
            write_rows(cfg.registry_path, rows, now_iso(), cfg.history_dir, machine=registry_machine(cfg))
        return True


def plugin_gap(cfg, old, new):
    """Plugins listed for profile old that profile new does not list (they will not be there after a switch)."""
    have = set(cfg.profiles[new].plugins)
    return [pid for pid in cfg.profiles[old].plugins if pid not in have]


def gap_line(cfg, old, new):
    gap = plugin_gap(cfg, old, new)
    return f"⚠ {new} 沒有裝：{'、'.join(gap)}（換過去後這些 plugin 用不到）" if gap else None


def rehome_stopped(cfg, run, out, name, row, profile, *, dry_run=False, launch=True):
    """Change a stopped, active Claude session's registry row to `profile`, moving its transcript where the new profile
    can see it (never copied: one copy of the conversation). The part of `sampan switch` that is the same whether or
    not the session is launched afterwards (`switch`, `switch --no-launch`, `send --restore --profile`). None when the
    row is changed (or, with dry_run, would be); else the exit code: a message was printed, nothing was changed."""
    if row.state != "active":
        out(f"❌ {name} 是 {row.state}；要接回請先 sampan activate {name}")
        return 2
    if not Path(row.cwd).is_dir():
        out(f"❌ {name}：目錄不存在 {row.cwd}，不換")
        return 2
    from .restore import _observe, _old_agent_alive
    try:
        live = _observe(cfg, run)
    except TmuxUnreadable as e:
        out(f"❌ {e}；不動 {name}")
        return 2
    where = live.by_id.get(row.session_id)
    if where is not None or _old_agent_alive(live.procs, os.kill, row.pid):
        out(f"❌ {name}：這個對話{f'已在 {where} 執行' if where else '上次記錄的 claude 還在執行'}，不換（避免兩邊同時寫）")
        return 1
    key = (row.session_id, row.cwd, row.profile, row.state)
    _carry, why = transcript_carry(cfg.profiles.values(), row.profile, profile, row.session_id)
    if why:
        out(f"❌ {name}：{why}，不動")
        return 1
    if dry_run:
        moved = f"搬逐字稿到 {profile}、" if _carry else ""
        then = f"，再用 {profile} 接回" if launch else "，不啟動"
        out(f"[dry-run] {name}（已停止）：{moved}登記表改成 {profile}{then}")
        return 0
    with lock(cfg.state_dir):
        rows = _load(cfg, out)
        if rows is None:
            return 2
        row = next((r for r in rows if r.tmux == name), None)
        if row is None or (row.session_id, row.cwd, row.profile, row.state) != key:
            out(f"❌ {name} 的登記剛被改過，什麼都沒動；再試一次")
            return 1
        carry, why = transcript_carry(cfg.profiles.values(), row.profile, profile, row.session_id)  # again, under the lock
        if why:
            out(f"❌ {name}：{why}，不動")
            return 1
        try:  # someone may have started it since the first look (a restore does not take this lock): look once more
            live = _observe(cfg, run)
        except TmuxUnreadable as e:
            out(f"❌ {e}；不動 {name}")
            return 2
        if name in live.running or live.by_id.get(row.session_id) is not None:
            out(f"❌ {name}：剛剛有人把它開起來了，不換（避免兩邊同時寫）")
            return 1
        old_profile, moved = row.profile, None
        if carry is not None:
            try:
                moved = move_transcript(carry, cfg.profiles[profile].projects_dir)
            except OSError as e:
                out(f"❌ {name}：逐字稿搬不過去（{e}），什麼都沒改")
                return 1
            out(f"  已把逐字稿搬到 {profile}")
        row.profile = profile
        try:
            write_rows(cfg.registry_path, rows, now_iso(), cfg.history_dir, machine=registry_machine(cfg))
        except OSError as e:
            if moved is not None:  # keep the transcript and the row in step: put the transcript back
                try:
                    move_transcript(moved, cfg.profiles[old_profile].projects_dir)
                except OSError:
                    pass
            out(f"❌ {name}：登記表寫不進去（{e}），什麼都沒改")
            return 1
    return None


def cmd_switch(cfg, run, out, name, profile, *, dry_run=False, own_pane=None, on_prompt=None, warn_gap=True,
               sleep=time.sleep, timeout=60, proc_root=Path("/proc"), restore_fn=None, no_launch=False,
               over_limit=False, ask_limit=None):
    """Continue a Claude session's conversation under another profile (another account, e.g. when one has used up its
    quota). A running session goes through cmd_move's flow in its own directory: /exit → relaunch with the new
    CLAUDE_CONFIG_DIR → trust only that directory → save. A stopped one gets its registry row changed and is restored
    under the new profile right away. A transcript the new profile cannot see is moved to it, never copied, so there is
    only ever one copy of the conversation.
    no_launch: only for a stopped session: move the transcript and change the registry row, but start nothing (several
    stopped sessions can be moved to another account without reattaching them all at once)."""
    if not dry_run:
        label = f"switch {_who(cfg, name)} → {profile}"
        out = actionlog.tee(cfg, label, out)
        on_prompt = actionlog.logged_prompt(cfg, label, on_prompt)
    rows = _load(cfg, out)
    if rows is None:
        return 2
    row = next((r for r in rows if r.tmux == name), None)
    if row is None:
        out(f"❌ 登記表沒有 {name}")
        return 2
    if row.agent != "claude":
        out(f"❌ {name} 是 {row.agent}，只有 Claude session 能換 profile")
        return 2
    if profile not in cfg.profiles:
        if disabled_problem(cfg, profile):
            out(disabled_problem(cfg, profile))
        else:
            out(f"❌ 未知的 profile：{profile}（設定檔裡有：{'、'.join(cfg.profiles)}）")
        return 2
    if profile == row.profile:
        out(f"= {name} 已經是 {profile}")
        return 0
    if row.profile not in cfg.profiles:
        if disabled_problem(cfg, row.profile):
            out(f"❌ {name}：{disabled_problem(cfg, row.profile).removeprefix('❌ ')}，要換先啟用它")
        else:
            out(f"❌ {name}：profile {row.profile} 不在設定檔")
        return 2
    gap = gap_line(cfg, row.profile, profile) if warn_gap else None
    if gap:
        out(gap)
    try:
        panes = Tmux(run).require_panes()
    except TmuxUnreadable as e:
        out(f"❌ {e}；不動 {name}")
        return 2
    if any(p.session == name for p in panes):
        if row.state == "retired":
            out(f"❌ {name} 是 retired 但還在執行（不該有的狀態）：sampan retire {name} 補停，或 sampan activate {name} 還原")
            return 2
        if no_launch:
            out(f"❌ {name} 在執行中；--no-launch 只搬已停止的 session（要換就用不帶 --no-launch 的 sampan switch {name} {profile}）")
            return 2
        return cmd_move(cfg, run, out, name, row.cwd, profile=profile, dry_run=dry_run, sleep=sleep, timeout=timeout,
                        own_pane=own_pane, proc_root=proc_root, on_prompt=on_prompt, over_limit=over_limit,
                        ask_limit=ask_limit)
    # stopped: no agent to end; change the registry row, then reattach under the new profile
    rc = rehome_stopped(cfg, run, out, name, row, profile, dry_run=dry_run, launch=not no_launch)
    if rc is not None:
        return rc
    if dry_run:
        return 0
    if no_launch:
        out(f"✔ {name}：登記表改成 {profile}，沒有啟動（之後 sampan restore {name}、或 send --restore 時用 {profile}）")
        return 0
    out(f"✔ {name}：登記表改成 {profile}，接回中…")
    if restore_fn is None:
        from .restore import cmd_restore as restore_fn
    extra = {"over_limit": True} if over_limit else {}
    if ask_limit is not None:
        extra["ask_limit"] = ask_limit
    rc = restore_fn(cfg, run, out, lambda _p: "", names=(name,), confirm=False, on_prompt=on_prompt, **extra)
    if rc:
        out(f"  （如果是被上限擋下：登記表已經改成 {profile}，有額度後 sampan restore {name} 會用 {profile}）")
    return rc
