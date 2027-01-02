#!/usr/bin/env python3
"""Minimal loopback stand-in for a MrMap test deployment (issue #1881).

It answers exactly the routes the k6 workload touches, with the contracts
of the real backend, so the workload can be validated without a stack:

* ``POST /api/auth/login`` - HTTP Basic -> ``{"token": ...}`` (Knox, like
  ``accounts/views/auth.py``); unknown credentials answer 401.
* ``POST /api/notify/websocket-ticket`` - ``Authorization: Token ...`` ->
  ``{"ticket": ..., "expires_in": 10}``; tickets are single use
  (``notify/views.py``, #1472).
* ``GET /ws/default/?ticket=`` - a real RFC 6455 handshake that answers
  pings with pongs. ``?token=`` is refused, mirroring a production
  deployment (``notify/auth.py``); ``--ws-mode token`` enables the
  development fallback. A handshake from a foreign Origin, or without the
  Origin header a browser always sends, answers 403 - the judgement the
  ``AllowedHostsOriginValidator`` of ``MrMap/asgi.py`` makes.
* the registry list paths answer ``200`` with a JSON:API body, the
  unrouted ``/__cheap_peer__`` answers a fast ``404`` (#1032).
* ``--missing PATH`` makes a list path answer 404 instead - the missing
  fixture case the workload must fail closed on.

Test-support only: it holds no state beyond issued tokens/tickets, binds
loopback and is started by ``scripts/test_k6_workload.py``.

Run directly for debugging:
``python3 test_deployment.py --port 18099 --users bench1:pw1``.
"""

import argparse
import base64
import hashlib
import json
import socketserver
import struct
import time

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
LIST_PATHS = (
    "/api/registry/keywords",
    "/api/registry/wms",
    "/api/registry/wfs",
    "/api/registry/layers",
    "/api/registry/harvesting/harvesting-jobs",
)


class Deployment:
    """The state and routing decisions of the stub."""

    def __init__(self, users, missing, ws_mode):
        self.users = dict(users)
        self.missing = tuple(missing)
        self.ws_mode = ws_mode
        self.tokens = set()
        self.tickets = set()
        self.ws_handshakes = 0


def _frames(payload):
    """Server-to-client frames are unmasked (RFC 6455 section 5.1)."""
    first = 0x80 | payload[0]
    body = payload[1:]
    length = len(body)
    if length < 126:
        head = struct.pack("!BB", first, length)
    else:
        head = struct.pack("!BBH", first, 126, length)
    return head + body


def _read_frame(sock):
    """One masked client frame -> (opcode, payload). None on clean EOF."""
    head = _read_exact(sock, 2)
    if head is None:
        return None, None
    opcode = head[0] & 0x0F
    masked = head[1] & 0x80
    length = head[1] & 0x7F
    if length == 126:
        extended = _read_exact(sock, 2)
        length = struct.unpack("!H", extended)[0] if extended else 0
    elif length == 127:
        wide = _read_exact(sock, 8)
        length = struct.unpack("!Q", wide)[0] if wide else 0
    mask = _read_exact(sock, 4) if masked else b""
    payload = _read_exact(sock, length) if length else b""
    if payload is None or (masked and (mask is None or len(mask) < 4)):
        return None, None
    if masked:
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return opcode, payload


def _read_exact(sock, count):
    chunks = bytearray()
    while len(chunks) < count:
        chunk = sock.recv(count - len(chunks))
        if not chunk:
            return None
        chunks += chunk
    return bytes(chunks)


