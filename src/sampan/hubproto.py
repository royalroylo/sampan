"""The hub protocol, version 1: the envelope, its signature, addressing and the limits both sides share.

Standard library only: `sampan connect` (the client) imports this, and sampan itself has no third-party dependency. The hub
(`sampan[hub]`) uses the same module, so the two cannot disagree about what a signed envelope is.

An envelope is a plain dict (JSON on the wire):

    v, id, kind (message | reply | receipt), to {machine, session}, from_session (what the sender calls itself),
    thread_id, in_reply_to, created, expires, body, body_len,
    status / reason (a reply: done or failed), phase / ref (a receipt), sig {kid, alg, mac}, stamp {…}

`stamp` is written by the hub alone, from the token that sent the envelope (never from the envelope): a client's own
`stamp` or `from` is dropped. `sig` is an HMAC-SHA256 over the fields that matter, with the owner key every one of the
owner's machines holds (put there by hand, never through the hub), so a hub that is taken over cannot make a message
look as if it came from another of the owner's machines.
"""
import base64
import hashlib
import hmac
import json
import re
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

PROTO = 1
PROTO_MIN = 1
USER_AGENT_PREFIX = "sampan-connect"
KINDS = ("message", "reply", "receipt")
REPLY_STATUS = ("done", "failed")
RECEIPT_PHASES = ("taken", "sent", "rejected", "expired")  # taken, rejected, expired: from the hub; sent: from the target machine
MAX_BODY = 8_000  # characters of one message (the existing batching limit)
MAX_REQUEST = 64 * 1024  # bytes of one request body
MAX_FROM_SESSION = 100
MAX_FIELD = 200  # characters of any other free-text field of an envelope (names, reason, thread id)
MAX_ENVELOPE = 20_000  # bytes of one whole envelope (the text is at most 8,000 characters)
POLL_BATCH = 20
POLL_WAIT = 30  # seconds a poll waits for something before answering "nothing"
VISIBILITY_TIMEOUT = 60  # seconds before an envelope that was handed out and not acked is handed out again
EXPIRY_SELF = timedelta(days=7)  # an envelope between the owner's own machines
EXPIRY_PERSON = timedelta(hours=48)  # across people (second phase)
BODY_KEEP = timedelta(days=14)  # how long the text stays after the target took it
TOMBSTONE_KEEP = timedelta(days=90)  # who sent what to whom, without the text
AUDIT_KEEP = timedelta(days=365)
SEEN_KEEP = timedelta(days=16)  # the receiver's list of ids it has taken: longer than BODY_KEEP plus a margin
MAX_AGE = timedelta(days=7)  # an envelope created longer ago than this is refused (replay)
SKEW_WARN = timedelta(minutes=5)
SKEW_REJECT = timedelta(minutes=15)
OFFLINE_AFTER = timedelta(minutes=2)  # a machine that has not asked for anything this long (a poll is at most 10 s) looks offline
DEFAULT_MAILBOX_CAP = 200  # pending envelopes per machine
DEFAULT_MAILBOX_BYTES = 1_000_000
DEFAULT_DAILY_MESSAGES = 500
DEFAULT_DAILY_BYTES = 2_000_000

# ---------- channels (messages between different people) ----------
CHANNEL_FEATURE = "channel"  # what a client that handles channel envelopes says in hello
CHANNEL_NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,32}")  # channel, handle and public session names: shown outside any quoting
REASON_CODES = ("not-running", "not-joined", "permission-mode", "expired", "other")  # all a reason across people may say
CHANNEL_HOURLY = 30  # messages of one sender in one channel
CHANNEL_DAILY = 100  # the same, over 24 hours
CHANNEL_TOTAL_DAILY = 200  # of everyone in one channel, over 24 hours
CHANNEL_UNTAKEN = 20  # of one sender to one person, not taken yet
CHANNEL_MAILBOX_CAP = 100  # channel envelopes waiting for one machine (its own mailbox is counted apart)
CHANNEL_MAILBOX_BYTES = 500_000
QUOTE = "│ "  # in front of every line of another person's text

