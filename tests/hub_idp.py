"""A fake identity provider for the device flow, on a loopback port: discovery, device authorization, token, revocation.
Access tokens are what hub.auth.StubVerifier takes (`stub.<device client>.<sub>`)."""
import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

CLIENT = "sampan-device"


class FakeIdp:
    def __init__(self, sub="sub-alice"):
        self.sub = sub
        self.script = []  # what the next device-code polls answer: "pending", "slow_down", "access_denied", ... then success
        self.refresh_mode = "ok"  # ok | invalid_grant | 500
        self.rotate = True
        self.refresh_extra = {}  # fields laid over the answer of a refresh
        self.refresh_tokens = set()
        self.requests, self.revoked, self.n = [], [], 0
        self.meta_override = {}
        self.device_override = {}  # fields laid over the device authorization answer
        idp = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def answer(self, status, payload):
                body = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                idp.requests.append((self.path, {}, self.headers.get("User-Agent")))
                if self.path == "/.well-known/openid-configuration":
                    return self.answer(200, {"issuer": idp.url, "device_authorization_endpoint": idp.url + "/device",
                                             "token_endpoint": idp.url + "/token", "revocation_endpoint": idp.url + "/revoke",
                                             **idp.meta_override})
                self.answer(404, {})

            def do_POST(self):
                form = {k: v[0] for k, v in parse_qs(self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()).items()}
                idp.requests.append((self.path, form, self.headers.get("User-Agent")))
                if self.path == "/device":
                    return self.answer(200, {"device_code": "dev-code", "user_code": "ABCD-EFGH", "interval": 5, "expires_in": 300,
                                             "verification_uri": idp.url + "/activate",
                                             "verification_uri_complete": idp.url + "/activate?c=ABCD-EFGH",
                                             **idp.device_override})
                if self.path == "/revoke":
                    idp.revoked.append(form.get("token"))
                    return self.answer(200, {})
                if form.get("grant_type") == "refresh_token":
                    if idp.refresh_mode == "500":
                        return self.answer(500, {})
                    if idp.refresh_mode != "ok" or form.get("refresh_token") not in idp.refresh_tokens:
                        return self.answer(400, {"error": "invalid_grant"})
                    if not idp.rotate:
                        return self.answer(200, {"access_token": idp.access(), "expires_in": 300})
                    idp.refresh_tokens.discard(form["refresh_token"])
                    return self.answer(200, {**idp.tokens(), **idp.refresh_extra})
                step = idp.script.pop(0) if idp.script else "ok"
                if step == "ok":
                    return self.answer(200, idp.tokens())
                if step == "500":
                    return self.answer(500, {})
                return self.answer(400, {"error": "authorization_pending" if step == "pending" else step})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def access(self):
        return f"stub.{CLIENT}.{self.sub}"

    def tokens(self):
        self.n += 1
        refresh = f"refresh-secret-{self.n}"
        self.refresh_tokens.add(refresh)
        name = self.sub.removeprefix("sub-")  # the account is whoever `sub` says: "sub-alice" is alice, "sub-bob" is bob
        claims = base64.urlsafe_b64encode(json.dumps({"sub": self.sub, "preferred_username": name}).encode()).decode().rstrip("=")
        return {"access_token": self.access(), "refresh_token": refresh, "expires_in": 300, "refresh_expires_in": 86400,
                "id_token": f"e30.{claims}.sig"}

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)
