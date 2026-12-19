"""Commands only a person may run: the command-level refusal of an agent.

An agent that runs a command through its shell tool (Claude's `!` prefix included) is not a person at a terminal. The
commands below stop, restart, reattach or move other sessions; an agent gets them through the MCP tools (which have their
own checks), not through the shell. One table (`needs_person`) decides, one function (`agent_verdict`) looks up who runs
the command. Only the caller kind counts, not whether there is a tty: ssh without -t and cron are people's commands too.

Internal functions (session_run.*, restore.*, profile_ops.*) never look at this: the screen, `restart` and the MCP
tools call them, and a check there would refuse the person's own screen.

A guard against accidents, not a security boundary: an agent that starts a command in a tmux pane of its own has a
terminal and no agent above it.
"""
import os

PERSON_ONLY = "這個指令要由人在一般終端機執行（agent 呼叫、含 Claude 的 ! 前綴都不行）：{cmd}"
UNSURE = "查不出是誰在執行（{reason}），請在一般終端機再試，或確認 ps 可用：{cmd}"

PERSON = "person"
ALLOWED = "allowed"
FLAGS = "flags"  # only with --restore, --raw or --set-repo
ACTIONS = "actions"  # decided per action, see ACTION_TABLE

# every sub-command of build_parser(): a test reads the parser and fails when one is missing here
COMMAND_TABLE = {
    "stop": PERSON, "retire": PERSON, "restore": PERSON, "restart": PERSON, "switch": PERSON, "move": PERSON,
    "forget": PERSON, "rename": PERSON, "activate": PERSON,
    "send": FLAGS, "send-batch": FLAGS,
    "dispatches": ACTIONS, "profile": ACTIONS, "wake": ACTIONS, "ctx": ACTIONS,
    # each has its own guard, or moves no session
    "ui": ALLOWED,  # the plain loop checks inside (ui.actions); the curses screen has a terminal
    "claude": ALLOWED, "codex": ALLOWED, "new": ALLOWED, "adopt": ALLOWED, "alias": ALLOWED, "model": ALLOWED,
    "save": ALLOWED, "limits": ALLOWED, "rc": ALLOWED, "connect": ALLOWED, "channel": ALLOWED,
    "local-channel": ALLOWED, "hub": ALLOWED, "machine": ALLOWED, "folder": ALLOWED, "tree": ALLOWED,
    "notify": ALLOWED, "tree-op": ALLOWED, "mcp": ALLOWED, "status": ALLOWED, "plugins": ALLOWED, "doctor": ALLOWED, "migrate": ALLOWED,
    "init": ALLOWED, "update": FLAGS, "statusline": ALLOWED, "hook": ALLOWED,
    "token": PERSON,  # keeps a credential and changes the global git settings
}

# (command, action) for the commands marked ACTIONS; the key None is the no-action default
ACTION_TABLE = {
    ("dispatches", "resend"): PERSON,
    ("dispatches", "cancel"): ALLOWED, ("dispatches", "show"): ALLOWED, ("dispatches", "search"): ALLOWED,
    ("dispatches", "inbox"): ALLOWED, ("dispatches", None): ALLOWED,
    ("profile", "forget"): PERSON,
    ("profile", "list"): ALLOWED, ("profile", "rename"): ALLOWED, ("profile", "disable"): ALLOWED,
    ("profile", "enable"): ALLOWED, ("profile", "add"): ALLOWED,
    # 0.38: switching wakes a stopped session for anyone in its channels (and lets sampan stop it when idle); listing is for anyone
    ("wake", "on"): PERSON, ("wake", "off"): PERSON, ("wake", "list"): ALLOWED, ("wake", None): ALLOWED,
    # 0.39: the context limit and label change what a send checks; show only reads
    ("ctx", "role"): PERSON, ("ctx", "limit"): PERSON, ("ctx", "show"): ALLOWED, ("ctx", None): ALLOWED,
}

# commands that already refuse an agent with send.AGENT_REFUSED while [mcp] confirm is on: that answer stays as it was
GUARDED_BY_CONFIRM = frozenset({"send", "send-batch", ("dispatches", "resend")})


def label(cmd, args):
    """The command as the person would type it (for the refusal text)."""
    action = getattr(args, "action", None)
    if cmd in ("dispatches", "profile", "wake", "token", "ctx") and action:
        return f"sampan {cmd} {action}"
    if cmd == "update" and getattr(args, "set_repo", None) is not None:
        return "sampan update --set-repo"
    return f"sampan {cmd}"


def needs_person(cmd, args, confirm=False):
    """The label of the command when only a person may run it, else None. confirm: [mcp] confirm is on (the commands that
    were already refused for an agent by AGENT_REFUSED keep that answer, word for word)."""
    kind = COMMAND_TABLE.get(cmd, ALLOWED)
    if kind == ACTIONS:
        kind = ACTION_TABLE.get((cmd, getattr(args, "action", None)), ALLOWED)
        guarded = (cmd, getattr(args, "action", None)) in GUARDED_BY_CONFIRM
    else:
        guarded = cmd in GUARDED_BY_CONFIRM
    if kind == FLAGS:
        kind = PERSON if (getattr(args, "restore", False) or getattr(args, "raw", False)
                          or getattr(args, "set_repo", None) is not None) else ALLOWED
    if kind != PERSON:
        return None
    if getattr(args, "dry_run", False):  # read-only: plans only
        return None
    if cmd == "switch" and confirm and _switch_many(args):
        return None  # _switch_many refuses an agent with AGENT_REFUSED under confirm
    if guarded and confirm:
        return None
    return label(cmd, args)


def _switch_many(args):
    words = getattr(args, "words", None) or []
    return getattr(args, "folder", None) is not None or len(words) > 2 or bool(getattr(args, "from_profile", None))


def _default_lookup(cfg, run):
    from .send import lookup_caller
    return lookup_caller(cfg, run, os.getpid())


lookup = _default_lookup  # the tests replace this (they run under an agent themselves)


def agent_verdict(cfg, run, caller_fn=None):
    """(is_agent, unsure reason): is_agent is True for an agent, and also when the lookup failed (a person cannot be
    told from an agent then); the reason is non-empty only for that failure."""
    from .send import CallerUnsure, caller_kind
    try:
        caller = (caller_fn or lookup)(cfg, run)
    except CallerUnsure as e:
        return True, str(e.args[0]) if e.args else "查不到"
    except Exception as e:  # noqa: BLE001  never let a lookup error become a person's permission
        return True, f"{type(e).__name__}"
    return caller_kind(caller) != "terminal", ""


def refuse(cfg, run, out, cmd_label, caller_fn=None):
    """Print why and return True when this command is run by an agent (or by someone who cannot be told from one)."""
    is_agent, reason = agent_verdict(cfg, run, caller_fn)
    if not is_agent:
        return False
    out("❌ " + (UNSURE.format(reason=reason, cmd=cmd_label) if reason else PERSON_ONLY.format(cmd=cmd_label)))
    return True
