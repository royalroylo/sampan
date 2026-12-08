"""state_dir/remote.db: what `sampan connect` keeps between runs (outbox, ids it has taken, what the hub told it). A
separate file from dispatches.db on purpose: the dispatch data and its schema version are not touched by the hub work, so
upgrading, downgrading or deleting this file never costs a dispatch."""
import json
import os
import random
import sqlite3
import threading
from datetime import timedelta
from pathlib import Path

from . import hubproto as hp

DB_FILE = "remote.db"
SCHEMA_VERSION = 1
SCHEMA = """
CREATE TABLE outbox (
    id TEXT PRIMARY KEY, dispatch_id TEXT, envelope TEXT NOT NULL, state TEXT NOT NULL, attempts INT DEFAULT 0,
    next_try TEXT, last_error TEXT, created TEXT, expires TEXT
);
CREATE INDEX outbox_due ON outbox(state, next_try);
CREATE TABLE seen (id TEXT PRIMARY KEY, at TEXT, local_message TEXT);
CREATE TABLE peers (machine_id TEXT PRIMARY KEY, name TEXT, sessions TEXT, updated TEXT);
CREATE TABLE published (session TEXT PRIMARY KEY, alias TEXT);
CREATE TABLE state (key TEXT PRIMARY KEY, value TEXT);
"""
# added beside version 1 rather than as a new version: an older sampan ignores it, and downgrading costs nothing
CHANNEL_BINDINGS = """CREATE TABLE IF NOT EXISTS channel_bindings (
    channel TEXT, session_id TEXT, public TEXT, primary_at TEXT, handle TEXT, joined_at TEXT, seat TEXT, PRIMARY KEY (channel, session_id)
)"""
BACKOFF_MAX = 300  # seconds between two tries of one envelope, at most


# local channels (another session on this machine): added beside version 1 like channel_bindings. Messages are in dispatches.db.
LOCAL_CHANNELS = """CREATE TABLE IF NOT EXISTS local_channels (
    name TEXT PRIMARY KEY, paused INTEGER NOT NULL DEFAULT 0, paused_at TEXT, created TEXT
)"""
LOCAL_MEMBERS = """CREATE TABLE IF NOT EXISTS local_members (
    session_id TEXT PRIMARY KEY, channel TEXT NOT NULL, profile TEXT NOT NULL, membership_id TEXT NOT NULL,
    consented_at TEXT, screen_version INTEGER NOT NULL, hb_pid INTEGER, hb_started TEXT, conversation TEXT,
    paused INTEGER NOT NULL DEFAULT 0, paused_why TEXT, paused_at TEXT
)"""
LOCAL_MEMBER_FIELDS = ("channel", "profile", "membership_id", "consented_at", "screen_version", "hb_pid", "hb_started",
                       "conversation", "paused", "paused_why", "paused_at")


