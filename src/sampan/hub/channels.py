"""Channels (0.33): messages between different people. The administrator makes a channel and adds people; each member's
machine says in hello which of its sessions joined; envelopes are routed by those records. Mixed into HubCore.

Nothing handed to another person names a machine, an account or an owner: only the channel, the sender's handle and the
public name of their session.
"""
from .. import hubproto as hp
from .atomic import atomic

NO_SUCH = "沒有頻道 {name}"
MAX_BINDINGS = 50  # of one machine
STATUSES = ("idle", "busy", "offline")


class ChannelMixin:
    def _channel(self, name):
        row = self.db.execute("SELECT * FROM channels WHERE name=?", (name,)).fetchone()
        if row is None:
            raise hp.ProtoError("not-found", NO_SUCH.format(name=name))
        return row

    def _member(self, channel, sub_key):
        return self.db.execute("SELECT 1 FROM channel_members WHERE channel=? AND sub_key=?", (channel, sub_key)).fetchone() is not None

    def _members(self, channel):
        """The active members, by handle."""
        return self.db.execute("SELECT p.* FROM channel_members m JOIN people p ON p.sub_key=m.sub_key WHERE m.channel=? AND p.state='active'"
                               " ORDER BY p.handle", (channel,)).fetchall()

    # ---------- the administrator ----------

    @atomic(immediate=True)
    def channel_create(self, name, charter="", actor="admin"):
        """A channel name is never used again (there is no delete)."""
        with self._lock:
            if not hp.channel_name_ok(name):
                raise hp.ProtoError("bad-request", "頻道名稱只能是英數、點、底線、減號，最多 32 字")
            if charter:
                try:
                    charter = hp.load_notice(charter.encode("utf-8"))
                except ValueError as e:
                    raise hp.ProtoError("bad-request", str(e).replace("須知", "公約")) from None
            if self.db.execute("SELECT 1 FROM channels WHERE name=?", (name,)).fetchone():
                raise hp.ProtoError("bad-request", f"頻道 {name} 已經有了")
            self.db.execute("INSERT INTO channels(name,charter,paused,created_at) VALUES(?,?,0,?)", (name, charter, self._t()))
            self.audit(actor, "channel-created", name)
            self._commit()
            return {"name": name}

    @atomic(immediate=True)
    def channel_add(self, name, handle, actor="admin"):
        with self._lock:
            self._channel(name)
            person = self._person(handle)
            if person["state"] != "active":
                raise hp.ProtoError("bad-request", "只能加已核准的人")
            if not hp.channel_name_ok(person["handle"]):
                raise hp.ProtoError("bad-request", "這個名稱不能進頻道：只收英數、點、底線、減號，最多 32 字")
            if not self._member(name, person["sub_key"]):
                self.db.execute("INSERT INTO channel_members(channel,sub_key,added_at) VALUES(?,?,?)", (name, person["sub_key"], self._t()))
                self.audit(actor, "channel-member-added", name, person["handle"])
            self._commit()
            return {"name": name, "handle": person["handle"]}

    @atomic(immediate=True)
    def channel_remove(self, name, handle, actor="admin"):
        with self._lock:
            self._channel(name)
            person = self._person(handle)
            if not self._member(name, person["sub_key"]):
                raise hp.ProtoError("not-found", f"{handle} 不在頻道 {name}")
            self._channel_drop(person, name)
            self.audit(actor, "channel-member-removed", name, person["handle"])
            self._commit()
            self._cond.notify_all()
            return {"name": name, "handle": person["handle"]}

    @atomic(immediate=True)
    def channel_pause(self, name, paused, actor="admin"):
        with self._lock:
            self._channel(name)
            self.db.execute("UPDATE channels SET paused=? WHERE name=?", (int(paused), name))
            self.audit(actor, "channel-paused" if paused else "channel-resumed", name)
            self._commit()
            self._cond.notify_all()
            return {"name": name, "paused": bool(paused)}

    def channel_list(self):
        with self._lock:
            out = []
            for c in self.db.execute("SELECT * FROM channels ORDER BY name").fetchall():
                members = [{"handle": p["handle"], "sessions": [
                    r["public"] for r in self.db.execute("SELECT public FROM channel_bindings WHERE channel=? AND sub_key=? ORDER BY public",
                                                         (c["name"], p["sub_key"]))]} for p in self._members(c["name"])]
                out.append({"name": c["name"], "paused": bool(c["paused"]), "created_at": c["created_at"], "members": members})
            return out

    # ---------- what the members' machines say, and what they are shown ----------

    def _set_bindings(self, m, person, payload, at):
        """Replace what this machine says it has joined (an older client says nothing: none). Only a member's entries are
        kept, a public name once per person; when a binding was first seen stays. The caller commits."""
        features = payload.get("features")
        able = isinstance(features, list) and hp.CHANNEL_FEATURE in features
        self.db.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (f"channel:{m['client_id']}", "1" if able else ""))
        old = {(r["channel"], r["session_id"]): r for r in
               self.db.execute("SELECT * FROM channel_bindings WHERE machine_id=?", (m["machine_id"],)).fetchall()}
        self.db.execute("DELETE FROM channel_bindings WHERE machine_id=?", (m["machine_id"],))  # the write lock, before any look
        kept = {}
        entries = payload.get("bindings") if able and person is not None else None
        for b in entries[:MAX_BINDINGS] if isinstance(entries, list) else ():
            if not isinstance(b, dict):
                continue
            channel, sid, public = b.get("channel"), b.get("session_id"), b.get("public")
            if not (hp.channel_name_ok(channel) and hp.valid_machine_id(sid) and hp.channel_name_ok(public)):
                continue
            key = (channel, sid)
            if key in kept or not self._member(channel, person["sub_key"]):
                continue
            if self.db.execute("SELECT 1 FROM channel_bindings WHERE channel=? AND sub_key=? AND public=?",
                               (channel, person["sub_key"], public)).fetchone():
                continue  # another machine of this person has the name: the later one is not taken
            chosen = hp.parse_time(b.get("primary"))
            self.db.execute("INSERT INTO channel_bindings(channel,sub_key,machine_id,session_id,public,primary_at,first_seen,status,updated)"
                            " VALUES(?,?,?,?,?,?,?,?,?)",
                            (channel, person["sub_key"], m["machine_id"], sid, public, hp.iso(chosen) if chosen else "",
                             old[key]["first_seen"] if key in old else at,
                             b.get("status") if b.get("status") in STATUSES else "", at))
            kept[key] = public
        handle = person["handle"] if person is not None else ""
        for key, public in kept.items():
            if key not in old:
                self.audit(m["client_id"], "channel-joined", key[0], f"{handle}/{public}")
        for key, row in old.items():
            if key not in kept:
                self.audit(m["client_id"], "channel-left", key[0], f"{handle}/{row['public']}")

    def _bound(self, channel, sub_key, public=""):
        """The binding a message to this person reaches: the named public session, else the primary one (the latest chosen
        with --primary, else the one seen first). Only on a machine that is still approved."""
        sql = ("SELECT b.*, m.owner AS owner, m.last_seen AS last_seen FROM channel_bindings b JOIN machines m ON m.machine_id=b.machine_id"
               " WHERE b.channel=? AND b.sub_key=? AND m.state='active'")
        args = (channel, sub_key)
        if public:
            sql, args = sql + " AND b.public=?", (*args, public)
        return self.db.execute(sql + " ORDER BY b.primary_at='', b.primary_at DESC, b.first_seen, b.rowid LIMIT 1", args).fetchone()

    def _channel_view(self, me):
        """The channels this machine's person is in: names, handles, public session names and busy or idle. Nothing about
        anybody's machine."""
        if self.version < 3 or me["kind"] != "person":
            return []
        out = []
        for c in self.db.execute("SELECT c.* FROM channels c JOIN channel_members m ON m.channel=c.name WHERE m.sub_key=?"
                                 " ORDER BY c.name", (me["person_sub_key"],)).fetchall():
            members = []
            for person in self._members(c["name"]):
                primary = self._bound(c["name"], person["sub_key"])
                rows = self.db.execute("SELECT b.*, m.last_seen AS last_seen FROM channel_bindings b JOIN machines m ON m.machine_id=b.machine_id"
                                       " WHERE b.channel=? AND b.sub_key=? AND m.state='active' ORDER BY b.public",
                                       (c["name"], person["sub_key"])).fetchall()
                members.append({"handle": person["handle"], "sessions": [
                    {"session": r["public"], "status": r["status"] if self._online(r["last_seen"]) else "offline",
                     "primary": r["public"] == primary["public"]} for r in rows]})
            bound = [r["session_id"] for r in self.db.execute(
                "SELECT session_id FROM channel_bindings WHERE channel=? AND machine_id=? ORDER BY session_id", (c["name"], me["machine_id"]))]
            out.append({"name": c["name"], "paused": bool(c["paused"]), "charter": c["charter"], "members": members, "bound": bound})
        return out

    @atomic
    def directory(self, p):
        """What /v1/peers answers: the owner's other machines, and the channels of whoever is asking."""
        with self._lock:
            peers = self.peers(p)
            return {"peers": peers, "channels": self._channel_view(self._active(p))}

    # ---------- leaving ----------

    def _channel_drop(self, person, channel=None):
        """This person is out of `channel` (None: of every channel): membership, bound sessions, and everything of theirs
        still waiting in it, both ways. A sender who stays is told their message was not delivered. The caller commits."""
        sub_key, handle, now = person["sub_key"], person["handle"], self._now()
        where, args = ("", ()) if channel is None else (" AND channel=?", (channel,))
        self.db.execute(f"DELETE FROM channel_members WHERE sub_key=?{where}", (sub_key, *args))
        self.db.execute(f"DELETE FROM channel_bindings WHERE sub_key=?{where}", (sub_key, *args))
        if not handle:
            return
        waiting = self.db.execute(f"SELECT * FROM envelopes WHERE channel IS NOT NULL AND (to_person=? OR sender_person=?)"
                                  f" AND state IN ('queued','delivered'){where}", (handle, handle, *args)).fetchall()
        for e in waiting:
            self.db.execute("UPDATE envelopes SET state='rejected', reason='not-joined', body=NULL WHERE id=?", (e["id"],))
            if e["kind"] == "message" and not e["hub"] and e["sender_person"] != handle:
                self._hub_receipt(e, "rejected", "not-joined", now)
