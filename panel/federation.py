"""Which other Matrix servers each server federates with, chosen in the panel.

The panel can't edit homeserver.yaml or restart Synapse itself (it runs as an unprivileged user with no Docker
access), so it hands the change over through two folders (federation_dir in the settings):

  requests/<id>.json   written by the panel: what the operator wants
  applied/<id>.json    written by root (mx.py federation, started by a systemd path unit): what Synapse now runs

Federation is allow-list only: Synapse's federation_domain_whitelist lists the servers this one may talk to, and
every other server is refused both ways. With the list empty (or federation off), the federation listener stays off.
"""
import json
import os
import re
import tempfile
import time
from pathlib import Path

# A Matrix server name: a DNS name with an optional port. No IP literals: servers here are always named.
SERVER_NAME = re.compile(r"^(?=.{1,253}(:|$))[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+(:\d{1,5})?$")
MAX_SERVERS = 200
NOTE_LEN = 120


def now_ms() -> int:
    return int(time.time() * 1000)


def clean_name(raw: str) -> str:
    name = str(raw or "").strip().lower().rstrip(".")
    if name.startswith("https://"):
        name = name[8:]
    name = name.split("/")[0]
    if not SERVER_NAME.match(name):
        raise ValueError(f"{raw!r} isn't a Matrix server name, e.g. chat.example.org")
    return name


def _read(path: Path) -> dict | None:
    try:
        with open(path, "rb") as f:
            raw = f.read(256 * 1024)
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


class FederationFiles:
    """One server's wanted and applied federation settings."""

    def __init__(self, folder: str | None, sid: str):
        self.folder = Path(folder) if folder else None
        self.sid = sid

    @property
    def managed(self) -> bool:
        """True when the node can apply changes (the folders are there)."""
        return bool(self.folder and (self.folder / "requests").is_dir())

    def wanted(self) -> dict:
        data = (_read(self.folder / "requests" / f"{self.sid}.json") if self.folder else None) or {}
        return {"enabled": bool(data.get("enabled")), "servers": list(data.get("servers") or []),
                "requested_ts": data.get("requested_ts"), "requested_by": data.get("requested_by")}

    def applied(self) -> dict | None:
        return _read(self.folder / "applied" / f"{self.sid}.json") if self.folder else None

    def save(self, wanted: dict, who: str) -> dict:
        if not self.managed:
            raise RuntimeError("This node can't change federation from the panel yet (no federation folder).")
        out = {"enabled": bool(wanted["enabled"]), "servers": wanted["servers"], "requested_ts": now_ms(),
               "requested_by": who}
        folder = self.folder / "requests"
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=f".{self.sid}.", suffix=".tmp")
        with os.fdopen(fd, "w") as f:
            json.dump(out, f, indent=1)
        os.chmod(tmp, 0o600)
        os.replace(tmp, folder / f"{self.sid}.json")   # one rename: the path unit sees a whole file
        return out

    def allowed_now(self) -> list[str]:
        a = self.applied()
        return list(a.get("allowed") or []) if a and a.get("enabled") else []

    def is_on(self, fallback: bool) -> bool:
        """Is federation running on this server right now (by the last applied change)?"""
        a = self.applied()
        if a is None:
            return fallback
        return bool(a.get("enabled") and a.get("allowed"))


def allowed_list(servers: list[dict]) -> list[str]:
    return sorted({s["name"] for s in servers if s.get("enabled")})