# error codes of the hub (the HTTP status is the first field)
ERRORS = {
    "bad-request": (400, "請求格式不對"),
    "bad-envelope": (400, "信封格式不對"),
    "too-large": (413, "訊息太長"),
    "unauthorized": (401, "token 無效或過期"),
    "pending-approval": (403, "這台機器還沒被核准（在 hub 主機上 sampan hub machines approve）"),
    "revoked": (403, "這台機器已被撤銷"),
    "machine-mismatch": (409, "這個 client 已綁定另一個機器 id"),
    "name-taken": (409, "機器名稱已被別台使用（sampan machine --name 改名）"),
    "unknown-target": (404, "找不到這個目標（機器沒登記、或 session 沒發布）"),
    "unsupported-target": (400, "這個版本只支援自己裝置之間（機器/session）"),
    "expired": (410, "訊息已過期"),
    "too-old": (400, "訊息建立時間太久以前，當成重放拒絕"),
    "clock-skew": (400, "兩邊時鐘差太多"),
    "mailbox-full": (429, "對方信箱已滿"),
    "rate-limited": (429, "超過額度"),
    "upgrade-required": (426, "需要更新 sampan（協定版本太舊）"),
    "superseded": (409, "有另一條長輪詢取代了這條"),
    "not-found": (404, "找不到"),
    "method-not-allowed": (405, "這個路徑不支援這個方法"),
    "person-pending": (403, "你的帳號還沒被管理者核准"),
    "machine-key-lost": (403, "這台機器的密鑰遺失，或 hub 網址已變（請確認網址是管理者給你的那個）；請管理者撤銷這台機器後重新登入"),
    "consent-required": (403, "要先閱讀並同意使用須知"),
    "consent-mismatch": (403, "同意的使用須知和 hub 目前的版本不同，請重新取得"),
    "notice-unavailable": (503, "hub 還沒有可用的使用須知，請通知管理者"),
    "channel-paused": (409, "頻道已暫停"),
    "channel-limit": (429, "超過頻道流量上限"),
}


class ProtoError(Exception):
    """A problem with a request or envelope; `code` is a key of ERRORS, `detail` an optional extra sentence, `extra`
    more fields for the answer's JSON (the notice a person has to agree to)."""

    def __init__(self, code, detail="", extra=None):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code, self.detail, self.extra = code, detail, extra or {}

    @property
    def status(self):
        return ERRORS[self.code][0]

    @property
    def message(self):
        text = ERRORS[self.code][1]
        return f"{text}（{self.detail}）" if self.detail else text


def user_agent(version):
    return f"{USER_AGENT_PREFIX}/{version} (proto {PROTO})"


# ---------- time ----------

def iso(when):
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(text):
    """A datetime (UTC) from an ISO-8601 string ending in Z or an offset; None for anything else."""
    if not isinstance(text, str) or not text:
        return None
    try:
        when = datetime.fromisoformat(text)
    except ValueError:
        return None
    try:
        return when.astimezone(timezone.utc) if when.tzinfo else None
    except (OverflowError, OSError):
        return None


BAD_CATEGORIES = ("Cc", "Cf", "Zl", "Zp")  # control, format (zero-width, bidi, BOM), line and paragraph separators
ALLOWED_CONTROL = ("\n", "\t")


def unsafe_char(text):
    """The first character of text that must never reach a terminal or a prompt (a description, e.g. "U+001B"), or None.
    An ESC (or \r, U+2028, a bidi mark…) in a message pasted into a session could end a bracketed paste early so the rest
    is typed as keys; only newline and tab are let through."""
    for ch in text or "":
        if ch not in ALLOWED_CONTROL and unicodedata.category(ch) in BAD_CATEGORIES:
            return f"U+{ord(ch):04X}"
    return None


