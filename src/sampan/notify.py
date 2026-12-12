"""[notify.<owner>] command and `sampan notify test | list` (0.36).

run_command calls the owner's notify script: argv only (no shell), its own process group, an environment built here (nothing inherited),
the message on stdin. What the script prints is never kept: only the exit code and how many bytes it wrote come back, so a script that echoes
its stdin (and so the confirmation code) leaves nothing in actions.log or on the screen.

`notify test` sends a random code through that command and passes only when the person types the same code at the terminal. That shows the
channel sends and somebody answers at this terminal; it does not show who the recipient is. A pass is kept in state/notify.json with a hash of
the argv (a script whose content changed is not noticed). Only a person at a terminal may run it (the same check as `sampan tree parent`).
"""
import fcntl
import hashlib
import json
import os
import secrets
import select
import signal
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from . import actionlog, clock, fsutil
from .treecmd import _default_isatty, _guard

FILE = "notify.json"
LOCK_FILE = "notify.lock"
CONFIRM_WAIT_S = 600  # how long the person has to type the code
CONFIRM_TRIES = 3
LOCK_WAIT_S = 10  # the same as tree.TREE_LOCK_WAIT_S: a write takes milliseconds, so more means a stuck process
STALE_DAYS = 7  # a pass older than this is "stale" (doctor warns, list says so)
OUTPUT_CAP = 4096  # bytes read from each of stdout and stderr
KILL_GRACE_S = 0.5  # SIGTERM to the group, then SIGKILL this much later
PATH = "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"
USAGE = "sampan notify test <owner> | list"
CHANNEL_NOTE = "（碼不會寫進紀錄；通知腳本的輸出不顯示）"


# ---- calling the command ----------------------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Result:
    """What came of one call. code None: it never ran or was killed by a signal (see error / timed_out). out_len / err_len: bytes read, at most
    OUTPUT_CAP each. The output itself is not kept."""
    code: int | None = None
    out_len: int = 0
    err_len: int = 0
    timed_out: bool = False
    error: str = ""

    @property
    def ok(self):
        return self.code == 0 and not self.timed_out and not self.error

    @property
    def length(self):
        return self.out_len + self.err_len


def environment(owner):
    """The only variables the script gets: no token, no other SAMPAN_*, no TMUX."""
    return {"PATH": PATH, "HOME": str(Path.home()), "LANG": os.environ.get("LANG") or "C.UTF-8", "SAMPAN_NOTIFY_OWNER": owner}


class _Drain(threading.Thread):
    """Reads one pipe to its end, keeping only a byte count capped at OUTPUT_CAP (the rest is read and thrown away so the script never blocks)."""

    def __init__(self, fh):
        super().__init__(daemon=True)
        self.fh, self.total = fh, 0

    def run(self):
        try:
            while True:
                chunk = os.read(self.fh.fileno(), 65536)
                if not chunk:
                    return
                self.total += len(chunk)
        except (OSError, ValueError):
            return

    @property
    def length(self):
        return min(self.total, OUTPUT_CAP)


def _group_alive(pgid):
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _signal_group(pgid, sig):
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def _stop_group(proc, pgid):
    """SIGTERM to the whole process group, SIGKILL 0.5 s later for whatever is left. The leader is reaped first (a zombie keeps the group 'alive')."""
    _signal_group(pgid, signal.SIGTERM)
    try:
        proc.wait(timeout=KILL_GRACE_S)
    except subprocess.TimeoutExpired:
        pass
    end = time.monotonic() + KILL_GRACE_S
    while _group_alive(pgid) and time.monotonic() < end:
        time.sleep(0.02)
    if proc.poll() is None or _group_alive(pgid):
        _signal_group(pgid, signal.SIGKILL)
    proc.wait()


