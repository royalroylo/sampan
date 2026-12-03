"""A stand-in token endpoint for the drills (OAuth client credentials): hands out `stub.<client>.<sub>` tokens, the form
`sampan hub serve --dev` accepts. Standard library only. Never for real use.

usage: python3 -I stubidp.py CLIENTS_FILE PORT_FILE
CLIENTS_FILE: lines `client_id secret` (read again on every request, so a drill can add a client while it runs).
PORT_FILE: the port it listens on is written here. The secrets are never printed or logged.
"""
import json
import os
import socketserver
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs


class Server(HTTPServer):
    def server_bind(self):
        # HTTPServer.server_bind asks the resolver for the host's full name (getfqdn), which can take many seconds on a
        # machine whose reverse lookup is slow (a CI runner): nothing here needs that name
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]


def clients(path):
    out = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) == 2:
                    out[parts[0]] = parts[1]
    except OSError:
        pass
    return out


def main(clients_file, port_file):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            form = parse_qs(self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode())
            client, secret = (form.get("client_id") or [""])[0], (form.get("client_secret") or [""])[0]
            if clients(clients_file).get(client) != secret or not secret:
                body, status = json.dumps({"error": "unauthorized_client"}).encode(), 401
            else:
                body, status = json.dumps({"access_token": f"stub.{client}.sub-{client}", "expires_in": 300,
                                           "token_type": "Bearer"}).encode(), 200
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    delay = os.environ.get("SAMPAN_DRILL_START_DELAY")  # a test slows the start down to show nothing depends on its speed
    if delay:
        time.sleep(float(delay))
    server = Server(("127.0.0.1", 0), Handler)
    with open(port_file, "w", encoding="utf-8") as fh:
        fh.write(str(server.server_address[1]))
    server.serve_forever()


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