def unsafe_name(text, *, strict=True):
    """Like unsafe_char, for what is a name (a machine, a person, the sender's own session name): newline and tab are no more
    allowed than an ESC, because the name is pasted on the first line of the message the session reads. strict (the default):
    no space other than U+0020 either (a no-break or ideographic space makes `a<ideographic space>b` look like two words to every
    output that splits on one). The hub passes strict=False only for a machine it registered before that rule."""
    for ch in text or "":
        cat = unicodedata.category(ch)
        if cat in BAD_CATEGORIES or (strict and cat == "Zs" and ch != " "):
            return f"U+{ord(ch):04X}"
    return None


BLANK_LETTERS = "\u034f\u115f\u1160\u17b4\u17b5\u2800\u3164\uffa0"  # letters and signs that draw nothing
VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+~-]{0,63}$")


def clean_version(value):
    """The version a client reported, as the hub keeps it: what a sampan version looks like (letters, digits, . _ + ~ -, at
    most 64 characters), anything else (a newline, an ESC, a space, a long text) becomes "" (shown as "-")."""
    return value if isinstance(value, str) and VERSION_RE.fullmatch(value) else ""


def printable(text):
    """text for a person's terminal: every character that could move the cursor, end a line, hide something or make a column
    ambiguous (control, format, line and paragraph separators, any space other than U+0020, unassigned and private-use
    characters, the common blank "filler" letters, variation selectors) as \\uXXXX, and a backslash as two (so what is shown
    as an escape is one), so a value the hub stored (a name, a version, an event's detail) cannot act on the terminal."""
    out = []
    for ch in str(text if text is not None else ""):
        cat = unicodedata.category(ch)
        if ch == "\\":
            out.append("\\\\")
        elif (cat in BAD_CATEGORIES or cat in ("Co", "Cn", "Cs") or (cat == "Zs" and ch != " ") or ch in BLANK_LETTERS
              or "\ufe00" <= ch <= "\ufe0f" or "\U000e0100" <= ch <= "\U000e01ef"):
            out.append(f"\\u{ord(ch):04x}" if ord(ch) <= 0xFFFF else f"\\U{ord(ch):08x}")
        else:
            out.append(ch)
    return "".join(out)


def clean_newlines(text):
    """CRLF and a lone CR become a newline (what a Windows editor sends); nothing else is touched."""
    return (text or "").replace("\r\n", "\n").replace("\r", "\n")


def new_id():
    return str(uuid.uuid4())


_ID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def is_id(text):
    return isinstance(text, str) and _ID_RE.fullmatch(text) is not None


# ---------- people: origin, machine secret, verification code, usage notice (both sides compute these the same way) ----------

CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # Crockford base32: no I, L, O or U
CODE_BITS = 80  # long enough that nobody can grind a key until its code matches another
NOTICE_MAX = 8 * 1024  # bytes of a usage notice
_HOST_BAD = re.compile(r"[\s\x00-\x20\x7f-\x9f/\\?#@%]")


def origin(url):
    """`scheme://host[:port]` of a hub URL, in one spelling: punycode and lower case, no trailing dot, no default port,
    no path, query or fragment. ValueError for anything that is not plainly one http(s) host."""
    if not isinstance(url, str) or any(unicodedata.category(c) in BAD_CATEGORIES or c.isspace() for c in url):
        raise ValueError("網址含空白或控制字元")
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or "@" in parts.netloc:
        raise ValueError("網址要是 http(s)://主機[:埠]，不能帶帳號")
    port = parts.port  # ValueError above 65535 or not a number
    host = parts.hostname or ""
    if port == 0 or not host:
        raise ValueError("網址的主機或埠不對")
    if parts.netloc.startswith("["):
        if _HOST_BAD.search(host):
            raise ValueError("網址的主機不對")
        host = f"[{host.lower()}]"
    else:
        host = host.rstrip(".")
        try:
            host = host.encode("idna").decode("ascii").lower()
        except UnicodeError:
            raise ValueError("網址的主機名稱不對") from None
        if not host or _HOST_BAD.search(host) or ":" in host:
            raise ValueError("網址的主機不對")
    default = 443 if scheme == "https" else 80
    return f"{scheme}://{host}" + (f":{port}" if port is not None and port != default else "")


