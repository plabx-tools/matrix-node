"""Voice and video calls (MatrixRTC): setup checks, live calls from LiveKit, and daily peaks.

PeerChat calls go through Element Call, which needs: a LiveKit SFU, the MatrixRTC authorization service
(lk-jwt-service) that hands out LiveKit tokens to Matrix users, the client .well-known pointing to that service
(org.matrix.msc4143.rtc_foci), and a few Synapse experimental features. Only counts, durations and health are
read here: never who is in a call, never what is said. Standard library only.
"""
import base64
import hashlib
import hmac
import json
import re
import ssl
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from .checks import fetch_json
from .config import Config
from .store import Store, now_ms
from .synapse import Synapse, SynapseError

HOUR_MS = 3600 * 1000
FOCI_KEY = "org.matrix.msc4143.rtc_foci"

# (unstable feature, name, level when missing, how to fix, Matrix spec version that made it standard or None)
SYNAPSE_FEATURES = [
    ("org.matrix.msc4140", "Synapse: delayed events (MSC4140)", "bad",
     "Set max_event_delay_duration: 24h in homeserver.yaml and restart Synapse. Without it, people who drop off "
     "(phone dies, no signal) stay in the call for everyone else.", None),
    ("org.matrix.msc3266", "Synapse: room summary (MSC3266)", "warn",
     "Add msc3266_enabled: true under experimental_features in homeserver.yaml and restart Synapse.", (1, 15)),
    ("org.matrix.msc4222", "Synapse: state_after in sync (MSC4222)", "warn",
     "Add msc4222_enabled: true under experimental_features in homeserver.yaml and restart Synapse.", (1, 16)),
]


class CallsError(Exception):
    pass


def utc_day(ts_ms: int | None = None) -> str:
    t = (ts_ms or now_ms()) / 1000
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def make_jwt(api_key: str, secret: str, grants: dict, now: float | None = None, ttl: int = 60) -> str:
    """A LiveKit access token: HS256, signed with the API secret, good for one minute."""
    t = int(now if now is not None else time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    claims = {"iss": api_key, "sub": "matrix-node", "nbf": t, "exp": t + ttl, "video": grants}
    enc = lambda d: _b64url(json.dumps(d, separators=(",", ":")).encode())  # noqa: E731
    signing = enc(header) + "." + enc(claims)
    sig = hmac.new(secret.encode(), signing.encode(), hashlib.sha256).digest()
    return signing + "." + _b64url(sig)


def http_url(url: str) -> str:
    """LiveKit's address is often written as ws:// or wss://; its HTTP API is on the same host and port."""
    if url.startswith("wss://"):
        return "https://" + url[6:]
    if url.startswith("ws://"):
        return "http://" + url[5:]
    return url


def fetch_status(url: str, timeout: float = 6) -> int:
    req = urllib.request.Request(url, headers={"User-Agent": "matrix-node"})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ssl.create_default_context()) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def _int(v) -> int:
    """Protobuf JSON writes 64-bit numbers as strings."""
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def short(name: str) -> str:
    """LiveKit room names are opaque hashes made by the authorization service. Show only the start."""
    return name if len(name) <= 10 else name[:8] + "…"


class LiveKit:
    """LiveKit's server API (Twirp: JSON over POST)."""

    def __init__(self, base_url: str, api_key: str, secret: str, timeout: float = 6):
        self.base = http_url(base_url).rstrip("/")
        self.api_key = api_key
        self.secret = secret
        self.timeout = timeout

    def call(self, method: str, body: dict, grants: dict) -> dict:
        token = make_jwt(self.api_key, self.secret, grants)
        req = urllib.request.Request(f"{self.base}/twirp/livekit.RoomService/{method}", data=json.dumps(body).encode(), method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("User-Agent", "matrix-node")
        req.add_header("Authorization", "Bearer " + token)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=ssl.create_default_context()) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                err = json.loads(e.read() or b"{}")
            except ValueError:
                err = {}
            raise CallsError(f"LiveKit refused {method} ({e.code} {err.get('code', '')}): {err.get('msg', '')}".strip()) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            raise CallsError(f"Can't reach LiveKit at {self.base}: {getattr(e, 'reason', e)}") from None

    def list_rooms(self) -> list[dict]:
        return self.call("ListRooms", {}, {"roomList": True, "roomAdmin": True}).get("rooms") or []

    def list_participants(self, room: str) -> list[dict]:
        # LiveKit checks that an admin token names the room it is used for.
        return self.call("ListParticipants", {"room": room}, {"roomList": True, "roomAdmin": True, "room": room}).get("participants") or []


