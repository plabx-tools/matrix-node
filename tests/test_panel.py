"""End-to-end tests: the real panel talking to a pretend Synapse. Run: python -m unittest discover tests"""
import base64
import hashlib
import hmac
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

from panel import opauth  # noqa: E402
from panel.calls import make_jwt  # noqa: E402
from panel.config import Config  # noqa: E402
from panel.qr import QrCode  # noqa: E402
from panel.store import Store  # noqa: E402
from panel.web import Hub, Panel, serve  # noqa: E402
from tests.fake_livekit import FakeLiveKit  # noqa: E402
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
        self.lk = FakeLiveKit().start()
        self.fake.rtc_service_url = self.lk.url + "/livekit/jwt"
        self.tmp = tempfile.TemporaryDirectory()
        self.secret_file = os.path.join(self.tmp.name, "livekit_secret")
        Path(self.secret_file).write_text(self.lk.secret + "\n")
        self.cfg = Config(synapse_url=self.fake.url, server_name="chat.example.org", bind="127.0.0.1", port=0,
                          db_path=os.path.join(self.tmp.name, "p.db"), media_path=self.tmp.name, data_path=None,
                          outside_checks=False, federation_enabled=False, public_host="chat.example.org", session_hours=8,
                          livekit_url=self.lk.url, livekit_api_key=self.lk.api_key, livekit_secret_file=self.secret_file)
        self.start_panel(self.cfg)

    def start_panel(self, cfg):
        self.panel = Panel(cfg, Store(cfg.db_path))
        self.panel.rtc.wellknown_url = self.fake.url + "/.well-known/matrix/client"
        self.httpd = serve(self.panel)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.c = Client(f"http://127.0.0.1:{self.httpd.server_address[1]}")

    def stop_panel(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def calls_on(self, **changes):
        """Restart the panel with PANEL_CALLS_ENABLED=true (and any other setting changes)."""
        self.stop_panel()
        self.start_panel(replace(self.cfg, calls_enabled=True, **changes))

    def tearDown(self):
        self.stop_panel()
        self.fake.stop()
        self.lk.stop()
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

    def test_answers_only_to_localhost_names(self):
        # A public/LAN address, or a website's own name pointed at 127.0.0.1 (DNS rebinding), is refused outright.
        for host in ("100.92.205.238:8090", "evil.example", "evil.example:8090", "localhost.evil.example",
                     "127.0.0.1.nip.io:8090"):
            self.assertEqual(self.c.call("GET", "/api/me", headers={"Host": host})[0], 421, host)
            self.assertEqual(self.c.call("GET", "/", headers={"Host": host}, raw=True)[0], 421, host)
        self.assertEqual(self.c.call("POST", "/api/login", {"user": "admin", "password": "correct horse"},
                                     headers={"X-Panel": "1", "Host": "evil.example"})[0], 421)
        for host in ("localhost:8090", "127.0.0.1:9999", "[::1]:8090", "LOCALHOST"):
            self.assertEqual(self.c.call("GET", "/api/me", headers={"Host": host})[0], 200, host)

    def test_origin_must_be_the_local_page(self):
        self.login()
        h = lambda origin: {"X-Panel": "1", "Host": "localhost:8090", "Origin": origin}
        for bad in ("https://localhost:8090", "http://localhost:8091", "null"):
            self.assertEqual(self.c.call("POST", "/api/invites", {"uses": 1}, headers=h(bad))[0], 403, bad)
        status, r = self.c.call("POST", "/api/invites", {"uses": 1}, headers=h("http://localhost:8090"))
        self.assertNotEqual(status, 403, r)   # past the origin check (sign-up is locked in the fake: 409)

    def test_node_refuses_to_listen_beyond_localhost(self):
        from panel import __main__ as entry
        f = os.path.join(self.tmp.name, "servers.json")
        Path(f).write_text(json.dumps({"bind": "0.0.0.0", "servers": [{"id": "a", "server_name": "a.example.org"}]}))
        os.environ["PANEL_SERVERS_FILE"] = f
        try:
            with self.assertRaises(SystemExit) as e:
                entry.main()
            self.assertIn("Refusing", str(e.exception))
        finally:
            del os.environ["PANEL_SERVERS_FILE"]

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
        self.assertEqual(o["unencrypted_rooms"], 1)
        self.assertTrue(any("encryption_enabled_by_default_for_room_type" in n["text"] for n in o["notices"]))
        self.assertTrue(o["signup_locked"])  # a new panel starts with sign-up locked
        self.assertFalse(any("without an invite" in n["text"] for n in o["notices"]))
        self.assertEqual(len(o["disks"]), 1)

    def open_signup(self):
        self.assertEqual(self.c.call("POST", "/api/signup/lock", {"locked": False})[0], 200)

    def test_invites_and_lock(self):
        self.login()
        # Locked from the start: no invite can be made until sign-up is opened.
        self.assertEqual(self.c.call("POST", "/api/invites", {"uses": 1})[0], 409)
        self.open_signup()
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
        self.open_signup()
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

    def test_one_person_invite(self):
        """An invite for one person: their account is matched to it, and sign-up locks again once it's used."""
        self.login()
        checks = self.panel.checks
        s = self.panel.sessions.any_token()
        from panel.synapse import Synapse
        syn = Synapse(self.fake.url, s)
        checks.watch_invites(syn)  # first look: the old used invite belongs to nobody we know
        self.open_signup()
        _, inv = self.c.call("POST", "/api/invites", {"uses": 1, "days": 2, "note": "Ana Ruiz"})
        checks.watch_invites(syn)
        self.assertFalse(self.panel.store.signup_locked())
        uid = self.fake.register("ana", inv["token"])
        r = checks.watch_invites(syn)
        self.assertEqual(r, {"matched": 1, "relocked": True})
        self.assertTrue(self.panel.store.signup_locked())
        _, sg = self.c.call("GET", "/api/signup")
        self.assertEqual(next(i for i in sg["invites"] if i["token"] == inv["token"])["used_by"], [uid])
        self.assertEqual([i["used_by"] for i in sg["invites"] if i["token"] == "OLDTOKEN1234"], [[]])
        _, u = self.c.call("GET", "/api/users/" + uid.replace("@", "%40").replace(":", "%3A"))
        self.assertEqual(u["joined_with"]["note"], "Ana Ruiz")
        # Made and used between two looks: still matched, still re-locked.
        self.open_signup()
        _, inv2 = self.c.call("POST", "/api/invites", {"uses": 1})
        self.fake.register("ben", inv2["token"])
        self.assertEqual(checks.watch_invites(syn), {"matched": 1, "relocked": True})
        # With auto re-lock off, sign-up stays open.
        self.open_signup()
        self.c.call("POST", "/api/signup/settings", {"auto_relock": False})
        _, inv3 = self.c.call("POST", "/api/invites", {"uses": 1})
        self.fake.register("cal", inv3["token"])
        self.assertFalse(checks.watch_invites(syn)["relocked"])
        self.assertFalse(self.panel.store.signup_locked())

    def test_signup_rule_warnings(self):
        self.login()
        _, sg = self.c.call("GET", "/api/signup")
        self.assertEqual(sg["rule"], "invite")
        self.fake.signup_rule = "open"
        self.panel._rule = None
        _, o = self.c.call("GET", "/api/overview")
        self.assertTrue(any(n["level"] == "bad" and "without an invite" in n["text"] for n in o["notices"]))
        self.fake.signup_rule = "off"
        self.panel._rule = None
        _, sg = self.c.call("GET", "/api/signup")
        self.assertEqual(sg["rule"], "off")

    def test_remove_from_network(self):
        self.login()
        rosa = "@rosa:chat.example.org"
        url = "/api/users/%40rosa%3Achat.example.org/action"
        self.fake.media_by_user[rosa] = 130
        self.assertEqual(self.c.call("POST", url, {"action": "remove", "confirm": "@rosa"})[0], 400)
        # Messages are still being deleted: she's banned at once, and the account closes later.
        status, r = self.c.call("POST", url, {"action": "remove", "confirm": rosa, "delete_messages": True, "delete_files": True})
        self.assertEqual(status, 200, r)
        self.assertEqual(r, {"removed": False, "files": 130})
        self.assertTrue(self.fake.users[rosa]["locked"])
        self.assertFalse(self.fake.users[rosa]["deactivated"])
        _, u = self.c.call("GET", "/api/users/%40rosa%3Achat.example.org")
        self.assertTrue(u["removing"])
        from panel.synapse import Synapse
        syn = Synapse(self.fake.url, self.panel.sessions.any_token())
        self.fake.redactions["r1"]["status"] = "complete"
        self.assertEqual(self.panel.checks.finish_removals(syn), [rosa])
        self.assertTrue(self.fake.users[rosa]["deactivated"] and self.fake.users[rosa]["erased"])
        # Without deleting messages it's done straight away.
        status, r = self.c.call("POST", "/api/users/%40sam%3Achat.example.org/action", {"action": "remove", "confirm": "@sam:chat.example.org"})
        self.assertEqual(r, {"removed": True, "files": 0})
        self.assertTrue(self.fake.users["@sam:chat.example.org"]["deactivated"])
        _, a = self.c.call("GET", "/api/activity")
        self.assertIn("Removed from the network", [x["action"] for x in a["items"]])
        # Not yourself.
        self.assertEqual(self.c.call("POST", "/api/users/%40admin%3Achat.example.org/action", {"action": "remove", "confirm": "@admin:chat.example.org"})[0], 400)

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
        self.assertNotIn("Server signing keys", names)  # federation is off: a private server doesn't publish them

    def test_activity_log(self):
        self.login()
        self.open_signup()
        self.c.call("POST", "/api/invites", {"uses": 1})
        _, a = self.c.call("GET", "/api/activity")
        self.assertEqual([x["action"] for x in a["items"]][:3], ["Made an invite", "Opened sign-up", "Signed in"])


    # ---- calls ----

    def test_jwt(self):
        token = make_jwt("APIkey", "s3cret", {"roomList": True, "roomAdmin": True}, now=1_700_000_000)
        head, body, sig = token.split(".")
        unb64 = lambda x: base64.urlsafe_b64decode(x + "=" * (-len(x) % 4))  # noqa: E731
        self.assertEqual(json.loads(unb64(head)), {"alg": "HS256", "typ": "JWT"})
        self.assertEqual(json.loads(unb64(body)), {"iss": "APIkey", "sub": "matrix-node", "nbf": 1_700_000_000, "exp": 1_700_000_060,
                                                   "video": {"roomList": True, "roomAdmin": True}})
        self.assertEqual(unb64(sig), hmac.new(b"s3cret", f"{head}.{body}".encode(), hashlib.sha256).digest())
        self.assertNotIn("=", token)

    def test_calls_setup_all_good(self):
        self.login()
        a = self.lk.add_call(3, minutes_ago=12)
        self.lk.add_call(2, minutes_ago=1)
        self.lk.add_call(0, minutes_ago=30)  # everyone left; LiveKit hasn't closed it yet
        status, r = self.c.call("GET", "/api/calls")
        self.assertEqual(status, 200, r)
        levels = {c["key"]: c["level"] for c in r["checks"]}
        self.assertEqual(levels, {"wellknown": "ok", "jwt": "ok", "org.matrix.msc4140": "ok", "org.matrix.msc3266": "ok",
                                  "org.matrix.msc4222": "ok", "livekit": "ok", "api": "ok", "turn": "info"})
        turn = next(c for c in r["checks"] if c["key"] == "turn")
        self.assertIn("2 TURN address(es)", turn["detail"])
        live = r["live"]
        self.assertEqual((live["total_calls"], live["total_participants"], live["empty_rooms"]), (2, 5, 1))
        self.assertEqual(live["calls"][0]["participants"], 3)
        self.assertTrue(11 * 60 <= live["calls"][0]["seconds"] <= 13 * 60)
        # Room names are shortened; who is in a call never reaches the page; the secret never does.
        text = json.dumps(r)
        self.assertNotIn(a, text)
        self.assertNotIn("@person", text)
        self.assertNotIn(self.lk.secret, text)
        self.assertEqual(self.lk.refused, [])
        self.assertEqual(self.lk.last_claims["iss"], self.lk.api_key)
        self.assertEqual(self.lk.last_claims["sub"], "matrix-node")
        self.assertEqual(r["peak_today"], {"day": r["peak_today"]["day"], "calls": 2, "participants": 5})

    def test_calls_setup_problems(self):
        self.login()
        self.fake.rtc_service_url = None
        self.fake.rtc_features["org.matrix.msc4140"] = False
        self.fake.turn_uris = []
        _, r = self.c.call("GET", "/api/calls")
        by = {c["key"]: c for c in r["checks"]}
        self.assertEqual(by["wellknown"]["level"], "bad")
        self.assertIn("rtc_foci", by["wellknown"]["fix"])
        self.assertEqual(by["jwt"]["level"], "bad")
        self.assertIn("PANEL_RTC_JWT_URL", by["jwt"]["fix"])
        self.assertEqual(by["org.matrix.msc4140"]["level"], "bad")
        self.assertIn("max_event_delay_duration", by["org.matrix.msc4140"]["fix"])
        self.assertEqual(by["org.matrix.msc3266"]["level"], "ok")
        self.assertEqual(by["turn"]["level"], "info")  # LiveKit has its own TURN: not an error
        # Overview: no call warnings while calls are off.
        _, o = self.c.call("GET", "/api/overview")
        self.assertIsNone(o["calls"])
        self.assertFalse(any(n["text"].startswith("Calls:") for n in o["notices"]))
        # With calls on, each failing check becomes a notice, and there's an active-calls card.
        self.calls_on(rtc_jwt_url=self.lk.url + "/livekit/jwt")
        self.login()
        self.lk.add_call(4, minutes_ago=5)
        self.lk.jwt_healthy = False
        _, o = self.c.call("GET", "/api/overview")
        texts = [n["text"] for n in o["notices"] if n["text"].startswith("Calls:")]
        self.assertEqual(len(texts), 3, texts)  # .well-known, the sign-in service, MSC4140
        self.assertTrue(any("healthz said 503" in t for t in texts))
        self.assertEqual(o["calls"], {"configured": True, "active": 1, "participants": 4, "error": None})

    def test_calls_wrong_secret_and_unset(self):
        self.login()
        Path(self.secret_file).write_text("not-the-secret")
        _, r = self.c.call("GET", "/api/calls")
        self.assertIn("refused ListRooms", r["live"]["error"])
        self.assertEqual(self.lk.refused[0], "bad signature")
        self.assertEqual(next(c for c in r["checks"] if c["key"] == "api")["level"], "bad")
        self.assertNotIn("not-the-secret", json.dumps(r))
        self.calls_on(livekit_url=None, livekit_api_key=None, livekit_secret_file=None)
        self.login()
        _, r = self.c.call("GET", "/api/calls")
        self.assertFalse(r["configured"])
        by = {c["key"]: c["level"] for c in r["checks"]}
        self.assertEqual((by["livekit"], by["api"], by["jwt"]), ("warn", "info", "ok"))
        _, o = self.c.call("GET", "/api/overview")
        self.assertFalse(o["calls"]["configured"])

    def test_call_peaks_tracked(self):
        self.login()
        rtc = self.panel.rtc
        a = self.lk.add_call(2, minutes_ago=3)
        rtc.sample()
        b = self.lk.add_call(3, minutes_ago=1)
        rtc.sample()
        self.lk.end_call(a)
        self.lk.end_call(b)
        rtc.sample()  # calls ended: the peak stays
        self.assertEqual(rtc.store.get("calls_now")["calls"], 0)
        self.assertEqual((rtc.peak_today()["calls"], rtc.peak_today()["participants"]), (2, 5))
        # The daily snapshot keeps today's peak.
        self.assertTrue(self.c.call("POST", "/api/checks")[1]["ok"])
        _, t = self.c.call("GET", "/api/tracking")
        self.assertEqual((t["snapshots"][-1]["calls_peak"], t["snapshots"][-1]["call_participants_peak"]), (2, 5))
        self.assertEqual(t["snapshots"][-1]["users"], 6)
        # A bigger moment later in the day updates the snapshot straight away.
        self.lk.add_call(6, minutes_ago=0)
        rtc.sample()
        _, t = self.c.call("GET", "/api/tracking")
        self.assertEqual(t["snapshots"][-1]["call_participants_peak"], 6)
        # When the day changes, the old day's peak is written to that day's snapshot and today's starts over.
        rtc.store.set("calls_peak", {"day": "2026-01-01", "calls": 7, "participants": 20})
        rtc.sample()
        days = {x["day"]: x for x in rtc.store.snapshots()}
        self.assertEqual(days["2026-01-01"]["calls_peak"], 7)
        self.assertEqual(rtc.peak_today()["participants"], 6)
        _, r = self.c.call("GET", "/api/calls")
        self.assertIn("2026-01-01", [x["day"] for x in r["snapshots"]])

    def test_selfcheck_includes_calls(self):
        self.calls_on()
        self.login()
        self.fake.rtc_features["org.matrix.msc4222"] = False
        self.c.call("POST", "/api/checks")
        _, f = self.c.call("GET", "/api/federation")
        results = {c["name"]: c for c in f["selfcheck"]["results"]}
        self.assertTrue(results["Calls: Call address in .well-known"]["ok"])
        self.assertFalse(results["Calls: Synapse: state_after in sync (MSC4222)"]["ok"])
        self.assertEqual(self.panel.store.get("calls_check")["results"][0]["key"], "wellknown")
        # A newer Synapse drops the unstable flags once the features are standard (room summary v1.15, state_after v1.16).
        self.fake.rtc_features.pop("org.matrix.msc3266")
        self.fake.spec_versions.append("v1.16")
        self.c.call("POST", "/api/checks")
        _, f = self.c.call("GET", "/api/federation")
        results = {c["name"]: c for c in f["selfcheck"]["results"]}
        self.assertTrue(results["Calls: Synapse: state_after in sync (MSC4222)"]["ok"])
        self.assertTrue(results["Calls: Synapse: room summary (MSC3266)"]["ok"])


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


class HubTest(unittest.TestCase):
    """One panel managing two Matrix servers on one node."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fakes = {"alpha": FakeSynapse("alpha.example.org").start(), "tango": FakeSynapse("tango.example.org").start()}
        # The panel's background admin key for each server (as install.sh makes them).
        for sid, f in self.fakes.items():
            f.tokens["bg-" + sid] = f"@admin:{sid}.example.org"
        self.keys = {"alpha": "bg-alpha", "tango": "bg-tango"}
        self.start()

    def cfg(self, sid):
        return Config(synapse_url=self.fakes[sid].url, server_name=f"{sid}.example.org", bind="127.0.0.1", port=0,
                      db_path=os.path.join(self.tmp.name, f"{sid}.db"), media_path=None, data_path=None,
                      outside_checks=False, federation_enabled=False, public_host=f"{sid}.example.org", session_hours=8,
                      id=sid)

    def start(self, operators=("@admin:alpha.example.org",)):
        self.hub = Hub.build([self.cfg("alpha"), self.cfg("tango")], operators=operators,
                             token_for=lambda c: self.keys.get(c.id))
        self.httpd = serve(self.hub)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.c = Client(f"http://127.0.0.1:{self.httpd.server_address[1]}")

    def restart(self, **kw):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.start(**kw)

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        for f in self.fakes.values():
            f.stop()
        self.tmp.cleanup()

    def login(self, server="alpha"):
        status, r = self.c.call("POST", "/api/login", {"user": "admin", "password": "correct horse", "server": server})
        self.assertEqual(status, 200, r)
        return r

    def test_federation_allow_list(self):
        """Federation chosen in the panel: saved per server for root to apply, never written into homeserver.yaml here."""
        fed = Path(self.tmp.name, "federation")
        (fed / "requests").mkdir(parents=True)
        (fed / "applied").mkdir()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.hub = Hub.build([replace(self.cfg(s), federation_dir=str(fed)) for s in ("alpha", "tango")],
                             operators=("@admin:alpha.example.org",), token_for=lambda c: self.keys.get(c.id))
        self.httpd = serve(self.hub)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.c = Client(f"http://127.0.0.1:{self.httpd.server_address[1]}")
        self.login()
        _, f = self.c.call("GET", "/api/s/alpha/federation")
        self.assertTrue(f["managed"])
        self.assertFalse(f["enabled"])
        self.assertEqual(f["siblings"], [{"name": "tango.example.org", "allows_us": False}])
        change = lambda sid, **b: self.c.call("POST", f"/api/s/{sid}/federation/change", b)
        status, f = change("alpha", action="add", name="https://Tango.Example.org/", note="our friends")
        self.assertEqual(status, 200, f)
        self.assertEqual([(x["name"], x["enabled"], x["note"]) for x in f["wanted"]["servers"]], [("tango.example.org", True, "our friends")])
        self.assertEqual(change("alpha", action="add", name="tango.example.org")[0], 409)
        self.assertEqual(change("alpha", action="add", name="alpha.example.org")[0], 400)
        self.assertEqual(change("alpha", action="add", name="bad name\nx: y")[0], 400)
        self.assertEqual(change("alpha", action="block", name="nope.example.org")[0], 404)
        status, f = change("alpha", action="on")
        self.assertTrue(f["wanted"]["enabled"] and f["pending"])
        self.assertFalse(f["enabled"])  # not live until root applies it
        req = json.loads((fed / "requests" / "alpha.json").read_text())
        self.assertEqual((req["enabled"], req["requested_by"]), (True, "@admin:alpha.example.org"))
        self.assertFalse((fed / "requests" / "tango.json").exists())  # each server on its own
        # Public rooms anyone on an allowed server could join are listed.
        self.fakes["alpha"].rooms["!everyone:alpha.example.org"].update(join_rules="public", federatable=True)
        _, f = self.c.call("GET", "/api/s/alpha/federation")
        self.assertEqual([r["room_id"] for r in f["open_rooms"]], ["!everyone:alpha.example.org"])
        # Root applies it (mx.py federation writes applied/alpha.json).
        (fed / "applied" / "alpha.json").write_text(json.dumps({"enabled": True, "allowed": ["tango.example.org"],
                                                              "request_ts": req["requested_ts"], "error": None}))
        _, f = self.c.call("GET", "/api/s/alpha/federation")
        self.assertTrue(f["enabled"])
        self.assertFalse(f["pending"])
        _, t = self.c.call("GET", "/api/s/tango/federation")
        self.assertEqual(t["siblings"], [{"name": "alpha.example.org", "allows_us": True}])
        self.assertFalse(t["enabled"])
        status, f = change("alpha", action="block", name="tango.example.org")
        self.assertEqual([x["enabled"] for x in f["wanted"]["servers"]], [False])
        status, f = change("alpha", action="remove", name="tango.example.org")
        self.assertEqual(f["wanted"]["servers"], [])
        _, act = self.c.call("GET", "/api/s/alpha/activity")
        self.assertIn("Turned federation on", [x["action"] for x in act["items"]])

    def test_federation_needs_node_support(self):
        self.login()
        _, f = self.c.call("GET", "/api/s/alpha/federation")
        self.assertFalse(f["managed"])
        self.assertEqual(self.c.call("POST", "/api/s/alpha/federation/change", {"action": "on"})[0], 409)

    def test_lists_servers_and_signs_in_once(self):
        status, me = self.c.call("GET", "/api/me")
        self.assertEqual([s["id"] for s in me["servers"]], ["alpha", "tango"])
        self.assertIsNone(me["user_id"])
        r = self.login()
        self.assertEqual((r["user_id"], r["home"]), ("@admin:alpha.example.org", "alpha"))
        status, me = self.c.call("GET", "/api/me")
        self.assertEqual(me["home"], "alpha")

    def test_only_operators_sign_in(self):
        # tango's admin runs their own group (e.g. from the app) but isn't an operator of this panel.
        status, r = self.c.call("POST", "/api/login", {"user": "admin", "password": "correct horse", "server": "tango"})
        self.assertEqual(status, 403)
        self.assertIn("operator", r["error"])
        status, r = self.c.call("POST", "/api/login", {"user": "admin", "password": "correct horse", "server": "nope"})
        self.assertEqual(status, 404)

    def test_each_server_separately(self):
        self.login()
        _, a = self.c.call("GET", "/api/s/alpha/users")
        _, t = self.c.call("GET", "/api/s/tango/users")
        self.assertTrue(a["users"] and all(u["name"].endswith(":alpha.example.org") for u in a["users"]))
        self.assertTrue(t["users"] and all(u["name"].endswith(":tango.example.org") for u in t["users"]))
        # Open sign-up and make an invite on tango only.
        self.assertEqual(self.c.call("POST", "/api/s/tango/signup/lock", {"locked": False})[0], 200)
        status, inv = self.c.call("POST", "/api/s/tango/invites", {"uses": 1, "days": 3})
        self.assertEqual(status, 200, inv)
        self.assertIn("s=tango.example.org", inv["link"])
        self.assertIn(inv["token"], self.fakes["tango"].reg_tokens)
        self.assertNotIn(inv["token"], self.fakes["alpha"].reg_tokens)
        _, sa = self.c.call("GET", "/api/s/alpha/signup")
        _, st = self.c.call("GET", "/api/s/tango/signup")
        self.assertTrue(sa["locked"])
        self.assertFalse(st["locked"])
        # Each server keeps its own records.
        _, acta = self.c.call("GET", "/api/s/alpha/activity")
        _, actt = self.c.call("GET", "/api/s/tango/activity")
        self.assertFalse(any(i["action"] == "Made an invite" for i in acta["items"]))
        self.assertTrue(any(i["action"] == "Made an invite" for i in actt["items"]))
        self.assertEqual(self.c.call("GET", "/api/s/nope/users")[0], 404)

    def test_all_servers_summary(self):
        self.login()
        status, r = self.c.call("GET", "/api/servers")
        self.assertEqual(status, 200)
        rows = {x["id"]: x for x in r["servers"]}
        self.assertTrue(rows["alpha"]["ok"] and rows["tango"]["ok"], r)
        self.assertEqual(rows["tango"]["users"], len([u for u in self.fakes["tango"].users.values() if not u.get("is_guest")]))
        self.assertTrue(rows["alpha"]["signup_locked"])

    def test_missing_or_broken_admin_key(self):
        self.keys = {"alpha": "bg-alpha"}  # no key for tango
        self.restart()
        self.login()
        self.assertEqual(self.c.call("GET", "/api/s/alpha/users")[0], 200)
        status, r = self.c.call("GET", "/api/s/tango/users")
        self.assertEqual(status, 503)
        self.assertIn("no admin key for tango.example.org", r["error"])
        _, s = self.c.call("GET", "/api/servers")
        self.assertFalse({x["id"]: x for x in s["servers"]}["tango"]["ok"])
        # A key that stopped working doesn't sign the operator out.
        self.keys = {"alpha": "bg-alpha", "tango": "revoked"}
        self.restart()
        self.login()
        status, r = self.c.call("GET", "/api/s/tango/users")
        self.assertEqual(status, 503)
        self.assertIn("no longer works", r["error"])
        self.assertEqual(self.c.call("GET", "/api/s/alpha/users")[0], 200)

    def test_other_servers_admin_key_account_is_protected(self):
        # Signed in on alpha, managing tango with tango's admin key: that key's account can't be broken from here.
        self.login()
        tango_admin = "/api/s/tango/users/%40admin%3Atango.example.org"
        for action in ("reset_password", "lock", "unadmin", "suspend", "deactivate", "delete_device"):
            status, r = self.c.call("POST", tango_admin + "/action", {"action": action, "confirm": "@admin:tango.example.org"})
            self.assertEqual(status, 400, action)
            self.assertIn("admin key", r["error"])
        self.assertEqual(self.fakes["tango"].passwords["@admin:tango.example.org"], "correct horse")
        _, u = self.c.call("GET", tango_admin)
        self.assertTrue(u["panel_account"])
        # Everyone else still can be.
        self.assertEqual(self.c.call("POST", "/api/s/tango/users/%40mary%3Atango.example.org/action", {"action": "lock"})[0], 200)


class OperatorTest(unittest.TestCase):
    """The panel's own operator account: one sign-in, no Matrix account, every server through its admin key."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fakes = {"alpha": FakeSynapse("alpha.example.org").start(), "tango": FakeSynapse("tango.example.org").start()}
        for sid, f in self.fakes.items():
            f.tokens["bg-" + sid] = f"@admin:{sid}.example.org"
        self.op_file = os.path.join(self.tmp.name, "panel_operator")
        self.set_password("a long operator password")
        cfgs = [HubTest.cfg(self, "alpha"), HubTest.cfg(self, "tango")]
        self.hub = Hub.build(cfgs, operators=("@admin:alpha.example.org",), token_for=lambda c: "bg-" + c.id,
                             operator_file=self.op_file)
        self.hub.login_delay = 0
        self.httpd = serve(self.hub)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.c = Client(f"http://127.0.0.1:{self.httpd.server_address[1]}")

    def set_password(self, pw, name="operator"):
        Path(self.op_file).write_text(f"{name}:{opauth.hash_password(pw, n=2 ** 10)}\n")

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        for f in self.fakes.values():
            f.stop()
        self.tmp.cleanup()

    def login(self, pw="a long operator password", user="operator"):
        return self.c.call("POST", "/api/login", {"user": user, "password": pw})

    def test_certificates_page(self):
        certs_dir = Path(self.tmp.name, "certs")
        (certs_dir / "requests").mkdir(parents=True)
        (certs_dir / "status").mkdir()
        (certs_dir / "status" / "status.json").write_text(json.dumps({"updated_ts": 1, "names": {
            "tango.example.org": {"state": "failed", "ts": 5, "error": "urn:ietf:params:acme:error:connection: Timeout during connect"}}}))
        self.hub.node = {"public_ip": "203.0.113.5", "rtc_host": "rtc.example.org", "certs_dir": str(certs_dir)}
        good = {"verified": True, "error": None, "code": None, "issuer": "Let's Encrypt", "days_left": 60.0, "lifetime_days": 90.0}
        self.hub.cert_probe = lambda name, ip: good if name != "tango.example.org" else \
            {"verified": False, "error": "self-signed certificate in certificate chain", "code": 19, "issuer_cn": "Caddy Local Authority - ECC Intermediate"}
        self.hub.cert_dns = lambda name, ip: {"needed": True, "addresses": ["203.0.113.5"]}
        self.assertEqual(self.c.call("GET", "/api/certs")[0], 401)
        self.login()
        status, r = self.c.call("GET", "/api/certs")
        self.assertEqual(status, 200, r)
        rows = {x["name"]: x for x in r["names"]}
        self.assertEqual(set(rows), {"alpha.example.org", "tango.example.org", "rtc.example.org"})
        self.assertEqual(rows["alpha.example.org"]["level"], "ok")
        self.assertEqual(rows["tango.example.org"]["level"], "bad")
        self.assertIn("port 80", rows["tango.example.org"]["text"])
        self.assertIsNone(r["act_problem"])
        # The overview of tango warns; alpha's doesn't (the last check is reused).
        _, o = self.c.call("GET", "/api/s/tango/overview")
        self.assertTrue(any("tango.example.org" in n["text"] for n in o["notices"]), o["notices"])
        _, o = self.c.call("GET", "/api/s/alpha/overview")
        self.assertFalse(any("Certificate" in n["text"] for n in o["notices"]), o["notices"])
        # A retry: the panel writes the request; root's status hasn't caught up, so it shows as pending.
        self.assertEqual(self.c.call("POST", "/api/certs", {"action": "nope"})[0], 400)
        status, _ = self.c.call("POST", "/api/certs", {"action": "retry"})
        self.assertEqual(status, 200)
        req = json.loads((certs_dir / "requests" / "request.json").read_text())
        self.assertEqual((req["action"], req["requested_by"]), ("retry", "operator"))
        _, r = self.c.call("GET", "/api/certs")
        self.assertEqual(r["pending"], "retry")
        st = json.loads((certs_dir / "status" / "status.json").read_text())
        (certs_dir / "status" / "status.json").write_text(json.dumps({**st, "request_ts": req["requested_ts"]}))
        _, r = self.c.call("GET", "/api/certs")
        self.assertIsNone(r["pending"])

    def test_hash(self):
        h = opauth.hash_password("pw one", n=2 ** 10)
        self.assertTrue(opauth.check_password("pw one", h))
        self.assertFalse(opauth.check_password("pw two", h))
        self.assertFalse(opauth.check_password("pw one", "scrypt$bad"))
        self.assertNotIn("pw one", h)

    def test_one_sign_in_manages_every_server(self):
        _, me = self.c.call("GET", "/api/me")
        self.assertEqual(me["sign_in"], "operator")
        status, r = self.login()
        self.assertEqual(status, 200, r)
        self.assertEqual(r["user_id"], "operator")
        for sid in ("alpha", "tango"):
            _, users = self.c.call("GET", f"/api/s/{sid}/users")
            self.assertTrue(users["users"] and all(u["name"].endswith(f":{sid}.example.org") for u in users["users"]))
            self.assertEqual(self.c.call("POST", f"/api/s/{sid}/signup/lock", {"locked": False})[0], 200)
            status, inv = self.c.call("POST", f"/api/s/{sid}/invites", {"uses": 1, "days": 3})
            self.assertEqual(status, 200, inv)
            self.assertIn(inv["token"], self.fakes[sid].reg_tokens)
            _, act = self.c.call("GET", f"/api/s/{sid}/activity")
            self.assertIn(("operator", "Made an invite"), [(i["admin"], i["action"]) for i in act["items"]])
        _, s = self.c.call("GET", "/api/servers")
        self.assertTrue(all(x["ok"] for x in s["servers"]), s)
        # No Matrix sign-in was made, and no admin key reached the browser.
        self.assertEqual(set(self.fakes["alpha"].tokens), {"bg-alpha"})
        self.assertNotIn("bg-", self.c.cookie + json.dumps(r))

    def test_matrix_accounts_cant_sign_in(self):
        for body in ({"user": "admin", "password": "correct horse"}, {"user": "admin", "password": "correct horse", "server": "alpha"}):
            self.assertEqual(self.c.call("POST", "/api/login", body)[0], 401)
        self.assertEqual(self.login(pw="wrong")[0], 401)
        self.assertEqual(self.login(user="someone")[0], 401)
        self.assertEqual(self.c.call("GET", "/api/s/alpha/users")[0], 401)

    def test_new_password_works_without_restart(self):
        self.set_password("the second password")
        self.assertEqual(self.login()[0], 401)
        self.assertEqual(self.login(pw="the second password")[0], 200)
        os.remove(self.op_file)
        self.c.cookie = None
        self.assertEqual(self.login(pw="the second password")[0], 401)

    def test_admin_key_accounts_protected_everywhere(self):
        self.login()
        for sid in ("alpha", "tango"):
            base = f"/api/s/{sid}/users/%40admin%3A{sid}.example.org"
            for action in ("reset_password", "lock", "unadmin", "deactivate", "remove"):
                status, r = self.c.call("POST", base + "/action", {"action": action, "confirm": f"@admin:{sid}.example.org"})
                self.assertEqual(status, 400, (sid, action, r))
            _, u = self.c.call("GET", base)
            self.assertTrue(u["panel_account"])
            self.assertFalse(u["is_me"])

    def test_logout(self):
        self.login()
        self.assertEqual(self.c.call("POST", "/api/logout")[0], 200)
        self.assertEqual(self.c.call("GET", "/api/s/alpha/users")[0], 401)
        self.assertIn("bg-alpha", self.fakes["alpha"].tokens)  # the admin keys keep working
        self.assertIn("Signed out (operator)", [i["action"] for i in self.hub.panels["tango"].store.activity(10, 0)])


class PasswordChangeTest(OperatorTest):
    """The operator changes their own password in the panel."""
    NEW = "a brand new operator password!"

    def change(self, current="a long operator password", new=NEW, repeat=None):
        return self.c.call("POST", "/api/password", {"current": current, "new": new, "repeat": new if repeat is None else repeat})

    def test_change_password(self):
        self.login()
        other = Client(self.c.base)
        self.assertEqual(other.call("POST", "/api/login", {"user": "operator", "password": "a long operator password"})[0], 200)
        status, r = self.change()
        self.assertEqual(status, 200, r)
        self.assertEqual(r["signed_out"], 1)
        self.assertEqual(self.c.call("GET", "/api/s/alpha/users")[0], 200)    # this session stays
        self.assertEqual(other.call("GET", "/api/s/alpha/users")[0], 401)     # every other one ends
        self.assertTrue(opauth.verify(self.op_file, "operator", self.NEW))
        self.assertFalse(opauth.verify(self.op_file, "operator", "a long operator password"))
        self.assertNotIn(self.NEW, Path(self.op_file).read_text())
        self.assertEqual(os.stat(self.op_file).st_mode & 0o777, 0o600)
        self.assertFalse(os.path.exists(self.op_file + ".new"))
        self.c.cookie = None
        self.assertEqual(self.login()[0], 401)
        self.assertEqual(self.login(pw=self.NEW)[0], 200)
        self.assertIn("Changed the operator password", [i["action"] for i in self.hub.panels["tango"].store.activity(10, 0)])

    def test_refused(self):
        self.assertEqual(self.change()[0], 401)   # not signed in
        self.login()
        for kw, word in (({"current": "wrong password here"}, "current password is wrong"),
                         ({"new": "short one"}, "16"), ({"repeat": "something else entirely"}, "differ"),
                         ({"new": "a long operator password"}, "have now"), ({"current": ""}, "current"),
                         ({"new": "a" * 20}, "repeats")):
            status, r = self.change(**kw)
            self.assertIn(status, (400, 403), (kw, r))
            self.assertIn(word, r["error"], kw)
        self.assertEqual(self.c.call("GET", "/api/s/alpha/users")[0], 200)    # a wrong current password doesn't sign out
        self.assertTrue(opauth.verify(self.op_file, "operator", "a long operator password"))

    def test_wrong_current_counts_in_lockout(self):
        self.login()
        for _ in range(5):
            self.assertEqual(self.change(current="not my password")[0], 403)
        status, r = self.change()
        self.assertEqual(status, 429, r)
        self.assertTrue(opauth.verify(self.op_file, "operator", "a long operator password"))

    def test_needs_the_same_origin(self):
        self.login()
        status, _ = self.c.call("POST", "/api/password", {"current": "a long operator password", "new": self.NEW,
                                                          "repeat": self.NEW}, headers={"Origin": "http://evil.example"})
        self.assertEqual(status, 403)
        self.assertTrue(opauth.verify(self.op_file, "operator", "a long operator password"))


class ManageServersTest(unittest.TestCase):
    """The operator adds, edits and removes servers on the Servers page. alpha and tango come from the servers file;
    delta is a third Synapse the operator adds."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        names = {"alpha": "alpha.example.org", "tango": "tango.example.org", "delta": "delta.example.org"}
        self.fakes = {sid: FakeSynapse(n).start() for sid, n in names.items()}
        for sid, f in self.fakes.items():
            f.tokens["bg-" + sid] = f"@admin:{sid}.example.org"
        self.op_file = os.path.join(self.tmp.name, "panel_operator")
        Path(self.op_file).write_text(f"operator:{opauth.hash_password('a long operator password', n=2 ** 10)}\n")
        self.store_dir = os.path.join(self.tmp.name, "panel-servers")
        self.start()

    def start(self, operator=True):
        cfgs = [HubTest.cfg(self, "alpha"), HubTest.cfg(self, "tango")]
        self.hub = Hub.build(cfgs, token_for=lambda c: ("bg-" + c.id) if c.source == "file" else
                             (Path(c.admin_token_file).read_text().strip() if c.admin_token_file and os.path.exists(c.admin_token_file) else None),
                             operator_file=self.op_file if operator else None, operators=("@admin:alpha.example.org",),
                             servers_store=self.store_dir)
        self.hub.login_delay = 0
        self.httpd = serve(self.hub)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.c = Client(f"http://127.0.0.1:{self.httpd.server_address[1]}")
        if operator:
            self.assertEqual(self.c.call("POST", "/api/login", {"user": "operator", "password": "a long operator password"})[0], 200)

    def restart(self, **kw):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.start(**kw)

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        for f in self.fakes.values():
            f.stop()
        self.tmp.cleanup()

    def add_delta(self, **kw):
        body = {"id": "delta", "server_name": "delta.example.org", "synapse_url": self.fakes["delta"].url,
                "admin_token": "bg-delta", **kw}
        return self.c.call("POST", "/api/manage/servers", body)

    def ids(self):
        return [x["id"] for x in self.c.call("GET", "/api/me")[1]["servers"]]

    def node(self):
        """A node around the panel: its servers file, create folder and root's mx.py with a stand-in new-group.sh."""
        import importlib.util
        from unittest import mock
        node, grps = Path(self.tmp.name, "node"), Path(self.tmp.name, "groups")
        for d in ("create/requests", "create/status", "create/logs"):
            (node / d).mkdir(parents=True)
        grps.mkdir()
        f = node / "panel-servers.json"
        entry = lambda sid: {"id": sid, "server_name": f"{sid}.example.org", "synapse_url": self.fakes[sid].url,
                             "db_path": os.path.join(self.tmp.name, sid + "-n.db")}
        conf = lambda *sids: json.dumps({"node": {"create_dir": str(node / "create"), "public_ip": "203.0.113.5",
            "ip_name": "203.0.113.5", "groups": list(sids), "taken": [s + ".example.org" for s in sids] + ["rtc.example.org"]},
            "servers": [entry(s) for s in sids]})
        f.write_text(conf("alpha", "tango"))
        (node / "after.json").write_text(conf("alpha", "tango", "delta"))
        script = node / "new-group.sh"
        script.write_text(f'#!/bin/sh\necho "==> Group $1 ($2)"\n[ -e {node}/broken ] && {{ echo "disk full"; exit 1; }}\ncat {node}/after.json > {f}\n')
        script.chmod(0o755)
        self.hub.servers_file, self.hub.node = str(f), json.loads(f.read_text())["node"]
        with mock.patch.dict(os.environ, {"MX_NODE_DIR": str(node), "MX_GROUPS_DIR": str(grps)}):
            spec = importlib.util.spec_from_file_location("mx_test", Path(__file__).parent.parent / "server/mx.py")
            mx = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mx)
        mx.create_dirs, mx.dns_problem = (lambda: None), (lambda d: None)
        return node, mx

    def test_create_on_this_machine_without_any_key(self):
        self.assertIsNone(self.c.call("GET", "/api/manage/servers")[1]["create"])   # not on a node
        self.assertEqual(self.c.call("POST", "/api/manage/create", {"server_name": "delta.example.org"})[0], 503)
        node, mx = self.node()
        self.assertEqual(self.c.call("GET", "/api/manage/servers")[1]["create"]["public_ip"], "203.0.113.5")
        for bad, code in (("not a name", 400), ("", 400), ("1.2.3.4", 400), ("../x", 400), ("rtc.example.org", 409), ("alpha.example.org", 409)):
            self.assertEqual(self.c.call("POST", "/api/manage/create", {"server_name": bad})[0], code, bad)
        self.assertEqual(list((node / "create/requests").iterdir()), [])
        # Asked, and root fails first: the page gets the reason and its last lines.
        (node / "broken").touch()
        status, r = self.c.call("POST", "/api/manage/create", {"server_name": "https://Delta.example.org/"})
        self.assertEqual((status, r["job"]["id"], r["job"]["server_name"], r["job"]["state"]), (200, "delta", "delta.example.org", "waiting"))
        self.assertEqual(self.c.call("POST", "/api/manage/create", {"server_name": "other.example.org"})[0], 409)
        mx.create_requests()
        job = self.c.call("GET", "/api/manage/create")[1]["job"]
        self.assertEqual((job["state"], job["log"][-1]), ("failed", "disk full"))
        # Try again keeps the id, and the new server shows up by itself: same session, no restart, no key typed.
        (node / "broken").unlink()
        self.assertEqual(self.c.call("POST", "/api/manage/create", {"server_name": "delta.example.org"})[1]["job"]["id"], "delta")
        mx.create_requests()
        self.assertEqual(self.c.call("GET", "/api/manage/create")[1]["job"]["state"], "done")
        self.assertEqual(self.ids(), ["alpha", "tango", "delta"])
        self.assertEqual(self.c.call("GET", "/api/s/delta/users")[0], 200)
        self.assertEqual(self.c.call("POST", "/api/manage/create", {"clear": True})[0], 200)
        self.assertIsNone(self.c.call("GET", "/api/manage/create")[1]["job"])

    def test_create_is_for_the_operator_only(self):
        self.node()
        anon = Client(self.c.base)
        self.assertEqual(anon.call("POST", "/api/manage/create", {"server_name": "delta.example.org"})[0], 401)
        self.assertEqual(anon.call("GET", "/api/manage/create")[0], 401)

    def test_create_says_when_root_never_starts_and_picks_free_ids(self):
        from panel import create
        node, _ = self.node()
        folder = str(node / "create")
        create.write_request(folder, "delta", "delta.example.org", "operator")
        f = node / "create/requests/delta.json"
        f.write_text(json.dumps({**json.loads(f.read_text()), "requested_ts": 1}))
        self.assertIn("matrix-create", create.job(folder)["error"])
        self.assertEqual(create.pick_id("chat.example.org", {"chat", "chat-2"}), "chat-3")
        self.assertEqual(create.pick_id("203.0.113.5:8449", {"main"}), "main-2")
        self.assertEqual(create.pick_id("4you.example.org", set()), "s-4you")
        (node / "panel-servers.json").write_text("{half")   # mid-write: nothing changes
        self.hub.refresh_file()
        self.assertEqual(self.ids(), ["alpha", "tango"])

    def test_add_checks_then_manages_it(self):
        _, me = self.c.call("GET", "/api/me")
        self.assertTrue(me["manage"])
        status, r = self.add_delta()
        self.assertEqual(status, 200, r)
        self.assertEqual(r["checked"]["user_id"], "@admin:delta.example.org")
        self.assertEqual(self.ids(), ["alpha", "tango", "delta"])
        _, users = self.c.call("GET", "/api/s/delta/users")
        self.assertTrue(users["users"] and all(u["name"].endswith(":delta.example.org") for u in users["users"]))
        # The key is kept on the server only: never in the listing, and the file is private.
        _, lst = self.c.call("GET", "/api/manage/servers")
        self.assertNotIn("bg-delta", json.dumps(lst))
        delta = next(x for x in lst["servers"] if x["id"] == "delta")
        self.assertEqual((delta["source"], delta["has_key"]), ("panel", True))
        key = os.path.join(self.store_dir, "keys", "delta.token")
        self.assertEqual(os.stat(key).st_mode & 0o777, 0o600)
        self.assertIn("Added a server to the panel", [i["action"] for i in self.hub.panels["alpha"].store.activity(10, 0)])
        # It's still there after a restart.
        self.restart()
        self.assertEqual(self.ids(), ["alpha", "tango", "delta"])
        self.assertEqual(self.c.call("GET", "/api/s/delta/users")[0], 200)

    def test_add_by_signing_in_as_admin(self):
        status, r = self.add_delta(admin_token="", admin_user="admin", admin_password="correct horse")
        self.assertEqual(status, 200, r)
        stored = Path(self.store_dir, "keys", "delta.token").read_text().strip()
        self.assertIn(stored, self.fakes["delta"].tokens)
        self.assertNotIn("correct horse", Path(self.store_dir, "servers.json").read_text())
        status, r = self.add_delta(id="delta2", admin_token="", admin_user="admin", admin_password="wrong")
        self.assertEqual(status, 400, r)   # never 401: that would sign the page out

    def test_add_refused(self):
        cases = [({"admin_token": "not-a-key-at-all"}, "doesn't accept"),
                 ({"admin_token": "foreign-key"}, "not an account on delta"),
                 ({"server_name": "wrong.example.org"}, "not an account on wrong"),
                 ({"synapse_url": "http://127.0.0.1:1"}, "Can't reach"),
                 ({"synapse_url": "file:///etc/passwd"}, "Synapse address"),
                 ({"id": "Bad Id"}, "short id"), ({"id": "all"}, "used by the panel"), ({"id": "alpha"}, "taken"),
                 ({"admin_token": ""}, "admin access token"), ({"server_name": "tango.example.org", "admin_token": "bg-tango"}, "already"),
                 ({"media_path": "relative/path"}, "full paths")]
        self.fakes["delta"].tokens["user-key"] = "@mary:delta.example.org"
        self.fakes["delta"].tokens["foreign-key"] = "@admin:alpha.example.org"
        cases.append(({"admin_token": "user-key"}, "isn't a server admin"))
        for kw, word in cases:
            status, r = self.add_delta(**kw)
            self.assertIn(status, (400, 409), (kw, r))
            self.assertIn(word, r["error"], kw)
        self.assertEqual(self.ids(), ["alpha", "tango"])
        self.assertFalse(os.path.exists(os.path.join(self.store_dir, "keys", "delta.token")))

    def test_finds_the_synapse_address(self):
        from unittest import mock

        from panel import discover
        delta, alpha = self.fakes["delta"].url, self.fakes["alpha"].url
        ok = (200, {"versions": ["v1.11"]})
        users = "/_synapse/admin/v2/users?limit=1"

        def web(pages):
            return mock.patch.object(discover, "fetch", lambda url: pages.get(url, (0, {})))
        name, home = "delta.example.org", "https://m.delta.example.org"
        wk = {f"https://{name}/.well-known/matrix/client": (200, {"m.homeserver": {"base_url": home + "/"}})}
        # A local Synapse counts only if it says it's that server.
        self.assertEqual(discover.find(name, local=(alpha, delta)), delta)
        with web({**wk, home + "/_matrix/client/versions": ok, home + users: (401, {})}):
            self.assertEqual(discover.find(name), home)
        with web({f"https://{name}/_matrix/client/versions": ok, f"https://{name}" + users: (401, {})}):
            self.assertEqual(discover.find(name), f"https://{name}")
        # Running, but its admin API is closed to the internet; not there at all; a .well-known that isn't https.
        with web({**wk, home + "/_matrix/client/versions": ok, home + users: (404, {})}):
            with self.assertRaisesRegex(discover.NotFound, "manage it there"):
                discover.find(name)
        for pages in ({}, {f"https://{name}/.well-known/matrix/client": (200, {"m.homeserver": {"base_url": alpha}}),
                           alpha + "/_matrix/client/versions": ok, alpha + users: (401, {})},
                      {f"https://{name}/.well-known/matrix/client": (200, {"m.homeserver": "odd"})}):
            with web(pages), self.assertRaisesRegex(discover.NotFound, "Couldn't find"):
                discover.find(name)

    def test_add_and_edit_without_an_address(self):
        from unittest import mock

        from panel import discover
        real = discover.find
        with mock.patch.object(discover, "find", lambda n: real(n, local=(self.fakes["alpha"].url, self.fakes["delta"].url))):
            status, r = self.add_delta(synapse_url="", admin_token="", admin_user="admin", admin_password="correct horse")
            self.assertEqual(status, 200, r)
            self.assertEqual(self.hub.panels["delta"].cfg.synapse_url, self.fakes["delta"].url)
            status, r = self.c.call("POST", "/api/manage/servers/delta", {"server_name": "delta.example.org"})
            self.assertEqual(status, 200, r)
            self.assertEqual(self.hub.panels["delta"].cfg.synapse_url, self.fakes["delta"].url)
            status, r = self.add_delta(id="two", synapse_url="", server_name="tango.example.org")
            self.assertEqual(status, 409, r)
        # Not found: refused, and the password went nowhere.
        with mock.patch.object(discover, "fetch", lambda url: (0, {})), mock.patch.object(Hub, "_key_from_form") as key:
            status, r = self.add_delta(id="nope", server_name="nope.example.org", synapse_url="", admin_user="admin", admin_password="x")
            self.assertEqual(status, 400, r)
            self.assertIn("Synapse address", r["error"])
            key.assert_not_called()

    def test_save_without_check(self):
        status, r = self.add_delta(synapse_url="http://127.0.0.1:1", skip_check=True)
        self.assertEqual(status, 200, r)
        self.assertIsNone(r["checked"])
        self.assertIn("delta", self.ids())

    def test_edit(self):
        self.add_delta()
        self.hub.panels["delta"].store.log("operator", "Something to keep")
        body = {"server_name": "delta.example.org", "synapse_url": self.fakes["delta"].url, "public_host": "m.delta.example.org",
                "calls_enabled": True, "livekit_secret": "a-livekit-secret"}
        status, r = self.c.call("POST", "/api/manage/servers/delta", body)
        self.assertEqual(status, 200, r)
        p = self.hub.panels["delta"]
        self.assertEqual((p.cfg.public_host, p.cfg.calls_enabled, p.background_token), ("m.delta.example.org", True, "bg-delta"))
        self.assertEqual(Path(p.cfg.livekit_secret_file).read_text().strip(), "a-livekit-secret")
        self.assertIn("Something to keep", [i["action"] for i in p.store.activity(10, 0)])   # records kept
        # A new key that doesn't work is refused, and the old one stays.
        status, r = self.c.call("POST", "/api/manage/servers/delta", {**body, "admin_token": "wrong-key-123"})
        self.assertEqual(status, 400, r)
        self.assertEqual(self.hub.panels["delta"].background_token, "bg-delta")
        # Servers from the servers file are changed on the server, not here.
        self.assertEqual(self.c.call("POST", "/api/manage/servers/alpha", body)[0], 400)

    def test_remove_needs_the_whole_name_typed(self):
        self.add_delta()
        db = self.hub.panels["delta"].cfg.db_path
        for confirm in (None, "", "delta", "delta.example", "DELTA.EXAMPLE.ORG", " delta.example.org"):
            status, r = self.c.call("POST", "/api/manage/servers/delta/remove", {} if confirm is None else {"confirm": confirm})
            self.assertEqual(status, 400, confirm)
            self.assertIn("whole server name", r["error"])
        self.assertIn("delta", self.ids())
        # Only from the panel's own page.
        status, _ = self.c.call("POST", "/api/manage/servers/delta/remove", {"confirm": "delta.example.org"},
                                headers={"X-Panel": "1", "Origin": "http://evil.example"})
        self.assertEqual(status, 403)
        self.assertIn("delta", self.ids())
        status, r = self.c.call("POST", "/api/manage/servers/delta/remove", {"confirm": "delta.example.org"})
        self.assertEqual(status, 200, r)
        self.assertEqual(self.ids(), ["alpha", "tango"])
        self.assertEqual(self.c.call("GET", "/api/s/delta/users")[0], 404)
        self.assertFalse(os.path.exists(db))
        self.assertFalse(os.path.exists(os.path.join(self.store_dir, "keys", "delta.token")))
        self.assertIn("bg-delta", self.fakes["delta"].tokens)   # the Matrix server itself is untouched
        self.assertIn("Removed a server from the panel", [i["action"] for i in self.hub.panels["alpha"].store.activity(10, 0)])
        self.restart()
        self.assertEqual(self.ids(), ["alpha", "tango"])

    def test_remove_and_show_again_a_servers_file_server(self):
        db = self.hub.panels["tango"].cfg.db_path
        status, r = self.c.call("POST", "/api/manage/servers/tango/remove", {"confirm": "tango.example.org"})
        self.assertEqual(status, 200, r)
        self.assertTrue(r["note"])
        self.assertEqual(self.ids(), ["alpha"])
        self.assertFalse(os.path.exists(db))
        self.restart()
        self.assertEqual(self.ids(), ["alpha"])   # stays hidden though the servers file still has it
        _, lst = self.c.call("GET", "/api/manage/servers")
        self.assertEqual(lst["hidden"], [{"id": "tango", "server_name": "tango.example.org"}])
        # The last server can't go.
        status, r = self.c.call("POST", "/api/manage/servers/alpha/remove", {"confirm": "alpha.example.org"})
        self.assertEqual(status, 400)
        self.assertIn("only server", r["error"])
        self.assertEqual(self.c.call("POST", "/api/manage/servers/tango/restore")[0], 200)
        self.assertEqual(self.ids(), ["alpha", "tango"])
        self.assertEqual(self.c.call("GET", "/api/s/tango/users")[0], 200)

    def test_only_the_operator(self):
        self.assertEqual(Client(self.c.base).call("GET", "/api/manage/servers")[0], 401)
        self.restart(operator=False)   # Matrix admins sign in: no adding or removing
        self.assertEqual(self.c.call("POST", "/api/login", {"user": "admin", "password": "correct horse", "server": "alpha"})[0], 200)
        _, me = self.c.call("GET", "/api/me")
        self.assertFalse(me["manage"])
        self.assertEqual(self.add_delta()[0], 403)
        self.assertEqual(self.c.call("POST", "/api/manage/servers/tango/remove", {"confirm": "tango.example.org"})[0], 403)
        self.assertEqual(self.ids(), ["alpha", "tango"])


