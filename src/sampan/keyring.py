"""The owner key file as a list of keys with dates, and what rotating it needs.

The file stays what connect.load_keys reads: one `kid:base64url` per line, `#` lines are comments. A line `# created=YYYY-MM-DD`
directly above a key says when it was made (a key without one has an unknown age). Which key this machine signs with is
kept in remote.db (`sign_kid`), not in the file, so copying the file between machines never changes it.
"""
import os
import re
from datetime import date, datetime, timezone

from . import hubproto as hp
from .connect import KEY_KID, load_keys

CREATED = re.compile(r"^#\s*created=(\d{4}-\d{2}-\d{2})\s*$")
KID = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
RETIRE_SAFE_DAYS = 16  # an envelope lives at most this long (the hub's replay table keeps ids this long)
USE_KEY = "kid_use"  # remote.db state: {kid: {"signed": iso, "verified": iso}}
SIGN_KEY = "sign_kid"
SWITCHED_KEY = "sign_kid_changed"  # remote.db state: when `keys use` last changed the signing key
USE_WRITE_EVERY = 60  # seconds: the "last used" times are written at most this often per key


def entries(path):
    """[(kid, created date or None)] in file order, for the lines load_keys would accept."""
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return []
    good = load_keys(path)
    out, created = [], None
    for line in lines:
        line = line.strip()
        m = CREATED.match(line)
        if m:
            try:
                created = date.fromisoformat(m.group(1))
            except ValueError:
                created = None
            continue
        if not line or line.startswith("#"):
            continue
        kid = line.partition(":")[0].strip() if ":" in line else KEY_KID
        if kid in good and kid not in [e[0] for e in out]:
            out.append((kid, created))
        created = None
    return out


def default_kid(keys):
    """The kid signed with when nothing was chosen: k1 when there is one, else the first in sort order."""
    return KEY_KID if KEY_KID in keys else sorted(keys)[0]


def current_kid(path, store):
    """The kid this machine signs with: the chosen one when it is still in the file, else the default."""
    keys = load_keys(path)
    if not keys:
        return None
    chosen = store.get(SIGN_KEY) if store is not None else None
    return chosen if chosen in keys else default_kid(keys)


def next_kid(kids):
    """k2 after k1; one past the highest k<number> there is."""
    top = 0
    for kid in kids:
        m = re.fullmatch(r"k(\d+)", kid)
        if m:
            top = max(top, int(m.group(1)))
    return f"k{top + 1}"


def link_problem(path):
    """A symlinked key file cannot be rewritten in place (the link would be replaced by a regular file): say so."""
    return f"{path} 是符號連結：sampan 不改寫它，請改成一般檔案" if os.path.islink(path) else None


def _write_atomic(path, text):
    """The file replaced in one step (a temp file made with O_EXCL, 0600), so a reader sees the old file or the new one."""
    tmp = f"{path}.new"
    try:
        os.unlink(tmp)
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def add_key(path, today, key_text=None):
    """Append a fresh key under the next kid (the current one is not changed). Returns (kid, the lines to copy to the owner's
    other machines: the created comment and the key)."""
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    kid = next_kid(load_keys(path))
    key_text = key_text or hp.new_key()
    block = f"# created={today.isoformat()}\n{kid}:{key_text}\n"
    _write_atomic(path, text + ("" if not text or text.endswith("\n") else "\n") + block)
    return kid, block.rstrip("\n")


def remove_key(path, kid):
    """The file without that key's line and the created comment above it."""
    with open(path, encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    out = []
    for line in lines:
        s = line.strip()
        is_key = bool(s) and not s.startswith("#") and ((s.partition(":")[0].strip() if ":" in s else KEY_KID) == kid)
        if is_key:
            if out and CREATED.match(out[-1].strip()):
                out.pop()
            continue
        out.append(line)
    _write_atomic(path, "\n".join(out) + ("\n" if out else ""))


def age_days(created, today):
    return None if created is None else (today - created).days


# ---------- what each key was last used for (kept in remote.db; times only, never key material) ----------

def note_use(store, kid, kind, now, cache):
    """Record that `kid` signed ("signed") or verified ("verified") something at `now`; written at most once a minute per key
    and kind (cache is a dict the caller keeps)."""
    last = cache.get((kid, kind))
    if last is not None and (now - last).total_seconds() < USE_WRITE_EVERY:
        return
    cache[(kid, kind)] = now
    used = store.get(USE_KEY, {}) or {}
    used.setdefault(kid, {})[kind] = hp.iso(now)
    store.put(USE_KEY, used)


def last_used(store, kid, kind):
    value = ((store.get(USE_KEY, {}) or {}).get(kid) or {}).get(kind)
    return hp.parse_time(value) if value else None


def retire_problem(store, path, kid, now, *, force=False):
    """Why `kid` should not be removed from the file now (or None)."""
    keys = load_keys(path)
    if kid not in keys:
        return f"沒有這把金鑰：{kid}"
    if kid == current_kid(path, store):
        return f"{kid} 是這台機器現在簽章用的：先 sampan connect keys use <另一把>"
    if len(keys) == 1:
        return "這是最後一把金鑰"
    switched = hp.parse_time(store.get(SWITCHED_KEY) or "") if store.get(SWITCHED_KEY) else None
    if switched is not None and not force and (now - switched).total_seconds() < RETIRE_SAFE_DAYS * 86400:
        return (f"這台 {int((now - switched).total_seconds() // 86400)} 天前才換了簽章用的金鑰：它寄出的舊信封可能還在途"
                f"（要隔 {RETIRE_SAFE_DAYS} 天）；確定要移除就加 --force")
    seen = last_used(store, kid, "verified")
    if seen is not None and not force and (now - seen).total_seconds() < RETIRE_SAFE_DAYS * 86400:
        days = int((now - seen).total_seconds() // 86400)
        return f"{days} 天前還驗過用 {kid} 簽的信封（要隔 {RETIRE_SAFE_DAYS} 天沒用到才安全）；確定要移除就加 --force"
    return None


def today_utc(clock=None):
    now = clock() if clock else datetime.now(timezone.utc)
    return now.date()
