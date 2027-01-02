"""New Matrix servers on this node, asked for on the panel's "Add a server" page.

The panel can't make one itself (it has no Docker and no root). It saves a wish in create/requests/<id>.json, its own
folder; root (mx.py create-requests, started by matrix-create.path) checks it again, runs new-group.sh, and reports in
create/status/<id>.json, which the panel only reads. Nobody types a key: new-group.sh makes the server's admin account
and hands the panel its key.
"""
import json
import os
import re
import time
from pathlib import Path

NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,30}$")                       # as in mx.py
DOMAIN_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")
NOT_STARTED_MS = 60_000        # root normally starts within a second
GIVEN_UP_MS = 30 * 60_000      # a run this old was cut off (the machine restarted)


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def clean_domain(raw) -> str | None:
    """'https://Chat.Example.org/' -> 'chat.example.org'; None if it isn't a domain name."""
    s = re.sub(r"^https?://", "", str(raw or "").strip().lower()).rstrip("/").rstrip(".")
    return s if len(s) <= 200 and DOMAIN_RE.match(s) and not s.replace(".", "").isdigit() else None


def pick_id(server_name: str, used: set[str]) -> str:
    """The server's short name on the node, from its domain: chat.example.org -> chat, or chat-2 if that's used."""
    label = server_name.split(":")[0].split(".")[0]
    base = "main" if label.isdigit() else label[:24].strip("-")
    if not NAME_RE.match(base):
        base = "s-" + base
    name, n = base, 2
    while name in used:
        name, n = f"{base}-{n}", n + 1
    return name


def writable(create_dir: str | None) -> bool:
    return bool(create_dir) and os.access(Path(create_dir) / "requests", os.W_OK)


def known_ids(create_dir: str) -> set[str]:
    """Ids asked for before, even if it failed: a half-made server may still hold that name."""
    return {f.stem for d in ("requests", "status") for f in (Path(create_dir) / d).glob("*.json")}


def job(create_dir: str | None) -> dict | None:
    """The newest request and how far it is: state waiting / working / failed / done."""
    if not create_dir:
        return None
    reqs = [r for r in map(_read, (Path(create_dir) / "requests").glob("*.json"))
            if NAME_RE.match(str(r.get("id"))) and isinstance(r.get("requested_ts"), int)]
    if not reqs:
        return None
    req = max(reqs, key=lambda r: r["requested_ts"])
    st = _read(Path(create_dir) / "status" / f"{req['id']}.json")
    out = {"id": req["id"], "server_name": req.get("server_name"), "state": "waiting", "step": None, "error": None, "log": []}
    now = int(time.time() * 1000)
    if st.get("request_ts") != req["requested_ts"]:
        if now - req["requested_ts"] > NOT_STARTED_MS:
            out.update(state="failed", error="This machine didn't start setting it up. Try again; if that doesn't help, run "
                                             "this on the server to see why: systemctl status matrix-create.path matrix-create.service")
        return out
    out.update({k: st.get(k) for k in ("state", "step", "error")}, log=[str(x) for x in st.get("log") or []])
    if out["state"] == "working" and now - (st.get("started_ts") or now) > GIVEN_UP_MS:
        out.update(state="failed", error="Setting it up was cut off. Try again: it picks up where it stopped.")
    return out


def clear(create_dir: str):
    for f in (Path(create_dir) / "requests").glob("*.json"):
        f.unlink(missing_ok=True)


def write_request(create_dir: str, sid: str, server_name: str, by: str):
    folder = Path(create_dir) / "requests"
    for f in folder.glob("*.json"):   # finished ones
        if f.stem != sid:
            f.unlink(missing_ok=True)
    tmp = folder / f"{sid}.tmp"
    tmp.write_text(json.dumps({"id": sid, "server_name": server_name, "requested_ts": int(time.time() * 1000),
                               "requested_by": by[:100]}) + "\n")
    os.replace(tmp, folder / f"{sid}.json")
