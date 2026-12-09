"""Channels (0.33): messages between different people. The administrator makes a channel and adds people; each member's
machine says in hello which of its sessions joined; envelopes are routed by those records. Mixed into HubCore.

Nothing handed to another person names a machine, an account or an owner: only the channel, the sender's handle and the
public name of their session.
"""
from datetime import timedelta

from .. import hubproto as hp
from .atomic import atomic

NO_SUCH = "沒有頻道 {name}"
ARCHIVED = "頻道 {name} 已封存"
ARCHIVE_KEY = "channel-archived:{name}"  # in meta: archiving is its own mark, not a paused channel without members
FINGERPRINT = 12
MAX_BINDINGS = 50  # of one machine
STATUSES = ("idle", "busy", "offline")
BINDING_LINES_A_DAY = 200  # join and leave lines of one person in the audit trail: a client chooses how often it changes its list


class ChannelMixin:
    def _channel(self, name):
        row = self.db.execute("SELECT * FROM channels WHERE name=?", (name,)).fetchone()
        if row is None:
            raise hp.ProtoError("not-found", NO_SUCH.format(name=name))
        return row

    def _archived(self, name):
        return self.meta(ARCHIVE_KEY.format(name=name)) is not None

    def _open_channel(self, name):
        """The channel, for a change that an archived one does not take."""
        row = self._channel(name)
        if self._archived(name):
            raise hp.ProtoError("bad-request", ARCHIVED.format(name=name))
        return row

    def _member(self, channel, sub_key):
        return self.db.execute("SELECT 1 FROM channel_members WHERE channel=? AND sub_key=?", (channel, sub_key)).fetchone() is not None

    def _seat(self, channel, m):
        """Which membership, on which registration of this machine (None: not a member): both a removal and a revoke make
        what was joined before count no more. Only ever told to that machine."""
        row = self.db.execute("SELECT seat FROM channel_members WHERE channel=? AND sub_key=?", (channel, m["person_sub_key"])).fetchone()
        return None if row is None else f"{row['seat']}.{m['ref']}"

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
            if not charter:
                charter = ""  # never b"": a stored BLOB is not JSON and would break every member's list
            else:
                try:
                    charter = hp.load_notice(charter if isinstance(charter, bytes) else charter.encode("utf-8"))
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
            self._open_channel(name)
            person = self._person(handle)
            if person["state"] != "active":
                raise hp.ProtoError("bad-request", "只能加已核准的人")
            if not hp.channel_name_ok(person["handle"]):
                raise hp.ProtoError("bad-request", "這個名稱不能進頻道：只收英數、點、底線、減號，最多 32 字")
            if not self._member(name, person["sub_key"]):
                self.db.execute("INSERT INTO channel_members(channel,sub_key,added_at,seat) VALUES(?,?,?,?)",
                                (name, person["sub_key"], self._t(), hp.new_id()))
                self.audit(actor, "channel-member-added", name, person["handle"])
            self._commit()
            return {"name": name, "handle": person["handle"]}

    @atomic(immediate=True)
    def channel_remove(self, name, handle, actor="admin"):
        with self._lock:
            self._open_channel(name)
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
            self._open_channel(name)
            self.db.execute("UPDATE channels SET paused=? WHERE name=?", (int(paused), name))
            self.audit(actor, "channel-paused" if paused else "channel-resumed", name)
            self._commit()
            self._cond.notify_all()
            return {"name": name, "paused": bool(paused)}

    @atomic(immediate=True)
    def channel_charter(self, name, charter, reconsent=True, actor="admin"):
        """Replace the charter (the file's bytes). By default every member must agree again, and that is true the moment this
        commits: a new seat for each, no binding left, nothing still waiting or handed over stands (so no old session
        sends or receives before any machine has heard). Members stay. reconsent False: the text only.
        {changed, reconsent}."""
        with self._lock:
            row = self._open_channel(name)
            try:
                text = hp.load_notice(charter if isinstance(charter, bytes) else charter.encode("utf-8"))
            except ValueError as e:
                raise hp.ProtoError("bad-request", str(e).replace("須知", "公約")) from None
            if text == row["charter"]:
                return {"changed": False, "reconsent": False}
            if reconsent:
                self._channel_reset(name)
                for m in self.db.execute("SELECT rowid AS r FROM channel_members WHERE channel=?", (name,)).fetchall():
                    self.db.execute("UPDATE channel_members SET seat=? WHERE rowid=?", (hp.new_id(), m["r"]))
            self.db.execute("UPDATE channels SET charter=? WHERE name=?", (text, name))
            self.audit(actor, "channel-charter-changed", name,
                       (f"old={self._fingerprint(row['charter'])} new={self._fingerprint(text)} "
                        f"len={len(row['charter'])}->{len(text)} reconsent={'yes' if reconsent else 'no'}")[:200])
            self._commit()
            self._cond.notify_all()
            return {"changed": True, "reconsent": bool(reconsent)}

    def _fingerprint(self, text):
        """Which charter, without saying what it is: keyed with the hub's secret, so a short or guessable text is not
        recovered from the audit trail."""
        return self._derive("charter", text)[:FINGERPRINT]

    @atomic(immediate=True)
    def channel_archive(self, name, actor="admin"):
        """Close a channel for good: paused, no member, nothing waiting, the name kept. {name, already}."""
        with self._lock:
            self._channel(name)
            if self._archived(name):
                return {"name": name, "already": True}
            self._channel_reset(name)
            self.db.execute("DELETE FROM channel_members WHERE channel=?", (name,))
            self.db.execute("UPDATE channels SET paused=1 WHERE name=?", (name,))
            self.set_meta(ARCHIVE_KEY.format(name=name), self._t())
            self.audit(actor, "channel-archived", name)
            self._commit()
            self._cond.notify_all()
            return {"name": name, "already": False}

    def channel_show(self, name):
        with self._lock:
            try:
                c = self._channel(name)
            except hp.ProtoError:
                names = [r["name"] for r in self.db.execute("SELECT name FROM channels ORDER BY name")]
                raise hp.ProtoError("not-found", f"沒有這個頻道 {name}；現有頻道：" + ("、".join(names) or "（無）")) from None
            return {**self._summary(c), "charter": c["charter"]}

    def _summary(self, c):
        members = [{"handle": p["handle"], "sessions": [
            r["public"] for r in self.db.execute("SELECT public FROM channel_bindings WHERE channel=? AND sub_key=? ORDER BY public",
                                                 (c["name"], p["sub_key"]))]} for p in self._members(c["name"])]
        return {"name": c["name"], "paused": bool(c["paused"]), "archived": self._archived(c["name"]), "created_at": c["created_at"],
                "members": members}

    def channel_list(self, all=False):
        with self._lock:
            out = [self._summary(c) for c in self.db.execute("SELECT * FROM channels ORDER BY name").fetchall()]
            return out if all else [c for c in out if not c["archived"]]

    # ---------- what the members' machines say, and what they are shown ----------

    def _set_bindings(self, m, person, payload, at):
        """Replace what this machine says it has joined (an older client says nothing: none). Only entries joined under the
        member's current seat are kept, a public name once per person; when a binding was first seen stays. The caller commits."""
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
            seat = self._seat(channel, m)
            if key in kept or seat is None or b.get("seat") != seat:  # joined before a removal, or by another account
                if seat is not None and key not in kept:
                    self._note_old_seat(m, person, channel, public, b.get("seat"), seat)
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
        changes = [("channel-joined", key[0], public) for key, public in kept.items() if key not in old]
        changes += [("channel-left", key[0], row["public"]) for key, row in old.items() if key not in kept]
        if changes:
            self._audit_bindings(m, handle, changes)

    def _note_old_seat(self, m, person, channel, public, told, seat):
        """A machine still says it joined under an earlier seat of the member (the charter changed, or the member was removed
        and added again): the audit trail says why it was left out, once for each machine, channel and current seat. A
        machine that is no longer a member, or re-registered (another ref), is not this."""
        if not isinstance(told, str) or told.partition(".")[0] == seat.partition(".")[0]:
            return
        key, now_seat = f"seat-changed:{m['machine_id']}:{channel}", seat.partition(".")[0]
        if self.meta(key) == now_seat:
            return
        self.db.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, now_seat))
        self.audit(m["client_id"], "channel-binding-ignored", channel, f"seat-changed {person['handle']}/{public}")

    def _audit_bindings(self, m, handle, changes):
        """One line a change, up to BINDING_LINES_A_DAY for a person (their machines together); then one line that says
        the rest of the day is not written. Does not commit."""
        key = f"binding-lines:{m['person_sub_key'] or m['client_id']}"
        day = self._now().strftime("%Y-%m-%d")
        seen_day, _, count = (self.meta(key) or "").partition(" ")
        written = int(count) if seen_day == day else 0
        for action, channel, public in changes:
            if written < BINDING_LINES_A_DAY:
                self.audit(m["client_id"], action, channel, f"{handle}/{public}")
            elif written == BINDING_LINES_A_DAY:
                self.audit(m["client_id"], "limit", handle, "channel-binding-audit")
            written += 1
        self.db.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, f"{day} {min(written, BINDING_LINES_A_DAY + 1)}"))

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
            out.append({"name": c["name"], "paused": bool(c["paused"]), "charter": c["charter"], "members": members, "bound": bound,
                        "seat": self._seat(c["name"], me)})
        return out

    @atomic
    def directory(self, p):
        """What /v1/peers answers: the owner's other machines, and the channels of whoever is asking."""
        with self._lock:
            peers = self.peers(p)
            return {"peers": peers, "channels": self._channel_view(self._active(p))}

    # ---------- envelopes ----------

    @staticmethod
    def _channel_envelope(r):
        """What the other person's machine is handed: these fields and no others."""
        env = {"v": hp.PROTO, "id": r["id"], "kind": r["kind"], "to": {"machine": r["to_machine"], "session": r["to_session"]},
               "channel": r["channel"], "from": {"person": r["sender_person"], "session": r["sender_public"] or ""},
               "created": r["created"], "expires": r["expires"], "body": r["body"] or "", "body_len": r["body_len"] or 0,
               "stamp": {"hub": bool(r["hub"])}}
        if r["kind"] == "reply":
            env.update(in_reply_to=r["in_reply_to"], status=r["status"], reason=r["reason"] or "")
        if r["kind"] == "receipt":
            env.update(ref=r["ref"], phase=r["phase"], reason=r["reason"] or "")
        return env

    def _channel_receipt(self, orig, phase, reason, now):
        """The hub's receipt for a channel message, to a sender who is still in the channel."""
        sender = self.db.execute("SELECT * FROM people WHERE handle=?", (orig["sender_person"],)).fetchone()
        if sender is None or not self._member(orig["channel"], sender["sub_key"]):
            return
        code = "" if phase == "taken" else "expired" if phase == "expired" else hp.reason_code(reason)
        self.db.execute(
            "INSERT INTO envelopes(id,kind,from_name,from_session,owner,to_machine,to_session,created,expires,state,body,body_len,"
            "phase,ref,reason,stamped_at,hub,channel,sender_person,sender_public,to_person,to_public,sender_owner)"
            " VALUES(?,'receipt','hub','',?,?,?,?,?,'queued','',0,?,?,?,?,1,?,?,?,?,?,?)",
            (hp.new_id(), orig["sender_owner"], orig["from_machine"], orig["from_session"], self._t(now),
             self._t(now + hp.EXPIRY_PERSON), phase, orig["id"], code, self._t(now), orig["channel"], orig["to_person"],
             orig["to_public"], orig["sender_person"], orig["sender_public"], orig["sender_owner"]))
        self._cond.notify_all()

    def _count_envelopes(self, where, *args):
        return self.db.execute(f"SELECT COUNT(*) FROM envelopes WHERE channel IS NOT NULL AND hub=0 AND {where}", args).fetchone()[0]

    def _channel_full(self, to_machine, size):
        row = self.db.execute("SELECT COUNT(*) n, COALESCE(SUM(size),0) b FROM envelopes WHERE to_machine=? AND channel IS NOT NULL"
                              " AND hub=0 AND state IN ('queued','delivered')", (to_machine,)).fetchone()
        return row["n"] + 1 > hp.CHANNEL_MAILBOX_CAP or row["b"] + size > hp.CHANNEL_MAILBOX_BYTES

    def _channel_limits(self, channel, sender, to_person, to_machine, size, now):
        """The brakes on messages (replies and receipts are not counted: one each per message)."""
        hour, day = self._t(now - timedelta(hours=1)), self._t(now - timedelta(days=1))
        sent = "channel=? AND kind='message' AND sender_person=? AND stamped_at>?"
        for what, full in (
                ("channel-hourly", lambda: self._count_envelopes(sent, channel, sender, hour) >= hp.CHANNEL_HOURLY),
                ("channel-daily", lambda: self._count_envelopes(sent, channel, sender, day) >= hp.CHANNEL_DAILY),
                ("channel-total", lambda: self._count_envelopes("channel=? AND kind='message' AND stamped_at>?", channel, day)
                 >= hp.CHANNEL_TOTAL_DAILY),
                ("channel-untaken", lambda: self._count_envelopes(
                    "kind='message' AND sender_person=? AND to_person=? AND state IN ('queued','delivered')", sender, to_person)
                 >= hp.CHANNEL_UNTAKEN),
                ("channel-mailbox", lambda: self._channel_full(to_machine, size))):
            if full():
                self.note_limit(f"{channel}/{sender}", what)
                raise hp.ProtoError("channel-limit")

    def _send_channel(self, p, m, fields, digest, now):
        """A channel envelope of an active machine, already validated and not seen before. Everyone who may not send it
        gets the same `unknown-target`, whatever the reason (a member alone is told the channel is paused)."""
        denied = hp.ProtoError("unknown-target")
        if not self.db.in_transaction:
            self.db.execute("BEGIN IMMEDIATE")  # membership looked at and the envelope written as one step
        name, kind = fields["to"]["channel"], fields["kind"]
        channel = self.db.execute("SELECT * FROM channels WHERE name=?", (name,)).fetchone()
        if channel is None or m["kind"] != "person" or not self._member(name, m["person_sub_key"]):
            raise denied
        me = self._person_by_key(m["person_sub_key"])["handle"]
        size = hp.envelope_size(fields)
        if kind == "message":
            mine = self.db.execute("SELECT * FROM channel_bindings WHERE channel=? AND machine_id=? AND session_id=?",
                                   (name, m["machine_id"], fields["from_session_id"])).fetchone()
            if mine is None:
                raise denied
            if channel["paused"]:
                raise hp.ProtoError("channel-paused")
            to = fields["to"]
            person = self.db.execute("SELECT * FROM people WHERE handle=? AND state='active'", (to["person"],)).fetchone()
            if person is None or person["sub_key"] == m["person_sub_key"] or not self._member(name, person["sub_key"]):
                raise denied
            target = self._bound(name, person["sub_key"], to["session"])
            if target is None:
                raise denied
            self._channel_limits(name, me, person["handle"], target["machine_id"], size, now)
            route = {"owner": target["owner"], "to_machine": target["machine_id"], "to_session": target["session_id"],
                     "from_session": mine["session_id"], "sender_public": mine["public"], "to_person": person["handle"],
                     "to_public": target["public"]}
        else:
            ref = fields["in_reply_to"] if kind == "reply" else fields["ref"]
            orig = self.db.execute("SELECT * FROM envelopes WHERE id=? AND channel=? AND kind='message' AND to_machine=? AND to_person=?"
                                   " AND state IN ('delivered','taken')", (ref, name, m["machine_id"], me)).fetchone()
            if orig is None:
                raise denied
            sender = self.db.execute("SELECT * FROM people WHERE handle=? AND state='active'", (orig["sender_person"],)).fetchone()
            there = self.db.execute("SELECT 1 FROM machines WHERE machine_id=? AND state='active'", (orig["from_machine"],)).fetchone()
            if sender is None or there is None or not self._member(name, sender["sub_key"]):
                raise denied
            column = "in_reply_to" if kind == "reply" else "ref"
            if self._count_envelopes(f"channel=? AND kind=? AND {column}=?", name, kind, ref):
                raise hp.ProtoError("bad-envelope", "這則已經回過了")
            if self._channel_full(orig["from_machine"], size):
                raise hp.ProtoError("mailbox-full")
            route = {"owner": orig["sender_owner"], "to_machine": orig["from_machine"], "to_session": orig["from_session"],
                     "from_session": orig["to_session"], "sender_public": orig["to_public"], "to_person": orig["sender_person"],
                     "to_public": orig["sender_public"]}
        self._quota(m, size)
        stamped = self._t(now)
        answers = kind != "message"  # a message carries none of these, whatever a client put there
        row = {"id": fields["id"], "kind": kind, "from_machine": m["machine_id"], "from_name": "", "channel": name,
               "sender_person": me, "sender_owner": m["owner"], "in_reply_to": fields.get("in_reply_to") if answers else None,
               "ref": fields.get("ref") if answers else None,
               # in the hub's own spelling: expiry is compared as text, and an offset would sort as a later time
               "created": hp.iso(hp.parse_time(fields["created"])), "expires": hp.iso(hp.parse_time(fields["expires"])), "state": "queued", "body": fields.get("body") or "",
               "body_len": len(fields.get("body") or ""), "size": size, "status": fields.get("status") if answers else None,
               "phase": fields.get("phase") if answers else None, "reason": (fields.get("reason") or "") if answers else "", "digest": digest, "stamped_at": stamped, **route}
        self.db.execute(f"INSERT INTO envelopes({','.join(row)}) VALUES({','.join('?' * len(row))})", tuple(row.values()))
        self._commit()
        self._cond.notify_all()
        return {"id": fields["id"], "accepted_at": stamped, "duplicate": False, "state": "queued"}

    # ---------- leaving ----------

    def _channel_withdrawn(self, orig, now):
        """Tell the machine that was handed a message that it no longer stands: its sender is out. The sender may be back
        before that machine's next channel list, so the list alone would not say."""
        self.db.execute(
            "INSERT INTO envelopes(id,kind,from_name,from_session,owner,to_machine,to_session,created,expires,state,body,body_len,"
            "phase,ref,reason,stamped_at,hub,channel,sender_person,sender_public,to_person,to_public,sender_owner)"
            " VALUES(?,'receipt','hub','',?,?,?,?,?,'queued','',0,'rejected',?,'not-joined',?,1,?,?,?,?,?,?)",
            (hp.new_id(), orig["owner"], orig["to_machine"], orig["to_session"], self._t(now), self._t(now + hp.EXPIRY_PERSON),
             orig["id"], self._t(now), orig["channel"], orig["sender_person"], orig["sender_public"], orig["to_person"],
             orig["to_public"], orig["sender_owner"]))
        self._cond.notify_all()

    def _close_taken(self, where, args, tell, now):
        """Messages already handed over (state taken) take no reply or receipt any more, not even after the same person or
        machine is back. Where `tell` says the sender stays, they are told unless they have the reply in hand (one still on
        its way is dropped, and their machine ignores the word about a message it already finished); otherwise the receiving
        machine is. The caller commits."""
        taken = self.db.execute(f"SELECT * FROM envelopes WHERE channel IS NOT NULL AND kind='message' AND state='taken' AND {where}",
                                args).fetchall()
        for e in taken:
            self.db.execute("UPDATE envelopes SET state='rejected', reason='not-joined', body=NULL WHERE id=?", (e["id"],))
            answered = self.db.execute("SELECT 1 FROM envelopes WHERE channel IS NOT NULL AND kind='reply' AND in_reply_to=?"
                                       " AND state='taken'", (e["id"],)).fetchone()
            if not tell(e):
                self._channel_withdrawn(e, now)
            elif answered is None:
                self._channel_receipt(e, "rejected", "not-joined", now)

    def _channel_reset(self, channel):
        """Everything of this channel that was joined or is on its way stands no more, all at once: bindings, what waits
        (queued, delivered), what was handed over (taken). Members stay. The messages are voided first, then the words
        about them are written: each sender is told (unless the reply is in hand), and the machine that was handed a
        message is always told it was withdrawn, whoever sent it. The caller commits."""
        now = self._now()
        self.db.execute("DELETE FROM channel_bindings WHERE channel=?", (channel,))
        live = self.db.execute("SELECT * FROM envelopes WHERE channel=? AND state IN ('queued','delivered','taken')", (channel,)).fetchall()
        void = [e for e in live if not (e["hub"] and e["phase"] in ("rejected", "expired"))  # the hub's word of failure stays
                and (e["state"] != "taken" or e["kind"] == "message")]  # a reply or receipt already taken is in its hands
        answered = {e["in_reply_to"] for e in live if e["kind"] == "reply" and e["state"] == "taken"}
        for e in void:
            self.db.execute("UPDATE envelopes SET state='rejected', reason='not-joined', body=NULL WHERE id=?", (e["id"],))
        for e in (e for e in void if e["kind"] == "message" and not e["hub"]):
            if e["state"] in ("delivered", "taken"):  # it may be stored there already
                self._channel_withdrawn(e, now)
            if e["id"] not in answered:
                self._hub_receipt(e, "rejected", "not-joined", now)

    def _channel_drop(self, person, channel=None):
        """This person is out of `channel` (None: of every channel): membership, bound sessions, everything of theirs still
        waiting in it, both ways, and the replies to what was already handed over. A sender who stays is told. The caller
        commits."""
        sub_key, handle, now = person["sub_key"], person["handle"], self._now()
        where, args = ("", ()) if channel is None else (" AND channel=?", (channel,))
        self.db.execute(f"DELETE FROM channel_members WHERE sub_key=?{where}", (sub_key, *args))
        self.db.execute(f"DELETE FROM channel_bindings WHERE sub_key=?{where}", (sub_key, *args))
        if not handle:
            return
        waiting = self.db.execute(f"SELECT * FROM envelopes WHERE channel IS NOT NULL AND (to_person=? OR sender_person=?)"
                                  f" AND state IN ('queued','delivered'){where}", (handle, handle, *args)).fetchall()
        for e in waiting:
            # the hub's own word that something failed or no longer stands, to someone who stays, is never taken back
            if e["hub"] and e["phase"] in ("rejected", "expired") and e["to_person"] != handle:
                continue
            self.db.execute("UPDATE envelopes SET state='rejected', reason='not-joined', body=NULL WHERE id=?", (e["id"],))
            if e["kind"] == "message" and not e["hub"]:
                if e["sender_person"] != handle:
                    self._hub_receipt(e, "rejected", "not-joined", now)
                elif e["state"] == "delivered":  # it may be stored there already
                    self._channel_withdrawn(e, now)
        self._close_taken(f"(to_person=? OR sender_person=?){where}", (handle, handle, *args),
                          lambda e: e["sender_person"] != handle, now)