class MxPasswordTest(unittest.TestCase):
    """server/mx.py's random operator password and its hash, which the panel must accept."""

    def setUp(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("mx", Path(__file__).resolve().parents[1] / "server" / "mx.py")
        if not spec or not os.path.exists(spec.origin):
            self.skipTest("server/mx.py is missing")
        self.mx = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mx)

    def test_random_password(self):
        seen = set()
        for _ in range(200):
            pw = self.mx.random_password()
            self.assertGreaterEqual(len(pw), 40)
            for chars in ("ABCDEFGHJKLMNPQRSTUVWXYZ", "abcdefghijkmnopqrstuvwxyz", "0123456789", "!#$%&*+-=?@^_~"):
                self.assertTrue(any(c in chars for c in pw), (pw, chars))
            self.assertFalse(set(pw) & set("'\" \\`:;,./ \t"), pw)
            self.assertIsNone(opauth.password_problem(pw))
            seen.add(pw)
        self.assertEqual(len(seen), 200)

    def test_hash_matches_panel(self):
        self.assertEqual(self.mx.OPERATOR, "admin")
        pw = self.mx.random_password()
        stored = self.mx.hash_password(pw)
        self.assertTrue(opauth.check_password(pw, stored))
        self.assertTrue(self.mx.check_password(pw, opauth.hash_password(pw, n=2 ** 10)))
        self.assertFalse(self.mx.check_password(pw + "x", stored))

    def test_operator_password_shows_the_sign_in(self):
        import contextlib
        import io
        from unittest import mock

        def show():
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.mx.operator_password()
            return out.getvalue()

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(self.mx.os, "chown"):
            node = Path(tmp)
            priv = node / "private"
            for name, path in {"NODE": node, "GROUPS": node / "groups", "NODE_FILE": node / "node.json",
                               "PANEL_HOST_FILE": node / "panel_host", "OP_DIR": priv / "panel-operator",
                               "OP_HASH": priv / "panel-operator" / "panel_operator",
                               "OP_PW": priv / "operator_password"}.items():
                setattr(self.mx, name, path)
            with contextlib.redirect_stdout(io.StringIO()):
                self.mx.operator()
            pw = (priv / "operator_password").read_text().strip()
            text = show()
            self.assertIn("ssh -L 8090:localhost:8090", text)
            self.assertIn("Username: admin\n", text)
            self.assertEqual([x for x in text.splitlines() if pw in x], [f"Password: {pw}"])   # deploy.sh drops it
            (node / "panel_host").write_text("panel.example.org\n")
            self.assertIn("https://panel.example.org\n", show())
            # Changed in the panel: it says so and how to get back in, and never shows the old one.
            self.mx.write_hash("admin", opauth.hash_password("another long password", n=2 ** 10))
            with self.assertRaises(SystemExit) as e:
                show()
            self.assertIn("matrix-login new", str(e.exception))
            self.assertNotIn(pw, str(e.exception))


