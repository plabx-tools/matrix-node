"""A pretend LiveKit server and MatrixRTC authorization service (lk-jwt-service) for the panel's tests and demo.

LiveKit part: GET / says OK, and the Twirp RoomService answers ListRooms and ListParticipants, but only for a
correctly signed HS256 token with the right claims, the way LiveKit checks them. The authorization service part
lives under /livekit/jwt and only answers /healthz.
"""
import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class FakeLiveKit:
    def __init__(self, api_key="APIpanel", secret="made-up-secret-for-tests-only"):
        self.api_key = api_key
        self.secret = secret
        self.rooms = {}          # name -> LiveKit room, as protobuf JSON writes it
        self.participants = {}   # name -> list of participants
        self.jwt_healthy = True
        self.last_claims = None
        self.refused = []        # why tokens were refused

    def add_call(self, people: int, minutes_ago: int, name: str | None = None) -> str:
        """A call like the authorization service makes: the room name is an opaque hash."""
        name = name or hashlib.sha256(secrets.token_bytes(16)).hexdigest()
        self.rooms[name] = {"sid": "RM_" + secrets.token_hex(6), "name": name, "empty_timeout": 300,
                            "creation_time": str(int(time.time()) - minutes_ago * 60), "num_participants": people}
        self.participants[name] = [{"sid": "PA_" + secrets.token_hex(6), "identity": f"@person{i}:chat.example.org:DEVICE{i}",
                                    "state": "ACTIVE", "joined_at": str(int(time.time()) - minutes_ago * 60)} for i in range(people)]
        return name

    def end_call(self, name: str):
        self.rooms.pop(name, None)
        self.participants.pop(name, None)

    # ---- token checks, as LiveKit does them ----

    def verify(self, auth: str, need: str, room: str | None = None) -> str | None:
        """Returns why the token is refused, or None."""
        if not auth.startswith("Bearer "):
            return "no token"
        try:
            head, body, sig = auth[7:].split(".")
            header, claims = json.loads(_unb64(head)), json.loads(_unb64(body))
        except ValueError:
            return "malformed token"
        if header.get("alg") != "HS256":
            return "wrong algorithm"
        good = hmac.new(self.secret.encode(), f"{head}.{body}".encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(good, _unb64(sig)):
            return "bad signature"
        t = time.time()
        if claims.get("iss") != self.api_key:
            return "unknown api key"
        if not claims.get("sub"):
            return "no sub"
        if not (claims.get("nbf", 0) <= t + 60 and claims.get("exp", 0) > t - 60):
            return "token not valid now"
        if claims["exp"] - claims["nbf"] > 600:
            return "token lives too long for a test"
        video = claims.get("video") or {}
        if not video.get(need):
            return f"no {need} grant"
        if need == "roomAdmin" and video.get("room") != room:
            return "token is for another room"
        self.last_claims = claims
        return None

    # ---- HTTP plumbing ----

    def start(self):
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, status, data, ctype="application/json"):
                raw = data if isinstance(data, bytes) else json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if self.path == "/":
                    return self._send(200, b"OK", "text/plain")
                if self.path == "/livekit/jwt/healthz":
                    return self._send(200 if fake.jwt_healthy else 503, b"", "text/plain")
                self._send(404, b"404 page not found", "text/plain")

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                auth = self.headers.get("Authorization", "")
                if self.path == "/twirp/livekit.RoomService/ListRooms":
                    why = fake.verify(auth, "roomList")
                    if why:
                        fake.refused.append(why)
                        return self._send(401, {"code": "unauthenticated", "msg": "permissions denied"})
                    return self._send(200, {"rooms": list(fake.rooms.values())})
                if self.path == "/twirp/livekit.RoomService/ListParticipants":
                    why = fake.verify(auth, "roomAdmin", body.get("room"))
                    if why:
                        fake.refused.append(why)
                        return self._send(401, {"code": "unauthenticated", "msg": "permissions denied"})
                    if body.get("room") not in fake.rooms:
                        return self._send(404, {"code": "not_found", "msg": "requested room does not exist"})
                    return self._send(200, {"participants": fake.participants.get(body["room"], [])})
                self._send(404, {"code": "bad_route", "msg": "no handler"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        return self

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
