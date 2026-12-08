"""The hub's behaviour: machines, envelopes, delivery, expiry, quotas. No HTTP, no token checking: callers hand in a
Principal (who the token says is calling) and get dicts or a hubproto.ProtoError back.

State of an envelope: queued → (handed out) → taken, or expired / rejected / cancelled. Handing out is at least once: an
envelope that was handed out and not acked within VISIBILITY_TIMEOUT is handed out again; the receiver tells repeats apart
by id. The text is dropped when the envelope expires (at once) or BODY_KEEP after it was taken.
"""
import hashlib
import hmac
import json
import os
import sqlite3
import threading
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from .. import hubproto as hp
from . import schema
from .atomic import atomic
from .auditlog import AuditFile, clean
from .channels import ChannelMixin
from .people import PeopleMixin

AUTH_FAILED_WINDOW = 60  # seconds: at most one auth-failed line per window (the rest are counted)
REFUSED_WINDOW = 300  # seconds: a refused hello (too old, name taken) gets one line per client per window
SUPERSEDED_WINDOW = 600  # seconds: at most one poll-superseded line per machine per window
SUB_MISMATCH_WINDOW = 3600  # seconds: at most one line per machine client whose subject changed
SEEN_EVERY = timedelta(seconds=30)  # last_seen is written this often at most (OFFLINE_AFTER is minutes)
WATCHED = ("auth-failed", "auth-failed-count", "poll-superseded", "poll-superseded-count", "hello-refused", "name-taken",
           "machine-revoked", "machine-reregistered", "sub-mismatch", "sub-mismatch-count", "sub-is-person", "sub-is-person-count",
           "code-mismatch", "code-mismatch-count", "machine-key-lost", "machine-key-lost-count", "limit", "limit-count")
LIVE = ("queued", "delivered")  # envelope states that still wait for the target
VACUUM_EVERY_DAYS = 1


def utcnow():
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class Principal:
    """Who is calling. A machine client (`kind` client): the OAuth client, one per machine, and its subject. A signed-in
    person (`kind` person): the subject, plus the machine id and machine key their request carries in headers; the hub
    derives `client_id` (the key of the machine's row) itself."""
    client_id: str
    sub: str = ""
    kind: str = "client"
    label: str = ""
    machine_id: str = ""
    machine_key: str = ""


@dataclass
class Limits:
    mailbox_cap: int = hp.DEFAULT_MAILBOX_CAP
    mailbox_bytes: int = hp.DEFAULT_MAILBOX_BYTES
    daily_messages: int = hp.DEFAULT_DAILY_MESSAGES
    daily_bytes: int = hp.DEFAULT_DAILY_BYTES
    visibility_timeout: int = hp.VISIBILITY_TIMEOUT
    max_pending: int = 20  # machines waiting for approval at once: a client the identity provider accepts cannot fill the table
    max_pending_people: int = 5
    max_pending_per_person: int = 3
    owner_machines: int = 8  # active and pending machines of one owner
    owner_factor: int = 4  # an owner's daily total is this many machines' worth
    owner_mailbox_bytes: int = 5_000_000