class PublicTest(unittest.TestCase):
    """The panel at its public name, behind Caddy on the same machine, with the sign-in lockout."""
    NAME = "panel.example.org"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fake = FakeSynapse("alpha.example.org").start()
        self.fakes = {"alpha": self.fake}
        self.fake.tokens["bg-alpha"] = "@admin:alpha.example.org"
        self.op_file = os.path.join(self.tmp.name, "panel_operator")
        Path(self.op_file).write_text(f"operator:{opauth.hash_password('a long operator password', n=2 ** 10)}\n")
        self.hub = Hub.build([HubTest.cfg(self, "alpha")], token_for=lambda c: "bg-" + c.id,
                             operator_file=self.op_file, public_name=self.NAME)
        self.hub.login_delay = 0
        self.httpd = serve(self.hub)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.c = Client(f"http://127.0.0.1:{self.httpd.server_address[1]}")

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.fake.stop()
        self.tmp.cleanup()

    def via_proxy(self, ip="203.0.113.7", **extra):
        return {"Host": self.NAME, "X-Forwarded-For": ip, "X-Forwarded-Proto": "https", "X-Panel": "1",
                "Origin": f"https://{self.NAME}", **extra}

    def login(self, pw="a long operator password", ip="203.0.113.7", public=True):
        h = self.via_proxy(ip) if public else {"X-Panel": "1"}
        return self.c.call("POST", "/api/login", {"user": "operator", "password": pw}, headers=h)

    def test_public_name_only_through_the_proxy(self):
        ok = self.via_proxy()
        self.assertEqual(self.c.call("GET", "/api/me", headers=ok)[0], 200)
        for missing in ("X-Forwarded-For", "X-Forwarded-Proto"):
            h = {k: v for k, v in ok.items() if k != missing}
            self.assertEqual(self.c.call("GET", "/api/me", headers=h)[0], 421, missing)
        self.assertEqual(self.c.call("GET", "/api/me", headers={**ok, "X-Forwarded-Proto": "http"})[0], 421)
        for host in ("evil.example", "203.0.113.1", "panel.example.org.evil.example"):
            self.assertEqual(self.c.call("GET", "/api/me", headers={**ok, "Host": host})[0], 421, host)
        # A localhost request that went through a proxy isn't from an SSH tunnel.
        self.assertEqual(self.c.call("GET", "/api/me", headers={"Host": "localhost", "X-Forwarded-For": "1.2.3.4"})[0], 421)
        self.assertEqual(self.c.call("GET", "/api/me", headers={"Host": "localhost:8090"})[0], 200)

    def test_public_sign_in_cookie_and_origin(self):
        status, headers, _ = self.c.call("POST", "/api/login", {"user": "operator", "password": "a long operator password"},
                                         headers=self.via_proxy(), raw=True)
        self.assertEqual(status, 200)
        self.assertIn("Secure", headers["Set-Cookie"])
        self.assertIn("max-age", headers["Strict-Transport-Security"])
        for bad in ("http://localhost:8090", "http://panel.example.org", "https://evil.example"):
            self.assertEqual(self.c.call("POST", "/api/s/alpha/signup/lock", {"locked": True},
                                         headers=self.via_proxy(Origin=bad))[0], 403, bad)
        self.assertEqual(self.c.call("POST", "/api/s/alpha/signup/lock", {"locked": True}, headers=self.via_proxy())[0], 200)
        acts = [(i["action"], i["detail"]) for i in self.hub.panels["alpha"].store.activity(20, 0)]
        self.assertIn(("Signed in from the internet", "203.0.113.7"), acts)
        # Through the tunnel: no Secure flag needed, no HSTS.
        status, headers, _ = self.c.call("POST", "/api/login", {"user": "operator", "password": "a long operator password"},
                                         headers={"X-Panel": "1"}, raw=True)
        self.assertNotIn("Secure", headers["Set-Cookie"])
        self.assertIsNone(headers.get("Strict-Transport-Security"))

    def test_address_locked_after_five_tries(self):
        for _ in range(5):
            self.assertEqual(self.login(pw="wrong")[0], 401)
        status, r = self.login()   # even the right password, from that address
        self.assertEqual(status, 429)
        self.assertIn("Try again", r["error"])
        self.assertEqual(self.login(ip="198.51.100.9")[0], 200)   # another address is fine
        acts = [(i["action"], i["target"]) for i in self.hub.panels["alpha"].store.activity(20, 0)]
        self.assertIn(("Sign-in locked for an address", "203.0.113.7"), acts)

    def test_right_password_gives_the_try_back(self):
        for _ in range(3):
            self.assertEqual(self.login()[0], 200)
            self.assertEqual(self.login(pw="wrong")[0], 401)
        self.assertEqual(self.login()[0], 200)   # 3 wrong, 4 right: not locked

    def test_ipv6_counts_by_64(self):
        for i in range(5):
            self.assertEqual(self.login(pw="wrong", ip=f"2001:db8:1:2::{i + 1}")[0], 401)
        self.assertEqual(self.login(ip="2001:db8:1:2:ffff::1")[0], 429)
        self.assertEqual(self.login(ip="2001:db8:1:3::1")[0], 200)

    def test_many_addresses_pause_internet_sign_in_but_not_the_tunnel(self):
        for i in range(20):
            self.assertEqual(self.login(pw="wrong", ip=f"192.0.2.{i + 1}")[0], 401)
        status, r = self.login(ip="198.51.100.9")
        self.assertEqual(status, 429)
        self.assertIn("SSH tunnel", r["error"])
        self.assertEqual(self.login(public=False)[0], 200)
        self.assertIn("Internet sign-in paused", [i["action"] for i in self.hub.panels["alpha"].store.activity(50, 0)])

    def test_guard_expires(self):
        from panel.guard import LoginGuard, Locked
        t = [1000.0]
        g = LoginGuard(clock=lambda: t[0])
        for _ in range(5):
            g.done(g.begin("192.0.2.1", "op", True), "op", True, ok=False)
        with self.assertRaises(Locked):
            g.begin("192.0.2.1", "op", True)
        t[0] += 15 * 60 + 1
        g.begin("192.0.2.1", "op", True)   # free again