class RemoteStore:
    def __init__(self, path, *, clock, rng=random.random):
        self.path, self.clock, self.rng = str(path), clock, rng
        self._lock = threading.RLock()
        fresh = not os.path.exists(self.path)
        os.makedirs(os.path.dirname(self.path) or ".", mode=0o700, exist_ok=True)
        old = os.umask(0o077)
        try:
            self.db = sqlite3.connect(self.path, check_same_thread=False, timeout=5.0)
        finally:
            os.umask(old)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        if fresh or self.db.execute("PRAGMA user_version").fetchone()[0] == 0:
            self.db.executescript(SCHEMA)
            self.db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            self.db.commit()
        self.db.execute(CHANNEL_BINDINGS)
        self.db.execute(LOCAL_CHANNELS)
        self.db.execute(LOCAL_MEMBERS)
        self.db.commit()
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    @classmethod
    def at(cls, state_dir, **kw):
        return cls(Path(state_dir) / DB_FILE, **kw)

    def close(self):
        with self._lock:
            self.db.close()

    def _t(self, when=None):
        return hp.iso(when or self.clock())

    # ---------- state ----------

    def get(self, key, default=None):
        row = self.db.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def put(self, key, value):
        with self._lock:
            self.db.execute("INSERT INTO state(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                            (key, json.dumps(value)))
            self.db.commit()

    # ---------- outbox ----------

    def outbox_add(self, env, dispatch_id=""):
        """Queue a signed envelope to be sent. Adding the same id again changes nothing."""
        with self._lock:
            now = self._t()
            self.db.execute("INSERT OR IGNORE INTO outbox(id,dispatch_id,envelope,state,attempts,next_try,created,expires) VALUES(?,?,?,?,?,?,?,?)",
                            (env["id"], dispatch_id, json.dumps(env), "pending", 0, now, now, env.get("expires")))
            self.db.commit()

    def outbox_due(self, limit=50):
        now = self._t()
        rows = self.db.execute("SELECT * FROM outbox WHERE state='pending' AND next_try<=? ORDER BY created, rowid LIMIT ?", (now, limit)).fetchall()
        return [dict(r, envelope=json.loads(r["envelope"])) for r in rows]

    def outbox_get(self, env_id):
        r = self.db.execute("SELECT * FROM outbox WHERE id=?", (env_id,)).fetchone()
        return dict(r, envelope=json.loads(r["envelope"])) if r else None

    def outbox_pending(self):
        return [dict(r, envelope=json.loads(r["envelope"])) for r in self.db.execute("SELECT * FROM outbox WHERE state='pending' ORDER BY created")]

    def outbox_sent(self, env_id):
        with self._lock:
            self.db.execute("UPDATE outbox SET state='sent', last_error=NULL WHERE id=?", (env_id,))
            self.db.commit()

    def outbox_failed(self, env_id, error):
        with self._lock:
            self.db.execute("UPDATE outbox SET state='failed', last_error=? WHERE id=?", (str(error)[:300], env_id))
            self.db.commit()

    def outbox_retry(self, env_id, error, *, floor=0):
        """Try again later: exponential backoff with jitter, at least `floor` seconds, at most BACKOFF_MAX."""
        with self._lock:
            row = self.db.execute("SELECT attempts FROM outbox WHERE id=?", (env_id,)).fetchone()
            attempts = (row["attempts"] if row else 0) + 1
            delay = min(BACKOFF_MAX, max(floor, 2 ** min(attempts, 10)))
            delay = delay * (0.75 + 0.5 * self.rng())
            self.db.execute("UPDATE outbox SET attempts=?, next_try=?, last_error=? WHERE id=?",
                            (attempts, self._t(self.clock() + timedelta(seconds=delay)), str(error)[:300], env_id))
            self.db.commit()
            return delay

    def outbox_withdraw(self, env_id):
        """Drop a pending envelope that was never sent (a cancelled dispatch). True if it was still pending."""
        with self._lock:
            n = self.db.execute("DELETE FROM outbox WHERE id=? AND state='pending'", (env_id,)).rowcount
            self.db.commit()
            return n > 0

    def outbox_purge(self, keep=hp.SEEN_KEEP):
        with self._lock:
            cut = self._t(self.clock() - keep)
            n = self.db.execute("DELETE FROM outbox WHERE state IN ('sent','failed') AND created<=?", (cut,)).rowcount
            self.db.commit()
            return n

    # ---------- ids already taken ----------

    def seen(self, env_id):
        row = self.db.execute("SELECT local_message FROM seen WHERE id=?", (env_id,)).fetchone()
        return None if row is None else (row["local_message"] or "")

    def seen_add(self, env_id, local_message=""):
        with self._lock:
            self.db.execute("INSERT OR IGNORE INTO seen(id,at,local_message) VALUES(?,?,?)", (env_id, self._t(), local_message))
            self.db.commit()

    def seen_purge(self, keep=hp.SEEN_KEEP):
        with self._lock:
            n = self.db.execute("DELETE FROM seen WHERE at<=?", (self._t(self.clock() - keep),)).rowcount
            self.db.commit()
            return n

    # ---------- what the hub told us / what we publish ----------

    def peers_set(self, peers):
        with self._lock:
            now = self._t()
            self.db.execute("DELETE FROM peers")
            for p in peers:
                self.db.execute("INSERT OR REPLACE INTO peers VALUES(?,?,?,?)",
                                (p["machine_id"], p["name"], json.dumps(p.get("sessions") or []), now))
            self.db.commit()

    def peers_get(self):
        return [{"machine_id": r["machine_id"], "name": r["name"], "sessions": json.loads(r["sessions"]), "updated": r["updated"]}
                for r in self.db.execute("SELECT * FROM peers ORDER BY name")]

    def bind(self, channel, session_id, public, handle, primary_at="", seat=""):
        """This session (its registry id) joined channel. primary_at: when --primary chose it (the others of the channel
        lose it), "" to keep what it had."""
        with self._lock:
            self._bind(channel, session_id, public, handle, primary_at, seat)
            self.db.commit()

    def _bind(self, channel, session_id, public, handle, primary_at, seat):
        if primary_at:
            self.db.execute("UPDATE channel_bindings SET primary_at='' WHERE channel=?", (channel,))
        self.db.execute("INSERT INTO channel_bindings VALUES(?,?,?,?,?,?,?) ON CONFLICT(channel,session_id) DO UPDATE SET"
                        " public=excluded.public, handle=excluded.handle, seat=excluded.seat,"
                        " primary_at=CASE WHEN excluded.primary_at='' THEN primary_at ELSE excluded.primary_at END",
                        (channel, session_id, public, primary_at, handle, self._t(), seat))

    def _exclusive(self, refuse, write, hook, immediate):
        """check-then-write as one transaction on this connection (the lock held for all of it): the write lock is taken
        BEFORE the check (BEGIN IMMEDIATE), so a second join, on any other connection, waits here until this one has
        committed and then finds its record. refuse() returns why the write may not happen, or None; hook() runs right
        after the check (tests only). immediate=False is the broken variant the tests prove they would notice."""
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            try:
                why = refuse()
                if hook is not None:
                    hook()
                if why is None:
                    write()
            except BaseException:
                self.db.rollback()
                raise
            if why is not None:
                self.db.rollback()
                return why
            self.db.commit()
            return None

    def bind_exclusive(self, channel, session_id, public, handle, primary_at="", seat="", *, _after_select=None,
                       _immediate=True):
        """bind, unless this session is a member of a local channel (a session is in one kind of channel only). None
        when it was written, else "local"."""
        return self._exclusive(lambda: "local" if self.local_member(session_id) is not None else None,
                               lambda: self._bind(channel, session_id, public, handle, primary_at, seat),
                               _after_select, _immediate)

    def local_join_exclusive(self, session_id, *, expect_membership=None, _after_select=None, _immediate=True, **fields):
        """Write the member row of session_id (fields: LOCAL_MEMBER_FIELDS, channel among them) unless the channel is not
        there ("no-channel"), the session is bound in a hub channel, whatever its state there ("hub"), or is in another
        local channel ("other-channel"). expect_membership (a resume): the member must still be there with this membership_id
        ("gone" otherwise: it was removed, or removed and added again, while the person was answering). None when it was
        written."""
        def refuse():
            if self.local_channel(fields["channel"]) is None:
                return "no-channel"
            if expect_membership is not None:
                m = self.local_member(session_id)
                if m is None or m["membership_id"] != expect_membership or m["channel"] != fields["channel"]:
                    return "gone"
            if any(b["session_id"] == session_id for b in self.bindings()):
                return "hub"
            m = self.local_member(session_id)
            return "other-channel" if m is not None and m["channel"] != fields["channel"] else None
        return self._exclusive(refuse, lambda: self._local_put(session_id, fields), _after_select, _immediate)

    def unbind(self, channel, session_id):
        with self._lock:
            n = self.db.execute("DELETE FROM channel_bindings WHERE channel=? AND session_id=?", (channel, session_id)).rowcount
            self.db.commit()
            return n > 0

    def bindings(self):
        return [dict(r) for r in self.db.execute("SELECT * FROM channel_bindings ORDER BY channel, public")]

    # ---------- local channels ----------

    def local_member(self, session_id):
        row = self.db.execute("SELECT * FROM local_members WHERE session_id=?", (session_id,)).fetchone()
        return dict(row) if row else None

    def local_members(self, channel=None):
        sql, args = "SELECT * FROM local_members", ()
        if channel is not None:
            sql, args = sql + " WHERE channel=?", (channel,)
        return [dict(r) for r in self.db.execute(sql + " ORDER BY channel, session_id", args)]

    def local_put_member(self, session_id, **fields):
        """Write (insert or replace) the member row of session_id; fields are LOCAL_MEMBER_FIELDS."""
        with self._lock:
            self._local_put(session_id, fields)
            self.db.commit()

    def _local_put(self, session_id, fields):
        bad = set(fields) - set(LOCAL_MEMBER_FIELDS)
        if bad:
            raise ValueError(f"not a member field: {sorted(bad)}")
        old = self.local_member(session_id) or {}
        row = {**{k: old.get(k) for k in LOCAL_MEMBER_FIELDS}, **fields}
        row["paused"] = int(row.get("paused") or 0)
        self.db.execute("INSERT OR REPLACE INTO local_members VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                        (session_id, *(row[k] for k in LOCAL_MEMBER_FIELDS)))

    def local_del_member(self, session_id):
        with self._lock:
            n = self.db.execute("DELETE FROM local_members WHERE session_id=?", (session_id,)).rowcount
            self.db.commit()
            return n > 0

    def local_channel(self, name):
        row = self.db.execute("SELECT * FROM local_channels WHERE name=?", (name,)).fetchone()
        return dict(row) if row else None

    def local_channels(self):
        return [dict(r) for r in self.db.execute("SELECT * FROM local_channels ORDER BY name")]

    def local_del_channel(self, name):
        """The channel and all its member rows go (one transaction)."""
        with self._lock:
            self.db.execute("DELETE FROM local_members WHERE channel=?", (name,))
            n = self.db.execute("DELETE FROM local_channels WHERE name=?", (name,)).rowcount
            self.db.commit()
            return n > 0

    def local_pause_channel(self, name, paused, at):
        """Set the channel flag and, when pausing, every member of it paused, in one transaction."""
        with self._lock:
            self.db.execute("UPDATE local_channels SET paused=?, paused_at=? WHERE name=?", (int(bool(paused)), at, name))
            if paused:
                # a member paused for safety (identity, profile, consent screen) keeps that reason
                self.db.execute("UPDATE local_members SET paused_why=CASE WHEN paused=1 AND paused_why IN "
                                "('identity-changed','profile-changed','reconsent') THEN paused_why ELSE 'channel-paused' END, "
                                "paused=1, paused_at=CASE WHEN paused=1 AND paused_at IS NOT NULL THEN paused_at ELSE ? END "
                                "WHERE channel=?", (at, name))
            self.db.commit()

    def local_put_channel(self, name, paused=0, paused_at=None):
        with self._lock:
            self.db.execute("INSERT INTO local_channels (name, paused, paused_at, created) VALUES(?,?,?,?) "
                            "ON CONFLICT(name) DO UPDATE SET paused=excluded.paused, paused_at=excluded.paused_at",
                            (name, int(bool(paused)), paused_at, self._t()))
            self.db.commit()

    def publish(self, session, alias=""):
        with self._lock:
            self.db.execute("INSERT INTO published(session,alias) VALUES(?,?) ON CONFLICT(session) DO UPDATE SET alias=excluded.alias",
                            (session, alias))
            self.db.commit()

    def unpublish(self, session):
        with self._lock:
            n = self.db.execute("DELETE FROM published WHERE session=?", (session,)).rowcount
            self.db.commit()
            return n > 0

    def published(self):
        return [{"session": r["session"], "alias": r["alias"]} for r in self.db.execute("SELECT * FROM published ORDER BY session")]