def _host_of(value):
    """The host of an Origin or Host header value, scheme and port removed."""
    without_scheme = value.split("://")[-1] if "://" in value else value
    host = without_scheme.split("/")[0]
    if host.startswith("["):  # IPv6 literal
        return host.split("]")[0] + "]"
    return host.split(":")[0]


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = self.request.recv(4096)
            if not chunk:
                return
            data += chunk
        head, _, rest = data.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        method, target, _ = lines[0].split(" ", 2)
        headers = {}
        for line in lines[1:]:
            name, sep, value = line.partition(":")
            if sep:
                headers[name.strip().lower()] = value.strip()
        path, _, query = target.partition("?")
        deployment = self.server.deployment
        if method == "POST" and path == "/api/auth/login":
            self._login(headers)
        elif method == "POST" and path == "/api/notify/websocket-ticket":
            self._ticket(headers)
        elif method == "GET" and path == "/ws/default/":
            self._websocket(headers, _query_params(query))
        elif method == "GET" and path == "/__cheap_peer__":
            self._respond(404, "text/plain", b"")
        elif method == "GET" and path in LIST_PATHS:
            if any(fragment in path for fragment in deployment.missing):
                self._respond(404, "application/json", b'{"errors":["missing"]}')
            else:
                body = json.dumps({"data": [], "links": {"self": path}}).encode()
                self._respond(200, "application/vnd.api+json", body)
        else:
            self._respond(404, "application/json", b'{"errors":["unrouted"]}')

    def _login(self, headers):
        given = headers.get("authorization", "")
        if not given.startswith("Basic "):
            self._respond(401, "application/json", b'{"detail":"no basic"}')
            return
        try:
            pair = base64.b64decode(given[6:], validate=True).decode()
        except (ValueError, UnicodeDecodeError):
            self._respond(401, "application/json", b'{"detail":"bad basic"}')
            return
        name, sep, password = pair.partition(":")
        if not sep or self.server.deployment.users.get(name) != password:
            self._respond(401, "application/json", b'{"detail":"bad credentials"}')
            return
        token = "tk-%d" % time.time_ns()
        self.server.deployment.tokens.add(token)
        self._respond(200, "application/json", json.dumps({"token": token}).encode())

    def _ticket(self, headers):
        deployment = self.server.deployment
        given = headers.get("authorization", "")
        if not given.startswith("Token ") or given[6:] not in deployment.tokens:
            self._respond(401, "application/json", b'{"detail":"no token"}')
            return
        ticket = "ticket-%d" % time.time_ns()
        deployment.tickets.add(ticket)
        body = json.dumps({"ticket": ticket, "expires_in": 10}).encode()
        self._respond(200, "application/json", body)

    def _origin_allowed(self, headers):
        """Whether the handshake carries a same-host Origin, as a browser does.

        ``MrMap/asgi.py`` wraps every socket in channels'
        ``AllowedHostsOriginValidator``, which judges the Origin header
        against ``ALLOWED_HOSTS`` and denies a foreign one. A browser always
        sends that header, so the stub refuses a handshake without it too: a
        workload that forgot it goes red instead of measuring a request shape
        no client makes.
        """
        origin = headers.get("origin", "")
        if not origin or "://" not in origin:
            return False
        expected = _host_of(headers.get("host", "")) or "127.0.0.1"
        return _host_of(origin) == expected

    def _websocket(self, headers, params):
        deployment = self.server.deployment
        key = headers.get("sec-websocket-key")
        if deployment.ws_mode == "refuse" or not key:
            self._respond(403, "text/plain", b"")
            return
        if not self._origin_allowed(headers):
            self._respond(403, "text/plain", b"")
            return
        if deployment.ws_mode == "ticket":
            ticket = params.get("ticket")
            if ticket not in deployment.tickets:  # single use, production rule
                self._respond(403, "text/plain", b"")
                return
            deployment.tickets.discard(ticket)
        elif deployment.ws_mode == "token":
            token = params.get("token")
            if token not in deployment.tokens:
                self._respond(403, "text/plain", b"")
                return
        accept = base64.b64encode(
            hashlib.sha1((key + WS_GUID).encode()).digest()
        ).decode()
        self.request.sendall(
            (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                "Sec-WebSocket-Accept: %s\r\n"
                "\r\n" % accept
            ).encode()
        )
        deployment.ws_handshakes += 1
        self.request.settimeout(30)
        try:
            self.request.sendall(_frames((0x1, b"mrmap-ready")))
            while True:
                opcode, _ = _read_frame(self.request)
                if opcode is None or opcode == 0x8:  # EOF or close
                    return
                if opcode == 0x9:  # ping -> pong
                    self.request.sendall(_frames((0xA, b"")))
        except (OSError, struct.error):
            return

    def _respond(self, status, content_type, body):
        reason = {200: "OK", 401: "Unauthorized", 403: "Forbidden", 404: "Not Found"}
        self.request.sendall(
            (
                "HTTP/1.1 %d %s\r\n"
                "content-type: %s\r\n"
                "content-length: %d\r\n"
                "connection: close\r\n"
                "\r\n" % (status, reason.get(status, "OK"), content_type, len(body))
            ).encode()
            + body
        )


def _query_params(query):
    params = {}
    for pair in (query or "").split("&"):
        name, sep, value = pair.partition("=")
        if sep:
            params[name] = value
    return params


class Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True
    # the socketserver default of 5 is smaller than one parity phase: the
    # held websockets keep their handler threads busy while the weighted
    # VUs and the peer probe keep connecting, and a full accept backlog
    # would drop a connection of the run that is supposed to be green
    request_queue_size = 128


def serve(port, users, missing=(), ws_mode="ticket"):
    deployment = Deployment(users, missing, ws_mode)
    server = Server(("127.0.0.1", port), Handler)
    server.deployment = deployment
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument(
        "--users",
        default="bench1:pw1",
        help="comma separated username:password pairs the stub accepts",
    )
    parser.add_argument(
        "--missing",
        action="append",
        default=[],
        help="path fragment whose list endpoint answers 404 (repeatable)",
    )
    parser.add_argument(
        "--ws-mode",
        choices=("ticket", "token", "refuse"),
        default="ticket",
        help="handshake the socket accepts; 'refuse' rejects every upgrade",
    )
    args = parser.parse_args()
    users = {}
    for pair in args.users.split(","):
        name, _, password = pair.partition(":")
        if name:
            users[name] = password
    server = serve(args.port, users, args.missing, args.ws_mode)
    print("stub up on 127.0.0.1:%d" % args.port, flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
