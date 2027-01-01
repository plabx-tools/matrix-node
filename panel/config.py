"""Settings. One server: environment variables. Several servers on one node: a JSON file (PANEL_SERVERS_FILE)."""
import json
import os
from dataclasses import dataclass, fields


def _bool(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    return default if v is None else v.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Config:
    # Where Synapse listens, from the panel's point of view (inside Docker: http://synapse:8008).
    synapse_url: str
    # The Matrix server name, e.g. chat.example.org (the part after the colon in @user:chat.example.org).
    server_name: str
    # Only localhost by default: reach the panel through an SSH tunnel.
    bind: str
    port: int
    db_path: str
    # Folders whose disk use the Overview shows (Synapse's media store, its database folder).
    media_path: str | None
    data_path: str | None
    # Daily checks against GitHub releases (Synapse and the Matrix spec). Sends nothing about this server.
    outside_checks: bool
    # Is federation turned off in homeserver.yaml? Shown on the Federation page.
    federation_enabled: bool
    # The public address phones use, for invite links and the federation self-check (defaults to server_name).
    public_host: str
    session_hours: int
    # Voice and video calls (MatrixRTC: LiveKit and its authorization service, lk-jwt-service).
    # Off: the Calls page still works, but the Overview shows no call warnings or call count.
    calls_enabled: bool = False
    # LiveKit's address as the panel sees it, e.g. http://livekit:7880 (ws:// and wss:// work too).
    livekit_url: str | None = None
    # An API key LiveKit knows, and a file holding its secret. The secret never leaves this process.
    livekit_api_key: str | None = None
    livekit_secret_file: str | None = None
    # The authorization service's address; normally found from rtc_foci in the client .well-known.
    rtc_jwt_url: str | None = None
    # Several servers: a short name for this one (used in the panel's addresses) and its admin token file.
    id: str = "main"
    admin_token_file: str | None = None
    # Federation chosen in the panel (see federation.py): a folder with requests/ (the panel writes) and applied/
    # (root writes, after changing homeserver.yaml). Unset: the Federation page only shows federation_enabled.
    federation_dir: str | None = None
    # Where this server's settings come from: "file" (the servers file or environment, changed on the server) or
    # "panel" (added by the operator on the panel's Servers page; see serverstore.py).
    source: str = "file"

    @staticmethod
    def from_env() -> "Config":
        server = os.environ.get("PANEL_SERVER_NAME", "").strip()
        if not server:
            raise SystemExit("Set PANEL_SERVER_NAME to your Matrix server name, e.g. chat.example.org")
        return Config(
            synapse_url=os.environ.get("PANEL_SYNAPSE_URL", "http://localhost:8008").rstrip("/"),
            server_name=server,
            bind=os.environ.get("PANEL_BIND", "127.0.0.1"),
            port=int(os.environ.get("PANEL_PORT", "8090")),
            db_path=os.environ.get("PANEL_DB", "./panel.db"),
            media_path=os.environ.get("PANEL_MEDIA_PATH") or None,
            data_path=os.environ.get("PANEL_DATA_PATH") or None,
            outside_checks=_bool("PANEL_OUTSIDE_CHECKS", True),
            federation_enabled=_bool("PANEL_FEDERATION_ENABLED", False),
            public_host=os.environ.get("PANEL_PUBLIC_HOST", server),
            session_hours=int(os.environ.get("PANEL_SESSION_HOURS", "8")),
            calls_enabled=_bool("PANEL_CALLS_ENABLED", False),
            livekit_url=(os.environ.get("PANEL_LIVEKIT_URL") or "").strip().rstrip("/") or None,
            livekit_api_key=(os.environ.get("PANEL_LIVEKIT_API_KEY") or "").strip() or None,
            livekit_secret_file=os.environ.get("PANEL_LIVEKIT_SECRET_FILE") or None,
            rtc_jwt_url=(os.environ.get("PANEL_RTC_JWT_URL") or "").strip().rstrip("/") or None,
            admin_token_file=os.environ.get("PANEL_ADMIN_TOKEN_FILE") or None,
            federation_dir=os.environ.get("PANEL_FEDERATION_DIR") or None,
        )


@dataclass(frozen=True)
class HubConfig:
    """The panel itself when it manages several Matrix servers on one node."""
    bind: str
    port: int
    session_hours: int
    # Matrix accounts allowed to sign in to the panel (they manage every server). Empty: any server admin.
    # Ignored when operator_file is set.
    operators: tuple[str, ...]
    servers: tuple[Config, ...]
    # The panel's own operator sign-in (see opauth.py). Set: no Matrix account can sign in to the panel; the
    # operator manages every server with its admin_token_file.
    operator_file: str | None = None
    # The panel's own public name (e.g. panel.example.org), served over HTTPS by a reverse proxy on this machine.
    # Unset: localhost only (an SSH tunnel). See README, Reaching it from the internet.
    public_name: str | None = None
    # The proxy's address as the panel sees it; only requests from it may use the public name.
    trusted_proxies: tuple[str, ...] = ("127.0.0.1", "::1")
    # A folder the panel can write, for servers added or removed on its Servers page (see serverstore.py).
    servers_store: str | None = None
    # The node the panel runs on (the servers file's "node", written by mx.py sync): its public address, where calls
    # go, and the folder for the Certificates page (certs.py). Empty when the panel runs on its own.
    node: dict | None = None


def make_config(merged: dict, sid: str, bind: str, port: int, hours: int, source: str = "file") -> Config:
    """One server's Config from a servers-file entry (or a server added in the panel). Field names as in Config."""
    name = merged.get("server_name") or ""
    return Config(
        synapse_url=str(merged.get("synapse_url", "http://localhost:8008")).rstrip("/"),
        server_name=name, bind=bind, port=port,
        db_path=merged.get("db_path") or f"./panel-{sid}.db",
        media_path=merged.get("media_path") or None, data_path=merged.get("data_path") or None,
        outside_checks=bool(merged.get("outside_checks", True)),
        federation_enabled=bool(merged.get("federation_enabled", False)),
        public_host=merged.get("public_host") or name, session_hours=hours,
        calls_enabled=bool(merged.get("calls_enabled", False)),
        livekit_url=(merged.get("livekit_url") or "").rstrip("/") or None,
        livekit_api_key=merged.get("livekit_api_key") or None, livekit_secret_file=merged.get("livekit_secret_file") or None,
        rtc_jwt_url=(merged.get("rtc_jwt_url") or "").rstrip("/") or None,
        id=sid, admin_token_file=merged.get("admin_token_file") or None,
        federation_dir=merged.get("federation_dir") or None, source=source,
    )


def public_settings() -> tuple[str | None, tuple[str, ...]]:
    """PANEL_PUBLIC_NAME and PANEL_TRUSTED_PROXIES, for the one-server (environment variable) setup."""
    proxies = tuple(x.strip() for x in os.environ.get("PANEL_TRUSTED_PROXIES", "").split(",") if x.strip())
    return (os.environ.get("PANEL_PUBLIC_NAME") or "").strip() or None, proxies or ("127.0.0.1", "::1")


def load_servers(path: str) -> HubConfig:
    """Reads the servers file:
    {"bind": "127.0.0.1", "port": 8090, "session_hours": 8, "operator_file": "/run/panel-operator/panel_operator",
     "defaults": {"calls_enabled": true, "livekit_url": "...", ...},          # shared by every server
     "servers": [{"id": "alpha", "server_name": "alpha.example.org", "synapse_url": "http://alpha-synapse:8008",
                  "admin_token_file": "...", "db_path": "/data/alpha.db", ...}, ...]}
    Server fields are Config's field names."""
    raw = json.loads(open(path).read())
    bind = raw.get("bind", "127.0.0.1")
    port = int(raw.get("port", 8090))
    hours = int(raw.get("session_hours", 8))
    known = {f.name for f in fields(Config)}
    defaults = raw.get("defaults", {})
    servers, seen = [], set()
    for entry in raw.get("servers", []):
        merged = {**defaults, **entry}
        unknown = set(merged) - known
        if unknown:
            raise SystemExit(f"Unknown setting(s) in {path}: {', '.join(sorted(unknown))}")
        sid = str(merged.get("id") or "").strip()
        if not sid or not sid.replace("-", "").isalnum() or sid in seen:
            raise SystemExit(f"Each server in {path} needs its own short id (letters, digits, dashes): {sid!r}")
        seen.add(sid)
        if not merged.get("server_name"):
            raise SystemExit(f"Server {sid} in {path} has no server_name")
        servers.append(make_config(merged, sid, bind, port, hours))
    if not servers:
        raise SystemExit(f"No servers in {path}")
    return HubConfig(bind=bind, port=port, session_hours=hours,
                     operators=tuple(raw.get("operators") or ()), servers=tuple(servers),
                     operator_file=raw.get("operator_file") or None,
                     public_name=(raw.get("public_name") or "").strip() or None,
                     trusted_proxies=tuple(raw.get("trusted_proxies") or ("127.0.0.1", "::1")),
                     servers_store=raw.get("servers_store") or None,
                     node=raw.get("node") if isinstance(raw.get("node"), dict) else None)
