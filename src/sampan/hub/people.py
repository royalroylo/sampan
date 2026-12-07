"""People (0.32): the usage notice they agree to, and what the administrator does with them. Mixed into HubCore."""
import hmac
import secrets
from datetime import timedelta

from .. import hubproto as hp
from .atomic import atomic
from .auditlog import clean

NOTICE_DEFAULT_LABEL = "default-1"
IDLE_AFTER = timedelta(days=7)  # an active machine unseen this long is pointed out when its person adds another
OWNER_CHARS = "abcdefghijklmnopqrstuvwxyz0123456789"


class PeopleMixin:
    # ---------- the hub's public origin and the usage notice ----------

    def set_public_origin(self, url):
        """The origin clients know this hub by (`--public-url`); the administrator's commands read it from the database."""
        self.set_meta("public_origin", hp.origin(url))

    def current_notice(self):
        row = self.db.execute("SELECT * FROM notices WHERE notice_id=?", (self.meta("notice_current", ""),)).fetchone()
        if row is None:
            return None
        return {"notice_id": row["notice_id"], "label": self.meta("notice_label"), "text": row["text"]}

    def notice_warning(self):
        return self.meta("notice_warning", "")

    def set_notice(self, path, label, *, edit=False):
        """Load the notice `hub serve` was given (path None: the built-in one). Returns the warnings; a file that cannot be
        used never makes the hub fall back to the built-in text, which would stop everyone and ask them to agree to the
        wrong words."""
        with self._lock:
            current, old_label = self.meta("notice_current", ""), self.meta("notice_label", "")
            if path is None:
                text, label = hp.default_notice(), NOTICE_DEFAULT_LABEL
            else:
                try:
                    with open(path, "rb") as fh:
                        text = hp.load_notice(fh.read(hp.NOTICE_MAX + 1))
                except (OSError, ValueError) as e:
                    why = str(e) if isinstance(e, ValueError) else (e.strerror or type(e).__name__)
                    rest = f"沿用資料庫裡的版本 {old_label}" if current else "還沒有任何版本，人的登入暫停"
                    return self._notice_warn(f"須知檔 {path} 不能用（{why}）：{rest}")
            new = hp.notice_id(text)
            if current and label == old_label and new != current and not edit:
                self.audit("hub", "notice-edit-ignored", label, new[:8])
                return self._notice_warn(f"須知內容改了、版本標籤還是 {label}：沒有套用。修錯字用 --notice-edit；要大家重新同意就換 --notice-version")
            self.db.execute("INSERT OR IGNORE INTO notices VALUES(?,?,?,?)", (new, label, text, self._t()))
            if not current:
                self.audit("hub", "notice-set", label, new[:8])
            elif label != old_label:
                self.audit("hub", "notice-changed", label, f"{old_label} -> {label} {new[:8]}")
            elif new != current:
                self.audit("hub", "notice-edited", label, new[:8])
            warning = []
            if path is None and current and old_label != label:
                warning = [f"沒有給 --notice-file，須知從 {old_label} 換成內建的 {label}：所有人要重新同意。要沿用就用 --notice-file 與 --notice-version {old_label} 重啟"]
            self._commit()
            for key, value in (("notice_current", new), ("notice_label", label), ("notice_warning", clean(" ".join(warning)))):
                self.set_meta(key, value)
            return warning

    def _notice_warn(self, text):
        self.set_meta("notice_warning", clean(text))
        return [text]

    # ---------- people ----------

    def _pcode(self, sub):
        """The code that tells the administrator which person is asking (from the subject alone)."""
        return self._derive("pcode", sub)[:6].upper()

    def _person_by_key(self, sub_key):
        return self.db.execute("SELECT * FROM people WHERE sub_key=?", (sub_key,)).fetchone()

    def _person(self, target):
        """A person by `#ref` or handle."""
        if target.startswith("#") and target[1:].isdigit():
            row = self.db.execute("SELECT * FROM people WHERE ref=?", (int(target[1:]),)).fetchone()
        else:
            row = self.db.execute("SELECT * FROM people WHERE handle=?", (target,)).fetchone()
        if row is None:
            raise hp.ProtoError("not-found", f"沒有這個人 {target}")
        return row

    @staticmethod
    def _needs_code(person):
        """Never approved, so never identified: waiting, or revoked while waiting (their code is then only listed here)."""
        return not (person["approved_at"] or person["handle"])

    def idle_machines(self, sub_key, but=None):
        cut = self._t(self._now() - IDLE_AFTER)
        rows = self.db.execute("SELECT * FROM machines WHERE person_sub_key=? AND state='active' AND last_seen<? ORDER BY ref", (sub_key, cut))
        return [f"#{r['ref']} {self.display(r)}" for r in rows if r["ref"] != but]

    def people(self):
        with self._lock:
            current = self.meta("notice_label")
            out = []
            for r in self.db.execute("SELECT * FROM people ORDER BY ref"):
                count = self.db.execute("SELECT COUNT(*) FROM machines WHERE person_sub_key=? AND state<>'revoked'", (r["sub_key"],)).fetchone()[0]
                out.append(dict(r, machines=count, pcode=self._pcode(r["sub"]) if self._needs_code(r) else None,
                                notice_ok=bool(current) and r["notice_label"] == current, idle=self.idle_machines(r["sub_key"])))
            return out

    def expected_code(self, target):
        """The verification code the hub computes for a person's machine. Never listed: the administrator types the one the
        user sends, and a hub that showed its own would offer a way around the comparison."""
        with self._lock:
            return self._expected(self._resolve(target))

    def _expected(self, row):
        origin = self.meta("public_origin")
        if not origin:
            raise hp.ProtoError("bad-request", "hub 還沒有 --public-url（用它重啟 hub serve 一次）")
        return hp.mcode(origin, row["machine_id"], row["commit_hash"], row["notice_id"])

    def _check_machine_code(self, row, code, actor):
        """`code` is what the user sent. A mismatch is written down without either code."""
        if not code:
            raise hp.ProtoError("bad-request", "要給使用者傳來的機器驗證碼")
        if not hp.code_matches(code, self._expected(row)):
            self.burst(f"code-mismatch:{row['ref']}", 300, actor, "code-mismatch", f"#{row['ref']}", "code mismatch")
            raise hp.ProtoError("bad-request", "碼不符：這台機器登記的 hub 網址可能與這個 hub 的 --public-url 不同，或碼抄錯。"
                                "不可改用 hub 列出的碼（hub 也不列）；請向本人重新取得，並核對完整網域")

    @atomic(immediate=True)
    def approve_person(self, target, code, handle, *, join_owner=None, confirm_join=False, first_machine=None,
                       machine_code=None, note="", actor="admin"):
        """Approve a person (and, with first_machine and its code, that one machine) in one step: every check comes before
        the first write, so a refusal leaves nothing half done."""
        with self._lock:
            person = self._person(target)
            if person["state"] == "active":
                raise hp.ProtoError("bad-request", "這個人已經核准了")
            # only someone approved before has had their identity checked (and a revoked person is shown no code again)
            if code or self._needs_code(person):
                if not hmac.compare_digest(str(code or "").strip().upper().encode("utf-8"), self._pcode(person["sub"]).encode("ascii")):
                    raise hp.ProtoError("bad-request", "人的驗證碼不符")
            if person["handle"]:
                if handle and handle != person["handle"]:
                    raise hp.ProtoError("bad-request", f"這個人的名稱是 {person['handle']}，不能改")
                handle = person["handle"]
            else:
                if not hp.valid_name(handle) or handle.startswith("#"):
                    raise hp.ProtoError("bad-request", "要給合規的 --handle")
                if self.db.execute("SELECT 1 FROM people WHERE handle=?", (handle,)).fetchone():
                    raise hp.ProtoError("bad-request", f"名稱 {handle} 已經用過（撤銷也不釋出）")
            label = self.meta("notice_label")
            # a revoked person cannot sign in to agree to a newer notice; every machine of theirs has to before it registers
            agreed = person["notice_label"] == label or (person["state"] == "revoked" and person["notice_label"])
            if not label or not agreed:
                raise hp.ProtoError("bad-request", "沒有目前版本使用須知的同意記錄，不能核准")
            if join_owner:
                if not confirm_join:
                    raise hp.ProtoError("bad-request", f"併入 {join_owner} 會看到它所有的機器與 session：確認現有成員同意後加 --confirm-join")
                if join_owner.startswith("pending:") or not (
                        join_owner == "self" or self.db.execute("SELECT 1 FROM machines WHERE owner=?", (join_owner,)).fetchone()
                        or self.db.execute("SELECT 1 FROM people WHERE owner=?", (join_owner,)).fetchone()):
                    raise hp.ProtoError("bad-request", f"沒有 owner {join_owner}")
            owner = join_owner or person["owner"] or "o-" + "".join(secrets.choice(OWNER_CHARS) for _ in range(6))
            shared = not join_owner and person["owner"] and self._shared_owner(owner, person["sub_key"])
            if shared and not confirm_join:  # going back into an owner others use is joining it again
                raise hp.ProtoError("bad-request", f"{owner} 還有別人在用，重新核准等於再併入一次：確認現有成員同意後加 --confirm-join")
            first = None
            if first_machine:
                if not first_machine.startswith("#"):
                    raise hp.ProtoError("bad-request", "--and-first-machine 要指定機器的 #ref")
                first = self._resolve(first_machine)
                if first["person_sub_key"] != person["sub_key"] or first["state"] != "pending":
                    raise hp.ProtoError("bad-request", "那不是這個人等核准的機器")
                self._check_machine_code(first, machine_code, actor)
            theirs = self.db.execute("SELECT * FROM machines WHERE person_sub_key=? AND state<>'revoked'", (person["sub_key"],)).fetchall()
            self._check_room(owner, [r["name"] for r in theirs])
            now = self._t()
            self.db.execute("UPDATE people SET state='active', handle=?, owner=?, approved_at=?, approved_by=?, revoked_at=NULL, note=? WHERE sub_key=?",
                            (handle, owner, now, actor, clean(note), person["sub_key"]))
            self.db.execute("UPDATE machines SET owner=? WHERE person_sub_key=? AND state<>'revoked'", (owner, person["sub_key"]))
            self.audit(actor, "person-approved", handle, f"owner={owner} notice={person['notice_label']} {clean(note)}".strip())
            if join_owner or shared:
                self.audit(actor, "owner-joined", owner, f"new member {handle}")
            if first is not None:
                self.db.execute("UPDATE machines SET state='active', approved_at=?, approved_by=? WHERE client_id=?",
                                (now, actor, first["client_id"]))
                self.audit(actor, "machine-approved", f"{owner}/{first['name']}")
            self._commit()
            self._cond.notify_all()
            return {"handle": handle, "owner": owner, "machine": f"{owner}/{first['name']}" if first is not None else None}

    def _shared_owner(self, owner, sub_key):
        """Whether anyone but this person is under `owner` (`self` always: it is the administrator's)."""
        return owner == "self" or bool(
            self.db.execute("SELECT 1 FROM people WHERE owner=? AND sub_key<>? AND state<>'revoked'", (owner, sub_key)).fetchone()
            or self.db.execute("SELECT 1 FROM machines WHERE owner=? AND state<>'revoked' AND COALESCE(person_sub_key,'')<>?",
                               (owner, sub_key)).fetchone())

    def _check_room(self, owner, names):
        """Whether these machine names can move under `owner`: no clash, and not past the owner's machine limit."""
        taken = [r["name"] for r in self.db.execute("SELECT name FROM machines WHERE owner=? AND state<>'revoked'", (owner,))]
        clash = sorted(set(taken) & set(names))
        if clash:
            raise hp.ProtoError("name-taken", f"{owner} 已經有 {'、'.join(clash)}：請那台機器改名後再核准")
        if len(taken) + len(names) > self.limits.owner_machines:
            self.note_limit(owner, "owner-machines")
            raise hp.ProtoError("rate-limited", f"{owner} 的機器數會超過 {self.limits.owner_machines}")

    @atomic(immediate=True)
    def revoke_person(self, target, *, actor="admin", reason=""):
        """Refuse this person and every machine of theirs from now on. The handle is never given to anyone else."""
        with self._lock:
            person = self._person(target)
            name = person["handle"] or f"#{person['ref']}"
            if person["state"] == "revoked":
                return {"name": name, "state": "revoked", "already": True}
            self.db.execute("UPDATE people SET state='revoked', revoked_at=? WHERE sub_key=?", (self._t(), person["sub_key"]))
            if self.version >= 3:  # before the machines: their channel messages are told of as `not-joined`
                self._channel_drop(person)
            for r in self.db.execute("SELECT * FROM machines WHERE person_sub_key=? AND state<>'revoked'", (person["sub_key"],)).fetchall():
                self._revoke_row(r, actor, reason)
            self.audit(actor, "person-revoked", name, reason)
            self._commit()
            self._cond.notify_all()
            return {"name": name, "state": "revoked"}



