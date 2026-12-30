"""Settings, all from environment variables so the same image runs anywhere."""
import os
from dataclasses import dataclass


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
        )
