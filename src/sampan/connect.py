"""`sampan connect`: this machine's side of the hub. The core is plain functions over a transport, a clock and a set of
hooks, so it runs (and is tested with faults) without sockets; the HTTP transport and the daemon loop are added on top.

What it does, in one pass (tick): say hello (registers the machine, refreshes what it publishes), send what the outbox holds,
take what the hub has for this machine. Everything is at least once: an envelope is sent until the hub accepts it (the hub
answers a repeat with the same answer), and taken until it is acked (a repeat is recognised by id and not applied twice).
"""
import os
import stat
from dataclasses import dataclass
from typing import Callable

from . import hubproto as hp

TRANSIENT = ("mailbox-full", "rate-limited", "pending-approval", "superseded", "unauthorized")  # try again later
SLOW = ("mailbox-full", "rate-limited")  # and not too soon
HUB_PHASES = ("taken", "rejected", "expired")  # receipts the hub may send without an owner signature
SLOW_FLOOR = 30
HELLO_EVERY = 60  # seconds between two hellos (they carry what the machine publishes and its busy/idle)
BINDINGS_HEARD = "bindings_heard"  # the BINDINGS_CHANGED value the channel list we hold was asked after
BINDINGS_CHANGED = "bindings_changed"  # remote.db state: set by `sampan channel join / leave`, so the hub hears at once
KEY_FILE = "owner.key"
KEY_KID = "k1"
HALT_TEXT = {"consent-required": "使用須知要重新同意：sampan connect consent", "login-required": "要重新登入：sampan connect login",
             "config-mismatch": "設定與登入不一致：sampan connect logout 後重新 login"}


class TransportError(Exception):
    """The hub could not be reached or answered with a server error: try again later."""


class Rejected(Exception):
    """Raised by a hook for an envelope that can never be applied here (the session is gone): it is acked as rejected."""


@dataclass
class Hooks:
    """What the core needs from the rest of sampan. The two that change dispatches must be idempotent by envelope id: a crash
    between applying and recording the id makes the envelope come again."""
    deliver_local: Callable  # (env) -> local message id; the target session gets it like any message
    apply_receipt: Callable  # (env): a receipt (taken, sent, rejected, expired) for a message this machine sent
    apply_reply: Callable  # (env): the answer to a message this machine sent
    accepted: Callable = lambda dispatch_id, env_id, resp: None  # the hub took an outbox envelope
    failed: Callable = lambda dispatch_id, env_id, code, message: None  # an outbox envelope can never be sent
    published_status: Callable = lambda: []  # () -> [{session, alias, status}] of what is published right now
    # channels
    bindings: Callable = lambda: []  # () -> [{channel, session_id, public, primary, status}] of the sessions that joined
    directory: Callable = lambda channels, handle: None  # the hub's channel list, with the name it knows us by
    revoked: Callable = lambda: None  # the hub refuses this machine for good
    may_send: Callable = lambda env: None  # (a channel envelope in the outbox) -> why it must not leave (a code), or None
    log: Callable = lambda line: None


def load_keys(path):
    """{kid: key bytes} from the owner key file: one `kid:base64url` per line (a bare line is kid k1). Empty when the file
    is missing or unreadable (nothing can be signed or verified then)."""
    keys = {}
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return keys
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        kid, _, raw = line.partition(":") if ":" in line else (KEY_KID, "", line)
        try:
            keys[kid.strip()] = hp.decode_key(raw)
        except ValueError:
            continue
    return {k: v for k, v in keys.items() if len(v) >= 16}


def write_key(path, key_text=None, kid=KEY_KID, created=None):
    """Create the owner key file (0600) with a fresh key; the text to copy to the owner's other machines is returned.
    `created` (a date) is written as a `# created=` line above the key, so the key's age can be watched. Refuses to
    overwrite an existing file."""
    key_text = key_text or hp.new_key()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        if created is not None:
            fh.write(f"# created={created.isoformat()}\n")
        fh.write(f"{kid}:{key_text}\n")
    return f"{kid}:{key_text}"


