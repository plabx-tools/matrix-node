"""The panel's web server: sign-in, the JSON API the page uses, and the page itself."""
import json
import mimetypes
import os
import re
import secrets
import shutil
import threading
import time
import urllib.parse
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import certs, create, discover, opauth
from .guard import Locked, LoginGuard
from .calls import CallMonitor
from .checks import DAY_MS, Checks, ms, version_tuple
from .config import Config, load_servers, make_config
from .federation import MAX_SERVERS, NOTE_LEN, FederationFiles, allowed_list, clean_name
from .qr import qr_svg
from .serverstore import (FIELDS, ID_RE, MAX_ADDED, RESERVED_IDS, FormError, ServerStore, StoreError, clean_entry,
                          clean_secret, delete_db, delete_file)
from .store import Store, now_ms
from .synapse import Synapse, SynapseError, q

STATIC = Path(__file__).parent / "static"
COOKIE = "panel_sid"
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "font-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
# Actions that would break the account the panel works with (yours, or the server's admin key) if done to it.
GUARDED = ("unadmin", "lock", "suspend", "deactivate", "remove", "reset_password", "delete_device")
# The names the panel answers to: localhost (an SSH tunnel) and, if set, its public name (through Caddy on this
# machine). Anything else (the server's IP, or a website that points its own name at 127.0.0.1 to reach your tunnel:
# DNS rebinding) is refused.
LOCAL_HOST = re.compile(r"^(localhost|127\.0\.0\.1|\[::1\])(:\d{1,5})?$", re.IGNORECASE)
LOOPBACK_BINDS = ("127.0.0.1", "localhost", "::1")
USER_ID = re.compile(r"^@[a-z0-9._=\-/+]+:[A-Za-z0-9.\-]+(:\d+)?$")
LOCALPART = re.compile(r"^[a-z0-9._=\-/+]{1,64}$")


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class Sessions:
    """Sign-ins, kept in memory. The Synapse token never reaches the browser. An operator sign-in (the panel's own
    account) has no token and no home: it works on every server through that server's admin key."""

    def __init__(self, hours: int):
        self.max_age = hours * 3600
        self.idle = 3600
        self.items: dict[str, dict] = {}
        self.lock = threading.Lock()

    def create(self, user_id: str, token: str | None, home: str | None = "main") -> str:
        """home: the id of the server this admin signed in on (their token works there only)."""
        sid = secrets.token_urlsafe(32)
        with self.lock:
            self.items[sid] = {"user_id": user_id, "token": token, "home": home, "created": time.time(), "last": time.time()}
        return sid

    def get(self, sid: str | None) -> dict | None:
        if not sid:
            return None
        with self.lock:
            s = self.items.get(sid)
            if not s:
                return None
            t = time.time()
            if t - s["created"] > self.max_age or t - s["last"] > self.idle:
                del self.items[sid]
                return None
            s["last"] = t
            return s

    def drop(self, sid: str) -> dict | None:
        with self.lock:
            return self.items.pop(sid, None)

    def drop_user(self, user_id: str, keep: str | None = None) -> int:
        """Signs user_id out everywhere but the session keep. How many it ended."""
        with self.lock:
            gone = [sid for sid, s in self.items.items() if s["user_id"] == user_id and sid != keep]
            for sid in gone:
                del self.items[sid]
        return len(gone)

    def any_token(self, home: str | None = None) -> str | None:
        """The newest signed-in admin token, for one server (home) or any."""
        with self.lock:
            live = sorted((s for s in self.items.values() if s.get("token") and (home is None or s.get("home") == home)),
                          key=lambda s: s["last"], reverse=True)
        return live[0]["token"] if live else None


