"""Servers added or removed on the panel's Servers page, kept in a folder the panel owns:

  <folder>/servers.json       {"added": {"<id>": {settings}}, "removed": ["<id of a servers-file server>", ...]}
  <folder>/keys/<id>.token    the admin access token for a server added here (chmod 600, never sent to the page)
  <folder>/keys/<id>.livekit  its LiveKit API secret, if one was given
  <folder>/<id>.db            its records (activity log, snapshots, invite notes)

The servers file (PANEL_SERVERS_FILE, made on the server, e.g. by mx.py sync) is never changed: removing one of its
servers here only hides it from the panel ("removed"), and it can be shown again. Removing a server never touches
the Matrix server itself.
"""
import json
import os
import re
import threading
from pathlib import Path

ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}$")
DOMAIN_RE = re.compile(r"^(?=.{1,253}(:\d{1,5})?$)[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*(:\d{1,5})?$")
URL_RE = re.compile(r"^(https?)://[A-Za-z0-9.\-\[\]:]+(/[A-Za-z0-9._~\-/]*)?$")
WS_URL_RE = re.compile(r"^(https?|wss?)://[A-Za-z0-9.\-\[\]:]+(/[A-Za-z0-9._~\-/]*)?$")
TOKEN_RE = re.compile(r"^[\x21-\x7e]{8,1024}$")   # printable, no spaces
MAX_ADDED = 50
# Names the page uses for its own addresses (#/all, #/servers), so no server may have them as its id.
RESERVED_IDS = ("all", "servers", "new", "connect", "manage")
# The settings the Servers page may set. Paths the panel writes (db_path, federation_dir) and key files are its own.
FIELDS = ("server_name", "synapse_url", "public_host", "media_path", "data_path", "outside_checks", "federation_enabled",
          "calls_enabled", "livekit_url", "livekit_api_key", "rtc_jwt_url")


class FormError(ValueError):
    pass


class StoreError(Exception):
    """The panel's servers.json can't be read."""


def clean_entry(body: dict) -> dict:
    """The settings from the Add/Edit form, checked. Raises FormError with a message for the page."""
    def text(k, n=300):
        v = body.get(k)
        v = "" if v is None else str(v).strip()
        if len(v) > n:
            raise FormError(f"{k} is too long.")
        return v

    e = {}
    name = text("server_name").lower()
    if not DOMAIN_RE.match(name):
        raise FormError("Type the Matrix server name, like chat.example.org (the part after the : in user IDs).")
    e["server_name"] = name
    url = text("synapse_url").rstrip("/")
    if url and not URL_RE.match(url):
        raise FormError("The Synapse address must look like http://127.0.0.1:8008 or https://matrix.example.org.")
    e["synapse_url"] = url or None   # None: the panel finds it from the server name before saving (discover.py)
    host = text("public_host").lower()
    if host and not DOMAIN_RE.match(host):
        raise FormError("The public address must be a host name, like chat.example.org.")
    e["public_host"] = host or name
    for k in ("media_path", "data_path"):
        p = text(k)
        if p and (not p.startswith("/") or "\x00" in p or ".." in p.split("/")):
            raise FormError("Disk folders must be full paths, like /var/lib/synapse/media_store.")
        e[k] = p or None
    for k, default in (("outside_checks", True), ("federation_enabled", False), ("calls_enabled", False)):
        e[k] = bool(body.get(k, default))
    for k in ("livekit_url", "rtc_jwt_url"):
        u = text(k).rstrip("/")
        if u and not (WS_URL_RE if k == "livekit_url" else URL_RE).match(u):
            raise FormError(f"{'The LiveKit address' if k == 'livekit_url' else 'The call sign-in address'} isn't a web address.")
        e[k] = u or None
    key = text("livekit_api_key", 200)
    if key and not re.match(r"^[\x21-\x7e]{1,200}$", key):
        raise FormError("The LiveKit API key has spaces or odd characters in it.")
    e["livekit_api_key"] = key or None
    return e


def clean_secret(raw, what: str) -> str | None:
    v = "" if raw is None else str(raw).strip()
    if not v:
        return None
    if not TOKEN_RE.match(v):
        raise FormError(f"That {what} doesn't look right (8 or more characters, no spaces).")
    return v


class ServerStore:
    def __init__(self, folder: str):
        self.dir = Path(folder)
        self.keys = self.dir / "keys"
        self.file = self.dir / "servers.json"
        self.lock = threading.Lock()

    def writable(self) -> bool:
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            self.keys.mkdir(mode=0o700, exist_ok=True)
            return os.access(self.dir, os.W_OK) and os.access(self.keys, os.W_OK)
        except OSError:
            return False

    def read(self) -> dict:
        try:
            raw = json.loads(self.file.read_text())
        except FileNotFoundError:
            raw = {}
        except (OSError, ValueError) as e:
            raise StoreError(f"Can't read {self.file}: {e}")
        added = raw.get("added") if isinstance(raw.get("added"), dict) else {}
        removed = [x for x in raw.get("removed") or [] if isinstance(x, str)]
        return {"added": {k: v for k, v in added.items() if ID_RE.match(k) and isinstance(v, dict)}, "removed": removed}

    def write(self, data: dict):
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.file.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(data, indent=2, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.file)

    # ---- files for one server added here ----

    def db_path(self, sid: str) -> str:
        return str(self.dir / f"{sid}.db")

    def token_path(self, sid: str) -> str:
        return str(self.keys / f"{sid}.token")

    def secret_path(self, sid: str) -> str:
        return str(self.keys / f"{sid}.livekit")

    def save_secret(self, path: str, value: str):
        self.keys.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(value + "\n")
        os.replace(tmp, path)

    def settings(self, sid: str, entry: dict) -> dict:
        """A server added here, as servers-file settings (for make_config)."""
        s = {k: entry.get(k) for k in FIELDS}
        s["db_path"] = self.db_path(sid)
        s["admin_token_file"] = self.token_path(sid)
        if Path(self.secret_path(sid)).exists():
            s["livekit_secret_file"] = self.secret_path(sid)
        return s


def delete_db(path: str) -> tuple[list[str], list[str]]:
    """Deletes a records database and SQLite's side files. (deleted, could not delete)."""
    gone, kept = [], []
    for p in (path, path + "-wal", path + "-shm", path + "-journal"):
        try:
            os.unlink(p)
            gone.append(p)
        except FileNotFoundError:
            pass
        except OSError:
            kept.append(p)
    return gone, kept


def delete_file(path: str) -> bool:
    """Deletes a file; True if it's gone (or never was)."""
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError:
        return False
    return True