class CallMonitor:
    def __init__(self, cfg: Config, store: Store):
        self.cfg = cfg
        self.store = store
        # Where phones read rtc_foci from. Tests and the demo point this at the pretend server.
        self.wellknown_url = f"https://{cfg.server_name}/.well-known/matrix/client"
        self.started = now_ms()  # checks from before a restart may have used other settings

    # ---- settings ----

    def configured(self) -> bool:
        """Can the panel read live calls? Needs LiveKit's address, an API key and the secret file."""
        return bool(self.cfg.livekit_url and self.cfg.livekit_api_key and self.cfg.livekit_secret_file)

    def wanted(self) -> bool:
        """Is anything about calls set up, so the daily checks should include them?"""
        return bool(self.cfg.calls_enabled or self.cfg.livekit_url or self.cfg.rtc_jwt_url)

    def livekit(self) -> LiveKit:
        try:
            secret = Path(self.cfg.livekit_secret_file).read_text().strip()
        except OSError:
            raise CallsError("Can't read the LiveKit secret file (PANEL_LIVEKIT_SECRET_FILE).") from None
        if not secret:
            raise CallsError("The LiveKit secret file (PANEL_LIVEKIT_SECRET_FILE) is empty.")
        return LiveKit(self.cfg.livekit_url, self.cfg.livekit_api_key, secret)

    # ---- setup checks ----

    def run_checks(self, s: Synapse | None) -> list[dict]:
        out = []

        def add(key, name, level, detail, fix=""):
            out.append({"key": key, "name": name, "level": level, "detail": detail, "fix": "" if level == "ok" else fix})

        # a. The client .well-known tells PeerChat (Element Call) where the authorization service is.
        service_url = None
        try:
            wk = fetch_json(self.wellknown_url, timeout=6)
            foci = wk.get(FOCI_KEY)
            lk = next((f for f in foci if isinstance(f, dict) and f.get("type") == "livekit"), None) if isinstance(foci, list) else None
            example = f'"{FOCI_KEY}": [{{"type": "livekit", "livekit_service_url": "https://…"}}]'
            if not foci:
                add("wellknown", "Call address in .well-known", "bad", f"{FOCI_KEY} is missing from /.well-known/matrix/client.",
                    f"Add {example} to /.well-known/matrix/client (or to extra_well_known_client_content in homeserver.yaml).")
            elif not lk:
                add("wellknown", "Call address in .well-known", "bad", f"{FOCI_KEY} has no entry of type livekit.", f"Make it {example}.")
            elif not lk.get("livekit_service_url"):
                add("wellknown", "Call address in .well-known", "bad", "The livekit entry has no livekit_service_url.",
                    "Set livekit_service_url to the public HTTPS address of the authorization service (lk-jwt-service).")
            else:
                service_url = str(lk["livekit_service_url"]).rstrip("/")
                add("wellknown", "Call address in .well-known", "ok", f"Points to {service_url}")
        except Exception as e:
            add("wellknown", "Call address in .well-known", "bad", f"Couldn't read {self.wellknown_url}: {str(e)[:160]}",
                "Serve /.well-known/matrix/client over HTTPS on the server name, as JSON, with Access-Control-Allow-Origin: *.")

        # b. The authorization service answers.
        jwt_url = self.cfg.rtc_jwt_url or service_url
        if not jwt_url:
            add("jwt", "Call sign-in service (lk-jwt-service)", "bad", "Its address isn't known.",
                "Fix the .well-known above, or set PANEL_RTC_JWT_URL to the service's address.")
        else:
            try:
                code = fetch_status(jwt_url + "/healthz")
                if code == 200:
                    add("jwt", "Call sign-in service (lk-jwt-service)", "ok", f"{jwt_url}/healthz answers")
                else:
                    add("jwt", "Call sign-in service (lk-jwt-service)", "bad", f"{jwt_url}/healthz said {code}",
                        "Check that lk-jwt-service is running and that the reverse proxy sends this address to it.")
            except Exception as e:
                add("jwt", "Call sign-in service (lk-jwt-service)", "bad", f"Can't reach {jwt_url}: {str(e)[:160]}",
                    "Start lk-jwt-service (the MatrixRTC authorization service) and route this address to it in the reverse proxy.")

        # c. Synapse features Element Call relies on.
        try:
            v = (s or Synapse(self.cfg.synapse_url)).get("/_matrix/client/versions")
            features = v.get("unstable_features", {})
            spec = max((tuple(int(x) for x in re.findall(r"\d+", ver)[:2]) for ver in v.get("versions", []) if re.match(r"v\d+\.\d+", ver)), default=())
            for key, name, missing, fix, stable in SYNAPSE_FEATURES:
                if features.get(key):
                    add(key, name, "ok", "Turned on")
                elif stable and spec >= stable:
                    add(key, name, "ok", f"Standard since Matrix v{stable[0]}.{stable[1]} (this Synapse supports v{spec[0]}.{spec[1]})")
                else:
                    add(key, name, missing, "Not turned on", fix)
        except SynapseError as e:
            for key, name, missing, fix, stable in SYNAPSE_FEATURES:
                add(key, name, "bad", f"Couldn't ask Synapse: {e}", "Check that Synapse is running.")

        # d. LiveKit itself.
        if not self.cfg.livekit_url:
            add("livekit", "LiveKit media server", "warn", "PANEL_LIVEKIT_URL isn't set, so the panel can't check it.",
                "Set PANEL_LIVEKIT_URL to LiveKit's address as the panel sees it, e.g. http://livekit:7880.")
        else:
            base = http_url(self.cfg.livekit_url)
            try:
                code = fetch_status(base + "/")
                if code == 200:
                    add("livekit", "LiveKit media server", "ok", f"{base} answers")
                else:
                    add("livekit", "LiveKit media server", "bad", f"{base} said {code}", "Check LiveKit's logs and that PANEL_LIVEKIT_URL is its HTTP port (7880 by default).")
            except Exception as e:
                add("livekit", "LiveKit media server", "bad", f"Can't reach {base}: {str(e)[:160]}",
                    "Start LiveKit, or fix PANEL_LIVEKIT_URL. Phones also need its UDP ports (50000-60000 by default) and TCP 7881 open.")

        # The panel's own key, for live call numbers.
        if self.configured():
            try:
                n = len(self.livekit().list_rooms())
                add("api", "Live call numbers", "ok", f"The panel's LiveKit key works ({n} room(s) open)")
            except CallsError as e:
                add("api", "Live call numbers", "bad", str(e)[:200],
                    "Check that PANEL_LIVEKIT_API_KEY and the secret file match a key in LiveKit's keys: setting.")
        else:
            add("api", "Live call numbers", "info", "Not set up.",
                "Set PANEL_LIVEKIT_URL, PANEL_LIVEKIT_API_KEY and PANEL_LIVEKIT_SECRET_FILE to see live calls here.")

        # e. TURN from Synapse: information only. LiveKit has its own TURN for Element Call.
        if s is None:
            add("turn", "TURN from Synapse", "info", "Not checked: needs an admin sign-in or PANEL_ADMIN_TOKEN_FILE.")
        else:
            try:
                uris = s.get("/_matrix/client/v3/voip/turnServer").get("uris") or []
                add("turn", "TURN from Synapse", "info",
                    f"{len(uris)} TURN address(es) set (turn_uris). Group calls use LiveKit's own TURN instead." if uris else
                    "None set (turn_uris). Not needed: calls go through LiveKit. Turn on LiveKit's built-in TURN for people behind strict firewalls.")
            except SynapseError as e:
                add("turn", "TURN from Synapse", "info", f"Couldn't ask Synapse: {e}")

        self.store.set("calls_check", {"ts": now_ms(), "results": out})
        return out

    def cached_checks(self, s: Synapse | None, max_age: int = HOUR_MS) -> dict:
        c = self.store.get("calls_check")
        if not c or c["ts"] < self.started or now_ms() - c["ts"] > max_age:
            self.run_checks(s)
            c = self.store.get("calls_check")
        return c

    def notices(self, s: Synapse | None) -> list[dict]:
        out = []
        for r in self.cached_checks(s)["results"]:
            if r["level"] in ("warn", "bad"):
                detail = r["detail"] if r["detail"].endswith((".", "!", "?")) else r["detail"] + "."
                out.append({"level": r["level"], "text": f"Calls: {r['name']}: {detail} {r['fix']}".strip()})
        return out

    # ---- live calls ----

    def live(self) -> dict:
        """Calls happening now. Counts and durations only: no names of people, no room names."""
        if not self.configured():
            return {"configured": False}
        lk = self.livekit()
        t = now_ms()
        calls, empty = [], 0
        for r in lk.list_rooms():
            name = str(r.get("name", ""))
            try:
                n = len(lk.list_participants(name))
            except CallsError:
                n = _int(r.get("num_participants"))
            if n == 0:
                empty += 1  # everyone left; LiveKit closes the room after a short wait
                continue
            started = _int(r.get("creation_time_ms")) or _int(r.get("creation_time")) * 1000 or None
            calls.append({"id": short(name), "participants": n, "started": started,
                          "seconds": max(0, (t - started) // 1000) if started else None})
        calls.sort(key=lambda c: -c["participants"])
        return {"configured": True, "ts": t, "calls": calls, "empty_rooms": empty,
                "total_calls": len(calls), "total_participants": sum(c["participants"] for c in calls)}

    def sample(self) -> dict:
        """Reads live calls, remembers the numbers and today's peak. Never raises for LiveKit problems."""
        if not self.configured():
            return {"configured": False}
        try:
            live = self.live()
        except (CallsError, ValueError) as e:
            self.store.set("calls_now", {"ts": now_ms(), "error": str(e)[:200]})
            return {"configured": True, "error": str(e)[:200]}
        self.store.set("calls_now", {"ts": live["ts"], "calls": live["total_calls"], "participants": live["total_participants"]})
        self._peak(live["total_calls"], live["total_participants"])
        return live

    def current(self, max_age: int = 90_000) -> dict:
        """The last sample if it is fresh (the background loop takes one every 30 s), else a new one."""
        c = self.store.get("calls_now")
        if not c or c["ts"] < self.started or now_ms() - c["ts"] > max_age:
            self.sample()
            c = self.store.get("calls_now") or {}
        return c

    # ---- peaks ----

    def _peak(self, calls: int, people: int):
        today = utc_day()
        p = self.store.get("calls_peak") or {}
        changed = False
        if p.get("day") != today:
            if p.get("day"):  # a new day: the old day's peak goes into its snapshot for good
                self.store.merge_snapshot(p["day"], {"calls_peak": p["calls"], "call_participants_peak": p["participants"]})
            p = {"day": today, "calls": 0, "participants": 0}
            changed = True
        if calls > p["calls"] or people > p["participants"]:
            p["calls"], p["participants"] = max(calls, p["calls"]), max(people, p["participants"])
            changed = True
            self.store.merge_snapshot(today, {"calls_peak": p["calls"], "call_participants_peak": p["participants"]}, create=False)
        if changed:
            self.store.set("calls_peak", p)

    def peak_today(self) -> dict:
        p = self.store.get("calls_peak") or {}
        return p if p.get("day") == utc_day() else {"day": utc_day(), "calls": 0, "participants": 0}

    def snapshot_fields(self) -> dict:
        """For the daily snapshot. Only when live calls can be read, so the chart doesn't show made-up zeros."""
        if not self.configured():
            return {}
        p = self.peak_today()
        return {"calls_peak": p["calls"], "call_participants_peak": p["participants"]}

    # ---- background ----

    def tick(self, s: Synapse | None):
        """Every 30 s from the background loop."""
        if self.configured():
            self.sample()
        if self.cfg.calls_enabled:
            self.cached_checks(s)
