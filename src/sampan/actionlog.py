"""actions.log under the state dir: every message a plugin / marketplace / restart / forget / switch action printed,
one line each with the time and the action, so an earlier action's messages can be read back (the screen keeps only
the last one). Credentials are masked (scrub); a log that can't be written never fails the action."""
import fcntl
import hashlib
import os
import re
from datetime import datetime

from . import ids
from .config import redact
from .fsutil import PRIVATE_FILE, private_dir, try_chmod

LOG_NAME = "actions.log"
MAX_BYTES = 1 << 20  # past this the log becomes actions.log.1 (one old copy is kept)
# besides user:token@ in URLs (config.redact): GitHub tokens, NAME_TOKEN=… style assignments, Authorization headers
_SECRETS = (
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"), "***"),
    (re.compile(r"\b([A-Za-z0-9_]*(?:TOKEN|SECRET|PASSWORD|PASSWD|API_KEY)[A-Za-z0-9_]*=)\S+", re.I), r"\1***"),
    (re.compile(r"(Authorization:\s*(?:\w+\s+)?)\S+", re.I), r"\1***"),
)


def who(name, sid):
    """How a session is named in the log: name#<first 8 of its id>, or the bare name when it has no id."""
    return f"{name}#{ids.short(sid)}" if sid else name


SALT_NAME = "log.salt"


def _salt(cfg):
    """A random per-machine salt (state dir, private), created on first use; b"" when it cannot be read or written."""
    path = cfg.state_dir / SALT_NAME
    try:
        return path.read_bytes()
    except OSError:
        pass
    tmp = path.with_name(f"{SALT_NAME}.{os.getpid()}.tmp")
    try:
        private_dir(path.parent)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, PRIVATE_FILE)
        with os.fdopen(fd, "wb") as fh:
            fh.write(os.urandom(16))
        os.link(tmp, path)  # whole or not there at all: a reader never sees a half-written salt
    except FileExistsError:
        pass
    except OSError:
        return b""
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    try:
        return path.read_bytes()
    except OSError:
        return b""


def body_note(cfg, text):
    """How a message is told apart in the log without writing it: its length and a short salted hash (the salt never leaves
    this machine, so the hash cannot be matched against guesses). The text itself never goes into a log."""
    text = text or ""
    salt = _salt(cfg) if getattr(cfg, "state_dir", None) is not None else b""
    if not salt:  # an unsalted hash of a short reply can be guessed: say only the length
        return f"（{len(text)} 字）"
    tag = hashlib.sha256(salt + text.encode("utf-8")).hexdigest()[:8]
    return f"（{len(text)} 字，#{tag}）"


def log_path(cfg):
    return cfg.state_dir / LOG_NAME


def _now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def scrub(text):
    """text with credentials masked: config.redact plus the _SECRETS patterns."""
    text = redact(text)
    for pattern, repl in _SECRETS:
        text = pattern.sub(repl, text)
    return text


def append(cfg, label, lines, *, now=_now):
    if getattr(cfg, "state_dir", None) is None:  # a stand-in cfg (tests) has nowhere to log
        return
    path = log_path(cfg)
    try:
        private_dir(path.parent)
        # one lock for the size check, the rotation and the append: two sampan processes must not rotate twice
        with os.fdopen(os.open(path.with_name(LOG_NAME + ".lock"), os.O_WRONLY | os.O_CREAT, PRIVATE_FILE)) as lk:
            fcntl.flock(lk.fileno(), fcntl.LOCK_EX)
            if path.exists() and path.stat().st_size >= MAX_BYTES:
                os.replace(path, path.with_name(LOG_NAME + ".1"))
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, PRIVATE_FILE), "a",
                           encoding="utf-8") as fh:
                try_chmod(fh.fileno(), PRIVATE_FILE)
                stamp, tag = now(), scrub(label)
                fh.writelines(f"{stamp} [{tag}] {scrub(line)}\n" for line in lines)
    except OSError:
        pass


def logged_prompt(cfg, label, on_prompt, *, now=_now):
    """on_prompt (prompts.Relay's question to the user) that also logs which answer was given; None stays None."""
    if on_prompt is None or getattr(cfg, "state_dir", None) is None or getattr(on_prompt, "actionlog", False):
        return on_prompt  # one already logging (an action inside another): answers are logged once, under the outer label
    from .prompts import prompt_choices  # lazy: prompts pulls in the screen parsers

    def ask(name, agent, p):
        choice = on_prompt(name, agent, p)
        answer = next((text for text, value in prompt_choices(p) if value == choice and choice is not None), str(choice))
        append(cfg, label, [f"{name}（{agent}）提示「{p.question or '（認不出問題）'}」→ {answer}"], now=now)
        return choice
    ask.actionlog = True
    return ask


def last_stamp(cfg):
    """The time at the start of the log's last line, or None (no log, or unreadable)."""
    try:
        with open(log_path(cfg), "rb") as fh:
            fh.seek(max(0, os.fstat(fh.fileno()).st_size - 4096))
            last = fh.read().decode("utf-8", "replace").strip().splitlines()[-1]
    except (OSError, IndexError):
        return None
    return last.split(" ", 1)[0]


def tee(cfg, label, out, *, now=_now):
    """out that also appends each non-empty line to actions.log under label. An out that already logs is returned
    as it is, so an action run inside another one is logged once, under the outer label."""
    if getattr(out, "actionlog", False):
        return out

    def logged(line=""):
        out(line)
        lines = [s for s in str(line).split("\n") if s.strip()]
        if lines:
            append(cfg, label, lines, now=now)
    logged.actionlog = True
    return logged