class Panel:
    def __init__(self, cfg: Config, store: Store, background_token: str | None = None,
                 sessions: Sessions | None = None, operators: tuple[str, ...] = ()):
        self.cfg = cfg
        self.store = store
        # Shared by every server when one panel manages several (see Hub).
        self.sessions = sessions or Sessions(cfg.session_hours)
        self.operators = tuple(operators)
        self.background_token = background_token
        self.rtc = CallMonitor(cfg, store)
        self.fed = FederationFiles(cfg.federation_dir, cfg.id)
        # The other servers on this node, by server name (set by Hub.build), so the page can suggest them and say
        # whether they allow this one back.
        self.siblings: dict[str, FederationFiles] = {}
        self.checks = Checks(cfg, store, lambda: self.background_token or self.sessions.any_token(cfg.id), calls=self.rtc)
        # Slow down password guessing: a pause after each failed sign-in (see LoginGuard for the lockout).
        self.login_delay = 1.0  # seconds per recent failure from the same address, up to 5
        # This server's certificate warnings, from the Certificates page's last check (set by Hub._relink).
        self.cert_notices = lambda: []

    def service_user(self) -> str | None:
        """The account behind the panel's admin key for this server (normally @admin:<server>). Asked once."""
        if not self.background_token:
            return None
        if not getattr(self, "_service_user", None):
            try:
                self._service_user = Synapse(self.cfg.synapse_url, self.background_token).get(
                    "/_matrix/client/v3/account/whoami")["user_id"]
            except (SynapseError, KeyError, OSError):
                return f"@admin:{self.cfg.server_name}"  # the usual name; asked again next time
        return self._service_user

    def invite_link(self, token: str) -> str:
        return "peerchat://join?" + urllib.parse.urlencode({"s": self.cfg.server_name, "code": token})

    def user_id(self, raw: str) -> str:
        raw = raw.strip()
        uid = raw if raw.startswith("@") else f"@{raw.lower()}:{self.cfg.server_name}"
        if not USER_ID.match(uid):
            raise ApiError(400, "That isn't a valid user ID.")
        return uid

    # ---------------------------------------------------------------------------------------------------------
    # API. Each handler gets (session, synapse, body, query, *path args) and returns JSON-able data.

    def login(self, body: dict) -> tuple[str, dict]:
        user, password = str(body.get("user", "")).strip(), str(body.get("password", ""))
        if not user or not password:
            raise ApiError(400, "Type your admin username and password.")
        anon = Synapse(self.cfg.synapse_url)
        try:
            r = anon.login(user, password)
        except SynapseError as e:
            if e.errcode == "M_FORBIDDEN":
                raise ApiError(401, "Wrong username or password.")
            raise
        s = Synapse(self.cfg.synapse_url, r["access_token"])
        try:
            admin = s.is_admin(r["user_id"])
        except SynapseError:
            admin = False
        if not admin:
            s.logout()
            raise ApiError(403, "That account isn't a server admin.")
        if self.operators and r["user_id"] not in self.operators:
            s.logout()
            raise ApiError(403, "That account can't use this panel. Sign in with an operator account.")
        self.store.log(r["user_id"], "Signed in")
        return self.sessions.create(r["user_id"], r["access_token"], self.cfg.id), {"user_id": r["user_id"]}

    def overview(self, sess, s: Synapse, body, query):
        users = s.get("/_synapse/admin/v2/users", limit=1, guests=False).get("total", 0)
        rooms = s.get("/_synapse/admin/v1/rooms", limit=1).get("total_rooms", 0)
        invites = s.get("/_synapse/admin/v1/registration_tokens", valid=True).get("registration_tokens", [])
        snaps = self.store.snapshots(1)
        versions = self.store.get("versions", {})
        unencrypted = self.unencrypted_rooms(s)
        disks = []
        for label, path in (("Media", self.cfg.media_path), ("Database", self.cfg.data_path)):
            if path:
                try:
                    du = shutil.disk_usage(path)
                    disks.append({"label": label, "path": path, "total": du.total, "used": du.used, "free": du.free})
                except OSError as e:
                    disks.append({"label": label, "path": path, "error": str(e)})
        calls, call_notices = None, []
        if self.cfg.calls_enabled:
            now = self.rtc.current() if self.rtc.configured() else {}
            calls = {"configured": self.rtc.configured(), "active": now.get("calls"), "participants": now.get("participants"),
                     "error": now.get("error")}
            call_notices = self.rtc.notices(s)
            if now.get("error") and not any(n["text"].startswith("Calls: Live call numbers") for n in call_notices):
                call_notices.append({"level": "warn", "text": "Calls: can't read live calls: " + now["error"]})
        return {
            "server_name": self.cfg.server_name,
            "synapse": s.get("/_synapse/admin/v1/server_version").get("server_version"),
            "users": users,
            "rooms": rooms,
            "active_week": snaps[-1]["active_week"] if snaps else None,
            "media_bytes": snaps[-1]["media_bytes"] if snaps else None,
            "signup_locked": self.store.signup_locked(),
            "valid_invites": len(invites),
            "disks": disks,
            "unencrypted_rooms": len(unencrypted),
            "notices": self.notices(versions) + ([{
                "level": "warn",
                "text": f"{len(unencrypted)} room(s) aren't end-to-end encrypted: {', '.join(unencrypted[:3])}. "
                        "Set encryption_enabled_by_default_for_room_type: all in homeserver.yaml so new rooms always are, "
                        "and ask the people in these rooms to tap Turn on in PeerChat.",
            }] if unencrypted else []) + self.rule_notices(s) + call_notices + self.cert_notices(),
            "calls": calls,
            "last_daily": self.store.get("last_daily"),
        }

    def rule_notices(self, s: Synapse) -> list[dict]:
        rule = self.signup_rule(s)
        if rule == "open":
            return [{"level": "bad", "text": "Anyone can sign up without an invite. Set enable_registration: true and "
                     "registration_requires_token: true in homeserver.yaml, then restart Synapse."}]
        if rule == "off":
            return [{"level": "warn", "text": "Synapse has sign-up turned off, so invites can't be used. To join by invite, set "
                     "enable_registration: true and registration_requires_token: true in homeserver.yaml."}]
        return []

    @staticmethod
    def unencrypted_rooms(s: Synapse, cap: int = 20000) -> list[str]:
        """Names of rooms without end-to-end encryption. The admin room list pages with next_batch."""
        out, frm, seen = [], 0, 0
        while seen < cap:
            page = s.get("/_synapse/admin/v1/rooms", limit=500, **{"from": frm})
            rooms = page.get("rooms", [])
            seen += len(rooms)
            out += [r.get("name") or r.get("canonical_alias") or r["room_id"] for r in rooms if not r.get("encryption")]
            if page.get("next_batch") is None or not rooms:
                break
            frm = page["next_batch"]
        return out

    def notices(self, versions: dict) -> list[dict]:
        out = []
        if not self.background_token:
            out.append({"level": "info", "text": "Background checks run only while an admin is signed in. Set PANEL_ADMIN_TOKEN_FILE to run them all the time."})
        for a in versions.get("advisories", []):
            if a.get("affects_us"):
                out.append({"level": "bad", "text": f"Security update for Synapse: {a['summary']} (fixed in {a['patched']})."})
        ours, latest = version_tuple(versions.get("synapse")), version_tuple(versions.get("latest_synapse"))
        if ours and latest and ours < latest:
            out.append({"level": "warn", "text": f"Synapse {versions['latest_synapse']} is out. This server runs {versions['synapse'].split(' ')[0]}."})
        stale = [d for d, r in self.store.destinations().items() if r.get("reachable") == 0]
        if stale:
            out.append({"level": "warn", "text": f"{len(stale)} federated server(s) unreachable at the last check: {', '.join(stale[:3])}."})
        err = self.store.get("last_error")
        if err and now_ms() - err["ts"] < DAY_MS:
            out.append({"level": "warn", "text": "Background check problem: " + err["text"]})
        return out

    # ---- sign-up ----

    def signup_rule(self, s: Synapse) -> str:
        """Cached for 10 minutes: Synapse rate-limits registration attempts."""
        cached = getattr(self, "_rule", None)
        if cached and now_ms() - cached[0] < 600_000:
            return cached[1]
        rule = s.signup_rule()
        self._rule = (now_ms(), rule)
        return rule

    def signup(self, sess, s, body, query):
        tokens = s.get("/_synapse/admin/v1/registration_tokens").get("registration_tokens", [])
        notes = self.store.invite_notes()
        used_by = {}
        for uid, row in self.store.invite_uses().items():
            if row["token"]:
                used_by.setdefault(row["token"], []).append(uid)
        t = now_ms()
        out = []
        for tok in tokens:
            n = notes.get(tok["token"], {})
            used_up = tok.get("uses_allowed") is not None and tok.get("completed", 0) >= tok["uses_allowed"]
            expired = tok.get("expiry_time") is not None and tok["expiry_time"] < t
            out.append({**tok, "note": n.get("note"), "made_by": n.get("admin"), "made_at": n.get("ts"),
                        "used_by": sorted(used_by.get(tok["token"], [])),
                        "state": "used" if used_up else "expired" if expired else "valid", "link": self.invite_link(tok["token"])})
        out.sort(key=lambda x: (x["state"] != "valid", -(x.get("made_at") or 0)))
        return {"locked": self.store.signup_locked(), "auto_relock": self.store.auto_relock(),
                "rule": self.signup_rule(s), "invites": out}

    def set_lock(self, sess, s, body, query):
        locked = bool(body.get("locked"))
        self.store.set("signup_locked", locked)
        self.store.log(sess["user_id"], "Locked sign-up" if locked else "Opened sign-up")
        removed = self.checks.enforce_lock() if locked else 0
        return {"locked": locked, "removed": removed}

    def signup_settings(self, sess, s, body, query):
        on = bool(body.get("auto_relock"))
        self.store.set("auto_relock", on)
        self.store.log(sess["user_id"], "Turned on locking sign-up again after the last invite" if on else "Turned off locking sign-up again after the last invite")
        return {"auto_relock": on}

    def new_invite(self, sess, s, body, query):
        if self.store.signup_locked():
            raise ApiError(409, "Sign-up is locked. Open it first.")
        uses = int(body.get("uses") or 1)
        days = int(body.get("days") or 7)
        if not (1 <= uses <= 500 and 1 <= days <= 365):
            raise ApiError(400, "Uses must be 1–500 and days 1–365.")
        note = str(body.get("note") or "").strip()[:120] or None
        tok = s.post("/_synapse/admin/v1/registration_tokens/new", {"uses_allowed": uses, "expiry_time": now_ms() + days * DAY_MS, "length": 16})
        self.store.add_invite(tok["token"], sess["user_id"], note)
        self.store.log(sess["user_id"], "Made an invite", tok["token"][:4] + "…", f"{uses} use(s), {days} days" + (f", for {note}" if note else ""))
        link = self.invite_link(tok["token"])
        return {**tok, "link": link, "svg": qr_svg(link)}

    def cancel_invite(self, sess, s, body, query, token):
        s.delete(f"/_synapse/admin/v1/registration_tokens/{q(token)}")
        self.store.log(sess["user_id"], "Cancelled an invite", token[:4] + "…")
        return {}

    def invite_qr(self, sess, s, body, query, token):
        return {"svg": qr_svg(self.invite_link(token)), "link": self.invite_link(token)}

    # ---- users ----

    def users(self, sess, s, body, query):
        params = {"limit": 50, "from": query.get("from", "0"), "guests": False,
                  "order_by": query.get("order", "name"), "dir": query.get("dir", "f")}
        if query.get("search"):
            params["name"] = query["search"]
        if query.get("show") == "deactivated":
            params["deactivated"] = True
        if query.get("show") == "locked":
            params["locked"] = True
        r = s.get("/_synapse/admin/v2/users", **params)
        users = r.get("users", [])
        if query.get("show") == "deactivated":
            users = [u for u in users if u.get("deactivated")]
        if query.get("show") == "locked":
            users = [u for u in users if u.get("locked")]
        for u in users:
            u["creation_ts"] = ms(u.get("creation_ts"))
        return {"users": users, "total": r.get("total"), "next": r.get("next_token")}

    def user(self, sess, s, body, query, uid):
        uid = self.user_id(uid)
        u = s.get(f"/_synapse/admin/v2/users/{q(uid)}")
        u["creation_ts"] = ms(u.get("creation_ts"))
        u["devices"] = s.get(f"/_synapse/admin/v2/users/{q(uid)}/devices").get("devices", [])
        u["joined_rooms"] = s.get(f"/_synapse/admin/v1/users/{q(uid)}/joined_rooms").get("total", 0)
        media = s.get("/_synapse/admin/v1/statistics/users/media", search_term=uid, limit=5).get("users", [])
        mine = next((m for m in media if m.get("user_id") == uid), {})
        u["media_count"], u["media_bytes"] = mine.get("media_count", 0), mine.get("media_length", 0)
        u.pop("threepids", None)
        u.pop("external_ids", None)
        u["is_me"] = uid == sess["user_id"]
        u["panel_account"] = uid == self.service_user()
        u["removing"] = uid in self.store.get("removals", {})
        use = self.store.invite_uses().get(uid)
        if use:
            note = self.store.invite_notes().get(use["token"] or "", {}).get("note")
            u["joined_with"] = {"invite": use["token"][:4] + "…", "note": note} if use["token"] else {"by_hand": True}
        return u

    def user_action(self, sess, s, body, query, uid):
        uid = self.user_id(uid)
        action = body.get("action")
        me = sess["user_id"]
        if uid == me and action in GUARDED:
            raise ApiError(400, "You can't do that to your own account.")
        if action in GUARDED and uid == self.service_user():
            raise ApiError(400, "The panel manages this server with this account, so it can't be changed here. "
                                "Changing it would stop the panel's admin key from working.")
        base = f"/_synapse/admin/v2/users/{q(uid)}"
        result = {}
        if action in ("admin", "unadmin"):
            s.put(f"/_synapse/admin/v1/users/{q(uid)}/admin", {"admin": action == "admin"})
            what = "Made admin" if action == "admin" else "Removed admin"
        elif action in ("lock", "unlock"):
            s.put(base, {"locked": action == "lock"})
            what = "Locked account" if action == "lock" else "Unlocked account"
        elif action in ("suspend", "unsuspend"):
            s.put(f"/_synapse/admin/v1/suspend/{q(uid)}", {"suspend": action == "suspend"})
            what = "Suspended account" if action == "suspend" else "Unsuspended account"
        elif action == "deactivate":
            if body.get("confirm") != uid:
                raise ApiError(400, "Type the full user ID to confirm.")
            s.post(f"/_synapse/admin/v1/deactivate/{q(uid)}", {"erase": True})
            what = "Deactivated account"
        elif action == "remove":
            if body.get("confirm") != uid:
                raise ApiError(400, "Type the full user ID to confirm.")
            return self.remove_user(sess, s, uid, bool(body.get("delete_messages")), bool(body.get("delete_files")))
        elif action == "reset_password":
            password = secrets.token_urlsafe(12)
            s.post(f"/_synapse/admin/v1/reset_password/{q(uid)}", {"new_password": password, "logout_devices": True})
            result["password"] = password
            what = "Reset password"
        elif action == "delete_device":
            device = str(body.get("device_id", ""))
            s.delete(f"{base}/devices/{q(device)}")
            what = f"Removed device {device}"
        else:
            raise ApiError(400, "Unknown action.")
        self.store.log(me, what, uid)
        return result

    def remove_user(self, sess, s: Synapse, uid: str, delete_messages: bool, delete_files: bool) -> dict:
        """Removes someone for good: locked straight away (signed out everywhere), then their messages and files deleted
        if asked, then deactivated and erased. Their username can never be used again."""
        me = sess["user_id"]
        redact_id = None
        if delete_messages:
            try:  # must start while they're still in their rooms; Synapse 1.116 or newer
                redact_id = s.post(f"/_synapse/admin/v1/user/{q(uid)}/redact", {"rooms": [], "reason": "Removed by a server admin"}).get("redact_id")
            except SynapseError as e:
                if e.status in (400, 404) and e.errcode in ("M_UNRECOGNIZED", ""):
                    raise ApiError(409, "This Synapse can't delete someone's messages (it needs 1.116 or newer). "
                                        "Untick “Delete their messages” to remove the account anyway.")
                raise
        s.put(f"/_synapse/admin/v2/users/{q(uid)}", {"locked": True})
        files = 0
        if delete_files:
            for _ in range(200):  # 100 at a time
                r = s.delete(f"/_synapse/admin/v1/users/{q(uid)}/media")
                files += r.get("total", 0)
                if not r.get("total"):
                    break
        pending = self.store.get("removals", {})
        pending[uid] = {"ts": now_ms(), "admin": me, "redact_id": redact_id}
        self.store.set("removals", pending)
        self.store.log(me, "Started removing from the network", uid,
                       ", ".join(x for x in ("deleting messages" if delete_messages else "", f"{files} file(s) deleted" if delete_files else "") if x) or None)
        for _ in range(10):  # usually quick; otherwise the background checks finish it
            if uid in self.checks.finish_removals(s):
                return {"removed": True, "files": files}
            time.sleep(0.5)
        return {"removed": False, "files": files}

    def create_user(self, sess, s, body, query):
        local = str(body.get("localpart", "")).strip().lower()
        if not LOCALPART.match(local):
            raise ApiError(400, "Usernames use lower-case letters, numbers, dots, dashes and underscores.")
        uid = f"@{local}:{self.cfg.server_name}"
        try:
            s.get(f"/_synapse/admin/v2/users/{q(uid)}")
            raise ApiError(409, "That username is taken.")
        except SynapseError as e:
            if e.status != 404:
                raise
        password = secrets.token_urlsafe(12)
        s.put(f"/_synapse/admin/v2/users/{q(uid)}", {
            "password": password, "displayname": str(body.get("displayname") or local)[:80], "admin": bool(body.get("admin")),
        })
        self.store.add_invite_use(uid, None)
        self.store.log(sess["user_id"], "Created account", uid, "admin" if body.get("admin") else None)
        return {"user_id": uid, "password": password}

    # ---- rooms ----

    def rooms(self, sess, s, body, query):
        params = {"limit": 50, "from": query.get("from", "0"), "order_by": query.get("order", "joined_members"), "dir": "b"}
        if query.get("search"):
            params["search_term"] = query["search"]
        r = s.get("/_synapse/admin/v1/rooms", **params)
        return {"rooms": r.get("rooms", []), "total": r.get("total_rooms"), "next": r.get("next_token") or r.get("next_batch")}

    def room_action(self, sess, s, body, query, room_id):
        action = body.get("action")
        if action in ("block", "unblock"):
            s.put(f"/_synapse/admin/v1/rooms/{q(room_id)}/block", {"block": action == "block"})
            what = "Blocked room" if action == "block" else "Unblocked room"
            result = {}
        elif action == "delete":
            if body.get("confirm") != "DELETE":
                raise ApiError(400, "Type DELETE to confirm.")
            result = s.delete(f"/_synapse/admin/v2/rooms/{q(room_id)}", {"block": bool(body.get("block")), "purge": True})
            what = "Deleted room" + (" and blocked it" if body.get("block") else "")
        else:
            raise ApiError(400, "Unknown action.")
        self.store.log(sess["user_id"], what, room_id)
        return result

    # ---- reports, announcements, media ----

    def reports(self, sess, s, body, query):
        r = s.get("/_synapse/admin/v1/event_reports", limit=100, **{"from": query.get("from", "0")})
        return {"reports": r.get("event_reports", []), "total": r.get("total"), "next": r.get("next_token")}

    def dismiss_report(self, sess, s, body, query, rid):
        s.delete(f"/_synapse/admin/v1/event_reports/{q(rid)}")
        self.store.log(sess["user_id"], "Dismissed report", rid)
        return {}

    def announce(self, sess, s, body, query):
        text = str(body.get("text", "")).strip()
        if not text:
            raise ApiError(400, "Write the message first.")
        if len(text) > 2000:
            raise ApiError(400, "Keep it under 2,000 characters.")
        to = str(body.get("to", "all"))
        targets = [self.user_id(to)] if to != "all" else [
            u["name"] for u in s.all_pages("/_synapse/admin/v2/users", "users", guests=False, deactivated=False)
            if not u.get("user_type")]
        sent, failed = 0, []
        for uid in targets:
            try:
                s.post("/_synapse/admin/v1/send_server_notice", {"user_id": uid, "content": {"msgtype": "m.text", "body": text}})
                sent += 1
            except SynapseError as e:
                failed.append(f"{uid}: {e}")
                if "not enabled" in str(e).lower() or e.status == 400 and sent == 0:
                    break
        self.store.log(sess["user_id"], "Sent an announcement", "everyone" if to == "all" else to, f"{sent} sent, {len(failed)} failed")
        return {"sent": sent, "failed": failed[:10]}

    def media(self, sess, s, body, query):
        r = s.get("/_synapse/admin/v1/statistics/users/media", order_by="media_length", dir="b", limit=100)
        return {"users": r.get("users", []), "total": r.get("total")}

    def media_action(self, sess, s, body, query):
        action = body.get("action")
        if action == "quarantine_user":
            uid = self.user_id(str(body.get("user_id", "")))
            r = s.post(f"/_synapse/admin/v1/user/{q(uid)}/media/quarantine")
            self.store.log(sess["user_id"], "Quarantined a user's media", uid, f"{r.get('num_quarantined', 0)} files")
            return r
        if action == "delete_old":
            days = int(body.get("days") or 0)
            if days < 30:
                raise ApiError(400, "Only media unused for at least 30 days can be deleted here.")
            size_mb = max(0, int(body.get("size_mb") or 0))
            r = s.post("/_synapse/admin/v1/media/delete", None, before_ts=now_ms() - days * DAY_MS,
                       size_gt=size_mb * 1024 * 1024, keep_profiles=True)
            self.store.log(sess["user_id"], "Deleted old media", None, f"unused {days}+ days, over {size_mb} MB: {r.get('total', 0)} files")
            return {"total": r.get("total", 0)}
        raise ApiError(400, "Unknown action.")

    # ---- tracking, versions, federation, activity ----

    def activity(self, sess, s, body, query):
        return {"items": self.store.activity(200, int(query.get("offset", 0)))}

    def tracking(self, sess, s, body, query):
        return {"snapshots": self.store.snapshots(int(query.get("days", 90)))}

    def versions(self, sess, s, body, query):
        return {"versions": self.store.get("versions", {}), "history": self.store.history(),
                "outside_checks": self.cfg.outside_checks}

    def calls(self, sess, s, body, query):
        """Setup checks, live calls and peaks. Counts and durations only; the LiveKit secret never leaves the panel."""
        checks = self.rtc.run_checks(s)
        live = self.rtc.sample()
        snaps = [x for x in self.store.snapshots(int(query.get("days", 90))) if "calls_peak" in x]
        return {"enabled": self.cfg.calls_enabled, "configured": self.rtc.configured(),
                "livekit_url": self.cfg.livekit_url, "jwt_url_override": self.cfg.rtc_jwt_url,
                "checks": checks, "live": live, "peak_today": self.rtc.peak_today(),
                "snapshots": [{"day": x["day"], "calls_peak": x.get("calls_peak", 0),
                               "call_participants_peak": x.get("call_participants_peak", 0)} for x in snaps]}

    def run_checks(self, sess, s, body, query):
        self.store.log(sess["user_id"], "Ran the daily checks now")
        result = self.checks.daily()
        self.checks.enforce_lock()
        return result

    def federation(self, sess, s, body, query):
        dests = s.all_pages("/_synapse/admin/v1/federation/destinations", "destinations", cap=2000)
        known = self.store.destinations()
        rows = []
        for d in dests:
            k = known.get(d["destination"], {})
            rows.append({**d, "software": k.get("software"), "version": k.get("version"), "reachable": k.get("reachable"),
                         "error": k.get("error"), "first_seen": k.get("first_seen"), "last_checked": k.get("last_checked")})
        wanted, applied = self.fed.wanted(), self.fed.applied()
        pending = bool(wanted["requested_ts"]) and (applied or {}).get("request_ts") != wanted["requested_ts"]
        on = self.fed.is_on(self.cfg.federation_enabled)
        mine = self.cfg.server_name
        siblings = [{"name": n, "allows_us": mine in f.allowed_now()} for n, f in sorted(self.siblings.items())]
        # Rooms anyone on an allowed server could join by their address: public and not "local only".
        open_rooms = []
        if on or wanted["enabled"]:
            try:
                rooms = s.all_pages("/_synapse/admin/v1/rooms", "rooms", cap=1000)
            except SynapseError:
                rooms = []
            open_rooms = [{"room_id": r.get("room_id"), "name": r.get("name") or r.get("canonical_alias") or r.get("room_id"),
                           "members": r.get("joined_local_members")}
                          for r in rooms if r.get("join_rules") == "public" and r.get("federatable") is not False]
        return {"enabled": on, "server_name": mine, "destinations": rows, "selfcheck": self.store.get("selfcheck"),
                "managed": self.fed.managed, "wanted": wanted, "applied": applied, "pending": pending,
                "siblings": siblings, "open_rooms": open_rooms}

    def federation_change(self, sess, s, body, query):
        """Turn federation on or off, or add, allow, block or remove one server. Saved for the node to apply."""
        if not self.fed.managed:
            raise ApiError(409, "This node can't change federation from the panel yet. Run mx.py sync and install-node.sh on it.")
        w = self.fed.wanted()
        servers = [x for x in w["servers"] if isinstance(x, dict) and x.get("name")]
        action = body.get("action")
        who = sess["user_id"]
        if action in ("on", "off"):
            w["enabled"] = action == "on"
            self.store.log(who, "Turned federation on" if w["enabled"] else "Turned federation off",
                           None, ", ".join(allowed_list(servers)) or "no servers allowed")
        else:
            try:
                name = clean_name(body.get("name", ""))
            except ValueError as e:
                raise ApiError(400, str(e))
            found = next((x for x in servers if x["name"] == name), None)
            if action == "add":
                if name == self.cfg.server_name:
                    raise ApiError(400, "That's this server.")
                if found:
                    raise ApiError(409, f"{name} is already on the list.")
                if len(servers) >= MAX_SERVERS:
                    raise ApiError(400, f"The list holds at most {MAX_SERVERS} servers.")
                note = str(body.get("note") or "").strip()[:NOTE_LEN] or None
                servers.append({"name": name, "enabled": True, "note": note, "added_by": who, "added_ts": now_ms()})
                self.store.log(who, "Allowed a server to federate", name, note)
            elif not found:
                raise ApiError(404, f"{name} isn't on the list.")
            elif action in ("allow", "block"):
                found["enabled"] = action == "allow"
                self.store.log(who, "Allowed a server to federate" if found["enabled"] else "Stopped federating with a server", name)
            elif action == "remove":
                servers.remove(found)
                self.store.log(who, "Removed a server from the federation list", name)
            else:
                raise ApiError(400, "Unknown action.")
        w["servers"] = sorted(servers, key=lambda x: x["name"])
        try:
            self.fed.save(w, who)
        except OSError as e:
            raise ApiError(500, f"Couldn't save the change: {e.strerror or e}")
        return self.federation(sess, s, {}, {})

    def destination_rooms(self, sess, s, body, query, dest):
        return s.get(f"/_synapse/admin/v1/federation/destinations/{q(dest)}/rooms", limit=100)

    def reset_destination(self, sess, s, body, query, dest):
        s.post(f"/_synapse/admin/v1/federation/destinations/{q(dest)}/reset_connection")
        self.store.log(sess["user_id"], "Retried federation now", dest)
        return {}