def run_command(ncfg, message):
    """Run ncfg.command with `message` on stdin. Never raises; never returns or logs what the script printed."""
    try:
        proc = subprocess.Popen(list(ncfg.command), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=environment(ncfg.owner), start_new_session=True, shell=False)
    except (OSError, ValueError) as e:
        return Result(error=f"無法執行 {ncfg.command[0] if ncfg.command else ''}（{type(e).__name__}）")
    pgid = proc.pid  # start_new_session: it leads its own group
    out, err = _Drain(proc.stdout), _Drain(proc.stderr)
    out.start()
    err.start()
    try:
        try:
            proc.stdin.write(message.encode("utf-8"))
            proc.stdin.close()
        except (OSError, ValueError):
            pass  # a script that does not read its stdin is not an error by itself
        timed_out = False
        try:
            proc.wait(timeout=ncfg.timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
    finally:
        _stop_group(proc, pgid)  # on success too: a background child must not outlive the call or hold the pipes
    for t in (out, err):
        t.join(1.0)
    for fh in (proc.stdout, proc.stderr):
        try:
            fh.close()
        except OSError:
            pass
    code = proc.returncode
    return Result(code if code is not None and code >= 0 else None, out.length, err.length, timed_out,
                  f"被信號 {-code} 結束" if code is not None and code < 0 and not timed_out else "")


# ---- notify.json ------------------------------------------------------------------------------------------------------------------------------

def command_hash(argv):
    return hashlib.sha256(json.dumps(list(argv), ensure_ascii=False).encode("utf-8")).hexdigest()


NEWER_NOTICE = "notify.json 是較新版本寫的，只讀、不能改，請升級 sampan"


def _read(state_dir):
    """(owners as written, the other top-level keys, newer, problem). problem is "" when the file is missing or fine. A file of a later version is
    read leniently (newer=True) and never written; a broken one has problem set and nothing else."""
    try:
        text = (Path(state_dir) / FILE).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}, {}, False, ""
    except (OSError, UnicodeDecodeError) as e:
        return {}, {}, False, f"讀不出（{type(e).__name__}）"
    try:
        data = json.loads(text)
    except ValueError:
        return {}, {}, False, "不是預期的格式"
    if not isinstance(data, dict):
        return {}, {}, False, "不是預期的格式"
    version = data.get("version", 1)
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        return {}, {}, False, f"version 不對（{version!r}）"
    newer = version > 1
    owners = data.get("owners", {})
    if not isinstance(owners, dict):
        if not newer:
            return {}, {}, False, "owners 不是物件"
        owners = {}
    return owners, {k: v for k, v in data.items() if k not in ("version", "owners")}, newer, ""


def read_state(state_dir):
    """({owner: {"passed_at", "command_hash"}}, problem). problem is "" when the file is missing or fine, else why it cannot be used (then the dict
    is empty). A later version's file is read as far as it makes sense (see state_newer). Reads only."""
    owners, _extra, _newer, problem = _read(state_dir)
    return {o: r for o, r in owners.items() if isinstance(r, dict) and isinstance(r.get("passed_at"), str)}, problem


def state_newer(state_dir):
    """True when notify.json was written by a later version (it is read only here)."""
    return _read(state_dir)[2]


def load(state_dir):
    """The passes by owner; {} when the file is missing, unreadable or not the expected shape. Reads only."""
    return read_state(state_dir)[0]


def broken_message(problem):
    return f"notify.json 壞了：{problem}；移走它再重新 notify test"


