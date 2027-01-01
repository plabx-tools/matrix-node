"""Background work: the sign-up lock watchdog, daily snapshots, version and spec checks, and federation status."""
import json
import re
import ssl
import threading
import time
import urllib.request
from datetime import datetime, timezone

from .config import Config
from .store import Store, now_ms
from .synapse import Synapse, SynapseError, q
from .federation import FederationFiles

DAY_MS = 24 * 3600 * 1000


def ms(ts) -> int | None:
    """Synapse docs disagree on whether creation_ts is seconds or milliseconds: accept both."""
    if not ts:
        return None
    return int(ts) * 1000 if ts < 100_000_000_000 else int(ts)


def version_tuple(v: str | None) -> tuple:
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", v or "")
    return tuple(int(x or 0) for x in m.groups()) if m else ()


def fetch_json(url: str, timeout: float = 8) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "matrix-node", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout, context=ssl.create_default_context()) as r:
        return json.loads(r.read() or b"{}")


class Checks:
    def __init__(self, cfg: Config, store: Store, token_source, calls=None):
        """token_source() returns an admin access token to use in the background, or None.
        calls is the CallMonitor (panel/calls.py), or None."""
        self.cfg = cfg
        self.store = store
        self.token_source = token_source
        self.calls = calls
        self._stop = threading.Event()
        self.running = threading.Lock()

    def synapse(self) -> Synapse | None:
        t = self.token_source()
        return Synapse(self.cfg.synapse_url, t) if t else None

    # ---- thread ----

    def start(self):
        threading.Thread(target=self._loop, name="checks", daemon=True).start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        while not self._stop.wait(30):
            try:
                self.enforce_lock()
                s = self.synapse()
                if s:
                    self.watch_invites(s)
                    self.finish_removals(s)
                last = self.store.get("last_daily", 0)
                if now_ms() - last > DAY_MS:
                    self.daily()
                if self.calls:  # live call numbers and today's peak; setup checks hourly when calls are on
                    self.calls.tick(self.synapse())
            except Exception as e:  # keep the loop alive; problems show on the Overview
                self.store.set("last_error", {"ts": now_ms(), "text": str(e)[:300]})

    # ---- sign-up lock ----

    def enforce_lock(self) -> int:
        """While sign-up is locked, no invite may stay valid, even one made from the phone app."""
        if not self.store.signup_locked():
            return 0
        s = self.synapse()
        if not s:
            return 0
        removed = 0
        for t in s.get("/_synapse/admin/v1/registration_tokens", valid=True).get("registration_tokens", []):
            s.delete(f"/_synapse/admin/v1/registration_tokens/{q(t['token'])}")
            self.store.log("panel", "Removed an invite made while sign-up was locked", t["token"][:4] + "…")
            removed += 1
        return removed

    def watch_invites(self, s: Synapse) -> dict:
        """Works out which new account used which invite, and locks sign-up again once the last invite is used up.

        Synapse counts uses per invite but doesn't record who used it. So: when an invite's count goes up, the accounts
        created since the last look are matched to it. With one-person invites that's exact."""
        result = {"matched": 0, "relocked": False}
        tokens = s.get("/_synapse/admin/v1/registration_tokens").get("registration_tokens", [])
        seen = self.store.get("invite_seen", {})
        t = now_ms()
        since = self.store.get("users_seen_ts")
        bumped = [(tok["token"], tok.get("completed", 0) - seen.get(tok["token"], 0)) for tok in tokens
                  if tok.get("completed", 0) > seen.get(tok["token"], 0)]
        used_now = bool(bumped)
        if since is None:  # first look: accounts that already exist were made before the panel watched
            bumped = []
        if bumped:
            known = self.store.invite_uses()
            recent = s.get("/_synapse/admin/v2/users", limit=100, guests=False, order_by="creation_ts", dir="b").get("users", [])
            new = sorted((u for u in recent if u["name"] not in known and (ms(u.get("creation_ts")) or 0) >= since - 60_000),
                         key=lambda u: ms(u.get("creation_ts")) or 0)
            bumped.sort(key=lambda b: self.store.invite_notes().get(b[0], {}).get("ts") or 0)
            for token, count in bumped:
                for _ in range(count):
                    if not new:
                        break
                    u = new.pop(0)
                    self.store.add_invite_use(u["name"], token)
                    note = self.store.invite_notes().get(token, {}).get("note")
                    self.store.log("panel", "Joined with an invite", u["name"], token[:4] + "…" + (f" (for {note})" if note else ""))
                    result["matched"] += 1
        self.store.set("invite_seen", {tok["token"]: tok.get("completed", 0) for tok in tokens})
        self.store.set("users_seen_ts", t)
        valid = sum(1 for tok in tokens
                    if (tok.get("uses_allowed") is None or tok.get("completed", 0) + tok.get("pending", 0) < tok["uses_allowed"])
                    and (tok.get("expiry_time") is None or tok["expiry_time"] > t))
        before = self.store.get("valid_invites_before")
        self.store.set("valid_invites_before", valid)
        if not self.store.signup_locked() and self.store.auto_relock() and valid == 0 and (before or used_now):
            self.store.set("signup_locked", True)
            self.store.log("panel", "Locked sign-up again: no invites are left")
            result["relocked"] = True
        return result

    # ---- removing someone from the network ----

    def finish_removals(self, s: Synapse) -> list[str]:
        """Accounts being removed wait here until Synapse has deleted their messages; then they're deactivated."""
        pending = self.store.get("removals", {})
        done = []
        for uid, r in list(pending.items()):
            status = "complete"
            if r.get("redact_id"):
                try:
                    status = s.get(f"/_synapse/admin/v1/user/redact_status/{q(r['redact_id'])}").get("status", "active")
                except SynapseError as e:
                    status = "failed" if e.status == 404 else "active"
            if status in ("scheduled", "active") and now_ms() - r["ts"] < 6 * 3600_000:
                continue
            s.post(f"/_synapse/admin/v1/deactivate/{q(uid)}", {"erase": True})
            detail = None if status == "complete" else "some messages couldn't be deleted" if status == "failed" else "gave up waiting for message deletion"
            self.store.log(r.get("admin", "panel"), "Removed from the network", uid, detail)
            pending.pop(uid)
            done.append(uid)
        if done:
            self.store.set("removals", pending)
        return done

    # ---- daily ----

    def daily(self) -> dict:
        with self.running:
            s = self.synapse()
            if not s:
                return {"ok": False, "reason": "No admin token for background checks"}
            result = {"ok": True}
            for name, fn in (("snapshot", self.snapshot), ("versions", self.versions), ("federation", self.federation), ("selfcheck", self.selfcheck)):
                try:
                    fn(s)
                except Exception as e:
                    result["ok"] = False
                    result[name] = str(e)[:300]
            self.store.set("last_daily", now_ms())
            self.store.set("last_daily_result", result)
            return result

    def snapshot(self, s: Synapse) -> dict:
        users = s.all_pages("/_synapse/admin/v2/users", "users", guests=False, deactivated=False)
        t = now_ms()
        seen = [ms(u.get("last_seen_ts")) for u in users]
        created = [ms(u.get("creation_ts")) for u in users]
        rooms = s.get("/_synapse/admin/v1/rooms", limit=1).get("total_rooms", 0)
        media = s.all_pages("/_synapse/admin/v1/statistics/users/media", "users")
        data = {
            "users": len(users),
            "admins": sum(1 for u in users if u.get("admin")),
            "locked": sum(1 for u in users if u.get("locked")),
            "active_day": sum(1 for x in seen if x and t - x < DAY_MS),
            "active_week": sum(1 for x in seen if x and t - x < 7 * DAY_MS),
            "active_month": sum(1 for x in seen if x and t - x < 30 * DAY_MS),
            "new_today": sum(1 for x in created if x and t - x < DAY_MS),
            "rooms": rooms,
            "media_bytes": sum(m.get("media_length", 0) for m in media),
            **(self.calls.snapshot_fields() if self.calls else {}),
        }
        self.store.save_snapshot(datetime.now(timezone.utc).strftime("%Y-%m-%d"), data)
        return data

    def versions(self, s: Synapse) -> dict:
        old = self.store.get("versions", {})
        server_version = s.get("/_synapse/admin/v1/server_version").get("server_version", "")
        client = s.get("/_matrix/client/versions")
        caps = s.get("/_matrix/client/v3/capabilities").get("capabilities", {})
        room_versions = caps.get("m.room_versions", {})
        v = {
            "checked": now_ms(),
            "synapse": server_version,
            "spec_versions": client.get("versions", []),
            "unstable_features": sorted(k for k, on in client.get("unstable_features", {}).items() if on),
            "room_default": room_versions.get("default"),
            "room_available": room_versions.get("available", {}),
            "latest_synapse": old.get("latest_synapse"),
            "latest_spec": old.get("latest_spec"),
            "advisories": old.get("advisories", []),
        }
        if self.cfg.outside_checks:
            try:
                v["latest_synapse"] = fetch_json("https://api.github.com/repos/element-hq/synapse/releases/latest").get("tag_name")
                v["latest_spec"] = fetch_json("https://api.github.com/repos/matrix-org/matrix-spec/releases/latest").get("tag_name")
                adv = fetch_json("https://api.github.com/repos/element-hq/synapse/security-advisories?per_page=30&sort=published&direction=desc")
                ours = version_tuple(server_version)
                v["advisories"] = []
                for a in adv if isinstance(adv, list) else []:
                    patched = ", ".join(filter(None, (x.get("patched_versions") for x in a.get("vulnerabilities", []))))
                    fixed_in = version_tuple(patched)
                    v["advisories"].append({
                        "id": a.get("ghsa_id"), "summary": a.get("summary"), "severity": a.get("severity"),
                        "published": a.get("published_at"), "patched": patched, "url": a.get("html_url"),
                        "affects_us": bool(ours and fixed_in and ours < fixed_in),
                    })
            except Exception as e:
                v["outside_error"] = str(e)[:200]
        # Note changes in the history.
        if old.get("synapse") and version_tuple(old["synapse"]) != version_tuple(server_version):
            self.store.add_history("synapse", f"Synapse {self._short(old['synapse'])} → {self._short(server_version)}")
        for sv in sorted(set(v["spec_versions"]) - set(old.get("spec_versions", []))):
            if old:
                self.store.add_history("spec", f"Spec {sv} now supported")
        if old.get("latest_spec") and v.get("latest_spec") and old["latest_spec"] != v["latest_spec"]:
            self.store.add_history("spec", f"New Matrix spec published: {v['latest_spec']}")
        if old.get("latest_synapse") and v.get("latest_synapse") and old["latest_synapse"] != v["latest_synapse"]:
            self.store.add_history("synapse", f"New Synapse release: {v['latest_synapse']}")
        if not old:
            self.store.add_history("synapse", f"First check: Synapse {self._short(server_version)}")
        self.store.set("versions", v)
        return v

    @staticmethod
    def _short(v: str) -> str:
        return v.split(" ")[0]

    def federation(self, s: Synapse) -> int:
        dests = s.all_pages("/_synapse/admin/v1/federation/destinations", "destinations", cap=2000)
        for d in dests[:100]:
            name = d["destination"]
            self.store.seen_destination(name)
            try:
                base = self._discover(name)
                ver = fetch_json(f"https://{base}/_matrix/federation/v1/version", timeout=6).get("server", {})
                self.store.update_destination(name, ver.get("name"), ver.get("version"), True, None)
            except Exception as e:
                self.store.update_destination(name, None, None, False, str(e)[:160])
        return len(dests)

    @staticmethod
    def _discover(server: str) -> str:
        """Simplified server discovery: .well-known delegation, else port 8448."""
        if re.search(r":\d+$", server):
            return server
        try:
            delegated = fetch_json(f"https://{server}/.well-known/matrix/server", timeout=5).get("m.server")
            if delegated:
                return delegated if ":" in delegated else delegated + ":8448"
        except Exception:
            pass
        return server + ":8448"

    def selfcheck(self, s: Synapse) -> list[dict]:
        host = self.cfg.public_host
        out = []

        def check(name: str, fn):
            try:
                detail = fn()
                out.append({"name": name, "ok": True, "detail": detail})
            except Exception as e:
                out.append({"name": name, "ok": False, "detail": str(e)[:200]})

        check("Phones can reach the server (HTTPS and certificate)",
              lambda: "Client API answers at https://%s" % host if fetch_json(f"https://{host}/_matrix/client/versions").get("versions") else "")

        def client_wk():
            try:
                base = fetch_json(f"https://{self.cfg.server_name}/.well-known/matrix/client").get("m.homeserver", {}).get("base_url")
                return f"Points to {base}" if base else "Present"
            except Exception:
                if host == self.cfg.server_name:
                    return "Not needed: the server name is the host"
                raise
        check(".well-known/matrix/client", client_wk)

        def signing_keys():
            keys = s.get("/_matrix/key/v2/server")
            if not keys.get("verify_keys"):
                raise ValueError("No signing keys")
            left = (keys.get("valid_until_ts", 0) - now_ms()) / DAY_MS
            return f"{len(keys['verify_keys'])} key(s), valid for {left:.0f} more days"
        fed_on = FederationFiles(self.cfg.federation_dir, self.cfg.id).is_on(self.cfg.federation_enabled)
        if fed_on:  # only other servers ask for these; a private server doesn't publish them
            check("Server signing keys", signing_keys)

        if fed_on:
            def fed():
                base = self._discover(self.cfg.server_name)
                ver = fetch_json(f"https://{base}/_matrix/federation/v1/version").get("server", {})
                return f"Other servers reach {base} ({ver.get('name')} {ver.get('version')})"
            check("Federation port reachable", fed)
        if self.calls and self.calls.wanted():
            for c in self.calls.run_checks(s):
                if self.cfg.calls_enabled or c["level"] != "info":
                    out.append({"name": "Calls: " + c["name"], "ok": c["level"] in ("ok", "info"), "detail": c["detail"]})
        self.store.set("selfcheck", {"ts": now_ms(), "results": out})
        return out