# Routes: (method, pattern, handler name). Patterns capture path arguments.
ROUTES = [
    ("GET", r"/api/overview", "overview"),
    ("GET", r"/api/signup", "signup"),
    ("POST", r"/api/signup/lock", "set_lock"),
    ("POST", r"/api/signup/settings", "signup_settings"),
    ("POST", r"/api/invites", "new_invite"),
    ("DELETE", r"/api/invites/([^/]+)", "cancel_invite"),
    ("GET", r"/api/invites/([^/]+)/qr", "invite_qr"),
    ("GET", r"/api/users", "users"),
    ("POST", r"/api/users", "create_user"),
    ("GET", r"/api/users/([^/]+)", "user"),
    ("POST", r"/api/users/([^/]+)/action", "user_action"),
    ("GET", r"/api/rooms", "rooms"),
    ("POST", r"/api/rooms/([^/]+)/action", "room_action"),
    ("GET", r"/api/reports", "reports"),
    ("DELETE", r"/api/reports/([^/]+)", "dismiss_report"),
    ("POST", r"/api/announce", "announce"),
    ("GET", r"/api/media", "media"),
    ("POST", r"/api/media", "media_action"),
    ("GET", r"/api/activity", "activity"),
    ("GET", r"/api/tracking", "tracking"),
    ("GET", r"/api/calls", "calls"),
    ("GET", r"/api/versions", "versions"),
    ("POST", r"/api/checks", "run_checks"),
    ("GET", r"/api/federation", "federation"),
    ("POST", r"/api/federation/change", "federation_change"),
    ("GET", r"/api/federation/([^/]+)/rooms", "destination_rooms"),
    ("POST", r"/api/federation/([^/]+)/reset", "reset_destination"),
]
COMPILED = [(m, re.compile("^" + p + "$"), h) for m, p, h in ROUTES]


