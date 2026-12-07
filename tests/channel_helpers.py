"""Shared by the channel tests: a hub with two signed-in people of different owners (alice, bob) in one channel, each with
one machine, and what their machines send."""
from sampan import hubproto as hp
from tests.hub_person import Device, enroll, person_hub

FEATURES = ["channel"]


def binding(session_id="sid-1", public="api", channel="team", primary="", status="idle"):
    return {"channel": channel, "session_id": session_id, "public": public, "primary": primary, "status": status}


def seats(hub, device):
    return {c["name"]: c["seat"] for c in hub.directory(device.who())["channels"]}


def hello(hub, device, bindings=(), features=FEATURES):
    """A binding without a seat of its own says the current one, as a join made now would."""
    if bindings:
        current = seats(hub, device)
        bindings = [dict(b, seat=current.get(b["channel"], "")) if isinstance(b, dict) and "seat" not in b else b for b in bindings]
    kw = {"bindings": list(bindings)}
    if features is not None:
        kw["features"] = features
    return device.hello(hub, **kw)


def channel_hub(case, channel="team", clock=None, limits=None, join=False):
    """(hub, clock, alice's machine, bob's machine). channel None: no channel yet. join: each has bound one session
    (alice: sid-a "web", bob: sid-b "api")."""
    hub, clock, _ = person_hub(clock=clock, limits=limits)
    case.addCleanup(hub.close)
    alice, bob = enroll(hub, Device("alice"), "alice"), enroll(hub, Device("bob"), "bob")
    if channel:
        hub.channel_create(channel)
        hub.channel_add(channel, "alice")
        hub.channel_add(channel, "bob")
    if join:
        hello(hub, alice, [binding("sid-a", "web", channel)])
        hello(hub, bob, [binding("sid-b", "api", channel)])
    return hub, clock, alice, bob


def message(clock, person="bob", session="api", body="hello", from_session_id="sid-a", channel="team", **kw):
    return hp.new_channel_envelope("message", channel, now=clock(), person=person, session=session, body=body,
                                   from_session_id=from_session_id, **kw)


def reply(clock, ref, body="done", status="done", reason="", channel="team", **kw):
    return hp.new_channel_envelope("reply", channel, now=clock(), in_reply_to=ref, body=body, status=status, reason=reason, **kw)


def receipt(clock, ref, channel="team"):
    return hp.new_channel_envelope("receipt", channel, now=clock(), ref=ref, phase="sent")


def send(hub, device, env):
    return hub.send(device.who(), env)


def fetch(hub, device):
    return hub.fetch(device.who())