class CertsTest(unittest.TestCase):
    """panel/certs.py: checking certificates the way a phone does, and saying what's wrong in plain words."""

    def test_names(self):
        from panel import certs
        names = certs.node_names([{"id": "a", "server_name": "A.example.org"}, {"id": "b", "server_name": "203.0.113.5"}],
                                 "203.0.113.5", "panel.example.org")
        self.assertEqual([n["name"] for n in names], ["a.example.org", "203.0.113.5", "panel.example.org"])
        self.assertEqual(names[1]["what"], "Matrix server b, calls")
        self.assertEqual(certs.split_name("203.0.113.5:8449"), ("203.0.113.5", 8449))
        self.assertEqual(certs.split_name("chat.example.org"), ("chat.example.org", None))

    def test_classify(self):
        from panel import certs
        dns_ok = {"needed": True, "addresses": ["203.0.113.5"]}
        ok = {"verified": True, "days_left": 60, "lifetime_days": 90}
        self.assertEqual(certs.classify(ok, dns_ok, None)[0], "ok")
        self.assertEqual(certs.classify({**ok, "days_left": 10}, dns_ok, None)[0], "warn")
        # A six-day certificate (an IP address) with 3 days left is normal; with 1 it isn't.
        short = {"verified": True, "days_left": 3, "lifetime_days": 6.9}
        self.assertEqual(certs.classify(short, {"needed": False}, None)[0], "ok")
        self.assertEqual(certs.classify({**short, "days_left": 1}, {"needed": False}, None)[0], "warn")
        level, text = certs.classify({"verified": False, "code": 19, "issuer_cn": "Caddy Local Authority - ECC Intermediate"}, dns_ok, None)
        self.assertEqual(level, "bad")
        self.assertIn("stand-in", text)
        self.assertIn("expired", certs.classify({"verified": False, "code": 10}, dns_ok, None)[1])
        _, text = certs.classify({"verified": False, "code": 62}, {"needed": True, "addresses": [], "problem": "no DNS record: x"}, None)
        self.assertIn("no DNS record", text)
        _, text = certs.classify({"verified": False, "code": 62}, dns_ok, {"state": "failed", "error": "urn:ietf:params:acme:error:rateLimited: too many"})
        self.assertIn("weekly limit", text)
        self.assertIn("proxy", certs.acme_hint("urn:ietf:params:acme:error:unauthorized: Invalid response from http://x/.well-known/acme-challenge/y: 404"))
        self.assertIn("CAA", certs.acme_hint("urn:ietf:params:acme:error:caa: CAA record for x prevents issuance"))

    def test_dns(self):
        from panel import certs
        self.assertEqual(certs.dns_check("203.0.113.5:8449", "203.0.113.5"), {"needed": False})
        self.assertIn("problem", certs.dns_check("no-such-name.invalid", "203.0.113.5"))
        r = certs.dns_check("localhost", "203.0.113.5")
        self.assertIn("somewhere else", r.get("problem", ""))

    def test_probe_real_tls(self):
        import shutil
        import socket
        import ssl
        import subprocess
        from panel import certs
        if not shutil.which("openssl"):
            self.skipTest("no openssl")
        with tempfile.TemporaryDirectory() as d:
            key, crt = os.path.join(d, "k.pem"), os.path.join(d, "c.pem")
            subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                            "-nodes", "-keyout", key, "-out", crt, "-days", "30", "-subj", "/CN=Caddy Local Authority - ECC Intermediate",
                            "-addext", "subjectAltName=DNS:chat.example.org"], check=True, capture_output=True)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(crt, key)
            srv = socket.socket()
            srv.bind(("127.0.0.1", 0))
            srv.listen(4)
            port = srv.getsockname()[1]

            def serve():
                for _ in range(2):
                    try:
                        conn, _ = srv.accept()
                        with ctx.wrap_socket(conn, server_side=True) as t:
                            t.recv(1)
                    except (OSError, ssl.SSLError):
                        pass
            th = threading.Thread(target=serve, daemon=True)
            th.start()
            p = certs.probe(f"chat.example.org:{port}")
            th.join(5)
            srv.close()
        self.assertFalse(p["verified"])
        self.assertIn(p["code"], (18, 19, 20, 21))
        self.assertEqual(p["names"], ["chat.example.org"])
        self.assertIn(round(p["lifetime_days"]), (30, 31))
        self.assertEqual(certs.classify(p, {"needed": True, "addresses": ["127.0.0.1"]}, None)[0], "bad")
        closed = socket.socket()
        closed.bind(("127.0.0.1", 0))
        cport = closed.getsockname()[1]
        closed.close()
        self.assertIn("couldn't connect", certs.probe(f"chat.example.org:{cport}")["error"])