def bound_key(secret, hub_url):
    """What a machine sends instead of its secret: bound to one hub origin, so another hub that collects it cannot use it."""
    return hmac.new(secret, b"sampan-hub\x00" + origin(hub_url).encode("ascii"), hashlib.sha256).hexdigest()


def commit_of(bound):
    """What the hub keeps of a machine's bound key (the one function every comparison uses)."""
    return hashlib.sha256(b"sampan-machine\x00" + str(bound).encode("utf-8")).hexdigest()


def mcode(hub_origin, machine_id, commit, notice, *, bits=CODE_BITS):
    """The verification code of a person's machine, computed by both sides from the origin each one knows: 16 characters
    in four groups. `notice` is the id of the usage notice the machine showed. `bits` is for the tests only."""
    data = "\x00".join(("sampan-mcode", hub_origin, machine_id, commit, notice or ""))
    value = int.from_bytes(hashlib.sha256(data.encode("utf-8")).digest(), "big") >> (256 - bits)
    chars = (bits + 4) // 5
    text = "".join(CODE_ALPHABET[(value >> (5 * i)) & 31] for i in reversed(range(chars)))
    return "-".join(text[i:i + 4] for i in range(0, len(text), 4))


def _typed_code(text):
    out = "".join(str(text or "").split()).replace("-", "").upper()
    return out.translate(str.maketrans("OIL", "011"))


def code_matches(given, correct):
    """All of the code, however it was typed (case, spaces, hyphens, O for 0, I or L for 1). Never a prefix."""
    return hmac.compare_digest(_typed_code(given).encode("utf-8"), _typed_code(correct).encode("utf-8"))


def load_notice(raw):
    """The text of a usage notice from its bytes: UTF-8, at most NOTICE_MAX, and nothing a terminal would show
    differently than it is written (so the hash of what a person saw is the hash of the file). ValueError says where."""
    if len(raw) > NOTICE_MAX:
        raise ValueError(f"須知超過 {NOTICE_MAX} 位元組")
    try:
        text = clean_newlines(raw.decode("utf-8"))
    except UnicodeDecodeError:
        raise ValueError("須知要是 UTF-8") from None
    if not text.strip():
        raise ValueError("須知是空的")
    for number, line in enumerate(text.split("\n"), 1):
        if printable(line) != line:
            bad = next(c for c in line if printable(c) != c)
            raise ValueError(f"須知第 {number} 行有不能用的字元 U+{ord(bad):04X}（tab、全形空白、反斜線、控制字元等）")
    return text


