"""A thin client for Synapse's Client-Server and Admin APIs. Standard library only."""
import json
import urllib.error
import urllib.parse
import urllib.request


class SynapseError(Exception):
    def __init__(self, status: int, errcode: str, message: str, body: dict | None = None):
        super().__init__(message)
        self.status = status
        self.errcode = errcode
        self.body = body or {}


def q(s: str) -> str:
    """Escapes one path segment (user IDs, room IDs, tokens)."""
    return urllib.parse.quote(s, safe="")


class Synapse:
    def __init__(self, base_url: str, token: str | None = None, timeout: float = 20):
        self.base = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def call(self, method: str, path: str, body: dict | None = None, params: dict | None = None):
        url = self.base + path
        if params:
            clean = {k: ("true" if v is True else "false" if v is False else v) for k, v in params.items() if v is not None}
            url += "?" + urllib.parse.urlencode(clean, doseq=True)
        data = json.dumps(body).encode() if body is not None else (b"{}" if method in ("POST", "PUT") else None)
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        req.add_header("User-Agent", "matrix-panel")
        if self.token:
            req.add_header("Authorization", "Bearer " + self.token)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                raw = r.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            try:
                err = json.loads(e.read() or b"{}")
            except ValueError:
                err = {}
            raise SynapseError(e.code, err.get("errcode", ""), err.get("error") or f"Synapse said {e.code}", err) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            raise SynapseError(502, "PANEL_UNREACHABLE", f"Can't reach Synapse at {self.base}: {getattr(e, 'reason', e)}") from None

    def get(self, path, **params):
        return self.call("GET", path, params=params)

    def post(self, path, body=None, **params):
        return self.call("POST", path, body or {}, params)

    def put(self, path, body=None):
        return self.call("PUT", path, body or {})

    def delete(self, path, body=None):
        return self.call("DELETE", path, body)

    # ---- sign-in ----

    def login(self, user: str, password: str) -> dict:
        return self.post("/_matrix/client/v3/login", {
            "type": "m.login.password",
            "identifier": {"type": "m.id.user", "user": user},
            "password": password,
            "initial_device_display_name": "matrix-panel",
        })

    def logout(self):
        self.post("/_matrix/client/v3/logout")

    def is_admin(self, user_id: str) -> bool:
        return bool(self.get(f"/_synapse/admin/v1/users/{q(user_id)}/admin").get("admin"))

    def signup_rule(self) -> str:
        """How Synapse lets new people register, read from the flows it offers (nothing is created):
        "invite" (a registration token is always needed), "open" (some way in needs no token), "off" or "unknown"."""
        try:
            Synapse(self.base, None, self.timeout).call("POST", "/_matrix/client/v3/register", {"initial_device_display_name": "matrix-panel check"})
            return "open"  # 200 with no auth at all would mean anyone can register
        except SynapseError as e:
            if e.status == 403:
                return "off"
            flows = e.body.get("flows") if e.status == 401 else None
            if not flows:
                return "unknown"
            return "invite" if all("m.login.registration_token" in f.get("stages", []) for f in flows) else "open"

    # ---- paging helper ----

    def all_pages(self, path: str, key: str, limit: int = 500, cap: int = 20000, **params) -> list:
        out, frm = [], 0
        while len(out) < cap:
            page = self.get(path, limit=limit, **{"from": frm}, **params)
            items = page.get(key, [])
            out.extend(items)
            nxt = page.get("next_token")
            if nxt is None or not items:
                break
            frm = nxt
        return out
