#!/bin/bash
# Inside the hub container of scripts/linux-smoke/channel.sh: two fake identity providers (alice, bob) and a --dev hub.
[ -f /.dockerenv ] || { echo "only runs inside the container" >&2; exit 1; }
cd "$(dirname "$0")/../.."
uv run --python 3.12 python - <<'PY' > "$HOME/idp.log" 2>&1 &
import threading, time
from tests.hub_idp import FakeIdp
from http.server import ThreadingHTTPServer

for port, sub in ((9001, "sub-alice"), (9002, "sub-bob")):
    real = ThreadingHTTPServer.__init__

    def fixed(self, address, handler, *a, port=port, **kw):
        real(self, ("127.0.0.1", port), handler, *a, **kw)
    ThreadingHTTPServer.__init__ = fixed
    FakeIdp(sub)
    ThreadingHTTPServer.__init__ = real
while True:
    time.sleep(3600)
PY
exec sampan hub serve --dev --device-client sampan-device --roles-claim roles --require-role sampan --public-url http://127.0.0.1:8787 --db "$HOME/hub.db"