class Hub:
    """One panel for several Matrix servers on one node. Each server keeps its own Panel (settings, records, checks);
    the hub shares one sign-in between them and sends each request to the server it names (/api/s/<id>/...)."""

    def __init__(self, panels: list[Panel], bind: str, port: int, session_hours: int, operator_file: str | None = None,
                 public_name: str | None = None, trusted_proxies: tuple[str, ...] = ("127.0.0.1", "::1")):
        # Replaced as a whole (never changed in place) when the operator adds or removes a server, so a request
        # going through the old dict isn't disturbed.
        self.panels = {p.cfg.id: p for p in panels}
        # Adding and removing servers (set by Hub.build): the panel's own list, the servers file's servers (including
        # any removed here), and how to read an admin key. None: the Servers page only lists them.
        self.server_store: ServerStore | None = None
        self.file_cfgs: dict[str, Config] = {}
        self.token_for = lambda c: None
        self.operators: tuple[str, ...] = ()
        self.manage_lock = threading.Lock()
        self.started = False
        # Set: the panel's own operator account signs in (no Matrix account can), and every server is managed with
        # its admin key. Unset: a Matrix server admin signs in, as before.
        self.operator_file = operator_file
        self.login_delay = 1.0
        self.login_lock = threading.Lock()  # one operator password check at a time (scrypt is heavy)
        # Set: the panel also answers at https://<public_name>, through a reverse proxy (Caddy) at one of
        # trusted_proxies, which must set X-Forwarded-For and X-Forwarded-Proto. Sign-in then has a lockout.
        self.public_name = (public_name or "").strip().lower() or None
        self.trusted_proxies = tuple(trusted_proxies)
        self.guard = LoginGuard()
        # The node's public address, calls name and certs folder (the servers file's "node"); see certs.py.
        self.node: dict = {}
        self.servers_file: str | None = None   # re-read when it changes, for servers made while the panel runs
        self._file_seen: tuple | None = None
        self._stopping = threading.Event()
        self._certs: dict | None = None
        self._certs_lock = threading.Lock()
        self.cert_probe, self.cert_dns = certs.probe, certs.dns_check   # replaced in tests
        self.first = panels[0]
        self.bind, self.port, self.session_hours = bind, port, session_hours
        self.sessions = self.first.sessions
        for p in panels:
            p.sessions = self.sessions

    @staticmethod
    def build(cfgs, operators=(), token_for=None, operator_file=None, public_name=None,
              trusted_proxies=("127.0.0.1", "::1"), servers_store: str | None = None) -> "Hub":
        """cfgs: the servers from the servers file (or environment). servers_store: the panel's own folder for
        servers added or removed on the Servers page (see serverstore.py); those changes are applied on top."""
        token_for = token_for or (lambda c: None)
        sessions = Sessions(cfgs[0].session_hours)
        bind, port, hours = cfgs[0].bind, cfgs[0].port, cfgs[0].session_hours
        active = list(cfgs)
        store = ServerStore(servers_store) if servers_store else None
        if store:
            try:
                data = store.read()
            except StoreError as e:
                raise SystemExit(f"{e}. Fix or remove it (it lists the servers added or removed in the panel).")
            ids = {c.id for c in cfgs}
            active = [c for c in cfgs if c.id not in data["removed"]]
            for sid, entry in data["added"].items():
                if sid in ids:
                    print(f"Warning: server {sid} added in the panel has the same id as one in the servers file; "
                          "using the servers file's.", flush=True)
                    continue
                active.append(make_config(store.settings(sid, entry), sid, bind, port, hours, source="panel"))
            if not active:
                print("Warning: every server was removed in the panel; showing the servers file's again.", flush=True)
                active = list(cfgs)
        panels = [Panel(c, Store(c.db_path), background_token=token_for(c), sessions=sessions, operators=operators)
                  for c in active]
        hub = Hub(panels, bind, port, hours, operator_file, public_name, trusted_proxies)
        hub.server_store, hub.token_for, hub.operators = store, token_for, tuple(operators)
        hub.file_cfgs = {c.id: c for c in cfgs}
        hub._relink()
        return hub

    def _relink(self):
        """After the list of servers changes: who is first, and each server's view of the others (federation)."""
        panels = list(self.panels.values())
        self.first = panels[0]
        for p in panels:
            p.siblings = {o.cfg.server_name: o.fed for o in panels if o is not p}
            p.cert_notices = (lambda name: lambda: self.cert_notices(name))(p.cfg.server_name)

    def panel(self, sid: str | None) -> Panel:
        if sid is None:
            return self.first
        p = self.panels.get(sid)
        if not p:
            raise ApiError(404, "No such server.")
        return p

    def operator_login(self, body: dict) -> tuple[str, dict]:
        user, password = str(body.get("user", "")).strip(), str(body.get("password", ""))
        if not user or not password:
            raise ApiError(400, "Type the operator username and password.")
        with self.login_lock:
            ok = opauth.verify(self.operator_file, user, password)
        if not ok:
            raise ApiError(401, "Wrong username or password.")
        for p in self.panels.values():
            p.store.log(user, "Signed in (operator)")
        return self.sessions.create(user, None, None), {"user_id": user}

    def guarded_login(self, body: dict, ip: str, public: bool, login, delay: float, log_ok: bool = True) -> tuple[str, dict]:
        """Runs login(body) inside the lockout. A wrong password waits a little longer each time from the same
        address; too many lock the address out, and (from the internet) too many for one account pause it."""
        user, password = str(body.get("user", "")).strip(), str(body.get("password", ""))
        if not user or not password:
            return login(body)   # asks for both; no password checked, so no attempt counted
        try:
            ticket = self.guard.begin(ip, user, public)
        except Locked as e:
            if e.new:
                self._log_all("Sign-in locked for an address", ip, "too many wrong passwords; 15 minutes")
            raise ApiError(429, (f"Signing in to this account from the internet is paused for {e.minutes} min after "
                                 "many wrong passwords. You can still sign in through an SSH tunnel.") if e.account
                           else f"Too many sign-in attempts. Try again in {e.minutes} min.")
        try:
            result = login(body)
        except ApiError as e:
            wrong = e.status == 401
            if wrong and self.guard.done(ticket, user, public, ok=False):
                self._log_all("Internet sign-in paused", user, "20 wrong passwords in an hour; 1 hour")
            if wrong:
                time.sleep(min(5.0, self.guard.failures(ip) * delay))
            else:
                self.guard.done(ticket, user, public, ok=True)   # not a wrong password (e.g. not an admin)
            raise
        except Exception:
            self.guard.done(ticket, user, public, ok=True)       # Synapse down etc.: no password was judged
            raise
        self.guard.done(ticket, user, public, ok=True)
        if public and log_ok:
            self._log_all("Signed in from the internet", user, ip)
        return result

    def change_password(self, sess: dict, sid: str, body: dict, ip: str, public: bool) -> dict:
        """The signed-in operator picks a new password. The current one is asked for again (and counts in the lockout,
        so a stolen session can't guess it), the file is rewritten, and every other session is signed out."""
        if not self.operator_file or sess.get("token"):
            raise ApiError(400, "Only the panel's operator account has a password here. Change a Matrix password in a Matrix app.")
        current, new = str(body.get("current", "")), str(body.get("new", ""))
        if not current:
            raise ApiError(400, "Type your current password.")
        if new != str(body.get("repeat", "")):
            raise ApiError(400, "The two new passwords differ.")
        problem = opauth.password_problem(new)
        if problem:
            raise ApiError(400, problem)
        if new == current:
            raise ApiError(400, "That's the password you have now.")
        user = sess["user_id"]
        try:
            self.guarded_login({"user": user, "password": current}, ip, public, self._check_operator, self.login_delay,
                               log_ok=False)
        except ApiError as e:
            if e.status == 401:   # 401 would sign the page out; this is only a wrong current password
                raise ApiError(403, "Your current password is wrong.")
            raise
        with self.login_lock:
            entry = opauth.read_file(self.operator_file)
            if not entry or entry[0] != user:
                raise ApiError(409, "The operator account changed on the server. Sign in again.")
            try:
                opauth.write_file(self.operator_file, user, new)
            except OSError:
                raise ApiError(503, "The panel can't save a new password here (its operator file is read-only). "
                                    "Use mx.py operator set on the server.")
        ended = self.sessions.drop_user(user, keep=sid)
        self._log_all("Changed the operator password", user, f"from {ip}" + (f"; signed out {ended} other session(s)" if ended else ""))
        return {"signed_out": ended}

    def _check_operator(self, body: dict):
        with self.login_lock:
            ok = opauth.verify(self.operator_file, body["user"], body["password"])
        if not ok:
            raise ApiError(401, "Wrong password.")
        return None

    def _log_all(self, action: str, target: str | None, detail: str | None):
        for p in self.panels.values():
            p.store.log("panel", action, target, detail)

    def servers(self) -> list[dict]:
        return [{"id": p.cfg.id, "server_name": p.cfg.server_name} for p in self.panels.values()]

    def token(self, p: Panel, sess: dict) -> str:
        """The admin's own token on the server they signed in on; the panel's admin key for the others (and for every
        server when the operator signed in)."""
        if sess.get("token") and sess.get("home", self.first.cfg.id) == p.cfg.id:
            return sess["token"]
        if p.background_token:
            return p.background_token
        raise ApiError(503, f"The panel has no admin key for {p.cfg.server_name}. Set its admin_token_file.")

    def summary(self, sess: dict) -> dict:
        """One line per server for the All servers page."""
        rows = []
        for p in self.panels.values():
            row = {"id": p.cfg.id, "server_name": p.cfg.server_name, "signup_locked": p.store.signup_locked()}
            try:
                s = Synapse(p.cfg.synapse_url, self.token(p, sess))
                row["users"] = s.get("/_synapse/admin/v2/users", limit=1, guests=False).get("total", 0)
                row["rooms"] = s.get("/_synapse/admin/v1/rooms", limit=1).get("total_rooms", 0)
                row["valid_invites"] = len(s.get("/_synapse/admin/v1/registration_tokens", valid=True).get("registration_tokens", []))
                row["rule"] = p.signup_rule(s)
                row["synapse"] = s.get("/_synapse/admin/v1/server_version").get("server_version")
                row["ok"] = True
            except (ApiError, SynapseError, OSError) as e:
                row["ok"], row["error"] = False, str(e)
            err = p.store.get("last_error")
            if err and now_ms() - err["ts"] < DAY_MS:
                row["check_problem"] = err["text"]
            rows.append(row)
        return {"servers": rows}

    # ---- adding and removing servers (the Servers page; the operator only) ----

    # ---- Certificates (certs.py) ----
    CERTS_FRESH_S = 6 * 3600   # the Overview's warnings use a check at most this old (the page checks each time)

    def cert_names(self) -> list[dict]:
        return certs.node_names([{"id": p.cfg.id, "server_name": p.cfg.server_name} for p in self.panels.values()],
                                self.node.get("rtc_host"), self.public_name)

    def certs_report(self) -> dict:
        with self._certs_lock:
            rep = certs.report(self.cert_names(), self.node.get("public_ip"), self.node.get("certs_dir"),
                               probe_fn=self.cert_probe, dns_fn=self.cert_dns)
            rep["can_act"] = bool(self.node.get("certs_dir"))
            self._certs = rep
            return rep

    def cert_notices(self, server_name: str) -> list[dict]:
        """The last check's warnings for this server and for the names every server shares (calls, the panel).
        An old or missing check: a new one starts in the background, for next time."""
        rep = self._certs
        if not rep or time.time() * 1000 - rep["checked_ts"] > self.CERTS_FRESH_S * 1000:
            if not self._certs_lock.locked():
                threading.Thread(target=self._certs_quietly, daemon=True).start()
            if not rep:
                return []
        mine = {"names": [r for r in rep["names"] if r["name"] == server_name or not r["what"].startswith("Matrix server")]}
        return certs.notices(mine)

    def _certs_quietly(self):
        try:
            self.certs_report()
        except Exception:
            pass

    def certs(self, sess: dict) -> dict:
        rep = self.certs_report()
        return {**rep, "act_problem": self.certs_problem(sess)}

    def certs_problem(self, sess: dict) -> str | None:
        if not self.node.get("certs_dir"):
            return "This panel isn't running on a node set up by mx.py, so it can only check certificates."
        if self.operator_file and sess.get("token"):
            return "Only the panel's operator account can retry certificates."
        return None

    def certs_action(self, sess: dict, body: dict) -> dict:
        problem = self.certs_problem(sess)
        if problem:
            raise ApiError(403, problem)
        if body.get("action") != "retry":
            raise ApiError(400, "Unknown action.")
        try:
            certs.write_request(self.node["certs_dir"], "retry", sess["user_id"])
        except OSError:
            raise ApiError(503, "The panel can't write its certs/requests folder. Run mx.py sync on the server.")
        for p in self.panels.values():
            p.store.log(sess["user_id"], "Certificates: retry asked")
        return {"ok": True}

    def manage_problem(self, sess: dict) -> str | None:
        """Why this session can't add or remove servers, or None."""
        if not self.operator_file or sess.get("token"):
            return "Only the panel's operator account can add or remove servers (set operator_file; see README, Signing in)."
        if not self.server_store:
            return "The panel has no folder of its own for servers (servers_store). See README, Adding and removing servers."
        return None

    def _need_manage(self, sess: dict):
        problem = self.manage_problem(sess)
        if problem:
            raise ApiError(403, problem)
        if not self.server_store.writable():
            raise ApiError(503, f"The panel can't write its servers folder {self.server_store.dir}. "
                                "It must belong to the panel's user (uid 10001).")

    @staticmethod
    def _describe(p: "Panel", many: bool) -> dict:
        c = p.cfg
        return {"id": c.id, "source": c.source, "removable": many, **{k: getattr(c, k) for k in FIELDS},
                "has_key": bool(p.background_token), "has_livekit_secret": bool(c.livekit_secret_file)}

    def manage_list(self, sess: dict) -> dict:
        panels = list(self.panels.values())
        removed = self.server_store.read()["removed"] if self.server_store else []
        return {"can_manage": self.manage_problem(sess) is None, "why_not": self.manage_problem(sess),
                "create": self.create_info(sess),   # set: this panel can make new servers on its own machine
                "folder": str(self.server_store.dir) if self.server_store else None,
                "servers": [self._describe(p, len(panels) > 1) for p in panels],
                "hidden": [{"id": c.id, "server_name": c.server_name} for sid, c in self.file_cfgs.items()
                           if sid in removed and sid not in self.panels]}

    def _check_server(self, url: str, server_name: str, token: str) -> dict:
        """Does this admin key work on that Synapse, for that server name, as a server admin? Raises ApiError(400).
        Never 401: that would sign the page out."""
        s = Synapse(url, token, timeout=10)
        try:
            who = s.get("/_matrix/client/v3/account/whoami").get("user_id", "")
        except SynapseError as e:
            if e.errcode == "PANEL_UNREACHABLE":
                raise ApiError(400, f"Can't reach Synapse at {url}. Check the address (as this panel reaches it).")
            if e.status == 401:
                raise ApiError(400, "That Synapse doesn't accept this admin key (it's wrong, or was signed out).")
            raise ApiError(400, f"Synapse at {url} answered: {e}")
        if not who.endswith(":" + server_name):
            raise ApiError(400, f"That key belongs to {who or 'an unknown account'}, not an account on {server_name}. "
                                "Check the server name and the key.")
        try:
            s.get("/_synapse/admin/v2/users", limit=1)
            version = s.get("/_synapse/admin/v1/server_version").get("server_version")
        except SynapseError as e:
            if e.status in (401, 403):
                raise ApiError(400, f"{who} isn't a server admin on {server_name}, so the panel can't manage it with this key.")
            raise ApiError(400, f"Synapse at {url} answered: {e}")
        return {"user_id": who, "synapse": version}

    def _fill_address(self, entry: dict, sid: str):
        """Finds the Synapse address when the form left it out. Before any key or password is sent anywhere."""
        if entry["synapse_url"]:
            return
        if any(p.cfg.server_name == entry["server_name"] for k, p in self.panels.items() if k != sid):
            raise ApiError(409, f"{entry['server_name']} is already in the panel.")
        try:
            entry["synapse_url"] = discover.find(entry["server_name"])
        except discover.NotFound as e:
            raise ApiError(400, str(e))

    def _key_from_form(self, body: dict, url: str) -> str | None:
        """An admin key from the form: pasted, or made by signing in as a server admin (the password isn't kept)."""
        token = clean_secret(body.get("admin_token"), "admin key")
        user, password = str(body.get("admin_user") or "").strip(), str(body.get("admin_password") or "")
        if token or not (user and password):
            return token
        try:
            r = Synapse(url, timeout=10).login(user, password)
        except SynapseError as e:
            if e.errcode == "PANEL_UNREACHABLE":
                raise ApiError(400, f"Can't reach Synapse at {url}. Check the address (as this panel reaches it).")
            raise ApiError(400, "That Synapse refused the username and password." if e.status in (401, 403)
                           else f"Signing in there failed: {e}")
        return r.get("access_token")

    def _new_panel(self, cfg: Config) -> "Panel":
        return Panel(cfg, Store(cfg.db_path), background_token=self.token_for(cfg), sessions=self.sessions,
                     operators=self.operators)

    def _swap(self, panels: dict):
        self.panels = panels
        self._relink()

    def _log_manage(self, sess: dict, action: str, target: str, detail: str | None = None):
        """In every server's activity log, as the panel-wide change it is."""
        for p in self.panels.values():
            p.store.log(sess["user_id"], action, target, detail)

    def add_server(self, sess: dict, body: dict) -> dict:
        self._need_manage(sess)
        st = self.server_store
        sid = str(body.get("id") or "").strip().lower()
        if not ID_RE.match(sid) or sid in RESERVED_IDS:
            raise ApiError(400, "Give it a short id: lower-case letters, digits and dashes, like delta or chat-2"
                                + (f" ({sid} is used by the panel itself)." if sid in RESERVED_IDS else "."))
        try:
            entry = clean_entry(body)
            secret = clean_secret(body.get("livekit_secret"), "LiveKit secret")
            self._fill_address(entry, sid)
            token = self._key_from_form(body, entry["synapse_url"])
        except FormError as e:
            raise ApiError(400, str(e))
        if not token:
            raise ApiError(400, "Paste an admin access token, or give a server admin's username and password.")
        with self.manage_lock:
            data = st.read()
            if sid in self.panels or sid in self.file_cfgs:
                raise ApiError(409, f"The id {sid} is taken" + (" by a server from the servers file (Show it again instead)."
                                                                if sid in self.file_cfgs else "."))
            if any(p.cfg.server_name == entry["server_name"] for p in self.panels.values()):
                raise ApiError(409, f"{entry['server_name']} is already in the panel.")
            if len(data["added"]) >= MAX_ADDED:
                raise ApiError(400, f"The panel holds at most {MAX_ADDED} added servers.")
            check = None if body.get("skip_check") else self._check_server(entry["synapse_url"], entry["server_name"], token)
            try:
                st.save_secret(st.token_path(sid), token)
                if secret:
                    st.save_secret(st.secret_path(sid), secret)
                delete_db(st.db_path(sid))   # never inherit records left from an earlier server with this id
                data["added"][sid] = entry
                st.write(data)
            except OSError as e:
                raise ApiError(503, f"The panel couldn't save the server: {e.strerror}")
            cfg = make_config(st.settings(sid, entry), sid, self.bind, self.port, self.session_hours, source="panel")
            p = self._new_panel(cfg)
            self._swap({**self.panels, sid: p})
            if self.started:
                p.checks.start()
        self._log_manage(sess, "Added a server to the panel", entry["server_name"],
                         f"id {sid}, Synapse {entry['synapse_url']}" + ("" if check else "; not checked"))
        return {"id": sid, "server_name": entry["server_name"], "checked": check}

    # ---- making a new server on this node (create.py) ----

    def create_info(self, sess: dict) -> dict | None:
        if self.manage_problem(sess) or not create.writable(self.node.get("create_dir")):
            return None
        return {"public_ip": self.node.get("public_ip"), "ip_name": self.node.get("ip_name"), "job": self.create_job()}

    def create_job(self) -> dict | None:
        job = create.job(self.node.get("create_dir"))
        if job and job["state"] == "done":
            self.refresh_file()
            p = self.panels.get(job["id"])
            if not p or p.cfg.server_name != job["server_name"]:
                job.update(state="working", step="Opening it in the panel")
        return job

    def _need_create(self, sess: dict) -> str:
        self._need_manage(sess)
        folder = self.node.get("create_dir")
        if not create.writable(folder):
            raise ApiError(503, "This panel can't make servers on its machine. Run mx.py sync and install-node.sh there.")
        return folder

    def create_server(self, sess: dict, body: dict) -> dict:
        """Asks root for a new Matrix server on this node: {"server_name": a domain} or {"ip": true}."""
        folder = self._need_create(sess)
        with self.manage_lock:
            job = create.job(folder)
            if job and job["state"] in ("waiting", "working"):
                raise ApiError(409, f"{job['server_name']} is still being set up. Wait until it's done.")
            again = job if job and job["state"] == "failed" else None
            if body.get("ip"):
                name = self.node.get("ip_name")
                if not name:
                    raise ApiError(400, "This machine has no IP address free for another server. Use a domain.")
            elif again and body.get("server_name") == again["server_name"]:
                name = again["server_name"]   # also an IP name
            else:
                name = create.clean_domain(body.get("server_name"))
                if not name:
                    raise ApiError(400, "Type a domain name, like chat.example.org.")
            if again and again["server_name"] == name:
                sid = again["id"]             # the same one again: new-group.sh picks up where it stopped
            else:
                if any(c.server_name == name for c in self.file_cfgs.values()) and not any(
                        p.cfg.server_name == name for p in self.panels.values()):
                    raise ApiError(409, f"{name} is already on this machine, but was removed from the panel. "
                                        "Use Show again on the servers page.")
                if name in (self.node.get("taken") or []) or name == self.public_name or any(
                        p.cfg.server_name == name for p in self.panels.values()):
                    raise ApiError(409, f"{name} is already in use here. Use another name.")
                if len(self.node.get("groups") or []) >= (self.node.get("max_groups") or 20):
                    raise ApiError(400, f"This machine holds at most {self.node.get('max_groups') or 20} servers.")
                sid = create.pick_id(name, set(self.panels) | set(self.file_cfgs) | set(self.node.get("groups") or [])
                                     | set(RESERVED_IDS) | create.known_ids(folder))
            try:
                create.write_request(folder, sid, name, sess["user_id"])
            except OSError:
                raise ApiError(503, "The panel can't write its create/requests folder. Run mx.py sync on the server.")
        self._log_manage(sess, "Asked for a new server", name, f"id {sid}, on this machine")
        return {"job": self.create_job()}

    def clear_create(self, sess: dict) -> dict:
        folder = self._need_create(sess)
        with self.manage_lock:
            job = create.job(folder)
            if job and job["state"] in ("waiting", "working"):
                raise ApiError(409, "It's still being set up.")
            create.clear(folder)
        return {"ok": True}

    def refresh_file(self):
        """Picks up servers mx.py sync added to the servers file, without a restart (nobody is signed out).
        Only additions; anything else in the file counts from the next start."""
        if not self.servers_file:
            return
        try:
            st = os.stat(self.servers_file)
            seen = (st.st_mtime_ns, st.st_size)
            if seen == self._file_seen:
                return
            hc = load_servers(self.servers_file)
        except (OSError, ValueError, SystemExit):
            return   # being written right now, or broken: look again next time
        with self.manage_lock:
            removed = self.server_store.read()["removed"] if self.server_store else []
            new = {}
            for c in hc.servers:
                if c.id in self.file_cfgs:
                    continue
                if c.id in self.panels:
                    print(f"Warning: {c.server_name} in the servers file has the id {c.id}, which a server added in "
                          "the panel uses.", flush=True)
                    continue
                self.file_cfgs[c.id] = c
                if c.id not in removed:
                    new[c.id] = self._new_panel(c)
            self.node = hc.node or {}
            if new:
                self._swap({**self.panels, **new})
                if self.started:
                    for p in new.values():
                        p.checks.start()
                print("Now also managing " + ", ".join(p.cfg.server_name for p in new.values()), flush=True)
            self._file_seen = seen

    def _watch_file(self):
        while not self._stopping.wait(5):
            try:
                self.refresh_file()
            except Exception as e:
                print(f"Couldn't re-read {self.servers_file}: {e}", flush=True)

    def edit_server(self, sess: dict, sid: str, body: dict) -> dict:
        self._need_manage(sess)
        st = self.server_store
        old = self.panels.get(sid)
        if not old:
            raise ApiError(404, "No such server.")
        if old.cfg.source != "panel":
            raise ApiError(400, "This server's settings come from the servers file on the server; change them there "
                                "(on a node: mx.py). You can remove it from the panel here.")
        try:
            entry = clean_entry(body)
            secret = clean_secret(body.get("livekit_secret"), "LiveKit secret")
            self._fill_address(entry, sid)
            token = self._key_from_form(body, entry["synapse_url"])
        except FormError as e:
            raise ApiError(400, str(e))
        key = token or old.background_token
        if not key:
            raise ApiError(400, "The panel has no admin key for this server. Paste one.")
        with self.manage_lock:
            if self.panels.get(sid) is not old:
                raise ApiError(409, "The server changed meanwhile. Open it again.")
            if any(p.cfg.server_name == entry["server_name"] for p in self.panels.values() if p is not old):
                raise ApiError(409, f"{entry['server_name']} is already in the panel.")
            check = None if body.get("skip_check") else self._check_server(entry["synapse_url"], entry["server_name"], key)
            data = st.read()
            try:
                if token:
                    st.save_secret(st.token_path(sid), token)
                if secret:
                    st.save_secret(st.secret_path(sid), secret)
                if body.get("clear_livekit_secret") and not secret:
                    delete_file(st.secret_path(sid))
                data["added"][sid] = entry
                st.write(data)
            except OSError as e:
                raise ApiError(503, f"The panel couldn't save the server: {e.strerror}")
            cfg = make_config(st.settings(sid, entry), sid, self.bind, self.port, self.session_hours, source="panel")
            p = self._new_panel(cfg)   # same records database as before
            old.checks.stop()
            self._swap({k: (p if k == sid else v) for k, v in self.panels.items()})
            if self.started:
                p.checks.start()
        changed = [k for k in FIELDS if getattr(old.cfg, k) != getattr(cfg, k)] + (["admin key"] if token else []) \
            + (["LiveKit secret"] if secret or body.get("clear_livekit_secret") else [])
        self._log_manage(sess, "Changed a server's settings", entry["server_name"],
                         (", ".join(changed) or "nothing changed") + ("" if check else "; not checked"))
        return {"id": sid, "server_name": entry["server_name"], "checked": check}

    def remove_server(self, sess: dict, sid: str, body: dict) -> dict:
        """Takes a server out of the panel and deletes everything the panel kept about it. The confirmation must be
        the whole server name, typed. The Matrix server itself is not touched."""
        self._need_manage(sess)
        st = self.server_store
        p = self.panels.get(sid)
        if not p:
            raise ApiError(404, "No such server.")
        name = p.cfg.server_name
        if str(body.get("confirm", "")) != name:
            raise ApiError(400, f"Type the whole server name, {name}, to remove it.")
        with self.manage_lock:
            if self.panels.get(sid) is not p:
                raise ApiError(409, "The server changed meanwhile. Open it again.")
            if len(self.panels) < 2:
                raise ApiError(400, "This is the panel's only server. Add another one before removing it.")
            data = st.read()
            if p.cfg.source == "panel":
                data["added"].pop(sid, None)
            elif sid not in data["removed"]:
                data["removed"].append(sid)
            try:
                st.write(data)
            except OSError as e:
                raise ApiError(503, f"The panel couldn't save the change: {e.strerror}")
            self._swap({k: v for k, v in self.panels.items() if k != sid})
            p.checks.stop()
            deleted, kept = delete_db(p.cfg.db_path)
            if p.cfg.source == "panel":
                for f in (st.token_path(sid), st.secret_path(sid)):
                    if os.path.exists(f):
                        (deleted if delete_file(f) else kept).append(f)
        self._log_manage(sess, "Removed a server from the panel", name,
                         f"id {sid}; deleted its records and keys in the panel" + (f"; couldn't delete {len(kept)} file(s)" if kept else ""))
        note = None if p.cfg.source == "panel" else ("It's still in the servers file, so it's hidden, not gone: "
                                                     "Show again brings it back (with empty records).")
        return {"removed": sid, "server_name": name, "deleted": len(deleted), "not_deleted": kept, "note": note}

    def restore_server(self, sess: dict, sid: str) -> dict:
        """Shows a servers-file server again after it was removed here. Its records start empty."""
        self._need_manage(sess)
        st = self.server_store
        with self.manage_lock:
            data = st.read()
            cfg = self.file_cfgs.get(sid)
            if not cfg or sid not in data["removed"] or sid in self.panels:
                raise ApiError(404, "That server isn't hidden.")
            data["removed"].remove(sid)
            try:
                st.write(data)
            except OSError as e:
                raise ApiError(503, f"The panel couldn't save the change: {e.strerror}")
            p = self._new_panel(cfg)
            self._swap({**self.panels, sid: p})
            if self.started:
                p.checks.start()
        self._log_manage(sess, "Showed a server again", cfg.server_name, f"id {sid}, from the servers file")
        return {"id": sid, "server_name": cfg.server_name}

    def manage(self, method: str, path: str, body: dict, sess: dict) -> dict:
        try:
            return self._manage(method, path, body, sess)
        except StoreError as e:
            raise ApiError(503, str(e))

    def _manage(self, method: str, path: str, body: dict, sess: dict) -> dict:
        if path == "/api/manage/servers":
            if method == "GET":
                return self.manage_list(sess)
            if method == "POST":
                return self.add_server(sess, body)
        if path == "/api/manage/create":
            if method == "GET":
                self._need_create(sess)
                return {"job": self.create_job()}
            if method == "POST":
                return self.clear_create(sess) if body.get("clear") else self.create_server(sess, body)
        m = re.match(r"^/api/manage/servers/([a-z0-9-]+)(/remove|/restore)?$", path)
        if m and method == "POST":
            sid, what = m.group(1), m.group(2)
            if what == "/remove":
                return self.remove_server(sess, sid, body)
            if what == "/restore":
                return self.restore_server(sess, sid)
            return self.edit_server(sess, sid, body)
        raise ApiError(404, "Not found.")

    def start(self):
        self.started = True
        if self.servers_file:
            threading.Thread(target=self._watch_file, daemon=True).start()
        for p in self.panels.values():
            p.checks.start()

    def stop(self):
        self._stopping.set()
        for p in self.panels.values():
            p.checks.stop()


