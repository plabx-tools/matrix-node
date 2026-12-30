"""End-to-end tests: the real panel talking to a pretend Synapse. Run: python -m unittest discover tests"""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from panel.config import Config  # noqa: E402
from panel.qr import QrCode  # noqa: E402
from panel.store import Store  # noqa: E402
from panel.web import Panel, serve  # noqa: E402
from tests.fake_synapse import FakeSynapse  # noqa: E402


class Client:
    def __init__(self, base):
        self.base = base
        self.cookie = None

    def call(self, method, path, body=None, headers=None, raw=False):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        if headers is None:
            req.add_header("X-Panel", "1")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        if self.cookie:
            req.add_header("Cookie", self.cookie)
        try:
            with urllib.request.urlopen(req) as r:
                if r.headers.get("Set-Cookie"):
                    self.cookie = r.headers["Set-Cookie"].split(";")[0]
                return (r.status, r.headers, r.read()) if raw else (r.status, json.loads(r.read()))
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read() or b"{}")


class PanelTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeSynapse().start()
        self.tmp = tempfile.TemporaryDirectory()
        cfg = Config(synapse_url=self.fake.url, server_name="chat.example.org", bind="127.0.0.1", port=0,
                     db_path=os.path.join(self.tmp.name, "p.db"), media_path=self.tmp.name, data_path=None,
                     outside_checks=False, federation_enabled=False, public_host="chat.example.org", session_hours=8)
        self.panel = Panel(cfg, Store(cfg.db_path))
        self.httpd = serve(self.panel)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.c = Client(f"http://127.0.0.1:{self.httpd.server_address[1]}")

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.fake.stop()
        self.tmp.cleanup()

    def login(self):
        status, r = self.c.call("POST", "/api/login", {"user": "admin", "password": "correct horse"})
        self.assertEqual(status, 200, r)
        return r

    # ---- sign-in and safety ----

    def test_needs_sign_in(self):
        self.assertEqual(self.c.call("GET", "/api/overview")[0], 401)

    def test_wrong_password_and_non_admin(self):
        self.panel.login_delay = 0  # no slow-down pause in tests
        self.assertEqual(self.c.call("POST", "/api/login", {"user": "admin", "password": "nope"})[0], 401)
        status, r = self.c.call("POST", "/api/login", {"user": "mary", "password": "pw-mary"})
        self.assertEqual(status, 403)
        self.assertIn("admin", r["error"])

    def test_changes_need_panel_header_and_same_origin(self):
        self.login()
        self.assertEqual(self.c.call("POST", "/api/invites", {"uses": 1}, headers={})[0], 403)
        self.assertEqual(self.c.call("POST", "/api/invites", {"uses": 1}, headers={"X-Panel": "1", "Origin": "http://evil.example"})[0], 403)

    def test_cookie_and_headers(self):
        self.c.call("POST", "/api/login", {"user": "admin", "password": "correct horse"})
        self.assertTrue(self.c.cookie.startswith("panel_sid="))
        status, headers, body = self.c.call("GET", "/", raw=True)
        self.assertEqual(status, 200)
        self.assertIn("script-src 'self'", headers["Content-Security-Policy"])
        self.assertEqual(headers["X-Frame-Options"], "DENY")
        self.assertIn(b"/app.js", body)
        # No path tricks out of the static folder.
        status, headers, body = self.c.call("GET", "/../web.py", raw=True)
        self.assertNotIn(b"import", body)

    def test_token_never_sent_to_browser(self):
        r = self.login()
        token = next(iter(self.fake.tokens))
        self.assertNotIn(token, json.dumps(r))
        self.assertNotIn(token, self.c.cookie)

    def test_logout(self):
        self.login()
        self.assertEqual(self.c.call("POST", "/api/logout")[0], 200)
        self.assertEqual(self.fake.tokens, {})
        self.assertEqual(self.c.call("GET", "/api/overview")[0], 401)

    # ---- features ----

    def test_overview(self):
        self.login()
        status, o = self.c.call("GET", "/api/overview")
        self.assertEqual(status, 200, o)
        self.assertEqual(o["users"], 6)
        self.assertEqual(o["rooms"], 3)
        self.assertFalse(o["signup_locked"])
        self.assertEqual(len(o["disks"]), 1)

    def test_invites_and_lock(self):
        self.login()
        status, inv = self.c.call("POST", "/api/invites", {"uses": 1, "days": 7, "note": "Rosa's sister"})
        self.assertEqual(status, 200, inv)
        self.assertTrue(inv["link"].startswith("peerchat://join?s=chat.example.org&code="))
        self.assertIn("<svg", inv["svg"])
        _, s = self.c.call("GET", "/api/signup")
        valid = [i for i in s["invites"] if i["state"] == "valid"]
        self.assertEqual(valid[0]["note"], "Rosa's sister")
        self.assertEqual([i["state"] for i in s["invites"] if i["token"] == "OLDTOKEN1234"], ["used"])
        # Locking removes every valid invite and refuses new ones.
        _, r = self.c.call("POST", "/api/signup/lock", {"locked": True})
        self.assertEqual(r["removed"], 1)
        self.assertEqual(self.c.call("POST", "/api/invites", {"uses": 1})[0], 409)
        # An invite made elsewhere (the phone app) while locked is removed by the watchdog.
        self.fake.reg_tokens["FROMPHONE"] = {"token": "FROMPHONE", "uses_allowed": 1, "pending": 0, "completed": 0, "expiry_time": None}
        self.assertEqual(self.panel.checks.enforce_lock(), 1)
        self.assertNotIn("FROMPHONE", self.fake.reg_tokens)
        self.c.call("POST", "/api/signup/lock", {"locked": False})
        self.assertEqual(self.c.call("POST", "/api/invites", {"uses": 1})[0], 200)

    def test_invite_limits(self):
        self.login()
        self.assertEqual(self.c.call("POST", "/api/invites", {"uses": 0, "days": 7})[0], 200)  # 0 means the default, 1
        self.assertEqual(self.c.call("POST", "/api/invites", {"uses": 1000})[0], 400)
        self.assertEqual(self.c.call("POST", "/api/invites", {"days": 999})[0], 400)

    def test_users(self):
        self.login()
        _, r = self.c.call("GET", "/api/users?search=mary")
        self.assertEqual([u["name"] for u in r["users"]], ["@mary:chat.example.org"])
        _, u = self.c.call("GET", "/api/users/%40mary%3Achat.example.org")
        self.assertEqual(u["media_bytes"], 48_000_000)
        self.assertEqual(len(u["devices"]), 1)
        mary = "/api/users/%40mary%3Achat.example.org/action"
        self.assertEqual(self.c.call("POST", mary, {"action": "lock"})[0], 200)
        self.assertTrue(self.fake.users["@mary:chat.example.org"]["locked"])
        self.assertEqual(self.c.call("POST", mary, {"action": "suspend"})[0], 200)
        self.assertTrue(self.fake.users["@mary:chat.example.org"]["suspended"])
        self.assertEqual(self.c.call("POST", mary, {"action": "admin"})[0], 200)
        self.assertTrue(self.fake.users["@mary:chat.example.org"]["admin"])
        _, pw = self.c.call("POST", mary, {"action": "reset_password"})
        self.assertEqual(self.fake.passwords["@mary:chat.example.org"], pw["password"])
        self.assertEqual(self.c.call("POST", mary, {"action": "delete_device", "device_id": "PHONE1"})[0], 200)
        self.assertEqual(self.fake.devices["@mary:chat.example.org"], [])
        # Deactivating needs the user ID typed out.
        self.assertEqual(self.c.call("POST", mary, {"action": "deactivate"})[0], 400)
        self.assertEqual(self.c.call("POST", mary, {"action": "deactivate", "confirm": "@mary:chat.example.org"})[0], 200)
        self.assertTrue(self.fake.users["@mary:chat.example.org"]["deactivated"])

    def test_cant_lock_yourself(self):
        self.login()
        status, r = self.c.call("POST", "/api/users/%40admin%3Achat.example.org/action", {"action": "lock"})
        self.assertEqual(status, 400)

    def test_bad_user_id(self):
        self.login()
        self.assertEqual(self.c.call("GET", "/api/users/%40bad%20id%3Ax")[0], 400)

    def test_create_user(self):
        self.login()
        status, r = self.c.call("POST", "/api/users", {"localpart": "nana", "displayname": "Nana"})
        self.assertEqual(status, 200, r)
        self.assertEqual(self.fake.passwords["@nana:chat.example.org"], r["password"])
        self.assertEqual(self.c.call("POST", "/api/users", {"localpart": "nana"})[0], 409)
        self.assertEqual(self.c.call("POST", "/api/users", {"localpart": "Bad Name"})[0], 400)

    def test_rooms_reports_announce_media(self):
        self.login()
        _, r = self.c.call("GET", "/api/rooms")
        self.assertEqual(r["total"], 3)
        garden = "/api/rooms/%21garden%3Achat.example.org/action"
        self.assertEqual(self.c.call("POST", garden, {"action": "delete"})[0], 400)
        self.assertEqual(self.c.call("POST", garden, {"action": "delete", "confirm": "DELETE"})[0], 200)
        self.assertNotIn("!garden:chat.example.org", self.fake.rooms)
        _, r = self.c.call("GET", "/api/reports")
        self.assertEqual(len(r["reports"]), 1)
        self.assertEqual(self.c.call("DELETE", "/api/reports/1")[0], 200)
        _, r = self.c.call("POST", "/api/announce", {"to": "all", "text": "Maintenance at 10"})
        self.assertEqual(r["sent"], 6)
        _, r = self.c.call("POST", "/api/announce", {"to": "@rosa:chat.example.org", "text": "Hi"})
        self.assertEqual(r["sent"], 1)
        self.assertEqual(self.c.call("POST", "/api/media", {"action": "delete_old", "days": 5})[0], 400)
        self.assertEqual(self.c.call("POST", "/api/media", {"action": "delete_old", "days": 90})[0], 200)
        _, r = self.c.call("POST", "/api/media", {"action": "quarantine_user", "user_id": "@sam:chat.example.org"})
        self.assertEqual(r["num_quarantined"], 3)

    def test_daily_checks_and_history(self):
        self.login()
        status, r = self.c.call("POST", "/api/checks")
        self.assertEqual(status, 200, r)
        self.assertTrue(r["ok"], r)
        _, t = self.c.call("GET", "/api/tracking")
        snap = t["snapshots"][-1]
        self.assertEqual(snap["users"], 6)
        self.assertGreaterEqual(snap["active_day"], 1)
        _, v = self.c.call("GET", "/api/versions")
        self.assertEqual(v["versions"]["synapse"], "1.150.0")
        self.assertIn("org.matrix.msc4186", v["versions"]["unstable_features"])
        self.assertNotIn("off.feature", v["versions"]["unstable_features"])
        self.assertTrue(any("1.150.0" in h["text"] for h in v["history"]))
        _, f = self.c.call("GET", "/api/federation")
        self.assertFalse(f["enabled"])
        names = [c["name"] for c in f["selfcheck"]["results"]]
        self.assertIn("Server signing keys", names)

    def test_activity_log(self):
        self.login()
        self.c.call("POST", "/api/invites", {"uses": 1})
        _, a = self.c.call("GET", "/api/activity")
        self.assertEqual([x["action"] for x in a["items"]][:2], ["Made an invite", "Signed in"])


class QrTest(unittest.TestCase):
    def test_sizes(self):
        self.assertEqual(QrCode("a").version, 1)
        self.assertEqual(QrCode("peerchat://join?s=chat.example.org&code=abcDEF123456ghij").version, 4)
        with self.assertRaises(ValueError):
            QrCode("x" * 300)

    def test_finder_patterns(self):
        q = QrCode("hello")
        n = q.size
        for (x, y) in ((0, 0), (n - 7, 0), (0, n - 7)):
            self.assertTrue(all(q.modules[y][x + i] for i in range(7)))
            self.assertFalse(q.modules[y + 1][x + 1])


if __name__ == "__main__":
    unittest.main()
