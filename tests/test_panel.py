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

from panel.calls import make_jwt  # noqa: E402
from panel.config import Config  # noqa: E402
from panel.qr import QrCode  # noqa: E402
from panel.store import Store  # noqa: E402
from panel.web import Panel, serve  # noqa: E402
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
        self.assertIn("Server signing keys", names)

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
        self.assertEqual(json.loads(unb64(body)), {"iss": "APIkey", "sub": "matrix-panel", "nbf": 1_700_000_000, "exp": 1_700_000_060,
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
        self.assertEqual(self.lk.last_claims["sub"], "matrix-panel")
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
