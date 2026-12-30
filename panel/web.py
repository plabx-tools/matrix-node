"""The panel's web server: sign-in, the JSON API the page uses, and the page itself."""
import json
import mimetypes
import re
import secrets
import shutil
import threading
import time
import urllib.parse
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .calls import CallMonitor
from .checks import DAY_MS, Checks, ms, version_tuple
from .config import Config
from .qr import qr_svg
from .store import Store, now_ms
from .synapse import Synapse, SynapseError, q

STATIC = Path(__file__).parent / "static"
COOKIE = "panel_sid"
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "font-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
USER_ID = re.compile(r"^@[a-z0-9._=\-/+]+:[A-Za-z0-9.\-]+(:\d+)?$")
LOCALPART = re.compile(r"^[a-z0-9._=\-/+]{1,64}$")


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class Sessions:
    """Admin sign-ins, kept in memory. The Synapse token never reaches the browser."""

    def __init__(self, hours: int):
        self.max_age = hours * 3600
        self.idle = 3600
        self.items: dict[str, dict] = {}
        self.lock = threading.Lock()

    def create(self, user_id: str, token: str) -> str:
        sid = secrets.token_urlsafe(32)
        with self.lock:
            self.items[sid] = {"user_id": user_id, "token": token, "created": time.time(), "last": time.time()}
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

    def any_token(self) -> str | None:
        with self.lock:
            live = sorted(self.items.values(), key=lambda s: s["last"], reverse=True)
        return live[0]["token"] if live else None


class Panel:
    def __init__(self, cfg: Config, store: Store, background_token: str | None = None):
        self.cfg = cfg
        self.store = store
        self.sessions = Sessions(cfg.session_hours)
        self.background_token = background_token
        self.rtc = CallMonitor(cfg, store)
        self.checks = Checks(cfg, store, lambda: self.background_token or self.sessions.any_token(), calls=self.rtc)
        # Slow down password guessing: a short pause after each failed sign-in.
        self.failed_logins = 0
        self.login_delay = 1.0  # seconds per recent failure, up to 5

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
                self.failed_logins += 1
                time.sleep(min(5.0, self.failed_logins * self.login_delay))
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
        self.failed_logins = 0
        self.store.log(r["user_id"], "Signed in")
        return self.sessions.create(r["user_id"], r["access_token"]), {"user_id": r["user_id"]}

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
            }] if unencrypted else []) + self.rule_notices(s) + call_notices,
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
        if uid == me and action in ("unadmin", "lock", "suspend", "deactivate", "remove"):
            raise ApiError(400, "You can't do that to your own account.")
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
        return {"enabled": self.cfg.federation_enabled, "destinations": rows, "selfcheck": self.store.get("selfcheck")}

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
    ("GET", r"/api/federation/([^/]+)/rooms", "destination_rooms"),
    ("POST", r"/api/federation/([^/]+)/reset", "reset_destination"),
]
COMPILED = [(m, re.compile("^" + p + "$"), h) for m, p, h in ROUTES]


def make_handler(panel: Panel):
    class Handler(BaseHTTPRequestHandler):
        server_version = "matrix-panel"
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
            return origin is None or urllib.parse.urlparse(origin).netloc == self.headers.get("Host")

        def _cookie(self, sid: str, max_age: int) -> dict:
            return {"Set-Cookie": f"{COOKIE}={sid}; HttpOnly; SameSite=Strict; Path=/; Max-Age={max_age}"}

        # ---- dispatch ----

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def do_DELETE(self):
            self._dispatch("DELETE")

        def _dispatch(self, method: str):
            url = urllib.parse.urlparse(self.path)
            path = url.path
            if not path.startswith("/api/"):
                return self._static(path) if method == "GET" else self._json(405, {"error": "Not allowed"})
            try:
                if method != "GET" and not self._same_origin():
                    raise ApiError(403, "Request refused.")
                if path == "/api/login" and method == "POST":
                    sid, data = panel.login(self._body())
                    return self._json(200, data, self._cookie(sid, panel.cfg.session_hours * 3600))
                sess = panel.sessions.get(self._sid())
                if path == "/api/me":
                    return self._json(200, {"user_id": sess["user_id"], "server_name": panel.cfg.server_name} if sess else {"user_id": None})
                if not sess:
                    raise ApiError(401, "Please sign in.")
                if path == "/api/logout" and method == "POST":
                    panel.sessions.drop(self._sid())
                    try:
                        Synapse(panel.cfg.synapse_url, sess["token"]).logout()
                    except SynapseError:
                        pass
                    panel.store.log(sess["user_id"], "Signed out")
                    return self._json(200, {}, self._cookie("", 0))
                query = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
                for m, pattern, name in COMPILED:
                    match = pattern.match(path)
                    if m == method and match:
                        args = [urllib.parse.unquote(a) for a in match.groups()]
                        body = self._body() if method != "GET" else {}
                        s = Synapse(panel.cfg.synapse_url, sess["token"])
                        return self._json(200, getattr(panel, name)(sess, s, body, query, *args))
                raise ApiError(404, "Not found.")
            except ApiError as e:
                self._json(e.status, {"error": str(e)})
            except SynapseError as e:
                if e.status == 401 and e.errcode == "M_UNKNOWN_TOKEN":
                    panel.sessions.drop(self._sid() or "")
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


def serve(panel: Panel):
    httpd = ThreadingHTTPServer((panel.cfg.bind, panel.cfg.port), make_handler(panel))
    httpd.daemon_threads = True
    return httpd