def notice_id(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def default_notice():
    """The notice a hub shows when the deployer gives none."""
    keep, wait = BODY_KEEP.days, EXPIRY_SELF.days
    return (
        "使用須知\n"
        "1. 這個 hub 的管理者在技術上讀得到所有訊息的明文。\n"
        f"2. 訊息本文送達後保留 {keep} 天；沒送達的 {wait} 天後過期並刪除本文。\n"
        "3. 稽核紀錄會記機器與人的名稱、核准與撤銷、帳號識別碼的簡寫；不記訊息本文與 token。\n"
        "4. 同意本須知是登記的前提；不同意就不能使用這個 hub。\n"
        "5. 須知改版時要重新同意。\n"
        "\n"
        "Terms of use\n"
        "1. The administrator of this hub can technically read every message in plain text.\n"
        f"2. The text of a message is kept {keep} days after delivery; an undelivered one expires after {wait} days.\n"
        "3. The audit trail records machine and person names, approvals and revocations, and a short form of the account id;\n"
        "   never message text or tokens.\n"
        "4. You have to agree to this notice to register; without agreeing you cannot use this hub.\n"
        "5. When the notice gets a new version you have to agree again.\n"
    )


# ---------- canonical form and signature ----------

def canonical(obj):
    """The bytes that are signed: keys sorted, no spaces, UTF-8 (not \\u escapes), so every implementation agrees."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def body_hash(body):
    return hashlib.sha256((body or "").encode("utf-8")).hexdigest()


def signed_core(env, sender_machine):
    """What the signature covers. The sender machine is the hub's stamp of who sent it, so a signature made for one
    machine does not verify as another's."""
    to = env.get("to") or {}
    return {
        "v": env.get("v"), "id": env.get("id"), "kind": env.get("kind"),
        "to": {"machine": to.get("machine"), "session": to.get("session")},
        "from_session": env.get("from_session") or "",
        "thread_id": env.get("thread_id"), "in_reply_to": env.get("in_reply_to"),
        "created": env.get("created"), "expires": env.get("expires"),
        "body_sha256": body_hash(env.get("body")),
        "status": env.get("status"), "reason": env.get("reason") or "", "phase": env.get("phase"),
        "ref": env.get("ref"), "sender_machine": sender_machine,
    }


def new_key():
    """A fresh owner key: 32 random bytes as base64url text (what goes into the key file)."""
    return base64.urlsafe_b64encode(uuid.uuid4().bytes + uuid.uuid4().bytes).decode("ascii").rstrip("=")


def decode_key(text):
    pad = "=" * (-len(text.strip()) % 4)
    return base64.urlsafe_b64decode(text.strip() + pad)


def sign(env, keys, kid, sender_machine):
    """Put `sig` on env (a copy): keys is {kid: key bytes}."""
    out = dict(env)
    mac = hmac.new(keys[kid], canonical(signed_core(out, sender_machine)), hashlib.sha256).digest()
    out["sig"] = {"kid": kid, "alg": "HMAC-SHA256", "mac": base64.urlsafe_b64encode(mac).decode("ascii").rstrip("=")}
    return out


def verify_reason(env, keys, sender_machine):
    """Why env's signature is not good for sender_machine under keys ({kid: key bytes}): "bad-signature" (missing, another
    algorithm, wrong), "unknown-kid" (signed with a key this machine does not have: the sender has a newer or another
    key file), or None when it is valid."""
    sig = env.get("sig")
    if not isinstance(sig, dict) or sig.get("alg") != "HMAC-SHA256":
        return "bad-signature"
    if sig.get("kid") not in keys:
        return "unknown-kid"
    mac = sig.get("mac")
    if not isinstance(mac, str):
        return "bad-signature"
    want = hmac.new(keys[sig["kid"]], canonical(signed_core(env, sender_machine)), hashlib.sha256).digest()
    try:
        got = base64.urlsafe_b64decode(mac + "=" * (-len(mac) % 4))
    except ValueError:
        return "bad-signature"
    return None if hmac.compare_digest(want, got) else "bad-signature"


def verify(env, keys, sender_machine):
    """True when env's signature is valid for sender_machine under one of keys ({kid: key bytes})."""
    return verify_reason(env, keys, sender_machine) is None


# ---------- the envelope ----------

CLIENT_FIELDS = ("v", "id", "kind", "to", "from_session", "thread_id", "in_reply_to", "created", "expires", "body",
                 "body_len", "status", "reason", "phase", "ref", "sig")  # what a client may send; anything else is dropped


def new_envelope(kind, to_machine, to_session, body, *, now, expires_in=EXPIRY_SELF, from_session="", thread_id=None,
                 in_reply_to=None, status=None, reason="", phase=None, ref=None, env_id=None):
    env = {
        "v": PROTO, "id": env_id or new_id(), "kind": kind, "to": {"machine": to_machine, "session": to_session},
        "from_session": from_session, "thread_id": thread_id, "in_reply_to": in_reply_to,
        "created": iso(now), "expires": iso(now + expires_in), "body": body, "body_len": len(body or ""),
    }
    if kind == "reply":
        env["status"], env["reason"] = status or "done", reason or ""
    if kind == "receipt":
        env["phase"], env["ref"] = phase, ref
    return env


def envelope_size(env):
    """Bytes of the envelope as it would be sent: what counts against the mailbox and the daily quota."""
    try:
        return len(json.dumps(env, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError):
        return MAX_ENVELOPE + 1


def is_channel(env):
    """Whether a client's envelope is addressed through a channel."""
    return isinstance(env, dict) and isinstance(env.get("to"), dict) and "channel" in env["to"]


def client_fields(env):
    """env with only the fields a client may set: its own `stamp` or `from` never reach the hub's logic."""
    fields = {k: env[k] for k in CLIENT_FIELDS if k in env}
    if is_channel(env):
        fields.pop("from_session", None)  # the hub puts the public name on; the local name never leaves the machine
        if "from_session_id" in env:
            fields["from_session_id"] = env["from_session_id"]
    return fields


def channel_name_ok(text):
    return isinstance(text, str) and CHANNEL_NAME_RE.fullmatch(text) is not None


def reason_code(text):
    return text if text in REASON_CODES else "other"


# what each fixed reason code says on a screen. Display only: what is sent and stored stays the code.
REASON_TEXT = {
    "not-running": "對方 session 沒在執行",
    "not-joined": "對方沒接上這個頻道",
    "permission-mode": "對方的權限模式不能接頻道",
    "expired": "已過期",
    "other": "其他原因",
    "unknown-target": "找不到這個目標",
    "channel-paused": "頻道已暫停",
    "channel-limit": "超過頻道流量上限",
    "identity-changed": "對方這個 session 的行程與對話都換了，要重新同意",
    "profile-changed": "對方這個 session 換了 profile，要重新同意",
    "reconsent": "本機頻道的同意畫面升級了，要重新同意",
    "paused": "已暫停",
    "identity-unsure": "還在確認這個 session 的身分，稍後再試",
}


def reason_text(reason):
    """A reason as people read it: a fixed code in Chinese; anything else (an older record that already says it in
    Chinese, or a code this version does not know) as it is."""
    return REASON_TEXT.get(reason, reason)


def parse_channel_target(text):
    """(handle, public session name or "") for `@handle` / `@handle/session`, else None."""
    if not isinstance(text, str) or not text.startswith("@"):
        return None
    person, slash, session = text[1:].partition("/")
    if not channel_name_ok(person) or (slash and not channel_name_ok(session)):
        return None
    return person, session


def quote(text):
    """Every line behind the quote mark, so nothing inside another person's text can pass for sampan's own lines."""
    return "\n".join(QUOTE + line for line in (text or "").split("\n"))


def new_channel_envelope(kind, channel, *, now, body="", person="", session="", from_session_id="", in_reply_to=None,
                         ref=None, status=None, reason="", phase=None, env_id=None):
    """A message goes to a person (and one of their public sessions, or "" for the primary one); a reply or receipt only
    names the channel and what it answers, and the hub knows where that came from. Never signed."""
    env = {"v": PROTO, "id": env_id or new_id(), "kind": kind, "to": {"channel": channel},
           "created": iso(now), "expires": iso(now + EXPIRY_PERSON), "body": body, "body_len": len(body or "")}
    if kind == "message":
        env["to"].update(person=person, session=session)
        env["from_session_id"] = from_session_id
    if kind == "reply":
        env.update(in_reply_to=in_reply_to, status=status or "done", reason=reason or "")
    if kind == "receipt":
        env.update(ref=ref, phase=phase, reason=reason or "")
    return env


def _check_channel_envelope(env, *, now, max_body):
    kind, to, body = env.get("kind"), env["to"], env.get("body")
    if kind not in KINDS:
        return ProtoError("bad-envelope", f"kind {kind!r}")
    if set(to) != ({"channel", "person", "session"} if kind == "message" else {"channel"}):
        return ProtoError("bad-envelope", "頻道信封的 to 不合規")
    if not channel_name_ok(to["channel"]):
        return ProtoError("bad-envelope", "頻道名稱不合規")
    if env.get("sig") is not None or env.get("thread_id") is not None:
        return ProtoError("bad-envelope", "頻道信封不簽章、沒有 thread")
    if kind == "receipt":
        if body not in (None, ""):
            return ProtoError("bad-envelope", "receipt 不帶 body")
    else:
        if not isinstance(body, str):
            return ProtoError("bad-envelope", "body 要是字串")
        if len(body) > max_body:
            return ProtoError("too-large", f"{len(body)} 字，上限 {max_body}")
        if bad := unsafe_char(body):
            return ProtoError("bad-envelope", f"含不能傳的控制字元 {bad}")
    if kind == "message":
        if not channel_name_ok(to["person"]) or not (to["session"] == "" or channel_name_ok(to["session"])):
            return ProtoError("bad-envelope", "收件人不合規")
        if not valid_machine_id(env.get("from_session_id")):
            return ProtoError("bad-envelope", "from_session_id 不合規")
        if not body.strip():
            return ProtoError("bad-envelope", "訊息是空的")
    else:
        if not is_id(env.get("in_reply_to") if kind == "reply" else env.get("ref")):
            return ProtoError("bad-envelope", "reply／receipt 要指向原信封")
        if env.get("reason") not in ("", None, *REASON_CODES):
            return ProtoError("bad-envelope", "reason 要是固定代碼")
    if kind == "reply" and env.get("status") not in REPLY_STATUS:
        return ProtoError("bad-envelope", "reply 要有 status")
    if kind == "receipt" and env.get("phase") != "sent":
        return ProtoError("bad-envelope", "client 只能送 phase=sent 的 receipt")
    if envelope_size(env) > MAX_ENVELOPE:
        return ProtoError("too-large", "整個信封太大")
    return _check_times(env, now=now, max_lifetime=EXPIRY_PERSON)


def _check_times(env, *, now, max_lifetime):
    created, expires = parse_time(env.get("created")), parse_time(env.get("expires"))
    if created is None or expires is None or expires <= created:
        return ProtoError("bad-envelope", "created／expires 不合規")
    if expires - created > max_lifetime:
        return ProtoError("bad-envelope", f"expires 比 created 晚超過 {max_lifetime.days} 天")
    if created - now > SKEW_REJECT:
        return ProtoError("clock-skew", "created 在未來太遠")
    if now - created > MAX_AGE:
        return ProtoError("too-old")
    if expires <= now:
        return ProtoError("expired")
    return None


def check_envelope(env, *, now, max_body=MAX_BODY, max_lifetime=EXPIRY_SELF):
    """The problem with a client's envelope as a ProtoError, or None. Time checks (too old, expired, skew) included."""
    if not isinstance(env, dict):
        return ProtoError("bad-envelope", "不是物件")
    if env.get("v") != PROTO:
        return ProtoError("upgrade-required", f"信封版本 {env.get('v')!r}")
    if not is_id(env.get("id")):
        return ProtoError("bad-envelope", "id 不是 uuid")
    if is_channel(env):
        return _check_channel_envelope(env, now=now, max_body=max_body)
    kind = env.get("kind")
    if kind not in KINDS:
        return ProtoError("bad-envelope", f"kind {kind!r}")
    to = env.get("to")
    if not isinstance(to, dict):
        return ProtoError("bad-envelope", "沒有 to")
    if "person" in to:
        return ProtoError("unsupported-target")
    if not all(isinstance(to.get(k), str) and to.get(k) for k in ("machine", "session")):
        return ProtoError("bad-envelope", "to 要有 machine 與 session")
    body = env.get("body")
    if kind in ("message", "reply"):
        if not isinstance(body, str):
            return ProtoError("bad-envelope", "body 要是字串")
        if len(body) > max_body:
            return ProtoError("too-large", f"{len(body)} 字，上限 {max_body}")
    elif body not in (None, ""):
        return ProtoError("bad-envelope", "receipt 不帶 body")
    if kind == "message" and not body.strip():
        return ProtoError("bad-envelope", "訊息是空的")
    if kind == "reply" and env.get("status") not in REPLY_STATUS:
        return ProtoError("bad-envelope", "reply 要有 status")
    if kind == "receipt" and env.get("phase") not in RECEIPT_PHASES:
        return ProtoError("bad-envelope", "receipt 要有 phase")
    if kind in ("reply", "receipt") and not is_id(env.get("in_reply_to") if kind == "reply" else env.get("ref")):
        return ProtoError("bad-envelope", "reply／receipt 要指向原信封")
    for field in ("thread_id", "in_reply_to", "reason", "status", "phase", "ref"):
        value = env.get(field)
        if value is not None and (not isinstance(value, str) or len(value) > MAX_FIELD):
            return ProtoError("bad-envelope", f"{field} 不合規")
    for text in (body, env.get("reason"), env.get("thread_id"), to["machine"], to["session"]):
        if isinstance(text, str) and (bad := unsafe_char(text)):
            return ProtoError("bad-envelope", f"含不能傳的控制字元 {bad}")
    for field in ("machine", "session"):
        if len(to[field]) > MAX_FIELD:
            return ProtoError("bad-envelope", f"to.{field} 太長")
    sig = env.get("sig")
    if sig is not None and (not isinstance(sig, dict) or len(sig) > 4
                            or not all(isinstance(k, str) and isinstance(v, str) and len(v) <= 100 for k, v in sig.items())):
        return ProtoError("bad-envelope", "sig 不合規")
    if envelope_size(env) > MAX_ENVELOPE:
        return ProtoError("too-large", "整個信封太大")
    fs = env.get("from_session", "")
    if not isinstance(fs, str) or len(fs) > MAX_FROM_SESSION or unsafe_name(fs, strict=False):  # a session's name may have been typed with any space
        return ProtoError("bad-envelope", "from_session 不合規")
    return _check_times(env, now=now, max_lifetime=max_lifetime)


# ---------- addressing ----------

NAME_MAX = 64


def valid_name(text, *, strict=True):
    """A machine or person name: not empty, no slash, no tilde (the hub's tombstones for revoked machines use one, so
    nobody can register a name that is one), no control characters, at most NAME_MAX characters. strict=False (only for
    finding a name that exists, or one registered before 0.31.2) lets a space other than U+0020 through."""
    return (isinstance(text, str) and 0 < len(text.strip()) <= NAME_MAX and text == text.strip()
            and "/" not in text and "~" not in text and unsafe_name(text, strict=strict) is None)


def valid_machine_id(text):
    """A machine id: 1 to 64 characters, no tilde (see valid_name), nothing unsafe in a name."""
    return isinstance(text, str) and 0 < len(text) <= 64 and "~" not in text and unsafe_name(text) is None


def parse_target(text):
    """("device", machine, session) for `machine/session`, ("person", name) for `@name`, None for anything else (a plain
    word is the caller's business: a local session first, then a person)."""
    if not isinstance(text, str):
        return None
    text = text.strip()
    if text.startswith("@"):
        name = text[1:]
        return ("person", name) if valid_name(name, strict=False) else None
    if "/" in text:
        machine, _, session = text.partition("/")
        if valid_name(machine, strict=False) and session and session == session.strip() and not any(ord(c) < 32 for c in session):
            return ("device", machine, session)
    return None


def resolve_target(text, local_names, person_names=()):
    """What `text` addresses: ("local", name), ("device", machine, session), ("person", name) or None. A `/` is always a
    remote machine; `@name` is always a person; a plain word is a local session first, then a person (local wins)."""
    parsed = parse_target(text)
    if parsed is not None:
        return parsed
    if "/" in (text or "") or (text or "").startswith("@"):
        return None
    word = (text or "").strip()
    if word in local_names:
        return ("local", word)
    if word in person_names:
        return ("person", word)
    return None


def expires_for(owner_is_self, now):
    return now + (EXPIRY_SELF if owner_is_self else EXPIRY_PERSON)