class HubCore(PeopleMixin, ChannelMixin):
    def __init__(self, path, *, clock=utcnow, limits=None, readonly=False, compat=False):
        """compat: also open a version 2 database for writing, for revoking only (self.version says which it is)."""
        self.path, self.clock, self.limits = str(path), clock, limits or Limits()
        self.readonly, self.version, self.compat = readonly, schema.SCHEMA_VERSION, compat
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._pollers = {}  # machine id → the poll that is waiting for it (a newer one replaces it)
        self._auth_lock, self._auth_start, self._auth_held = threading.Lock(), None, 0  # see note_auth_failed
        self._unfiled = []  # audit lines of the open transaction, see _commit
        self._bursts = {}  # key → [window start (monotonic), events held back since the last line]
        self.audit_file = AuditFile(os.path.join(os.path.dirname(os.path.abspath(self.path)), "audit.log"))
        self._open()

    # ---------- storage ----------

    def _open(self):
        """Create or open the database. An older database is never migrated here (that is `hub serve`'s job, through
        schema.upgrade): OldSchema, except read only, where it is read as it is."""
        if self.readonly:
            self.db = sqlite3.connect(f"file:{quote(self.path)}?mode=ro", uri=True, check_same_thread=False, timeout=5.0)
            self.db.row_factory = sqlite3.Row
            self.version = self.db.execute("PRAGMA user_version").fetchone()[0]
            return
        fresh = not os.path.exists(self.path)
        old = os.umask(0o077)  # the db, its -wal and -shm are owner only
        try:
            self.db = sqlite3.connect(self.path, check_same_thread=False, timeout=5.0)
        finally:
            os.umask(old)
        self.db.row_factory = sqlite3.Row
        found = 0 if fresh else self.db.execute("PRAGMA user_version").fetchone()[0]
        if found in (1, 2) and not (found == 2 and self.compat):
            self.db.close()
            raise schema.OldSchema(f"資料庫還是 v{found}：請重啟 hub 以完成遷移")
        if found > schema.SCHEMA_VERSION:
            self.db.close()
            raise schema.UpgradeError(f"資料庫是版本 {found}，比這個 sampan 新；請升級 sampan")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA secure_delete=ON")
        self.db.execute("PRAGMA foreign_keys=ON")
        if found == 0:
            schema.create(self.db)
        else:
            self.version = found
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def _derive(self, purpose, value):
        """Everything derived from a subject is keyed with the hub's own secret, one purpose each, so a short form in the
        audit trail says nothing about a verification code."""
        secret = bytes.fromhex(self.meta("hub_secret"))
        return hmac.new(secret, f"{purpose}\x00{value}".encode("utf-8"), hashlib.sha256).hexdigest()

    def close(self):
        with self._lock:
            self.db.close()

    def _now(self):
        return self.clock()

    def _t(self, when=None):
        return hp.iso(when or self._now())

    def meta(self, key, default=None):
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def set_meta(self, key, value):
        with self._lock:
            self.db.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                            (key, str(value)))
            self._commit()

    @property
    def min_client_proto(self):
        return int(self.meta("min_client_proto", hp.PROTO_MIN))

    def _commit(self):
        """Commit, and only then copy the audit lines of what was committed to audit.log."""
        try:
            self.db.commit()
        except BaseException:
            self._rollback()  # nothing of it may be committed, or filed, by whoever commits next
            raise
        lines, self._unfiled = self._unfiled, []
        for line in lines:
            self.audit_file.append(*line)

    def _rollback(self):
        self.db.rollback()
        self._unfiled = []

    def audit(self, actor, action, subject="", detail=""):
        """One line in the audit trail (the table, and the same line in audit.log). Never the text of a message, a token or a
        secret: what is passed in is cleaned (credentials masked, control characters and newlines gone, 200 characters).
        The caller commits."""
        actor, action, subject, detail = (clean(x) for x in (actor, action, subject, detail))
        at = self._t()
        self.db.execute("INSERT INTO audit(at,actor,action,subject,detail) VALUES(?,?,?,?,?)", (at, actor, action, subject, detail))
        self._unfiled.append((at, actor, action, subject, detail))

    def burst(self, key, window, actor, action, subject="", detail=""):
        """An event that can come in floods (failed logins, a poll replaced again and again): the first one in a window
        gets its line; the others are only counted, and `tick` writes one line `<action>-count` with how many came after.
        Needs the lock; commits."""
        now = time.monotonic()
        entry = self._bursts.get(key)
        if entry is not None and now - entry[0] < window:
            entry[1] += 1
            return
        self._flush_burst(key, entry, actor, action, subject, window)
        self._bursts[key] = [now, 0, actor, action, subject, window]
        self.audit(actor, action, subject, detail)
        self._commit()

    def _flush_burst(self, key, entry, actor, action, subject, window):
        if entry is not None and entry[1]:
            self.audit(entry[2], entry[3] + "-count", entry[4], f"{entry[1]} more within {int(entry[5])} s")
            self._commit()

    def flush_bursts(self):
        now = time.monotonic()
        for key, entry in list(self._bursts.items()):
            if now - entry[0] >= entry[5]:
                self._flush_burst(key, entry, entry[2], entry[3], entry[4], entry[5])
                del self._bursts[key]

    def note_auth_failed(self):
        """A request whose token did not verify. Nothing about who (a token that did not verify names nobody), so one
        global burst: the first failure of each minute gets a line, the rest are counted. The count has its own small lock:
        a flood of bad tokens must not queue up on the lock every real request needs."""
        now = time.monotonic()
        with self._auth_lock:
            if self._auth_start is not None and now - self._auth_start < AUTH_FAILED_WINDOW:
                self._auth_held += 1
                return
            held, self._auth_held, self._auth_start = self._auth_held, 0, now
        with self._lock:  # the first of a window: its line, and the count the last window held back
            if held:
                self.audit("-", "auth-failed-count", "", f"{held} more within {AUTH_FAILED_WINDOW} s")
            self.audit("-", "auth-failed", "", "auth-failed")
            self._commit()

    def flush_auth_failed(self):
        """Write the held-back count of a window that is over (called from tick, so a quiet minute still reports)."""
        now = time.monotonic()
        with self._auth_lock:
            if not self._auth_held or self._auth_start is None or now - self._auth_start < AUTH_FAILED_WINDOW:
                return
            held, self._auth_held, self._auth_start = self._auth_held, 0, None
        with self._lock:
            self.audit("-", "auth-failed-count", "", f"{held} more within {AUTH_FAILED_WINDOW} s")
            self._commit()

    # ---------- who is calling ----------

    def _machine(self, p):
        return self.db.execute("SELECT * FROM machines WHERE client_id=?", (p.client_id,)).fetchone()

    def _person_key(self, p):
        sub_key = self._derive("key", p.sub)
        return sub_key, replace(p, client_id=f"person:{sub_key[:16]}/{p.machine_id}")

    @staticmethod
    def _throttle(p):
        """Whose throttle an event counts against: the client, or the person (never a machine id the caller picks)."""
        return p.client_id.split("/")[0] if p.kind == "person" else p.client_id

    def note_limit(self, owner, what):
        """A limit was hit: one line a day for each owner (or person) and limit."""
        with self._lock:
            self.burst(f"limit:{what}:{owner}", 86400, "hub", "limit", "pending" if owner.startswith("pending:") else owner, what)

    def _admit(self, p, hello=None):
        """(principal, machine row or None, person row or None) of an authenticated request, or a refusal. Needs the lock.
        `hello`: the body of a hello, which alone may register a machine."""
        if p.kind == "person":
            return self._admit_person(p, hello)
        if p.client_id.startswith("person:"):  # the two kinds of identity share one column and must not meet
            raise hp.ProtoError("unauthorized", "client-name")
        if p.sub and self.db.execute("SELECT 1 FROM people WHERE sub=?", (p.sub,)).fetchone():
            # a person got a token that names a machine client: the identity provider allows that client more than it should
            self.burst(f"sub-is-person:{p.client_id}", REFUSED_WINDOW, p.client_id, "sub-is-person", "", self._derive("audit", p.sub)[:8])
            raise hp.ProtoError("unauthorized", "sub-is-person")
        row = self._machine(p)
        if row is not None and row["state"] != "revoked" and p.sub:
            if not row["sub"]:
                self.db.execute("UPDATE machines SET sub=? WHERE client_id=?", (p.sub, p.client_id))
                self.audit(p.client_id, "sub-bound", self.display(row), self._derive("audit", p.sub)[:8])
                self._commit()
                row = self._machine(p)
            elif row["sub"] != p.sub:  # written down, not refused (yet)
                self.burst(f"sub-mismatch:{p.client_id}", SUB_MISMATCH_WINDOW, p.client_id, "sub-mismatch", self.display(row),
                           f"{self._derive('audit', row['sub'])[:8]} -> {self._derive('audit', p.sub)[:8]}")
        return p, row, None

    def _admit_person(self, p, hello):
        """In this order: the headers, a revoked person, the machine secret, and only then the usage notice. Everything a
        caller without the right secret gets is the same 401, so a token alone cannot tell which machines exist."""
        denied = hp.ProtoError("unauthorized", "machine-key")
        if not p.sub or not hp.valid_machine_id(p.machine_id) or not 0 < len(p.machine_key) <= 128:
            raise denied
        if hello is not None and hello.get("machine_id") != p.machine_id:
            raise denied
        sub_key, p = self._person_key(p)
        person = self._person_by_key(sub_key)
        if person is not None and person["state"] == "revoked":
            raise hp.ProtoError("revoked")
        row = self._machine(p)
        commit = hp.commit_of(p.machine_key)
        claimed = None if hello is None else hello.get("commit")
        if row is None:
            if claimed != commit:
                raise denied
            return p, None, person
        if claimed == commit and commit != row["commit_hash"]:  # it says this is its secret now: the old one is lost
            self.burst(f"machine-key-lost:{p.client_id}", REFUSED_WINDOW, p.client_id, "machine-key-lost", self.display(row))
            raise hp.ProtoError("machine-key-lost", f"#{row['ref']}")
        if not hmac.compare_digest(commit, row["commit_hash"]) or (claimed is not None and claimed != commit):
            raise denied
        if hello is None:
            label = self.meta("notice_label")
            if label and person["notice_label"] != label:
                raise hp.ProtoError("consent-required")
        return p, row, person

    def _consent(self, p, payload, row, person):
        """The notice id a person's hello agrees to (None: it carries no consent and needs none), or a refusal."""
        notice = self.current_notice()
        if notice is None:
            raise hp.ProtoError("notice-unavailable")
        current = {"notice_id": notice["notice_id"], "notice_label": notice["label"], "notice_text": notice["text"]}
        given = payload.get("consent")
        if given is not None:
            agreed = given.get("notice") if isinstance(given, dict) else None
            if agreed != notice["notice_id"]:
                self.burst(f"consent-mismatch:{self._throttle(p)}", REFUSED_WINDOW, "hub", "consent-mismatch", "", notice["label"])
                raise hp.ProtoError("consent-mismatch", extra=current)  # the client has to show the current one
            return agreed
        if row is None or person is None or person["notice_label"] != notice["label"]:  # every new machine shows it itself
            raise hp.ProtoError("consent-required", extra=current)
        return None

    def _record_consent(self, p, person, agreed):
        label = self.meta("notice_label")
        row = self._machine(p)
        if person["notice_label"] == label and person["notice_id"] == agreed and row["notice_id"] == agreed:
            return
        self.db.execute("UPDATE people SET notice_id=?, notice_label=?, notice_at=? WHERE sub_key=?",
                        (agreed, label, self._t(), person["sub_key"]))
        self.db.execute("UPDATE machines SET notice_id=? WHERE client_id=?", (agreed, p.client_id))
        renewed = person["notice_label"] not in (None, label)
        self.audit(p.client_id, "consent-renewed" if renewed else "consent-accepted", self._derive("audit", person["sub"])[:8],
                   f"{label} {agreed[:8]}")

    @staticmethod
    def display(row):
        """`owner/name`, as the audit trail and the administrator's commands write a machine."""
        data = dict(row)
        owner = str(data.get("owner") or "self")
        name = _was(data).get("name") or data["name"]
        return f"{'pending' if owner.startswith('pending:') else owner}/{name}"

    def _seen(self, row):
        seen = hp.parse_time(row["last_seen"])
        if seen is None or self._now() - seen >= SEEN_EVERY:
            self.db.execute("UPDATE machines SET last_seen=? WHERE client_id=?", (self._t(), row["client_id"]))
            self._commit()

    def _active(self, p):
        """The machine row of an active caller, or ProtoError (unknown → pending-approval after hello, pending, revoked)."""
        p, m, person = self._admit(p)
        if m is None:
            raise hp.ProtoError("pending-approval", "先送 hello")
        if m["state"] == "revoked":
            raise hp.ProtoError("revoked")
        if person is not None and person["state"] != "active":
            raise hp.ProtoError("person-pending")
        if m["state"] != "active":
            raise hp.ProtoError("pending-approval")
        self._seen(m)
        return m

    def connection_group(self, p):
        """(owner, waiting): whose share of the connections a request takes. Reads only, and a person's request counts
        for an owner only with the right machine secret, so a token alone cannot use an owner's share up."""
        with self._lock:
            if p.kind == "person":
                if not p.sub or not p.machine_key:
                    return "pending:", True
                p = self._person_key(p)[1]
                m = self._machine(p)
                if m is None or not hmac.compare_digest(hp.commit_of(p.machine_key), m["commit_hash"]):
                    return "pending:", True
            else:
                m = self._machine(p)
            if m is None or m["state"] == "revoked":
                return "pending:", True
            return m["owner"], m["state"] != "active"

    # ---------- machines ----------

    @atomic
    def hello(self, p, payload):
        """Register or refresh a machine. A first hello makes a `pending` machine; the administrator approves it on the hub
        host (a person's first machine also makes the pending person)."""
        if not isinstance(payload, dict):
            raise hp.ProtoError("bad-request")
        with self._lock:
            p, m, person = self._admit(p, payload)
            agreed = self._consent(p, payload, m, person) if p.kind == "person" else None
            machine_id, name = payload.get("machine_id"), payload.get("name")
            if not hp.valid_machine_id(machine_id) or not hp.valid_name(name):
                # a machine registered before names lost the tilde keeps working under what it has
                if not (m is not None and m["state"] != "revoked" and m["machine_id"] == machine_id and m["name"] == name
                        and isinstance(name, str) and name.strip() == name and "/" not in name and hp.unsafe_name(name, strict=False) is None
                        and isinstance(machine_id, str) and 0 < len(machine_id) <= 64 and hp.unsafe_name(machine_id, strict=False) is None):
                    raise hp.ProtoError("bad-request", "機器 id 或名稱不合規")
            lo, hi = payload.get("proto_min"), payload.get("proto_max")
            if not isinstance(lo, int) or not isinstance(hi, int) or not 0 <= lo <= hi <= 1_000_000:
                raise hp.ProtoError("bad-request", "protocol 範圍")
            if hi < self.min_client_proto or hi < hp.PROTO_MIN or lo > hp.PROTO:
                self.burst(f"hello-refused:{self._throttle(p)}", REFUSED_WINDOW, p.client_id, "hello-refused", name,
                           f"upgrade-required (client proto {lo}-{hi})")
                if lo > hp.PROTO:
                    raise hp.ProtoError("upgrade-required", "hub 比這個客戶端舊")
                raise hp.ProtoError("upgrade-required", f"hub 最低要求協定 {self.min_client_proto}")
            now = self._now()
            at = self._t(now)
            version = hp.clean_version(payload.get("version"))
            if m is None:
                m, person = self._register(p, person, machine_id, name, lo, hi, version, at)
            else:
                if m["state"] == "revoked":  # before the id check: a tombstoned row no longer holds the id it had
                    raise hp.ProtoError("revoked")
                if m["machine_id"] != machine_id:
                    raise hp.ProtoError("machine-mismatch")
                if name != m["name"]:
                    if self.db.execute("SELECT 1 FROM machines WHERE owner=? AND name=? AND client_id<>?",
                                       (m["owner"], name, p.client_id)).fetchone():
                        raise hp.ProtoError("name-taken")
                    self.db.execute("UPDATE machines SET name=? WHERE client_id=?", (name, p.client_id))
                self.db.execute("UPDATE machines SET last_seen=?, proto_min=?, proto_max=?, version=? WHERE client_id=?",
                                (at, lo, hi, version, p.client_id))
            if person is not None:
                if agreed is not None:
                    self._record_consent(p, person, agreed)
                self.db.execute("UPDATE people SET last_seen=?, label=? WHERE sub_key=?", (at, clean(p.label, 64), person["sub_key"]))
                person = self._person_by_key(person["sub_key"])
            active = m["state"] == "active" and (person is None or person["state"] == "active")
            if active:
                self._set_published(machine_id, payload.get("published"), at)
                self._set_bindings(self._machine(p), person, payload, at)
            seen = hp.parse_time(payload.get("client_time")) if isinstance(payload.get("client_time"), str) else None
            if seen is not None:  # how far this machine's clock is from the hub's (it is told, never relied on)
                self.db.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                                (f"skew:{p.client_id}", str(int((seen - self._now()).total_seconds()))))
            self._commit()
            m = self._machine(p)
            answer = {"state": m["state"], "machine_id": machine_id, "proto": hp.PROTO, "proto_min": hp.PROTO_MIN,
                      "min_client_proto": self.min_client_proto, "require_sig": True, "server_time": at}
            if person is None:
                answer["code"] = self._verification_code(m)
            elif person["state"] != "active":  # a person's machine code is computed by the client itself, never sent
                answer.update(state="person-pending", pcode=self._pcode(person["sub"]))
            if active:
                answer["owner"] = m["owner"]
                if person is not None:
                    answer["handle"] = person["handle"]
            return answer

    def _count(self, where, *args):
        return self.db.execute(f"SELECT COUNT(*) FROM machines WHERE {where}", args).fetchone()[0]

    def _register(self, p, person, machine_id, name, lo, hi, version, at):
        """The new, pending row (and the person's, when this is their first). Every limit is checked before any write."""
        sub_key = self._derive("key", p.sub) if p.kind == "person" else None
        who = sub_key or "self"
        if self._count("state='pending'") >= self.limits.max_pending:
            self.note_limit("hub", "pending-machines")
            raise hp.ProtoError("rate-limited", "等核准的機器太多了：先核准或撤銷一些")
        owner = "self"
        if sub_key:
            if person is None and self.db.execute("SELECT COUNT(*) FROM people WHERE state='pending'").fetchone()[0] >= self.limits.max_pending_people:
                self.note_limit("hub", "pending-people")
                raise hp.ProtoError("rate-limited", "等核准的人太多了")
            if self._count("state='pending' AND person_sub_key=?", sub_key) >= self.limits.max_pending_per_person:
                self.note_limit(f"pending:{who}", "pending-per-person")
                raise hp.ProtoError("rate-limited", "這個帳號等核准的機器太多了")
            owner = person["owner"] if person is not None and person["state"] == "active" else f"pending:{sub_key}"
        if not owner.startswith("pending:") and self._count("owner=? AND state<>'revoked'", owner) >= self.limits.owner_machines:
            self.note_limit(owner, "owner-machines")
            raise hp.ProtoError("rate-limited", "這個 owner 的機器數到上限了：先撤銷用不到的")
        if self.db.execute("SELECT 1 FROM machines WHERE owner=? AND name=?", (owner, name)).fetchone():
            self.burst(f"name-taken:{self._throttle(p)}", REFUSED_WINDOW, p.client_id, "name-taken", name)
            raise hp.ProtoError("name-taken")
        if self.db.execute("SELECT 1 FROM machines WHERE machine_id=?", (machine_id,)).fetchone():
            raise hp.ProtoError("machine-mismatch", "這個機器 id 已登記")
        if sub_key and person is None:
            self.db.execute("INSERT INTO people(sub_key,sub,state,label,first_seen,last_seen) VALUES(?,?,?,?,?,?)",
                            (sub_key, p.sub, "pending", clean(p.label, 64), at, at))
            person = self._person_by_key(sub_key)
        self.db.execute(
            "INSERT INTO machines(client_id,machine_id,name,owner,sub,state,proto_min,proto_max,version,first_seen,last_seen,"
            "kind,person_sub_key,commit_hash) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (p.client_id, machine_id, name, owner, p.sub, "pending", lo, hi, version, at, at,
             p.kind, sub_key, hp.commit_of(p.machine_key) if sub_key else None))
        m = self._machine(p)
        self.audit(p.client_id, "machine-registered", self.display(m), machine_id)
        if any(_was(r).get("machine_id") == machine_id for r in self._revoked_rows()):
            # the same machine came back with a new client (the old one was revoked and its names tombstoned)
            self.audit(p.client_id, "machine-reregistered", self.display(m), machine_id)
        return m, person

    @staticmethod
    def _verification_code(m):
        return verification_code(m["machine_id"], m["client_id"])

    def _set_published(self, machine_id, sessions, now):
        self.db.execute("DELETE FROM published WHERE machine_id=?", (machine_id,))
        if not isinstance(sessions, list):
            return
        for s in sessions[:200]:
            if isinstance(s, dict) and isinstance(s.get("session"), str) and s["session"]:
                self.db.execute("INSERT OR REPLACE INTO published VALUES(?,?,?,?,?)",
                                (machine_id, s["session"][:100], str(s.get("alias") or "")[:100],
                                 str(s.get("status") or "")[:20], now))

    @atomic
    def peers(self, p):
        """The owner's other machines and what they published (session names, aliases and busy/idle)."""
        with self._lock:
            me = self._active(p)
            out = []
            for m in self.db.execute("SELECT * FROM machines WHERE state='active' AND owner=? AND machine_id<>? ORDER BY name",
                                     (me["owner"], me["machine_id"])):
                sessions = [{"session": r["session"], "alias": r["alias"], "status": r["status"]}
                            for r in self.db.execute("SELECT * FROM published WHERE machine_id=? ORDER BY session",
                                                     (m["machine_id"],))]
                out.append({"machine_id": m["machine_id"], "name": m["name"], "last_seen": m["last_seen"],
                            "online": self._online(m["last_seen"]), "sessions": sessions})
            self._commit()
            return out

    # ---------- send ----------

    def _row_envelope(self, r):
        if r["channel"]:
            return self._channel_envelope(r)
        env = {"v": hp.PROTO, "id": r["id"], "kind": r["kind"], "to": {"machine": r["to_machine"], "session": r["to_session"]},
               "from_session": r["from_session"] or "", "thread_id": r["thread_id"], "in_reply_to": r["in_reply_to"],
               "created": r["created"], "expires": r["expires"], "body": r["body"] or "", "body_len": r["body_len"] or 0,
               "stamp": {"sender_machine": r["from_machine"], "sender_machine_name": r["from_name"],
                         "sender_sub": r["from_sub"], "owner": r["owner"], "at": r["stamped_at"], "hub": bool(r["hub"])}}
        if r["kind"] == "reply":
            env["status"], env["reason"] = r["status"], r["reason"] or ""
        if r["kind"] == "receipt":
            env["phase"], env["ref"], env["reason"] = r["phase"], r["ref"], r["reason"] or ""
        if r["sig"]:
            env["sig"] = json.loads(r["sig"])
        return env

    def _digest(self, env):
        return hp.body_hash(hp.canonical(hp.client_fields(env)).decode("utf-8"))

    def _quota(self, m, size):
        day = self._now().strftime("%Y-%m-%d")
        row = self.db.execute("SELECT count, bytes FROM quota WHERE client_id=? AND day=?", (m["client_id"], day)).fetchone()
        count, used = (row["count"], row["bytes"]) if row else (0, 0)
        shared = f"\x00owner:{m['owner']}"
        row = self.db.execute("SELECT count, bytes FROM quota WHERE client_id=? AND day=?", (shared, day)).fetchone()
        o_count, o_used = (row["count"], row["bytes"]) if row else (0, 0)
        factor = self.limits.owner_factor
        if (count + 1 > self.limits.daily_messages or used + size > self.limits.daily_bytes
                or o_count + 1 > self.limits.daily_messages * factor or o_used + size > self.limits.daily_bytes * factor):
            key = f"quota-audited:{m['client_id']}"
            if self.meta(key) != day:  # one line a day: the trail is kept a year and must not be fillable by hitting the limit
                self.audit(m["client_id"], "quota", self.display(m), f"{count} messages, {used} bytes today (owner: {o_count}, {o_used})")
                self.db.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, day))
            self._commit()
            raise hp.ProtoError("rate-limited", "今天的額度用完了")
        for who in (m["client_id"], shared):
            self.db.execute("INSERT INTO quota VALUES(?,?,?,?) ON CONFLICT(client_id,day) DO UPDATE SET count=count+1, bytes=bytes+?",
                            (who, day, 1, size, size))

    def _mailbox_full(self, to_machine, size, owner):
        # channel envelopes are counted apart (_channel_full): other people cannot fill the owner's own mailbox
        row = self.db.execute("SELECT COUNT(*) n, COALESCE(SUM(size),0) b FROM envelopes WHERE to_machine=? AND channel IS NULL"
                              " AND state IN ('queued','delivered')", (to_machine,)).fetchone()
        total = self.db.execute("SELECT COALESCE(SUM(size),0) FROM envelopes WHERE owner=? AND channel IS NULL AND state IN ('queued','delivered')",
                                (owner,)).fetchone()[0]
        if total + size > self.limits.owner_mailbox_bytes:
            self.note_limit(owner, "owner-mailbox")
            return True
        return row["n"] + 1 > self.limits.mailbox_cap or row["b"] + size > self.limits.mailbox_bytes

    @atomic
    def send(self, p, env):
        """Accept an envelope from an active machine: validated, stamped by the hub, stored. Idempotent by id: the same
        envelope again answers the same. Returns {id, accepted_at, duplicate}."""
        with self._lock:
            m = self._active(p)
            now = self._now()
            fields = hp.client_fields(env) if isinstance(env, dict) else env
            problem = hp.check_envelope(fields, now=now)
            if problem is not None and not (problem.code in ("too-old", "expired") and self._known(fields, m["owner"])):
                raise problem
            digest = self._digest(fields)
            known = self.db.execute("SELECT * FROM envelopes WHERE id=?", (fields["id"],)).fetchone()
            unknown = hp.ProtoError("unknown-target", "機器沒登記、還沒核准或已撤銷")
            if known is not None:
                if known["sender_owner"] != m["owner"]:  # another owner's id: the same answer as a target that is not there
                    raise unknown
                if known["from_machine"] != m["machine_id"] or known["digest"] != digest:
                    raise hp.ProtoError("bad-envelope", "這個 id 已用在別的信封")
                return {"id": fields["id"], "accepted_at": known["stamped_at"], "duplicate": True, "state": known["state"]}
            if hp.is_channel(fields):
                return self._send_channel(p, m, fields, digest, now)
            if fields["kind"] == "receipt" and fields.get("phase") != "sent":
                raise hp.ProtoError("bad-envelope", "client 只能送 phase=sent 的 receipt")
            to = fields["to"]
            target = self.db.execute("SELECT * FROM machines WHERE machine_id=? AND owner=? AND state='active'",
                                     (to["machine"], m["owner"])).fetchone()
            if target is None:
                raise unknown
            if fields["kind"] == "message":
                if not self.db.execute("SELECT 1 FROM published WHERE machine_id=? AND session=?", (to["machine"], to["session"])).fetchone():
                    raise hp.ProtoError("unknown-target", f"{target['name']} 沒有發布 {to['session']}")
            else:
                orig_id = fields.get("in_reply_to") if fields["kind"] == "reply" else fields.get("ref")
                orig = self.db.execute("SELECT * FROM envelopes WHERE id=?", (orig_id,)).fetchone()
                if (orig is None or orig["kind"] != "message" or orig["channel"] is not None or orig["from_machine"] != to["machine"]
                        or orig["to_machine"] != m["machine_id"]):
                    raise hp.ProtoError("unknown-target", "回覆或回條要指向送給你的訊息")
            size = hp.envelope_size(fields)  # the whole envelope counts, not just the text
            if self._mailbox_full(to["machine"], size, m["owner"]):
                raise hp.ProtoError("mailbox-full")
            self._quota(m, size)
            stamped = self._t(now)
            try:
                self.db.execute(
                    "INSERT INTO envelopes(id,kind,from_machine,from_name,from_sub,from_session,owner,to_machine,to_session,thread_id,"
                "in_reply_to,created,expires,state,body,body_len,size,status,phase,ref,reason,sig,digest,stamped_at,sender_owner)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (fields["id"], fields["kind"], m["machine_id"], m["name"], p.sub, fields.get("from_session") or "", m["owner"],
                 to["machine"], to["session"], fields.get("thread_id"), fields.get("in_reply_to"), fields["created"],
                 fields["expires"], "queued", fields.get("body") or "", len(fields.get("body") or ""), size, fields.get("status"),
                 fields.get("phase"), fields.get("ref"), fields.get("reason") or "",
                 json.dumps(fields["sig"]) if isinstance(fields.get("sig"), dict) else None, digest, stamped, m["owner"]))
            except sqlite3.IntegrityError:
                self._rollback()
                raise unknown from None
            self._commit()
            self._cond.notify_all()
            return {"id": fields["id"], "accepted_at": stamped, "duplicate": False, "state": "queued"}

    def _known(self, fields, owner):
        return isinstance(fields, dict) and self.db.execute("SELECT 1 FROM envelopes WHERE id=? AND sender_owner=?",
                                                            (fields.get("id"), owner)).fetchone()

    # ---------- receive ----------

    @atomic
    def fetch(self, p, limit=hp.POLL_BATCH):
        """Hand out what is waiting for this machine (not yet handed out, or handed out and not acked in time)."""
        with self._lock:
            m = self._active(p)
            now = self._now()
            stale = self._t(now - timedelta(seconds=self.limits.visibility_timeout))
            able = self.meta(f"channel:{m['client_id']}") == "1"  # an older client is handed no channel envelopes

            def waiting():
                return self.db.execute(
                    "SELECT * FROM envelopes WHERE to_machine=? AND owner=? AND expires>? AND (state='queued' OR (state='delivered' AND last_attempt<=?))"
                    " AND (from_machine IS NULL OR from_machine IN (SELECT machine_id FROM machines WHERE state='active'))"  # not from a revoked machine
                    " AND (channel IS NULL OR (? AND (kind<>'message' OR channel NOT IN (SELECT name FROM channels WHERE paused=1))))"
                    " ORDER BY seq LIMIT ?", (m["machine_id"], m["owner"], self._t(now), stale, able, min(limit, hp.POLL_BATCH))).fetchall()
            rows = waiting()
            if rows and not self.db.in_transaction:
                self.db.execute("BEGIN IMMEDIATE")  # looked at again under the write lock: a removal in between stays removed
                rows = waiting()
            for r in rows:
                self.db.execute("UPDATE envelopes SET state='delivered', attempts=attempts+1, last_attempt=? WHERE id=?",
                                (self._t(now), r["id"]))
            self._commit()
            return [dict(self._row_envelope(r), attempt=r["attempts"] + 1) for r in rows]

    def poll(self, p, wait=hp.POLL_WAIT):
        """fetch, but when nothing is waiting, wait up to `wait` seconds for something. Only one poll per machine waits:
        a newer one replaces the older (which gets `superseded`)."""
        deadline = time.monotonic() + max(0.0, wait)
        with self._lock:
            m = self._active(p)
            token = object()
            if m["machine_id"] in self._pollers:  # a second poll from the same machine: two sources, or one that reconnected
                self.burst(f"superseded:{m['machine_id']}", SUPERSEDED_WINDOW, m["client_id"], "poll-superseded", self.display(m))
            self._pollers[m["machine_id"]] = token
            try:
                while True:
                    items = self.fetch(p)
                    if items:
                        return items
                    left = deadline - time.monotonic()
                    if left <= 0:
                        return []
                    self._cond.wait(min(left, 0.5))
                    if self._pollers.get(m["machine_id"]) is not token:
                        raise hp.ProtoError("superseded")
                    if self.db.execute("SELECT 1 FROM machines WHERE ref=? AND state='revoked'", (m["ref"],)).fetchone():
                        raise hp.ProtoError("revoked")  # a person's revoked row no longer answers to the key it had
                    self._active(p)
            finally:
                if self._pollers.get(m["machine_id"]) is token:
                    del self._pollers[m["machine_id"]]

    def wake(self):
        with self._lock:
            self._cond.notify_all()

    @atomic
    def ack(self, p, ids, result, reason=""):
        """The machine took (or refused) these envelopes. Taken starts the text's 14 days, and the sender gets the hub's
        receipt `taken` (or `rejected` with the reason)."""
        if result not in ("taken", "rejected") or not isinstance(ids, list):
            raise hp.ProtoError("bad-request")
        with self._lock:
            m = self._active(p)
            now = self._now()
            done = 0
            if not self.db.in_transaction:
                self.db.execute("BEGIN IMMEDIATE")
            for i in ids[:hp.POLL_BATCH * 5]:
                r = self.db.execute("SELECT * FROM envelopes WHERE id=? AND to_machine=? AND owner=?", (i, m["machine_id"], m["owner"])).fetchone()
                if r is None:
                    continue
                if r["state"] in ("taken", "rejected", "expired", "cancelled"):
                    done += 1  # an ack that arrives again
                    continue
                if result == "taken":
                    self.db.execute("UPDATE envelopes SET state='taken', taken_at=?, body_purge_at=? WHERE id=?",
                                    (self._t(now), self._t(now + hp.BODY_KEEP), i))
                else:
                    why = hp.reason_code(reason) if r["channel"] else str(reason)[:200]
                    self.db.execute("UPDATE envelopes SET state='rejected', reason=?, body=NULL WHERE id=?", (why, i))
                if r["kind"] == "message":
                    self._hub_receipt(r, "taken" if result == "taken" else "rejected", str(reason)[:200], now)
                done += 1
            self._commit()
            return {"acked": done}

    def _hub_receipt(self, orig, phase, reason, now):
        """The hub's own receipt for a message, to the machine that sent it (no signature: the hub says it, not the owner)."""
        if not orig["from_machine"]:
            return
        if self.version >= 3 and orig["channel"]:
            self._channel_receipt(orig, phase, reason, now)
            return
        rid = hp.new_id()
        self.db.execute(
            "INSERT INTO envelopes(id,kind,from_machine,from_name,from_sub,from_session,owner,to_machine,to_session,created,expires,"
            "state,body,body_len,phase,ref,reason,stamped_at,hub) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)",
            (rid, "receipt", None, "hub", None, "", orig["owner"], orig["from_machine"], orig["from_session"], self._t(now),
             self._t(now + hp.EXPIRY_SELF), "queued", "", 0, phase, orig["id"], reason, self._t(now)))
        if self.version >= 3:
            self.db.execute("UPDATE envelopes SET sender_owner=owner WHERE id=?", (rid,))
        self._cond.notify_all()

    @atomic
    def cancel(self, p, env_id):
        """Take back an envelope the target has not been handed. {cancelled, state}."""
        with self._lock:
            m = self._active(p)
            r = self.db.execute("SELECT * FROM envelopes WHERE id=? AND from_machine=? AND sender_owner=?",
                                (env_id, m["machine_id"], m["owner"])).fetchone()
            if r is None:
                raise hp.ProtoError("not-found")
            if r["state"] == "queued":
                self.db.execute("UPDATE envelopes SET state='cancelled', body=NULL WHERE id=?", (env_id,))
                self._commit()
                return {"cancelled": True, "state": "cancelled"}
            return {"cancelled": r["state"] == "cancelled", "state": r["state"]}

    # ---------- time ----------

    def tick(self):
        """Expiry and cleaning; run about once a minute. Returns counts."""
        with self._lock:
            self.flush_bursts()
            self.flush_auth_failed()
            now = self._now()
            t = self._t(now)
            expired = purged = 0
            for r in self.db.execute("SELECT * FROM envelopes WHERE state IN ('queued','delivered') AND expires<=?", (t,)).fetchall():
                self.db.execute("UPDATE envelopes SET state='expired', body=NULL WHERE id=?", (r["id"],))
                if r["kind"] == "message":
                    self._hub_receipt(r, "expired", "對方一直沒上線，已過期", now)
                expired += 1
            purged += self.db.execute("UPDATE envelopes SET body=NULL WHERE body IS NOT NULL AND body_purge_at IS NOT NULL AND body_purge_at<=?",
                                      (t,)).rowcount
            cut = self._t(now - hp.TOMBSTONE_KEEP)
            gone = self.db.execute("DELETE FROM envelopes WHERE state IN ('taken','expired','rejected','cancelled') AND created<=?",
                                   (cut,)).rowcount
            self.db.execute("DELETE FROM audit WHERE at<=?", (self._t(now - hp.AUDIT_KEEP),))
            self.db.execute("DELETE FROM quota WHERE day<?", ((now - timedelta(days=3)).strftime("%Y-%m-%d"),))
            self.db.execute("DELETE FROM meta WHERE key LIKE 'quota-audited:%' AND value<?", ((now - timedelta(days=3)).strftime("%Y-%m-%d"),))
            self._commit()
            last = hp.parse_time(self.meta("last_vacuum"))
            if last is None or (now - last).days >= VACUUM_EVERY_DAYS:
                self.db.execute("VACUUM")
                self.set_meta("last_vacuum", t)
            # secure_delete blanks the page, but the old text may still sit in the write-ahead log: empty it (last, so
            # nothing written after it puts anything back)
            self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            return {"expired": expired, "purged": purged, "deleted": gone}

    # ---------- admin (the hub host's own commands) ----------

    def _online(self, last_seen):
        seen = hp.parse_time(last_seen)
        return seen is not None and self._now() - seen <= hp.OFFLINE_AFTER

    def _revoked_rows(self):
        return self.db.execute("SELECT * FROM machines WHERE state='revoked'").fetchall()

    def machines(self):
        """Every machine row. `code` is the code a machine client printed; for a person's machine there is none to show."""
        with self._lock:
            out = []
            for r in self.db.execute("SELECT * FROM machines ORDER BY first_seen"):
                row = dict(r)
                row.setdefault("ref", None)  # a version 1 database, read as it is
                row.setdefault("kind", "client")
                row.update(code=None if row["kind"] == "person" else verification_code(r["machine_id"], r["client_id"]),
                           online=self._online(r["last_seen"]))
                was = _was(r)
                if was:  # a revoked row: its names are tombstones, show the ones it had
                    row.update(name=was.get("name", r["name"]), machine_id=row["machine_id"], tombstone=r["name"])
                out.append(row)
            return out

    def skews(self):
        """{(owner, machine name): seconds its clock was ahead of the hub's (negative: behind) at its last hello}."""
        with self._lock:
            out = {}
            for r in self.db.execute("SELECT name, owner, client_id FROM machines WHERE state<>'revoked'"):
                v = self.meta(f"skew:{r['client_id']}")
                if v is not None:
                    out[(r["owner"], r["name"])] = int(v)
            return out

    def _resolve(self, target):
        """The one machine a reference means: `#ref`, `owner/name` or a name. Current names first, then the names revoked
        rows had. A name that means more than one machine is an error naming each."""
        target = str(target or "")
        if target.startswith("#") and target[1:].isdigit():
            r = self.db.execute("SELECT * FROM machines WHERE ref=?", (int(target[1:]),)).fetchone()
            if r is None:
                raise hp.ProtoError("not-found", f"沒有機器 {target}")
            return r
        owner, slash, name = target.rpartition("/")
        owner = owner if slash else None

        def mine(r):
            return owner is None or r["owner"] == owner
        found = [r for r in self.db.execute("SELECT * FROM machines WHERE name=? ORDER BY ref", (name,)) if mine(r)]
        if not found:
            old = [r for r in self._revoked_rows() if _was(r).get("name") == name and mine(r)]
            found = sorted(old, key=lambda r: r["ref"])  # several: they are listed, never guessed between
        if not found:
            raise hp.ProtoError("not-found", f"沒有機器 {target}")
        if len(found) > 1:
            names = "、".join(f"#{r['ref']} {self.display(r)}（{r['state']}）" for r in found)
            raise hp.ProtoError("bad-request", f"{target} 不只一台，用 #ref 或 owner/名稱指定：{names}")
        return found[0]

    @atomic(immediate=True)
    def approve(self, target, actor="admin", code=None, owner=None):
        """Approve a pending machine. A machine client's `code` is checked when given; a person's machine always needs the
        code its user sent. `owner` puts a machine client under that owner."""
        with self._lock:
            r = self._resolve(target)
            if r["state"] == "revoked":
                raise hp.ProtoError("revoked", "已撤銷的不能核准")
            if r["kind"] == "person":
                person = self._person_by_key(r["person_sub_key"])
                if person["state"] != "active":
                    raise hp.ProtoError("bad-request", f"先核准人：sampan hub people approve #{person['ref']}")
                if owner:
                    raise hp.ProtoError("bad-request", "人的機器跟著人的 owner，不能另外指定")
                self._check_machine_code(r, code, actor)
            elif code is not None and code != verification_code(r["machine_id"], r["client_id"]):
                raise hp.ProtoError("bad-request", "驗證碼不符")
            if owner and owner != r["owner"]:
                if r["state"] != "pending" or not hp.valid_name(owner) or owner == "pending" or owner.startswith(("pending:", "#")):
                    raise hp.ProtoError("bad-request", "只有等核准的機器能指定 --owner，名稱要合規（不能是 pending）")
                if self.db.execute("SELECT 1 FROM people WHERE owner=?", (owner,)).fetchone():
                    raise hp.ProtoError("bad-request", f"{owner} 是某個人的 owner：機器憑證的機器不能放進去")
                self._check_room(owner, [r["name"]])
                self.db.execute("UPDATE machines SET owner=? WHERE client_id=?", (owner, r["client_id"]))
                r = self.db.execute("SELECT * FROM machines WHERE client_id=?", (r["client_id"],)).fetchone()
            self.db.execute("UPDATE machines SET state='active', approved_at=?, approved_by=? WHERE client_id=?",
                            (self._t(), actor, r["client_id"]))
            self.audit(actor, "machine-approved", self.display(r))
            self._commit()
            idle = self.idle_machines(r["person_sub_key"], but=r["ref"]) if r["kind"] == "person" else []
            return {"name": self.display(r), "state": "active", "idle": idle}

    @atomic(immediate=True)
    def revoke(self, target, actor="admin", reason=""):
        """Refuse this machine from now on (the next request of each kind is refused; a poll that is waiting ends within
        a second, the time it takes to look again) and drop what waits for it. Its name and machine id become tombstones
        (a suffix hashed from its client id, which no other row has), so the same machine can register again; what they
        were is kept in `note`. Revoking one already revoked changes nothing (an older revoke that left the names alone gets
        its tombstones now)."""
        with self._lock:
            r = self._resolve(target)
            name = self.display(r)
            if r["state"] == "revoked":
                if not _was(r):
                    self._tombstone(r, reason)
                    self.audit(actor, "machine-tombstoned", name, f"client {hashlib.sha256(r['client_id'].encode('utf-8')).hexdigest()[:10]}")
                    self._commit()
                return {"name": name, "state": "revoked", "already": True}
            self._revoke_row(r, actor, reason)
            self._commit()
            self._cond.notify_all()
            return {"name": name, "state": "revoked", "kind": r["kind"]}

    def _revoke_row(self, r, actor, reason):
        """The caller holds the lock, commits and wakes the pollers."""
        name = self.display(r)
        now = self._now()
        self.db.execute("UPDATE machines SET state='revoked', revoked_at=? WHERE client_id=?", (self._t(now), r["client_id"]))
        self.db.execute("DELETE FROM published WHERE machine_id=?", (r["machine_id"],))
        if self.version >= 3:
            self.db.execute("DELETE FROM channel_bindings WHERE machine_id=?", (r["machine_id"],))
        for e in self.db.execute("SELECT * FROM envelopes WHERE to_machine=? AND state IN ('queued','delivered')",
                                 (r["machine_id"],)).fetchall():
            self.db.execute("UPDATE envelopes SET state='rejected', reason='machine-revoked', body=NULL WHERE id=?", (e["id"],))
            if e["kind"] == "message":
                self._hub_receipt(e, "rejected", "machine-revoked", now)
        if self.version >= 3:  # channel messages it sent that may be stored over there already
            for e in self.db.execute("SELECT * FROM envelopes WHERE from_machine=? AND state='delivered' AND kind='message'"
                                     " AND channel IS NOT NULL", (r["machine_id"],)).fetchall():
                self._channel_withdrawn(e, now)
        # what it sent and nobody has taken yet goes too (a stolen machine's queued messages must not arrive later)
        self.db.execute("UPDATE envelopes SET state='rejected', reason='sender-revoked', body=NULL WHERE from_machine=? AND state IN ('queued','delivered')",
                        (r["machine_id"],))
        if self.version >= 3:  # a channel message handed over before this takes no answer, also once the machine signs in again
            self._close_taken("(to_machine=? OR from_machine=?)", (r["machine_id"], r["machine_id"]),
                              lambda e: e["to_machine"] == r["machine_id"], now)
        self._tombstone(r, reason)
        self.audit(actor, "machine-revoked", name, reason)

    def _tombstone(self, r, reason=""):
        """Rename the row's name and machine id to values nobody can register (valid_name and valid_machine_id refuse a
        tilde), so revoking always commits and the names are free again. A hashed suffix of the client id; if a row somehow
        holds it already, a random one. A person's machine also gives its key up: the same machine signing in again gets a
        new row and has to be approved again. A machine client keeps its key, which is what keeps refusing it."""
        note = json.dumps({"was": {"name": r["name"], "machine_id": r["machine_id"]}, "reason": clean(reason)}, ensure_ascii=False)
        tag = f"~revoked~{hashlib.sha256(r['client_id'].encode('utf-8')).hexdigest()[:10]}"
        for _ in range(5):
            try:
                key = r["client_id"] + f"~revoked~{os.urandom(5).hex()}" if r["kind"] == "person" else r["client_id"]
                self.db.execute("UPDATE machines SET name=?, machine_id=?, note=?, client_id=? WHERE client_id=?",
                                (r["name"] + tag, r["machine_id"] + tag, note, key, r["client_id"]))
                return
            except sqlite3.IntegrityError:
                tag = f"~revoked~{os.urandom(5).hex()}"
        raise hp.ProtoError("bad-request", "墓碑名稱一直撞名")

    def audit_log(self, limit=100, since=None, action=None):
        """The newest first. since: an ISO time (or date); action: one kind of event."""
        sql, args = "SELECT * FROM audit", []
        where = []
        if since:
            where.append("at>=?")
            args.append(since)
        if action:
            where.append("action=?")
            args.append(action)
        if where:
            sql += " WHERE " + " AND ".join(where)
        with self._lock:
            return [dict(r) for r in self.db.execute(sql + " ORDER BY id DESC LIMIT ?", (*args, limit))]

    def event_counts(self, since):
        """{action: n} of the events a person watches (failed logins, replaced polls, refused hellos) since `since`."""
        with self._lock:
            marks = ",".join("?" * len(WATCHED))
            return {r["action"]: r["n"] for r in self.db.execute(
                f"SELECT action, COUNT(*) n FROM audit WHERE at>=? AND action IN ({marks}) GROUP BY action", (since, *WATCHED))}

    def stuck(self, before):
        """How many envelopes were queued before `before` and are still waiting to be taken."""
        with self._lock:
            return self.db.execute("SELECT COUNT(*) FROM envelopes WHERE state IN ('queued','delivered') AND created<=?", (before,)).fetchone()[0]

    def status(self):
        with self._lock:
            counts = {r["state"]: r["n"] for r in self.db.execute("SELECT state, COUNT(*) n FROM machines GROUP BY state")}
            env = {r["state"]: r["n"] for r in self.db.execute("SELECT state, COUNT(*) n FROM envelopes GROUP BY state")}
            return {"machines": counts, "envelopes": env, "proto": hp.PROTO, "min_client_proto": self.min_client_proto}


def _was(row):
    """What a revoked row's name and machine id were before they became tombstones ({} for any other row)."""
    try:
        data = json.loads(row["note"] or "")
    except (ValueError, KeyError):
        return {}
    was = data.get("was") if isinstance(data, dict) else None
    return was if isinstance(was, dict) else {}


def verification_code(machine_id, client_id):
    """Six characters from the machine id and client id, the same on both sides, so the owner can match the machine
    asking in front of them with the one the hub lists as pending."""
    digest = hashlib.sha256(f"{machine_id}\n{client_id}".encode("utf-8")).hexdigest()
    return f"{digest[:3]}-{digest[3:6]}".upper()
