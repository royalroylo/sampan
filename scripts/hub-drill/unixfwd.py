"""A stand-in for a tunnel or reverse proxy in the drills: listens on a loopback TCP port and passes every connection to a
Unix socket (what a tunnel or reverse proxy does with a `unix:` upstream). Standard library only. Never for real use.

usage: python3 -I unixfwd.py SOCKET_PATH TCP_PORT
"""
import socket
import socketserver
import sys
import threading


def pipe(src, dst):
    try:
        while chunk := src.recv(65536):
            dst.sendall(chunk)
    except OSError:
        pass
    finally:
        for s in (src, dst):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


class Forward(socketserver.BaseRequestHandler):
    def handle(self):
        upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            upstream.connect(self.server.unix_path)
        except OSError:
            upstream.close()
            return
        t = threading.Thread(target=pipe, args=(self.request, upstream), daemon=True)
        t.start()
        pipe(upstream, self.request)
        t.join(5)
        upstream.close()


class Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


def main(path, port):
    server = Server(("127.0.0.1", int(port)), Forward)
    server.unix_path = path
    server.serve_forever()


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