def record_pass(state_dir, owner, argv, at, lock_wait=LOCK_WAIT_S, sleep=time.sleep, monotonic=time.monotonic):
    """Under notify.lock (waited for at most lock_wait seconds): read the file, set this owner's pass, write it back (0600, atomic). A file that cannot
    be read, or that a later version wrote, is not replaced (it would drop the other owners' passes). Entries without a passed_at and top-level keys
    this version does not know are written back as they were. Raises OSError."""
    state_dir = Path(state_dir)
    fsutil.private_dir(state_dir)
    with os.fdopen(os.open(state_dir / LOCK_FILE, os.O_WRONLY | os.O_CREAT, fsutil.PRIVATE_FILE), "w") as lk:
        end = monotonic() + lock_wait
        while True:
            try:
                fcntl.flock(lk.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if monotonic() >= end:
                    raise OSError("notify.json 正被另一個指令寫入，稍後再試") from None
                sleep(0.05)
        owners, extra, newer, problem = _read(state_dir)
        if problem:
            raise OSError(broken_message(problem))
        if newer:
            raise OSError(NEWER_NOTICE)
        owners[owner] = {"passed_at": at, "command_hash": command_hash(argv)}
        body = {**extra, "version": 1, "owners": owners}
        fsutil.atomic_write(state_dir / FILE, json.dumps(body, indent=1, ensure_ascii=False) + "\n",
                            mode=fsutil.PRIVATE_FILE, encoding="utf-8")


def is_current(record, ncfg):
    """The pass was made with this very argv."""
    return bool(record) and record.get("command_hash") == command_hash(ncfg.command)


def stale(record, now):
    """True when the pass is older than STALE_DAYS (or its time cannot be read)."""
    at = clock.parse_iso(record.get("passed_at"))
    return at is None or (now - at).total_seconds() > STALE_DAYS * 86400


def when(record):
    at = clock.parse_iso(record.get("passed_at"))
    return at.strftime("%Y-%m-%d %H:%M") if at else "?"


# ---- the commands -----------------------------------------------------------------------------------------------------------------------------

def _clean(text):
    return " ".join(str(text).split())


def _log(cfg, line):
    actionlog.append(cfg, "notify", [_clean(line)])


def _default_ask(prompt, wait):
    """input() with a limit: TimeoutError after `wait` seconds without a line."""
    sys.stdout.write(prompt)
    sys.stdout.flush()
    ready, _, _ = select.select([sys.stdin], [], [], wait)
    if not ready:
        raise TimeoutError
    line = sys.stdin.readline()
    if not line:
        raise EOFError
    return line.rstrip("\n")


def cmd_notify(cfg, run, out, action, args, *, ask=_default_ask, isatty=None, pid=None, lookup=None, now=clock.now_iso, runner=run_command):
    """Exit codes: 0 passed / listed, 1 not passed, 2 refused or a wrong command line."""
    if action == "list":
        if args:
            out(f"❌ 用法：{USAGE}")
            return 2
        return _list(cfg, out, now)
    if action != "test" or len(args) != 1:
        out(f"❌ 用法：{USAGE}")
        return 2
    return _test(cfg, run, out, args[0], ask, isatty or _default_isatty, pid, lookup, now, runner)


def _test(cfg, run, out, owner, ask, isatty, pid, lookup, now, runner):
    kind, tty, problem = _guard(cfg, run, pid, lookup, isatty)
    if problem:
        _log(cfg, f"notify test {owner} 結果=拒絕：不是本人在終端機 caller={kind} tty={'有' if tty else '無'}")
        out(problem)
        return 2
    n = cfg.notify.get(owner)
    if n is None:
        out(f"❌ 沒有 [notify.{owner}] 設定（config.toml 加 [notify.{owner}] command = [\"/絕對路徑/腳本\", …]）")
        return 2
    if n.problems or not n.command:
        out(f"❌ [notify.{owner}] 設定有問題，不能測試：" + "；".join(n.problems or ("command 是空的",)))
        return 2
    code = secrets.token_hex(3)
    message = f"sampan 通知測試。請回到 {socket.gethostname()} 的終端機輸入：{code}"
    res = runner(n, message)
    shown = f"結束碼={res.code if res.code is not None else '-'} 輸出長度={res.length}"
    if not res.ok:
        why = "逾時，已結束整組行程" if res.timed_out else (res.error or f"結束碼 {res.code}")
        _log(cfg, f"notify test {owner} 結果=失敗 {shown}" + (" 逾時" if res.timed_out else ""))
        out(f"❌ 通知指令沒有成功：{why}（輸出 {res.length} 位元組，不顯示）；要排查請自己手動跑腳本")
        return 1
    out(f"已送出測試訊息給 {owner}。請在這裡輸入收到的確認碼（{CONFIRM_WAIT_S // 60} 分鐘內，最多 {CONFIRM_TRIES} 次）。")
    for attempt in range(CONFIRM_TRIES):
        try:
            answer = ask("確認碼：", CONFIRM_WAIT_S)
        except (TimeoutError, EOFError) as e:
            what = "逾時" if isinstance(e, TimeoutError) else "輸入中斷"
            _log(cfg, f"notify test {owner} 結果=未通過：{what} {shown}")
            out(f"❌ 沒有通過：{what}")
            return 1
        if secrets.compare_digest(answer.strip().lower().encode(), code.encode()):
            try:
                record_pass(cfg.state_dir, owner, n.command, now())
            except OSError as e:
                _log(cfg, f"notify test {owner} 結果=失敗：通過紀錄寫不進去 {shown}")
                out(f"❌ 確認碼對了，但通過紀錄寫不進去（{e}）")
                return 1
            _log(cfg, f"notify test {owner} 結果=通過 {shown}")
            out(f"✅ {owner} 的通知通道通過測試。{CHANNEL_NOTE}")
            return 0
        if attempt + 1 < CONFIRM_TRIES:
            out(f"❌ 不對，再試一次（剩 {CONFIRM_TRIES - attempt - 1} 次）")
    _log(cfg, f"notify test {owner} 結果=未通過：錯 {CONFIRM_TRIES} 次 {shown}")
    out(f"❌ 沒有通過：錯了 {CONFIRM_TRIES} 次")
    return 1


def _list(cfg, out, now):
    if not cfg.notify:
        out("沒有 [notify.*] 設定")
        return 0
    passes = load(cfg.state_dir)
    when_now = clock.parse_iso(now())
    for owner, n in sorted(cfg.notify.items()):
        name = owner or "(設定的形狀錯誤)"
        if n.problems or not n.command:
            out(f"{name}  設定有問題：" + "；".join(n.problems or ("command 是空的",)))
            continue
        shown = n.command[0] + (" …" if len(n.command) > 1 else "")
        rec = passes.get(owner)
        if not rec:
            state = "從未通過 notify test"
        else:
            state = f"最後通過 {when(rec)}"
            if when_now and stale(rec, when_now):
                state += f"（超過 {STALE_DAYS} 天）"
            if not is_current(rec, n):
                state += "（指令已改過，通過紀錄不算，要重新 notify test）"
        out(f"{name}  {shown}  {state}")
    return 0
