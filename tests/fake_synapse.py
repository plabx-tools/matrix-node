"""A pretend Synapse with just enough of the Client and Admin APIs for the panel's tests and demo screenshots."""
import json
import re
import secrets
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DAY = 86400_000


def now() -> int:
    return int(time.time() * 1000)


class FakeSynapse:
    def __init__(self, server_name="chat.example.org"):
        self.server = server_name
        self.tokens = {}  # access token -> user id
        self.passwords = {}
        self.users = {}
        self.devices = {}
        self.reg_tokens = {}
        self.rooms = {}
        self.reports = []
        self.notices = []
        self.blocked_rooms = set()
        self.calls = []
        self.spec_versions = ["v1.11", "v1.12", "v1.13"]
        self.signup_rule = "invite"  # "invite", "open" or "off": how /register answers
        self.redactions = {}  # redact id -> {"user": ..., "status": ...}
        self.media_by_user = {}  # user id -> number of files
        # Calls (MatrixRTC): the Synapse features Element Call needs, TURN, and where .well-known points.
        self.rtc_features = {"org.matrix.msc4140": True, "org.matrix.msc3266": True, "org.matrix.msc4222": True}
        self.turn_uris = ["turn:turn.example.org:3478?transport=udp", "turns:turn.example.org:5349?transport=tcp"]
        self.rtc_service_url = None  # e.g. FakeLiveKit.url + "/livekit/jwt"; None leaves rtc_foci out
        t = now()
        people = [("admin", "Server Admin", True), ("mary", "Mary Lopez", False), ("james", "James Carter", False),
                  ("rosa", "Rosa Delgado", False), ("sam", "Sam Patel", False), ("grace", "Grace Whitfield", False)]
        for i, (local, name, admin) in enumerate(people):
            uid = f"@{local}:{server_name}"
            self.users[uid] = {"name": uid, "displayname": name, "admin": admin, "deactivated": False, "locked": False,
                               "suspended": False, "is_guest": False, "user_type": None, "shadow_banned": False, "erased": False,
                               "creation_ts": t - (40 - i * 5) * DAY, "last_seen_ts": t - i * 3 * 3600_000, "avatar_url": None}
            self.passwords[uid] = "correct horse" if local == "admin" else "pw-" + local
            self.devices[uid] = [{"device_id": "PHONE" + str(i), "display_name": "PeerChat", "last_seen_ts": t - i * 3600_000,
                                  "last_seen_ip": "203.0.113.%d" % (10 + i), "last_seen_user_agent": "PeerChat/0.1.0 Android", "user_id": uid}]
        self.rooms = {
            "!everyone:" + server_name: {"room_id": "!everyone:" + server_name, "name": "Everyone", "canonical_alias": "#everyone:" + server_name,
                                         "joined_members": 6, "joined_local_members": 6, "encryption": None, "public": True, "federatable": False},
            "!garden:" + server_name: {"room_id": "!garden:" + server_name, "name": "Garden club", "canonical_alias": None,
                                       "joined_members": 4, "joined_local_members": 4, "encryption": "m.megolm.v1.aes-sha2", "public": False, "federatable": False},
            "!dm1:" + server_name: {"room_id": "!dm1:" + server_name, "name": None, "canonical_alias": None,
                                    "joined_members": 2, "joined_local_members": 2, "encryption": "m.megolm.v1.aes-sha2", "public": False, "federatable": False},
        }
        self.reports = [{"id": 1, "received_ts": t - 2 * 3600_000, "room_id": "!garden:" + server_name, "name": "Garden club",
                         "event_id": "$abc", "user_id": f"@rosa:{server_name}", "reason": "Spam links", "score": -100,
                         "sender": f"@sam:{server_name}", "canonical_alias": None}]
        self.reg_tokens = {"OLDTOKEN1234": {"token": "OLDTOKEN1234", "uses_allowed": 1, "pending": 0, "completed": 1, "expiry_time": t - DAY}}

    # ---- HTTP plumbing ----

    def start(self):
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _go(self, method):
                url = urllib.parse.urlparse(self.path)
                qs = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n)) if n else {}
                auth = self.headers.get("Authorization", "")
                who = fake.tokens.get(auth[7:]) if auth.startswith("Bearer ") else None
                fake.calls.append((method, url.path))
                status, data = fake.handle(method, urllib.parse.unquote(url.path), qs, body, who)
                raw = json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                self._go("GET")

            def do_POST(self):
                self._go("POST")

            def do_PUT(self):
                self._go("PUT")

            def do_DELETE(self):
                self._go("DELETE")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        return self

    def stop(self):
        self.httpd.shutdown()

    def register(self, local: str, token: str) -> str:
        """Someone signs up with an invite (what PeerChat does)."""
        uid = f"@{local}:{self.server}"
        self.users[uid] = {"name": uid, "displayname": local, "admin": False, "deactivated": False, "locked": False, "suspended": False,
                           "is_guest": False, "user_type": None, "shadow_banned": False, "erased": False,
                           "creation_ts": now(), "last_seen_ts": now(), "avatar_url": None}
        self.devices[uid] = []
        self.reg_tokens[token]["completed"] += 1
        return uid

    # ---- endpoints ----

    def handle(self, method, path, qs, body, who):
        err = lambda s, code, msg: (s, {"errcode": code, "error": msg})
        if path == "/_matrix/client/v3/login" and method == "POST":
            user = body.get("identifier", {}).get("user", "")
            uid = user if user.startswith("@") else f"@{user}:{self.server}"
            if self.passwords.get(uid) != body.get("password") or self.users.get(uid, {}).get("locked"):
                return err(403, "M_FORBIDDEN", "Invalid username or password")
            tok = secrets.token_hex(8)
            self.tokens[tok] = uid
            return 200, {"access_token": tok, "user_id": uid, "device_id": "PANEL"}
        if path == "/_matrix/client/versions":
            return 200, {"versions": list(self.spec_versions), "unstable_features": {
                "org.matrix.msc4186": True, "org.matrix.msc3916.stable": True, "off.feature": False, **self.rtc_features}}
        if path == "/.well-known/matrix/client":
            wk = {"m.homeserver": {"base_url": f"https://{self.server}"}}
            if self.rtc_service_url:
                wk["org.matrix.msc4143.rtc_foci"] = [{"type": "livekit", "livekit_service_url": self.rtc_service_url}]
            return 200, wk
        if path == "/_matrix/client/v3/register" and method == "POST":
            if self.signup_rule == "off":
                return err(403, "M_FORBIDDEN", "Registration has been disabled")
            flows = [{"stages": ["m.login.registration_token", "m.login.dummy"]}]
            if self.signup_rule == "open":
                flows.append({"stages": ["m.login.dummy"]})
            return 401, {"session": "s", "flows": flows, "params": {}}
        if path == "/_matrix/key/v2/server":
            return 200, {"server_name": self.server, "verify_keys": {"ed25519:a_x": {"key": "x"}}, "valid_until_ts": now() + 5 * DAY}
        if not who:
            return err(401, "M_UNKNOWN_TOKEN", "Unknown token")
        if path == "/_matrix/client/v3/account/whoami":
            return 200, {"user_id": who}
        if path == "/_matrix/client/v3/logout":
            self.tokens = {k: v for k, v in self.tokens.items() if v != who}
            return 200, {}
        if path == "/_matrix/client/v3/voip/turnServer":
            return 200, ({"username": "1700000000:" + who, "password": "made-up", "uris": self.turn_uris, "ttl": 86400} if self.turn_uris else {})
        if path == "/_matrix/client/v3/capabilities":
            return 200, {"capabilities": {"m.room_versions": {"default": "10", "available": {"10": "stable", "11": "stable", "org.matrix.msc4289": "unstable"}}}}
        if not self.users[who]["admin"]:
            return err(403, "M_FORBIDDEN", "You are not a server admin")

        if path == "/_synapse/admin/v1/server_version":
            return 200, {"server_version": "1.150.0"}
        m = re.match(r"^/_synapse/admin/v1/users/(@[^/]+)/admin$", path)
        if m:
            u = self.users.get(m[1])
            if not u:
                return err(404, "M_NOT_FOUND", "User not found")
            if method == "PUT":
                u["admin"] = bool(body.get("admin"))
            return 200, {"admin": u["admin"]}
        if path == "/_synapse/admin/v2/users":
            items = [u for u in self.users.values() if not qs.get("name") or qs["name"].lower() in (u["name"] + (u["displayname"] or "")).lower()]
            if qs.get("deactivated") != "true":
                items = [u for u in items if not u["deactivated"]]
            frm, limit = int(qs.get("from", 0)), int(qs.get("limit", 100))
            if qs.get("order_by") == "creation_ts":
                items.sort(key=lambda u: u["creation_ts"] * (1000 if u["creation_ts"] < 100_000_000_000 else 1), reverse=qs.get("dir") == "b")
            page = items[frm:frm + limit]
            out = {"users": [dict(u) for u in page], "total": len(items)}
            if frm + limit < len(items):
                out["next_token"] = str(frm + limit)
            return 200, out
        m = re.match(r"^/_synapse/admin/v2/users/(@[^/]+)$", path)
        if m:
            uid = m[1]
            if method == "GET":
                return (200, dict(self.users[uid])) if uid in self.users else err(404, "M_NOT_FOUND", "User not found")
            if method == "PUT":
                if uid not in self.users:
                    self.users[uid] = {"name": uid, "displayname": body.get("displayname"), "admin": bool(body.get("admin")), "deactivated": False,
                                       "locked": False, "suspended": False, "is_guest": False, "user_type": None, "shadow_banned": False,
                                       "erased": False, "creation_ts": now() // 1000, "last_seen_ts": None, "avatar_url": None}
                    self.devices[uid] = []
                    if "password" in body:
                        self.passwords[uid] = body["password"]
                    return 201, dict(self.users[uid])
                for k in ("locked", "deactivated", "displayname", "admin"):
                    if k in body:
                        self.users[uid][k] = body[k]
                return 200, dict(self.users[uid])
        m = re.match(r"^/_synapse/admin/v2/users/(@[^/]+)/devices(?:/(.+))?$", path)
        if m:
            if method == "DELETE":
                self.devices[m[1]] = [d for d in self.devices[m[1]] if d["device_id"] != m[2]]
                return 200, {}
            return 200, {"devices": self.devices.get(m[1], []), "total": len(self.devices.get(m[1], []))}
        m = re.match(r"^/_synapse/admin/v1/users/(@[^/]+)/joined_rooms$", path)
        if m:
            return 200, {"joined_rooms": ["!everyone:" + self.server], "total": 1}
        m = re.match(r"^/_synapse/admin/v1/suspend/(@[^/]+)$", path)
        if m:
            self.users[m[1]]["suspended"] = bool(body.get("suspend"))
            return 200, {}
        m = re.match(r"^/_synapse/admin/v1/deactivate/(@[^/]+)$", path)
        if m:
            self.users[m[1]]["deactivated"] = True
            self.users[m[1]]["erased"] = bool(body.get("erase"))
            return 200, {"id_server_unbind_result": "success"}
        m = re.match(r"^/_synapse/admin/v1/user/(@[^/]+)/redact$", path)
        if m:
            rid = "r" + str(len(self.redactions) + 1)
            self.redactions[rid] = {"user": m[1], "status": "active"}
            return 200, {"redact_id": rid}
        m = re.match(r"^/_synapse/admin/v1/user/redact_status/(.+)$", path)
        if m:
            r = self.redactions.get(m[1])
            return (200, {"status": r["status"], "failed_redactions": {}}) if r else err(404, "M_NOT_FOUND", "No such redaction")
        m = re.match(r"^/_synapse/admin/v1/users/(@[^/]+)/media$", path)
        if m and method == "DELETE":
            n = min(100, self.media_by_user.get(m[1], 0))
            self.media_by_user[m[1]] = self.media_by_user.get(m[1], 0) - n
            return 200, {"deleted_media": ["m%d" % i for i in range(n)], "total": n}
        m = re.match(r"^/_synapse/admin/v1/reset_password/(@[^/]+)$", path)
        if m:
            self.passwords[m[1]] = body["new_password"]
            return 200, {}

        if path == "/_synapse/admin/v1/registration_tokens":
            toks = list(self.reg_tokens.values())
            if qs.get("valid") == "true":
                toks = [t for t in toks if (t["uses_allowed"] is None or t["completed"] < t["uses_allowed"]) and (t["expiry_time"] is None or t["expiry_time"] > now())]
            return 200, {"registration_tokens": toks}
        if path == "/_synapse/admin/v1/registration_tokens/new":
            tok = secrets.token_urlsafe(12)[: body.get("length", 16)]
            self.reg_tokens[tok] = {"token": tok, "uses_allowed": body.get("uses_allowed"), "pending": 0, "completed": 0, "expiry_time": body.get("expiry_time")}
            return 200, self.reg_tokens[tok]
        m = re.match(r"^/_synapse/admin/v1/registration_tokens/(.+)$", path)
        if m and method == "DELETE":
            return (200, {}) if self.reg_tokens.pop(m[1], None) else err(404, "M_NOT_FOUND", "No such token")

        if path == "/_synapse/admin/v1/rooms":
            rooms = [r for r in self.rooms.values() if not qs.get("search_term") or qs["search_term"].lower() in (r["name"] or "").lower()]
            return 200, {"rooms": rooms, "total_rooms": len(rooms), "offset": 0}
        m = re.match(r"^/_synapse/admin/v1/rooms/(![^/]+)/block$", path)
        if m:
            (self.blocked_rooms.add if body.get("block") else self.blocked_rooms.discard)(m[1])
            return 200, {"block": bool(body.get("block"))}
        m = re.match(r"^/_synapse/admin/v2/rooms/(![^/]+)$", path)
        if m and method == "DELETE":
            self.rooms.pop(m[1], None)
            return 200, {"delete_id": "del1"}

        if path == "/_synapse/admin/v1/event_reports":
            return 200, {"event_reports": self.reports, "total": len(self.reports)}
        m = re.match(r"^/_synapse/admin/v1/event_reports/(\d+)$", path)
        if m:
            self.reports = [r for r in self.reports if r["id"] != int(m[1])]
            return 200, {}
        if path == "/_synapse/admin/v1/send_server_notice":
            self.notices.append(body)
            return 200, {"event_id": "$n" + str(len(self.notices))}
        if path == "/_synapse/admin/v1/statistics/users/media":
            rows = [{"user_id": f"@mary:{self.server}", "displayname": "Mary Lopez", "media_count": 31, "media_length": 48_000_000},
                    {"user_id": f"@rosa:{self.server}", "displayname": "Rosa Delgado", "media_count": 12, "media_length": 9_500_000}]
            if qs.get("search_term"):
                rows = [r for r in rows if r["user_id"] == qs["search_term"]]
            return 200, {"users": rows, "total": len(rows)}
        m = re.match(r"^/_synapse/admin/v1/user/(@[^/]+)/media/quarantine$", path)
        if m:
            return 200, {"num_quarantined": 3}
        if path == "/_synapse/admin/v1/media/delete":
            return 200, {"deleted_media": [], "total": 0}
        if path == "/_synapse/admin/v1/federation/destinations":
            return 200, {"destinations": [], "total": 0}
        return err(404, "M_UNRECOGNIZED", f"Fake Synapse doesn't know {method} {path}")
