"""Fake identity providers for the device flow (tests/hub_idp.FakeIdp, from a checkout), one per account.

  fakeidp.py PORTFILE SUB...
  fakeidp.py --check          exit 0 when FakeIdp can be loaded, 3 when not

Writes `<sub> <port>` lines to PORTFILE once they are all listening, then runs until it is killed. Exits 3 when the checkout's
tests/ folder is not there (an installed sampan has none). Standard library only."""
import os
import sys
import time


def load_fake_idp():
    """FakeIdp from the checkout's tests/hub_idp.py, loaded by path: importing the `tests` package would set up its own
    temporary folder (which the drill must not leave behind). None when there is no such file."""
    import importlib.util
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tests", "hub_idp.py")
    if not os.path.isfile(path):
        return None
    spec = importlib.util.spec_from_file_location("drill_hub_idp", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.FakeIdp


def main(port_file, subs):
    FakeIdp = load_fake_idp()
    if FakeIdp is None:
        return 3
    idps = [(sub, FakeIdp(sub)) for sub in subs]
    tmp = port_file + ".part"
    with open(tmp, "w", encoding="utf-8") as fh:
        for sub, idp in idps:
            fh.write(f"{sub} {idp.server.server_address[1]}\n")
    os.replace(tmp, port_file)
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    if sys.argv[1:] == ["--check"]:
        sys.exit(0 if load_fake_idp() else 3)
    sys.exit(main(sys.argv[1], sys.argv[2:]))