class MxCertsTest(unittest.TestCase):
    """server/mx.py reading Caddy's log for certificates it couldn't get."""

    def test_events(self):
        import importlib.util
        from unittest import mock
        spec = importlib.util.spec_from_file_location("mx", Path(__file__).resolve().parents[1] / "server" / "mx.py")
        mx = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mx)
        lines = [
            'caddy starting',
            json.dumps({"level": "error", "ts": 100.0, "logger": "tls.obtain", "msg": "could not get certificate from issuer",
                        "identifier": "a.example.org", "error": "HTTP 400 urn:ietf:params:acme:error:connection - Timeout"}),
            json.dumps({"level": "error", "ts": 101.0, "logger": "tls.obtain", "msg": "will retry",
                        "error": "[b.example.org] Obtain: DNS problem: NXDOMAIN", "attempt": 1}),
            json.dumps({"level": "info", "ts": 90.0, "logger": "tls.obtain", "msg": "certificate obtained successfully", "identifier": "b.example.org"}),
            json.dumps({"level": "info", "ts": 200.0, "logger": "tls.obtain", "msg": "certificate obtained successfully", "identifier": "a.example.org"}),
            json.dumps({"level": "info", "ts": 50.0, "logger": "tls.obtain", "msg": "obtaining certificate", "identifier": "c.example.org"}),
            json.dumps({"level": "info", "ts": 50.0, "logger": "http.log", "msg": "x", "identifier": "d.example.org"}),
        ]
        done = mock.Mock(stdout="\n".join(lines) + "\n", returncode=0)
        with mock.patch.object(mx.subprocess, "run", return_value=done):
            ev = mx.caddy_cert_events()
        self.assertEqual(ev["a.example.org"]["state"], "obtained")
        self.assertEqual(ev["b.example.org"]["state"], "failed")
        self.assertIn("NXDOMAIN", ev["b.example.org"]["error"])
        self.assertNotIn("c.example.org", ev)
        self.assertNotIn("d.example.org", ev)
