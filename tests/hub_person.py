"""Shared by the 0.32 hub tests: a hub with the person flow on, and a signed-in person's machine."""
import secrets

from sampan import hubproto as hp
from sampan.hub.core import Principal
from tests.hub_helpers import hello_payload, new_hub

PUBLIC = "https://hub.example.com"


def person_hub(clock=None, limits=None, path=None):
    hub, clock, path = new_hub(clock, limits, path)
    hub.set_public_origin(PUBLIC)
    hub.set_notice(None, None)
    return hub, clock, path


class Device:
    """One machine of one person: its secret, and what it sends."""

    def __init__(self, sub, name="laptop", machine_id=None, origin=PUBLIC):
        self.sub, self.name = f"sub-{sub}", name
        self.machine_id = machine_id or f"id-{sub}-{name}"
        self.origin = origin
        self.secret = secrets.token_bytes(32)
        self.shown = ""  # the notice id this machine showed its user

    @property
    def key(self):
        return hp.bound_key(self.secret, self.origin)

    def who(self, key=None, machine_id=None):
        return Principal("", self.sub, kind="person", label=self.sub.removeprefix("sub-"), machine_id=self.machine_id if machine_id is None else machine_id,
                         machine_key=self.key if key is None else key)

    def payload(self, hub, *, consent=True, **kw):
        out = hello_payload(self.name, **{k: v for k, v in kw.items() if k == "published"})
        out.update(machine_id=self.machine_id, commit=hp.commit_of(self.key))
        if consent is True:
            self.shown = hub.current_notice()["notice_id"]
            out["consent"] = {"notice": self.shown}
        elif consent:
            out["consent"] = consent
        out.update({k: v for k, v in kw.items() if k != "published"})
        return out

    def hello(self, hub, **kw):
        return hub.hello(self.who(), self.payload(hub, **kw))

    def code(self):
        return hp.mcode(self.origin, self.machine_id, hp.commit_of(self.key), self.shown)


def person_row(hub, device):
    return next(p for p in hub.people() if p["sub"] == device.sub)


def machine_row(hub, device):
    return next(m for m in hub.machines() if m["machine_id"] == device.machine_id)


def enroll(hub, device, handle, **kw):
    """hello, then the administrator approves the person and this first machine."""
    answer = device.hello(hub)
    ref = person_row(hub, device)["ref"]
    hub.approve_person(f"#{ref}", answer["pcode"], handle, first_machine=f"#{machine_row(hub, device)['ref']}",
                       machine_code=device.code(), **kw)
    device.hello(hub)  # published is only kept once active
    return device