def file_problem(path):
    """Why a secret file is not private enough (it should be a regular file only its owner can read), or None."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return f"{path} 不是一般檔案"
    if st.st_mode & 0o077:
        return f"{path} 的權限是 {st.st_mode & 0o777:o}，別人讀得到（要 600）"
    return None


REFUSED_401 = "refused_401_since"  # remote.db state: since when the hub answers 401 to this machine (reachable, but refusing)


class Connector:
    STATES = ("unknown", "pending", "active", "revoked", "unsupported", "person-pending", "consent-required", "login-required",
              "config-mismatch", "key-lost")
    HALTED = ("consent-required", "login-required", "config-mismatch")  # nothing is asked again until a person acts

    def __init__(self, store, transport, hooks, *, machine_id, machine_name, version, keys, kid=KEY_KID, clock, key_path=None,
                 local_code=None, commit=None):
        self.store, self.transport, self.hooks = store, transport, hooks
        self.machine_id, self.machine_name, self.version = machine_id, machine_name, version
        self.keys, self.kid, self.clock = keys, kid, clock
        self._bindings_seen = store.get(BINDINGS_CHANGED, "")
        self._bindings_said = ""  # what BINDINGS_CHANGED was when the last hello was put together
        self.key_path, self._use_cache, self._key_problem = key_path, {}, None
        self._key_sig = self._key_file_sig()
        self.state = store.get("machine_state", "unknown")  # one of STATES
        if self.state in self.HALTED:
            self.state = "unknown"  # a restart asks once more
        self.commit = commit  # () -> the commit of this machine's key for the hub (signed-in machines only)
        self.local_code = local_code  # a signed-in machine computes its own verification code; None: the hub's is shown
        self._suspects = set()  # envelopes of another owner, waiting for one more hello before they are refused
        self.code = store.get("verification_code", "")
        self._last_hello = None
        self._last_refusal = ""
        self._last_ok_written = None

    def use_transport(self, transport):
        """New credentials (the file changed): talk through `transport` from now on and ask the hub again who this machine is."""
        self.transport = transport
        self._last_hello = None
        self._last_refusal = ""
        self.state = "unknown"
        self.store.put("machine_state", "unknown")
        self.store.put("owner", "")
        self.store.put("handle", "")  # who we are in channels is asked again
        self.store.put("channels", {})
        self.hooks.log("憑證檔變了：用新的憑證重新連 hub")

    def _ok(self):
        """A pass that reached the hub and got an answer: when (at most every 30 s) and the end of an outage."""
        now = self.clock()
        if self._last_ok_written is None or (now - self._last_ok_written).total_seconds() >= 30:
            self.store.put("last_ok", hp.iso(now))
            self._last_ok_written = now
        if self.store.get("down_since"):
            self.store.put("down_since", "")
        if self.store.get(REFUSED_401):
            self.store.put(REFUSED_401, "")

    def _refused_401(self):
        """The hub answered and refused who this machine is (401): it is reachable (no down_since), but nothing counts as a
        good pass (no last_ok). The first refusal's time is kept until a pass gets through."""
        if self.store.get("down_since"):
            self.store.put("down_since", "")
        if not self.store.get(REFUSED_401):
            self.store.put(REFUSED_401, hp.iso(self.clock()))

    def _down(self):
        if not self.store.get("down_since"):
            self.store.put("down_since", hp.iso(self.clock()))

    # ---------- signing ----------

    def _key_file_sig(self):
        """What identifies the key file as it is now: when, which file, how big, and its mode (a chmod must count as a change)."""
        try:
            st = os.stat(self.key_path) if self.key_path else None
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_ino, st.st_size, st.st_mode) if st else None

    def reload_keys(self):
        """Read the owner key file again when it changed (a key was added, retired or copied here by hand), so a running
        daemon signs and verifies with the file as it is now. A file that is gone, too open or has no good key is not used and
        is looked at again on the next pass (a change only counts as seen once it was loaded); the keys already loaded stay
        meanwhile, so a mistake in the file cannot stop the daemon."""
        sig = self._key_file_sig()
        if self.key_path is None or sig is None or sig == self._key_sig:
            return
        if (problem := file_problem(self.key_path)):
            if sig != self._key_problem:  # said once per state of the file, not on every pass
                self._key_problem = sig
                self.hooks.log(f"owner key 檔不能用，繼續用已讀進來的金鑰：{problem}")
            return
        keys = load_keys(self.key_path)
        if not keys:
            return
        self._key_sig = sig
        self._key_problem = None
        self.keys = keys
        if self.kid not in keys:
            self.kid = KEY_KID if KEY_KID in keys else sorted(keys)[0]
        self.hooks.log("owner key 檔變了：已重新讀取（" + "、".join(sorted(keys)) + "）")

    def _sign_kid(self):
        """The kid to sign with: the one `connect keys use` chose (kept in remote.db) while the file still has it."""
        from . import keyring
        chosen = self.store.get(keyring.SIGN_KEY)
        return chosen if chosen in self.keys else self.kid

    def sign(self, env):
        """The envelope with this machine's signature (the owner key); a machine without a key cannot send."""
        from . import keyring
        kid = self._sign_kid()
        if kid not in self.keys:
            raise Rejected("沒有 owner key（~/.config/sampan/hub/owner.key），不能簽章")
        keyring.note_use(self.store, kid, "signed", self.clock(), self._use_cache)
        return hp.sign(env, self.keys, kid, self.machine_id)

    # ---------- hello ----------

    def hello(self):
        """Register or refresh this machine at the hub. The state it comes back with decides what else happens."""
        self._bindings_said = self.store.get(BINDINGS_CHANGED, "")  # before the bindings are read
        payload = {"machine_id": self.machine_id, "name": self.machine_name, "version": self.version,
                   "proto_min": hp.PROTO_MIN, "proto_max": hp.PROTO, "published": self.hooks.published_status(),
                   "features": [hp.CHANNEL_FEATURE], "bindings": self.hooks.bindings(),
                   "client_time": hp.iso(self.clock())}  # lets the hub see how far this clock is from its own
        if self.commit and (commit := self.commit()):  # a signed-in machine: the hub can answer machine-key-lost, not just 401
            payload["commit"] = commit
        try:
            resp = self.transport.hello(payload)
        except hp.ProtoError as e:
            self._refused_as(e.code)
            line = f"hello 被拒：{e.message}"
            if line != self._last_refusal:  # the same refusal every retry is one line, not one per retry
                self.hooks.log(line)
                self._last_refusal = line
            raise
        self._last_refusal = ""
        server_time = hp.parse_time(resp.get("server_time")) if isinstance(resp.get("server_time"), str) else None
        if server_time is not None:
            self.store.put("clock_skew_s", str(int((self.clock() - server_time).total_seconds())))
        if resp.get("proto_min", 1) > hp.PROTO or resp.get("proto", hp.PROTO) < hp.PROTO_MIN:
            self._set_state("unsupported")
            self.hooks.log("hub 的協定版本和這個 sampan 不相容，需要更新其中一邊")
            raise hp.ProtoError("upgrade-required", "hub 的協定版本不相容")
        if not resp.get("require_sig", True):
            self.hooks.log("hub 說不用簽章：忽略（簽章不能被降級）")
        mine = self.local_code() if self.local_code else None  # a signed-in machine's own code; the hub's word is not shown for it
        self.code = mine if mine is not None else resp.get("code", "")
        self.store.put("verification_code", self.code)
        if resp.get("state") == "active":  # on every active hello: approval changes the owner; an older hub sends none
            self.store.put("owner", str(resp.get("owner") or ""))
            handle = resp.get("handle")
            self.store.put("handle", handle if hp.channel_name_ok(handle) else "")
        self._set_state(resp.get("state", "pending"))
        self._last_hello = self.clock()
        return resp

    def _set_state(self, state):
        if state not in self.STATES:  # what the hub says is printed and stored: only the known words
            state = "unknown"
        if state != self.state:
            self.hooks.log(f"機器狀態：{self.state} → {state}")
            if state == "revoked":
                self.hooks.revoked()
        self.state = state
        self.store.put("machine_state", state)

    def _refused_as(self, code):
        state = {"revoked": "revoked", "upgrade-required": "unsupported", "consent-required": "consent-required",
                 "consent-mismatch": "consent-required", "machine-key-lost": "key-lost", "person-pending": "person-pending"}.get(code)
        if state:
            if state == "consent-required" and self.state != state:
                self.hooks.log("使用須知要重新同意：執行 sampan connect consent")
            self._set_state(state)

    def hello_now(self):
        """The next pass sends a hello whatever its time (the bindings' state may have changed: a reloaded config)."""
        self._last_hello = None

    def hello_due(self):
        changed = self.store.get(BINDINGS_CHANGED, "")
        if changed != self._bindings_seen:
            self._bindings_seen = changed
            self._last_hello = None
        return self._last_hello is None or (self.clock() - self._last_hello).total_seconds() >= HELLO_EVERY

    # ---------- outbox ----------

    def send_outbox(self):
        """Send what is due. Stops at the first network failure (everything after it would fail the same way)."""
        sent = failed = retried = 0
        now = self.clock()
        for row in self.store.outbox_due():
            env, env_id, did = row["envelope"], row["id"], row["dispatch_id"]
            expires = hp.parse_time(env.get("expires"))
            if expires is not None and now >= expires:
                self.store.outbox_failed(env_id, "expired")
                self.hooks.failed(did, env_id, "expired", "對方一直沒上線，已過期")
                failed += 1
                continue
            if hp.is_channel(env) and (code := self.hooks.may_send(env)):
                self.store.outbox_failed(env_id, code)
                self.hooks.failed(did, env_id, code, code)
                failed += 1
                continue
            try:
                resp = self.transport.send(env)
            except TransportError as e:
                self.store.outbox_retry(env_id, f"hub 連不上：{e}")
                retried += 1
                break
            except hp.ProtoError as e:
                if e.code in TRANSIENT:
                    self.store.outbox_retry(env_id, e.message, floor=SLOW_FLOOR if e.code in SLOW else 0)
                    retried += 1
                    if e.code in ("pending-approval", "unauthorized"):
                        break
                    continue
                if e.code in ("revoked", "consent-required", "person-pending"):  # this machine, not the envelope: keep it
                    self._refused_as(e.code)
                    self.store.outbox_retry(env_id, e.message, floor=SLOW_FLOOR)
                    retried += 1
                    break
                self.store.outbox_failed(env_id, e.message)
                self.hooks.failed(did, env_id, e.code, e.message)
                failed += 1
                continue
            self.store.outbox_sent(env_id)
            self.hooks.accepted(did, env_id, resp)
            sent += 1
        return {"sent": sent, "failed": failed, "retried": retried}

    # ---------- inbound ----------

    def _check_inbound(self, env):
        """None when env may be applied, else the reason (a short code) it is refused."""
        if not isinstance(env, dict) or env.get("v") != hp.PROTO or not hp.is_id(env.get("id")):
            return "bad-envelope"
        stamp = env.get("stamp") or {}
        if (env.get("to") or {}).get("machine") != self.machine_id:
            return "wrong-machine"
        if "channel" in env:
            return self._check_channel(env)
        now = self.clock()
        created, expires = hp.parse_time(env.get("created")), hp.parse_time(env.get("expires"))
        if created is None or expires is None:
            return "bad-envelope"
        if now >= expires:
            return "expired"
        if now - created > hp.MAX_AGE:
            return "too-old"
        if created - now > hp.SKEW_REJECT:
            return "clock-skew"  # from the future: it could be replayed once the ids it was taken under are forgotten
        if expires - created > hp.EXPIRY_SELF:
            return "bad-envelope"
        for text in (env.get("body"), env.get("reason")):
            if isinstance(text, str) and hp.unsafe_char(text):
                return "unsafe-characters"  # never reaches a session: an ESC could end a bracketed paste early
        for text in (env.get("from_session"), stamp.get("sender_machine_name"), stamp.get("sender_sub")):
            if isinstance(text, str) and hp.unsafe_name(text, strict=False):
                return "unsafe-characters"  # names are pasted on the first line of a message: no newline either
        if env.get("kind") == "receipt" and stamp.get("hub") and not env.get("sig"):
            # the hub's own receipt: it says it itself, no owner signature; but only these phases, about a real envelope.
            # `sent` (pasted into the session) is the other machine's word and needs the owner signature.
            return None if env.get("phase") in HUB_PHASES and hp.is_id(env.get("ref")) else "bad-envelope"
        if env.get("kind") not in hp.KINDS or not stamp.get("sender_machine"):
            return "bad-envelope"
        owner = self.store.get("owner", "")
        if owner and stamp.get("owner") != owner:  # a guard, not the boundary: the hub stamps it
            return "owner-mismatch"
        reason = hp.verify_reason(env, self.keys, stamp["sender_machine"])  # None, "unknown-kid" or "bad-signature"
        if reason is None:
            from . import keyring
            keyring.note_use(self.store, env["sig"]["kid"], "verified", now, self._use_cache)  # retiring a key checks this
        return reason

    def _check_channel(self, env):
        """A channel envelope: unsigned (people share no key), so it is believed only as far as the channel path goes. It
        can make a message for a session that joined here, or answer one this machine sent; nothing else. None, or a code."""
        source, stamp = env.get("from"), env.get("stamp")
        if not isinstance(source, dict) or not isinstance(stamp, dict) or env.get("kind") not in hp.KINDS:
            return "other"
        if not hp.channel_name_ok(env.get("channel")) or not hp.channel_name_ok(source.get("person")):
            return "other"
        if not (source.get("session") == "" or hp.channel_name_ok(source.get("session"))):
            return "other"
        if source["person"] == self.store.get("handle", ""):
            return "other"  # one's own devices only ever use the signed way
        if not self.store.get("handle", ""):
            return "other"
        now = self.clock()
        created, expires = hp.parse_time(env.get("created")), hp.parse_time(env.get("expires"))
        if created is None or expires is None or expires - created > hp.EXPIRY_PERSON or created - now > hp.SKEW_REJECT:
            return "other"
        if now >= expires:
            return "expired"
        body = env.get("body")
        if body is not None and (not isinstance(body, str) or len(body) > hp.MAX_BODY or hp.unsafe_char(body)):
            return "other"
        if env["kind"] == "message" and (not source["session"] or not (body or "").strip()):
            return "other"
        if env["kind"] == "receipt" and (env.get("phase") not in (HUB_PHASES if stamp.get("hub") else ("sent",))
                                         or not hp.is_id(env.get("ref"))):
            return "other"
        if env["kind"] == "reply" and (stamp.get("hub") or env.get("status") not in hp.REPLY_STATUS
                                       or not hp.is_id(env.get("in_reply_to"))):
            return "other"
        return None

    def pull(self, wait=0):
        """Take what the hub has for this machine and apply it. Returns counts. An envelope whose hook raises is left
        unacked (the hub hands it out again), never applied half."""
        items = self.transport.poll(wait)
        taken, rejected, repeats, errors = [], [], 0, 0
        for env in items:
            env_id = env.get("id") if isinstance(env, dict) else None
            if not hp.is_id(env_id):
                continue
            if self.store.seen(env_id) is not None:
                taken.append(env_id)  # already applied, the ack was lost
                repeats += 1
                continue
            problem = self._check_inbound(env)
            if problem == "owner-mismatch" and env_id not in self._suspects:
                self._suspects.add(env_id)  # our owner may be what is out of date: ask the hub, then judge
                self._last_hello = None
                continue
            if problem is not None:
                self.hooks.log(f"拒收信封 {env_id[:8]}：{problem}")
                if "channel" in env:  # another person reads this: only the fixed codes, never our own words
                    problem = hp.reason_code(problem)
                rejected.append((env_id, problem))
                continue
            try:
                local = self._apply(env)
                self.store.seen_add(env_id, local or "")  # applied, then recorded: a crash in between replays the id
            except Rejected as e:
                rejected.append((env_id, hp.reason_code(str(e)) if "channel" in env else str(e)[:100]))
                self.hooks.log(f"拒收信封 {env_id[:8]}：{e}")
                continue
            except Exception as e:  # noqa: BLE001  not acked: the hub hands it out again, and applying is idempotent by id
                errors += 1
                self.hooks.log(f"處理信封 {env_id[:8]} 失敗，稍後會再送：{type(e).__name__}: {e}")
                continue
            taken.append(env_id)
        if taken:
            self.transport.ack(taken, "taken")
        by_reason = {}
        for env_id, reason in rejected:
            by_reason.setdefault(reason, []).append(env_id)
        for reason, ids in by_reason.items():
            self.transport.ack(ids, "rejected", reason)
        return {"taken": len(taken) - repeats, "repeats": repeats, "rejected": len(rejected), "errors": errors}

    def _apply(self, env):
        kind = env["kind"]
        if kind == "message":
            return self.hooks.deliver_local(env)
        if kind == "reply":
            self.hooks.apply_reply(env)
        else:
            self.hooks.apply_receipt(env)
        return ""

    # ---------- one pass ----------

    def tick(self, wait=0):
        """hello (when due), send, take. Nothing is sent or taken until the hub says this machine is approved.
        A pass that got any answer from the hub (a refusal too) counts as reachable; only a network failure is "down"."""
        out = {"state": self.state}
        self.reload_keys()
        if self._halted(out):
            return out
        if self.hello_due() or self.state != "active":
            try:
                self.hello()
            except hp.ProtoError as e:
                self._refused_401() if e.code == "unauthorized" else self._ok()
                out["state"], out["error"] = self.state, e.message
                return out
            except TransportError as e:
                if self._halted(out):
                    return out
                self._down()
                out["error"] = f"hub 連不上：{e}"
                return out
            self._ok()
            out["state"] = self.state
            if self.state == "active":
                self._refresh_peers(out)
        if self.state != "active":
            return out
        try:
            out["send"] = self.send_outbox()
            out["pull"] = self.pull(wait)
            self._ok()
        except TransportError as e:
            if self._halted(out):
                return out
            self._down()
            out["error"] = f"hub 連不上：{e}"
        except hp.ProtoError as e:
            if e.code != "unauthorized":
                self._ok()
            elif self.commit and self.commit():
                self._ok()  # a signed-in machine the hub no longer knows: a legitimate new hello is next, it says why (a 401 there is recorded)
                self._last_hello = None
            else:
                self._refused_401()  # credentials.toml: there is no new hello to explain it, this is the hub's refusal
            self._refused_as(e.code)
            out["error"] = e.message
        return out

    def _halted(self, out):
        """Whether a person has to act before anything is sent (the sign-in says so, or the hub asked for consent)."""
        token = getattr(self.transport, "token", None)
        state = getattr(token, "halted", None)
        if state:
            self._set_state(state)
        if self.state not in self.HALTED:
            return False
        out["state"], out["error"] = self.state, HALT_TEXT[self.state]
        return True

    def _refresh_peers(self, out):
        """The owner's other machines and what they publish, kept for `machine/session` addressing, and the channels (with
        each hello)."""
        try:
            data = self.transport.directory()
            self.store.peers_set(data.get("peers") or [])
            if isinstance(data.get("channels"), list):  # a hub from before channels sends none: keep what we have
                self.hooks.directory(data["channels"], self.store.get("handle", ""))
                self.store.put(BINDINGS_HEARD, self._bindings_said)
        except (TransportError, hp.ProtoError) as e:
            out["peers_error"] = str(e)

    def maintenance(self):
        """Forget what is old: the ids taken (16 days), finished outbox rows."""
        return {"seen": self.store.seen_purge(), "outbox": self.store.outbox_purge()}