SERVER_PATH = re.compile(r"^/api/s/([A-Za-z0-9-]+)(/.*)$")


def make_handler(target):
    hub = target if isinstance(target, Hub) else Hub([target], target.cfg.bind, target.cfg.port, target.cfg.session_hours)
    public_origin = f"https://{hub.public_name}" if hub.public_name else None

    class Handler(BaseHTTPRequestHandler):
        server_version = "matrix-node"
        sys_version = ""

        def log_message(self, fmt, *args):  # quiet: no request logging with IDs in it
            pass

        # ---- helpers ----

        def _headers(self, status: int, ctype: str, extra: dict | None = None):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Cache-Control", "no-store")
            if getattr(self, "public", False):
                self.send_header("Strict-Transport-Security", "max-age=31536000")
            for k, v in (extra or {}).items():
                self.send_header(k, v)

        def _json(self, status: int, data, extra: dict | None = None):
            raw = json.dumps(data).encode()
            self._headers(status, "application/json", extra)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _sid(self) -> str | None:
            c = SimpleCookie(self.headers.get("Cookie", ""))
            return c[COOKIE].value if COOKIE in c else None

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 100_000:
                raise ApiError(413, "Too much data.")
            if not n:
                return {}
            try:
                data = json.loads(self.rfile.read(n))
            except ValueError:
                raise ApiError(400, "Bad JSON.")
            return data if isinstance(data, dict) else {}

        def _same_origin(self) -> bool:
            """Requests that change things must come from the panel's own page."""
            if self.headers.get("X-Panel") != "1":
                return False
            origin = self.headers.get("Origin")
            if origin is None:
                return True
            if self.public:
                return origin.lower() == public_origin
            o = urllib.parse.urlparse(origin)
            return o.scheme == "http" and o.netloc == self.headers.get("Host") and bool(LOCAL_HOST.match(o.netloc))

        def _cookie(self, sid: str, max_age: int) -> dict:
            secure = "; Secure" if self.public else ""
            return {"Set-Cookie": f"{COOKIE}={sid}; HttpOnly; SameSite=Strict; Path=/; Max-Age={max_age}{secure}"}

        def _where(self) -> tuple[str, bool] | None:
            """(the client's address, came from the internet?), or None to refuse the request. Internet requests
            must be for the public name and come through the trusted proxy over HTTPS; the proxy's X-Forwarded-For
            (its last entry, the one it added) gives the client's address. A localhost request must not carry it."""
            host = (self.headers.get("Host") or "").lower()
            peer = self.client_address[0]
            fwd = self.headers.get("X-Forwarded-For")
            if LOCAL_HOST.match(host) and fwd is None:
                return peer, False
            if not hub.public_name or host not in (hub.public_name, hub.public_name + ":443"):
                return None
            if peer not in hub.trusted_proxies or not fwd or self.headers.get("X-Forwarded-Proto") != "https":
                return None
            return fwd.split(",")[-1].strip(), True

        # ---- dispatch ----

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def do_DELETE(self):
            self._dispatch("DELETE")

        def _dispatch(self, method: str):
            self.public = False
            where = self._where()
            if where is None:
                return self._json(421, {"error": f"Open the panel at {public_origin or 'http://localhost'}"
                                                 + ("" if public_origin else " through an SSH tunnel") + "."})
            ip, self.public = where
            url = urllib.parse.urlparse(self.path)
            path = url.path
            if not path.startswith("/api/"):
                return self._static(path) if method == "GET" else self._json(405, {"error": "Not allowed"})
            try:
                if method != "GET" and not self._same_origin():
                    raise ApiError(403, "Request refused.")
                m_server = SERVER_PATH.match(path)
                panel = hub.panel(m_server.group(1) if m_server else None)
                if m_server:
                    path = "/api" + m_server.group(2)
                if path == "/api/login" and method == "POST":
                    body = self._body()
                    if hub.operator_file:
                        sid, data = hub.guarded_login(body, ip, self.public, hub.operator_login, hub.login_delay)
                        return self._json(200, {**data, "home": None}, self._cookie(sid, hub.session_hours * 3600))
                    home = hub.panel(body.get("server") or None) if not m_server else panel
                    sid, data = hub.guarded_login(body, ip, self.public, home.login, home.login_delay)
                    return self._json(200, {**data, "home": home.cfg.id}, self._cookie(sid, hub.session_hours * 3600))
                sess = hub.sessions.get(self._sid())
                if path == "/api/me":
                    servers = hub.servers()
                    sign_in = "operator" if hub.operator_file else "matrix"
                    if not sess:
                        return self._json(200, {"user_id": None, "servers": servers, "sign_in": sign_in})
                    home = hub.panel(sess.get("home") or hub.first.cfg.id)
                    return self._json(200, {"user_id": sess["user_id"], "home": home.cfg.id, "sign_in": sign_in,
                                            "server_name": home.cfg.server_name, "servers": servers,
                                            "manage": hub.manage_problem(sess) is None})
                if not sess:
                    raise ApiError(401, "Please sign in.")
                if path == "/api/logout" and method == "POST":
                    hub.sessions.drop(self._sid())
                    if sess.get("token"):
                        home = hub.panel(sess.get("home") or hub.first.cfg.id)
                        try:
                            Synapse(home.cfg.synapse_url, sess["token"]).logout()
                        except SynapseError:
                            pass
                        home.store.log(sess["user_id"], "Signed out")
                    else:
                        for p in hub.panels.values():
                            p.store.log(sess["user_id"], "Signed out (operator)")
                    return self._json(200, {}, self._cookie("", 0))
                if path == "/api/password" and method == "POST":
                    return self._json(200, hub.change_password(sess, self._sid(), self._body(), ip, self.public))
                if path == "/api/servers" and method == "GET":
                    return self._json(200, hub.summary(sess))
                if path == "/api/certs" and method == "GET" and not m_server:
                    return self._json(200, hub.certs(sess))
                if path == "/api/certs" and method == "POST" and not m_server:
                    return self._json(200, hub.certs_action(sess, self._body()))
                if path.startswith("/api/manage/") and not m_server:
                    return self._json(200, hub.manage(method, path, self._body() if method != "GET" else {}, sess))
                query = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
                for m, pattern, name in COMPILED:
                    match = pattern.match(path)
                    if m == method and match:
                        args = [urllib.parse.unquote(a) for a in match.groups()]
                        body = self._body() if method != "GET" else {}
                        token = hub.token(panel, sess)
                        s = Synapse(panel.cfg.synapse_url, token)
                        try:
                            return self._json(200, getattr(panel, name)(sess, s, body, query, *args))
                        except SynapseError as e:
                            if e.status == 401 and e.errcode == "M_UNKNOWN_TOKEN" and token != sess["token"]:
                                raise ApiError(503, f"The panel's admin key for {panel.cfg.server_name} no longer works.")
                            raise
                raise ApiError(404, "Not found.")
            except ApiError as e:
                self._json(e.status, {"error": str(e)}, {"Retry-After": "60"} if e.status == 429 else None)
            except SynapseError as e:
                if e.status == 401 and e.errcode == "M_UNKNOWN_TOKEN":
                    hub.sessions.drop(self._sid() or "")
                    return self._json(401, {"error": "Your session ended. Please sign in again."})
                self._json(502 if e.status >= 500 else 400, {"error": str(e), "errcode": e.errcode})
            except Exception as e:  # never leak a stack trace to the page
                self._json(500, {"error": f"Something went wrong: {type(e).__name__}"})

        def _static(self, path: str):
            name = "index.html" if path in ("/", "/index.html") else path.lstrip("/")
            f = (STATIC / name).resolve()
            if STATIC.resolve() not in f.parents or not f.is_file():
                f = STATIC / "index.html"
            raw = f.read_bytes()
            ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype == "application/javascript":
                ctype += "; charset=utf-8"
            self._headers(200, ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    return Handler


def serve(target):
    """target: a Panel (one server) or a Hub (several)."""
    bind, port = (target.bind, target.port) if isinstance(target, Hub) else (target.cfg.bind, target.cfg.port)
    httpd = ThreadingHTTPServer((bind, port), make_handler(target))
    httpd.daemon_threads = True
    return httpd

