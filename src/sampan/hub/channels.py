"""Channels (0.33): messages between different people. The administrator makes a channel and adds people; each member's
machine says in hello which of its sessions joined; envelopes are routed by those records. Mixed into HubCore.

Nothing handed to another person names a machine, an account or an owner: only the channel, the sender's handle and the
public name of their session.
"""
from .. import hubproto as hp
from .atomic import atomic

NO_SUCH = "沒有頻道 {name}"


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
