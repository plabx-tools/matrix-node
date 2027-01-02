#!/usr/bin/env python3
"""Helper for the Matrix node. Run as root on the server. Prints no secrets, except `operator password`.

  mx.py node-secrets              make the node's LiveKit keys and the panel's operator account (kept if they exist)
  mx.py operator [new|set]        the panel's operator account (username admin): make it if missing with a random
                                  40-character password, make a new random one, or type your own
  mx.py operator password         show where the panel opens and the operator's username and password (the one mx.py
                                  made). Changed in the panel since: says so, as the server no longer knows it.
                                  Short form, from any folder: matrix-login (matrix-login new: a new password)
  mx.py new-group NAME DOMAIN     make /opt/matrix-groups/NAME: settings, passwords, ports (kept if they exist)
  mx.py token NAME                sign in as the group's admin and save the panel's admin key for it
  mx.py panel-host [NAME|off]     open the panel at https://NAME through Caddy (sign-in lockout on), or back to
                                  SSH tunnel only. No argument: show it. Then: mx.py sync and restart caddy + panel
  mx.py sync                      rewrite the shared Caddyfile, livekit.yaml and panel-servers.json from the groups
  mx.py federation [NAME] [--force]
                                  apply the federation changes saved in the panel: rewrite each group's allow-list
                                  in homeserver.yaml and restart its Synapse (started by matrix-federation.path)
  mx.py connect NAME SERVER [--note TEXT]
                                  allow SERVER for group NAME (the same list as the panel), apply it, and check
                                  that SERVER is reachable and allows NAME back
  mx.py disconnect NAME SERVER    stop federating with SERVER (it stays on the list, switched off)
  mx.py check NAME SERVER         only the checks, no change
  mx.py list                      the groups, their server names and ports
  mx.py exposure                  every way past SSH to the panel or Matrix services: ports beyond localhost
                                  (internet, LAN, any VPN), Docker version, SSH logins

A new node (setup-node.sh runs these):
  mx.py node-setup [--ip IP] [--panel-host NAME] [--rtc-host NAME]
                                  write node.json: this machine's public IPv4 address, where calls go (default: the
                                  IP address) and where the panel opens (default: https://IP:8443)
  mx.py server-name NAME ARG      the server name NAME gets: ARG itself (a domain), or "ip" for this machine's IP
                                  address (the first group) or IP:8449, IP:8450... (later ones)
  mx.py create-requests           make the Matrix servers asked for in the panel (started by matrix-create.path)
  mx.py livekit-cert              restart LiveKit if Caddy renewed the calls certificate (a timer, every 6 hours)
  mx.py certs                     read Caddy's log for certificates it couldn't get (and why) for the panel's
                                  Certificates page, and do a retry asked for there: restart Caddy, which asks
                                  Let's Encrypt again at once (matrix-certs.path, and the 6-hour timer)
  mx.py firewall-ports            the extra ports this node opens (IP-address servers and the panel on :8443)
  mx.py rtc-host                  where calls go

Layout: /opt/matrix (shared: Caddy, LiveKit, matrix-node) and /opt/matrix-groups/<name> (one group each).
"""
import base64
import fcntl
import getpass
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

NODE = Path(os.environ.get("MX_NODE_DIR", "/opt/matrix"))
GROUPS = Path(os.environ.get("MX_GROUPS_DIR", "/opt/matrix-groups"))
# This node's own settings, written once by setup-node.sh (mx.py node-setup): {"ip": "203.0.113.5", "rtc_host": ...}.
# Missing (the first node, made before there was a setup script): calls at rtc.boxi.io, no IP-address servers.
NODE_FILE = NODE / "node.json"


def node_conf() -> dict:
    try:
        data = json.loads(NODE_FILE.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


RTC_HOST = os.environ.get("MX_RTC_HOST") or node_conf().get("rtc_host") or "rtc.boxi.io"
TEMPLATE = NODE / "group-template"
SYNAPSE_UID = 991
POSTGRES_UID = 70
PANEL_UID = 10001   # the matrix-node image runs as this user
NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
DOMAIN_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")
# Federation chosen in the panel: it writes requests/<group>.json (it owns that folder); this script writes
# applied/<group>.json (root's; the panel only reads it). See matrix-node/panel/federation.py.
FED = NODE / "federation"
FED_MAX = 200
# The panel's public name, if it's opened to the internet (mx.py panel-host). Missing: SSH tunnel only.
PANEL_HOST_FILE = NODE / "panel_host"
# Matrix servers asked for in the panel: it writes create/requests/<group>.json (its folder); this script makes the
# group and reports in create/status/<group>.json (root's; the panel only reads it). See matrix-node/panel/create.py.
CREATE = NODE / "create"
CERTS = NODE / "certs"
CERTS_RETRY_GAP = 300   # seconds: at most one Caddy restart this often (Let's Encrypt limits failed tries)
MAX_GROUPS = 20

# Servers without a domain name use the node's IP address, with a Let's Encrypt certificate for the address itself
# (six-day "shortlived" certificates, which Caddy renews by itself). The first such server is the bare address: phones
# use https://IP (443) and other Matrix servers reach it on IP:8448, as the Matrix spec says for an IP address. Later
# ones are IP:8449, IP:8450...: phones and other servers both use that port. The panel opens at https://IP:8443.
IP_FED_PORT = 8448
IP_PORTS = range(8449, 8460)
PANEL_IP_PORT = 8443


def die(msg):
    sys.exit("mx.py: " + msg)


def is_ipv4(s: str) -> bool:
    try:
        ipaddress.IPv4Address(s)
        return True
    except ValueError:
        return False


def split_name(name: str) -> tuple[str, int | None]:
    """'1.2.3.4:8449' -> ('1.2.3.4', 8449); 'chat.example.org' -> ('chat.example.org', None)."""
    host, sep, port = name.rpartition(":")
    if sep and port.isdigit():
        return host, int(port)
    return name, None


def node_ip() -> str | None:
    """The node's public IPv4 address from node.json (setup-node.sh). Set: servers may be named by it."""
    ip = str(node_conf().get("ip") or "")
    return ip if is_ipv4(ip) else None


def detected_ip() -> str | None:
    """The address this machine sends from (the public one on most servers; a private one behind NAT)."""
    out = run_out(["ip", "-4", "-o", "route", "get", "1.1.1.1"])
    ip = out.split(" src ")[1].split()[0] if " src " in out else ""
    return ip if is_ipv4(ip) else None


def public_ip() -> str | None:
    return node_ip() or detected_ip()


def is_ip_name(name: str) -> bool:
    return is_ipv4(split_name(name)[0])


def server_name_problem(name: str) -> str | None:
    """Why NAME can't be a group's Matrix server name on this node, or None. A domain, or this node's IP address
    (bare, or with one of the IP_PORTS)."""
    host, port = split_name(name)
    if is_ipv4(host):
        ip = node_ip()
        if not ip:
            return "this node has no IP address set for servers without a domain (setup-node.sh sets it)"
        if host != ip:
            return f"{host} isn't this node's address ({ip})"
        if port is not None and port not in IP_PORTS:
            return f"use {ip} or {ip}:{IP_PORTS[0]}…{IP_PORTS[-1]}"
        return None
    if port is not None or not DOMAIN_RE.match(name) or len(name) > 200:
        return f"not a domain name: {name}"
    if name == RTC_HOST or name == panel_host():
        return f"{name} is already used for calls or the panel"
    return None


def next_ip_name(taken: set[str]) -> str | None:
    """The next free server name on the node's IP address: the bare address first, then IP:8449, IP:8450..."""
    ip = node_ip()
    if not ip:
        return None
    for name in [ip] + [f"{ip}:{p}" for p in IP_PORTS]:
        if name not in taken:
            return name
    return None


def resolve_server_name(group: str, arg: str) -> str:
    """ARG for new-group: a domain, an IP name, or "ip" (this node's address; an existing group keeps its name)."""
    arg = arg.strip().lower().rstrip(".")
    gs = groups()
    mine = next((g for g in gs if g["name"] == group), None)
    if arg == "ip":
        if mine and is_ip_name(mine["domain"]):
            return mine["domain"]
        name = next_ip_name({g["domain"] for g in gs})
        if not name:
            die("no IP address name left: this node has no IP address set (setup-node.sh), or every port is used")
        return name
    problem = server_name_problem(arg)
    if problem:
        die(problem)
    return arg


def dns_problem(domain: str) -> str | None:
    """Does DOMAIN point at this node? Caddy can't get its certificate otherwise. None: it does (or no IP to check)."""
    ip = public_ip()
    if not ip or is_ip_name(domain):
        return None
    try:
        found = sorted({a[4][0] for a in socket.getaddrinfo(domain, 443, socket.AF_INET, socket.SOCK_STREAM)})
    except (OSError, UnicodeError):
        return f"{domain} doesn't resolve yet. Add a DNS A record pointing it at {ip} (no proxy), then try again."
    if ip not in found:
        return (f"{domain} points at {', '.join(found)}, not at this server ({ip}). Point its A record here "
                f"(on Cloudflare: DNS only, no proxy), then try again.")
    return None


def gen(path: Path, nbytes: int):
    if not path.exists() or not path.read_text().strip():
        path.write_text(secrets.token_urlsafe(nbytes) + "\n")


def env_of(group_dir: Path) -> dict:
    out = {}
    for line in (group_dir / ".env").read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def groups() -> list[dict]:
    """Every group folder with a .env, in name order."""
    if not GROUPS.is_dir():
        return []
    out = []
    for d in sorted(GROUPS.iterdir()):
        if (d / ".env").is_file():
            e = env_of(d)
            out.append({"name": e["GROUP"], "domain": e["SERVER_NAME"], "synapse_port": int(e["SYNAPSE_PORT"]),
                        "jwt_port": int(e["JWT_PORT"]), "dir": d})
    return out


def check_password(password: str, stored: str) -> bool:
    """The same check as matrix-node's panel/opauth.py."""
    try:
        kind, n, r, p, salt, want = stored.split("$")
        n, r, p = int(n), int(r), int(p)
        if kind != "scrypt" or not (2 ** 10 <= n <= 2 ** 20 and 1 <= r <= 32 and p == 1):
            return False
        want = base64.b64decode(want)
        dk = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=n, r=r, p=p,
                            maxmem=2 * 128 * n * r + 2 ** 20, dklen=len(want))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(dk, want)


def hash_password(password: str) -> str:
    """The same format as matrix-node's panel/opauth.py: scrypt$n$r$p$salt$hash."""
    n, r, p = 2 ** 15, 8, 1
    salt = os.urandom(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=2 * 128 * n * r + 2 ** 20, dklen=32)
    return f"scrypt${n}${r}${p}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def render(src: Path, out: Path, vals: dict):
    t = src.read_text()
    for k, v in vals.items():
        t = t.replace(k, v)
    left = sorted(set(re.findall(r"__[A-Z_]+__", t)))
    if left:
        die(f"unfilled value(s) left in {out}: {left}")
    out.write_text(t)


# ---- commands ----

def node_secrets():
    priv = NODE / "private"
    priv.mkdir(mode=0o700, exist_ok=True)
    (priv / "tokens").mkdir(mode=0o700, exist_ok=True)
    os.chown(priv / "tokens", PANEL_UID, PANEL_UID)
    gen(priv / "livekit_peerchat", 48)
    gen(priv / "livekit_panel", 48)
    # Containers read these as their own users; /opt/matrix itself is root-only (700), so nobody else on the host can.
    for n in ("livekit_peerchat", "livekit_panel"):
        os.chmod(priv / n, 0o644)
    operator()
    federation_dirs()
    create_dirs()
    print("Node keys ready")


def federation_dirs():
    FED.mkdir(mode=0o755, exist_ok=True)
    (FED / "requests").mkdir(mode=0o700, exist_ok=True)
    os.chown(FED / "requests", PANEL_UID, PANEL_UID)
    os.chmod(FED / "requests", 0o700)
    (FED / "applied").mkdir(mode=0o755, exist_ok=True)
    os.chown(FED / "applied", 0, 0)
    os.chmod(FED / "applied", 0o755)


def create_dirs():
    """create/requests (the panel's), create/status (root's, the panel reads it), create/logs (root only)."""
    CREATE.mkdir(mode=0o755, exist_ok=True)
    os.chmod(CREATE, 0o755)
    (CREATE / "requests").mkdir(mode=0o700, exist_ok=True)
    os.chown(CREATE / "requests", PANEL_UID, PANEL_UID)
    os.chmod(CREATE / "requests", 0o700)
    (CREATE / "status").mkdir(mode=0o755, exist_ok=True)
    os.chown(CREATE / "status", 0, 0)
    os.chmod(CREATE / "status", 0o755)
    (CREATE / "logs").mkdir(mode=0o700, exist_ok=True)


OPERATOR = "admin"
OLD_OPERATOR = "operator"   # the name before; renamed to admin (same password) the next time mx.py runs
PW_SETS = ("ABCDEFGHJKLMNPQRSTUVWXYZ", "abcdefghijkmnopqrstuvwxyz", "23456789", "!#$%&*+-=?@^_~")
PW_LEN = 40
PW_MIN = 16   # one you type (the panel asks the same)
# The hash lives in a folder of its own that the panel's user owns, so the panel can replace it when the operator
# changes the password. Mounted at /run/panel-operator; private/ itself stays root's.
OP_DIR = NODE / "private" / "panel-operator"
OP_HASH = OP_DIR / "panel_operator"
OP_PW = NODE / "private" / "operator_password"   # root only; the password mx.py made, until changed in the panel


def random_password(length: int = PW_LEN) -> str:
    """length characters (40 or more) from upper and lower case letters, digits and symbols, at least one of each.
    Look-alikes (O 0 I l 1) and characters that trip up shells or config files (quotes, \\, spaces) are left out."""
    if length < 40:
        die("operator passwords are 40 or more characters")
    everything = "".join(PW_SETS)
    while True:
        pw = "".join(secrets.choice(everything) for _ in range(length))
        if all(any(c in s for c in pw) for s in PW_SETS):
            return pw


def operator_dir():
    """private/panel-operator, owned by the panel's user. Moves the hash from where it used to be (private/
    panel_operator) and renames the old operator username to admin; the password stays the same."""
    priv = NODE / "private"
    priv.mkdir(mode=0o700, exist_ok=True)
    OP_DIR.mkdir(mode=0o700, exist_ok=True)
    os.chown(OP_DIR, PANEL_UID, PANEL_UID)
    os.chmod(OP_DIR, 0o700)
    old = priv / "panel_operator"
    if old.is_file() and not old.is_symlink():
        if not OP_HASH.exists():
            os.replace(old, OP_HASH)
            print(f"Moved the operator's password hash to {OP_HASH}")
        else:
            old.unlink()
    line = read_operator()
    if line and line[0] == OLD_OPERATOR:
        write_hash(OPERATOR, line[1])
        print(f"Renamed the panel's operator from {OLD_OPERATOR} to {OPERATOR} (same password)")


def read_operator() -> tuple[str, str] | None:
    try:
        name, _, stored = OP_HASH.read_text().strip().partition(":")
    except OSError:
        return None
    return (name, stored) if name and stored.startswith("scrypt$") else None


def write_hash(name: str, stored: str):
    tmp = OP_DIR / "panel_operator.new"
    tmp.write_text(f"{name}:{stored}\n")
    os.chown(tmp, PANEL_UID, PANEL_UID)
    os.chmod(tmp, 0o600)
    os.replace(tmp, OP_HASH)   # same file name: the panel reads it at each sign-in, no restart needed


def operator(how: str = ""):
    """The panel's own sign-in. It manages every group with the groups' admin keys; no group's password opens it.
    private/panel-operator/panel_operator holds only a hash (the panel's user reads it, and rewrites it when the
    operator changes the password in the panel); private/operator_password the password mx.py made (root only).
    how: "" keeps an existing one, "new" makes a new random password, "set" asks for one."""
    operator_dir()
    if how == "" and read_operator():
        return
    if how == "set":
        pw = getpass.getpass(f"New operator password ({PW_MIN} or more characters): ")
        if len(pw) < PW_MIN:
            die(f"use at least {PW_MIN} characters")
        if pw != pw.strip():
            die("don't start or end the password with a space")
        if getpass.getpass("Again: ") != pw:
            die("the two passwords differ")
        OP_PW.unlink(missing_ok=True)   # you chose it, so it isn't kept on the server
    else:
        pw = random_password()
        tmp = OP_PW.with_name("operator_password.new")
        tmp.unlink(missing_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(pw + "\n")
        os.replace(tmp, OP_PW)
    write_hash(OPERATOR, hash_password(pw))
    print(f"Panel operator ready: username {OPERATOR}, "
          + ("password the one you typed" if how == "set" else "see the password with: matrix-login"))


def operator_password():
    """Prints where the panel opens and the operator's username and password, if the server still knows it.
    release/deploy.sh drops the line starting "Password:", so keep the password on that line only."""
    operator_dir()
    line = read_operator()
    if not line:
        die("no operator account yet. Make one with: mx.py operator")
    ph = panel_host()
    print(f"Panel:    https://{ph}" if ph else
          f"Panel:    http://localhost:8090 after, on your computer: ssh -L 8090:localhost:8090 root@{node_ip() or '<this server>'}")
    if not groups():
        print("          (it starts with the first Matrix server: cd /opt/matrix && ./new-group.sh NAME DOMAIN)")
    try:
        pw = OP_PW.read_text().strip()
    except FileNotFoundError:
        pw = None
    if pw and check_password(pw, line[1]):
        print(f"Username: {line[0]}")
        print(f"Password: {pw}")
        return
    if pw:
        OP_PW.unlink()   # out of date: the password was changed in the panel
    die(f"Username: {line[0]}. The password isn't kept on the server: it was changed in the panel or typed with "
        "mx.py operator set. If it's lost, make a new random one with: matrix-login new   (works at once, no restart)")


def new_group(name: str, domain: str):
    if not NAME_RE.match(name):
        die("group name: lowercase letters, digits and dashes, starting with a letter")
    problem = server_name_problem(domain)
    if problem:
        die(problem)
    GROUPS.mkdir(mode=0o700, exist_ok=True)
    d = GROUPS / name
    taken = [g for g in groups() if g["name"] != name]
    if any(g["domain"] == domain for g in taken):
        die(f"{domain} already belongs to another group")
    d.mkdir(mode=0o700, exist_ok=True)
    if (d / ".env").exists():
        e = env_of(d)
        if e["SERVER_NAME"] != domain:
            die(f"{name} is already {e['SERVER_NAME']}; a Matrix server's name can't change")
        sp, jp = int(e["SYNAPSE_PORT"]), int(e["JWT_PORT"])
    else:
        used_s = {g["synapse_port"] for g in taken}
        used_j = {g["jwt_port"] for g in taken}
        sp = next(p for p in range(8101, 8200) if p not in used_s)
        jp = next(p for p in range(8201, 8300) if p not in used_j)
    (d / ".env").write_text(f"# This group's settings (made by mx.py new-group).\nGROUP={name}\nSERVER_NAME={domain}\n"
                            f"SYNAPSE_PORT={sp}\nJWT_PORT={jp}\nRTC_HOST={RTC_HOST}\n")
    shutil.copy(TEMPLATE / "compose.yaml", d / "compose.yaml")
    priv = d / "private"
    priv.mkdir(mode=0o700, exist_ok=True)
    for n, size in (("pg_password", 32), ("registration_secret", 48), ("macaroon_secret", 48), ("form_secret", 48),
                    ("admin_password", 18)):
        gen(priv / n, size)
    (priv / "panel_admin_token").touch()
    reg = priv / "lk-jwt-registration.yaml"
    if not reg.exists() or not reg.read_text().strip():
        reg.write_text(f'''id: lk-jwt-service
as_token: "{secrets.token_hex(32)}"
hs_token: "{secrets.token_hex(32)}"
sender_localpart: _lk_jwt_service
namespaces:
  users:
    - exclusive: false
      regex: ".*"
url: null
io.element.msc4502.scopes: ["urn:matrix:client:io.element.msc4502:rooms:is_joined"]
io.element.msc4512.proxy_prefix: "rtc/livekit"
io.element.msc4512.proxy_url: "http://lk-jwt:8080"
''')
    os.chmod(reg, 0o644)
    os.chown(priv / "pg_password", POSTGRES_UID, POSTGRES_UID)
    os.chmod(priv / "pg_password", 0o600)
    for n in ("registration_secret", "macaroon_secret", "form_secret", "admin_password", "panel_admin_token"):
        os.chmod(priv / n, 0o600)
    syn = d / "synapse"
    syn.mkdir(exist_ok=True)
    (syn / "media_store").mkdir(exist_ok=True)
    p = lambda n: (priv / n).read_text().strip()
    render(TEMPLATE / "templates" / "homeserver.yaml", syn / "homeserver.yaml", {
        "__SERVER_NAME__": domain, "__GROUP__": name, "__RTC_HOST__": RTC_HOST,
        "__PG_PASSWORD__": p("pg_password"), "__REGISTRATION_SECRET__": p("registration_secret"),
        "__MACAROON_SECRET__": p("macaroon_secret"), "__FORM_SECRET__": p("form_secret")})
    # Running this again rewrites homeserver.yaml from the template: keep the federation the panel last applied.
    try:
        kept = json.loads((FED / "applied" / f"{name}.json").read_text()).get("allowed") or []
    except (OSError, ValueError):
        kept = []
    if kept:
        hs = syn / "homeserver.yaml"
        hs.write_text(federation_yaml(hs.read_text(), kept))
    shutil.copy(TEMPLATE / "templates" / "log.config", syn / "log.config")
    for root, dirs, files in os.walk(syn):
        for x in dirs + files:
            os.chown(os.path.join(root, x), SYNAPSE_UID, SYNAPSE_UID)
    os.chown(syn, SYNAPSE_UID, SYNAPSE_UID)
    os.chmod(syn / "homeserver.yaml", 0o600)
    print(f"Group {name} ready: {domain}, Synapse on 127.0.0.1:{sp}, call tickets on 127.0.0.1:{jp}")


def token(name: str):
    g = next((g for g in groups() if g["name"] == name), None) or die(f"no group {name}")
    priv = g["dir"] / "private"
    if (priv / "panel_admin_token").read_text().strip():
        print(f"{name}: the panel already has an admin key")
        return
    body = json.dumps({"type": "m.login.password", "identifier": {"type": "m.id.user", "user": "admin"},
                       "password": (priv / "admin_password").read_text().strip(),
                       "initial_device_display_name": "matrix-node (background checks)"}).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{g['synapse_port']}/_matrix/client/v3/login", body,
                                 {"Content-Type": "application/json"})
    tok = json.load(urllib.request.urlopen(req, timeout=30))["access_token"]
    (priv / "panel_admin_token").write_text(tok + "\n")
    print(f"{name}: panel admin key saved")


def certs_dirs():
    """certs/requests (the panel's: a retry), certs/status (root's report; the panel reads it)."""
    CERTS.mkdir(mode=0o755, exist_ok=True)
    os.chmod(CERTS, 0o755)
    (CERTS / "requests").mkdir(mode=0o700, exist_ok=True)
    os.chown(CERTS / "requests", PANEL_UID, PANEL_UID)
    os.chmod(CERTS / "requests", 0o700)
    (CERTS / "status").mkdir(mode=0o755, exist_ok=True)
    os.chown(CERTS / "status", 0, 0)
    os.chmod(CERTS / "status", 0o755)


def panel_host() -> str | None:
    try:
        name = PANEL_HOST_FILE.read_text().strip().lower()
    except OSError:
        return None
    return name if panel_host_ok(name) else None


def panel_host_ok(name: str) -> bool:
    """A domain, or this node's IP address with the panel's port (IP:8443)."""
    host, port = split_name(name)
    if is_ipv4(host):
        return host == node_ip() and port == PANEL_IP_PORT
    return port is None and bool(DOMAIN_RE.match(name))


def set_panel_host(arg: str | None, then_sync: bool = True):
    if arg is None:
        ph = panel_host()
        print(f"The panel is at https://{ph} (and by SSH tunnel)." if ph else "The panel is reachable by SSH tunnel only.")
        return
    if arg == "off":
        PANEL_HOST_FILE.unlink(missing_ok=True)
        print("Panel back to SSH tunnel only.")
    else:
        name = arg.strip().lower()
        if name == "ip" and node_ip():
            name = f"{node_ip()}:{PANEL_IP_PORT}"
        if not panel_host_ok(name):
            die(f"not a domain name (or {node_ip() or 'IP'}:{PANEL_IP_PORT} for this node's IP address): {arg}")
        if name in {g["domain"] for g in groups()} or name == RTC_HOST:
            die(f"{name} is already used by a group or for calls: give the panel a name of its own")
        PANEL_HOST_FILE.write_text(name + "\n")
        os.chmod(PANEL_HOST_FILE, 0o644)
        print(f"Panel at https://{name}." + ("" if is_ip_name(name) else
                                             " Point its DNS at this server first, so Caddy can get the certificate."))
    if then_sync:
        sync()
        print("Now: docker compose up -d --force-recreate caddy matrix-node   (in /opt/matrix)")


# A certificate for an IP address: Let's Encrypt gives those only with its six-day "shortlived" profile (Caddy
# renews them by itself). Without this, Caddy would use its own local authority, which phones don't trust.
IPCERT = ["# Let's Encrypt certificates for this node's IP address: only its six-day \"shortlived\" profile has them.",
          "(ipcert) {", "\ttls {", "\t\tissuer acme {", "\t\t\tprofile shortlived", "\t\t}", "\t}", "}", ""]


def group_routes(g: dict) -> list[str]:
    """The inside of a group's site block, without the final 404."""
    name = g["domain"]
    client = json.dumps({"m.homeserver": {"base_url": f"https://{name}"},
                         "org.matrix.msc4143.rtc_foci": [{"type": "livekit",
                                                          "livekit_service_url": f"https://{RTC_HOST}/{g['name']}/livekit/jwt"}]},
                        separators=(",", ":"))
    up = f"127.0.0.1:{g['synapse_port']}"
    out = ["\theader /.well-known/matrix/* Content-Type application/json",
           "\theader /.well-known/matrix/* Access-Control-Allow-Origin *",
           "\t# Where phones find the server and where calls go.",
           f"\thandle /.well-known/matrix/client {{\n\t\trespond `{client}`\n\t}}"]
    if is_ip_name(name):
        out += ["\t# Named by an IP address: other Matrix servers come straight to "
                + (f"{name}" if split_name(name)[1] else f"port {IP_FED_PORT}") + " (no .well-known/matrix/server)."]
    else:
        server = json.dumps({"m.server": f"{name}:443"}, separators=(",", ":"))
        out += ["\t# For the call-ticket service's sign-in check (OpenID), and for the servers this group federates with",
                "\t# (chosen in the panel; Synapse refuses every other server).",
                f"\thandle /.well-known/matrix/server {{\n\t\trespond `{server}`\n\t}}"]
    out += ["\t# The client API. The admin API is NOT published, except invites (list/make/cancel) for PeerChat's",
            "\t# Admin section; Synapse refuses those to anyone who isn't this server's admin. No dots: no \"../\".",
            f"\thandle /_matrix/* {{\n\t\treverse_proxy {up}\n\t}}",
            f"\thandle /_synapse/client/* {{\n\t\treverse_proxy {up}\n\t}}",
            "\t@invites path_regexp ^/_synapse/admin/v1/registration_tokens(/new|/[A-Za-z0-9_-]{1,64})?$",
            f"\thandle @invites {{\n\t\treverse_proxy {up}\n\t}}"]
    return out


def rtc_routes(gs: list[dict], shared: bool) -> list[str]:
    """Calls: each group's call-ticket service, and LiveKit's signalling. shared: the site also serves other things
    (an IP address), so LiveKit gets only its own paths (/rtc...), not everything else."""
    out = []
    for g in gs:
        out += [f"\t# group {g['name']}: its own call-ticket service",
                f"\thandle_path /{g['name']}/livekit/jwt/* {{\n\t\treverse_proxy 127.0.0.1:{g['jwt_port']}\n\t}}"]
    out += ["\t# LiveKit signalling (WebSocket). Media goes direct on 7881/tcp and 50100-50200/udp."]
    out += ["\thandle /rtc* {\n\t\treverse_proxy 127.0.0.1:7880\n\t}"] if shared else \
           ["\thandle {\n\t\treverse_proxy 127.0.0.1:7880\n\t}"]
    return out


def caddyfile(gs: list[dict]) -> str:
    out = ["# HTTPS for every group on this node. Made by mx.py sync from /opt/matrix-groups: don't edit by hand.",
           "{", "\tadmin off", "}", ""]
    ph = panel_host()
    ip_sites = any(is_ip_name(x) for x in [g["domain"] for g in gs] + [RTC_HOST, ph or ""])
    if ip_sites:
        out += IPCERT
    tls = lambda addr: ["\timport ipcert"] if is_ip_name(addr) else []
    rtc_done = False
    for g in gs:
        name = g["domain"]
        up = f"127.0.0.1:{g['synapse_port']}"
        with_rtc = name == RTC_HOST
        rtc_done |= with_rtc
        out += [f"# ---- group {g['name']} ----" + (" (and calls, shared by every group)" if with_rtc else ""),
                f"{name} {{", *tls(name), *group_routes(g)]
        if with_rtc:
            out += rtc_routes(gs, shared=True)
        out += ["\thandle {\n\t\trespond 404\n\t}", "}", ""]
        if is_ip_name(name) and split_name(name)[1] is None:
            out += [f"# group {g['name']}: other Matrix servers reach {name} on port {IP_FED_PORT}",
                    f"{name}:{IP_FED_PORT} {{", *tls(name),
                    f"\thandle /_matrix/federation/* {{\n\t\treverse_proxy {up}\n\t}}",
                    f"\thandle /_matrix/key/* {{\n\t\treverse_proxy {up}\n\t}}",
                    "\thandle {\n\t\trespond 404\n\t}", "}", ""]
    if not rtc_done:
        shared = is_ip_name(RTC_HOST)
        out += [f"# ---- calls, shared by every group ----", f"{RTC_HOST} {{", *tls(RTC_HOST), *rtc_routes(gs, shared)]
        out += (["\thandle {\n\t\trespond 404\n\t}"] if shared else []) + ["}", ""]
    if ph:
        out += ["# ---- the panel, from the internet (mx.py panel-host) ----", f"{ph} {{", *tls(ph),
                "\t# The real address, for the panel's sign-in lockout. It replaces anything the browser sent.",
                "\treverse_proxy 127.0.0.1:8090 {\n\t\theader_up X-Forwarded-For {remote_host}\n\t}", "}", ""]
    return "\n".join(out)


def caddy_volume() -> str | None:
    try:
        return subprocess.run(["docker", "volume", "inspect", "-f", "{{.Mountpoint}}", "matrix_caddy-data"],
                              capture_output=True, text=True, check=True).stdout.strip() or None
    except (OSError, subprocess.CalledProcessError):
        return None


def turn_cert() -> tuple[str, str] | None:
    """The rtc host's certificate in Caddy's volume, as LiveKit sees it (/caddy/...). Only a public one (ACME), not
    one from Caddy's local authority."""
    vol = caddy_volume()
    if not vol:
        return None
    host = split_name(RTC_HOST)[0]
    found = sorted(p for p in Path(vol, "caddy", "certificates").glob(f"*/{host}/{host}.crt") if p.parent.parent.name != "local")
    if not found:
        return None
    rel = str(found[0])[len(vol):]
    return "/caddy" + rel, "/caddy" + rel[:-4] + ".key"


def livekit_yaml(gs: list[dict], cert: tuple[str, str]) -> str:
    ip = public_ip() or "127.0.0.1"
    p = lambda n: (NODE / "private" / n).read_text().strip()
    hooks = "\n".join(f"    - http://127.0.0.1:{g['jwt_port']}/sfu_webhook   # group {g['name']}" for g in gs) or "    []"
    return f"""# LiveKit (call media server), shared by every group on this node. Made by mx.py sync: don't edit by hand.
port: 7880
bind_addresses: ["127.0.0.1"]   # the API (7880): only Caddy (wss://{RTC_HOST}) and the panel, both on this machine.
                                # Not 0.0.0.0: closed even if ufw is off or misconfigured.
log_level: info
rtc:
  tcp_port: 7881
  port_range_start: 50100
  port_range_end: 50200
  node_ip: "{ip}"        # the server's public address, so no outside STUN lookup is needed
  use_external_ip: false
turn:
  enabled: true
  domain: {split_name(RTC_HOST)[0]}
  udp_port: 3478
  tls_port: 5349
  relay_range_start: 50300      # TURN relay ports; opened in the firewall
  relay_range_end: 50400
  cert_file: "{cert[0]}"
  key_file: "{cert[1]}"
keys:
  peerchat: "{p('livekit_peerchat')}"   # every group's call-ticket service signs tickets with this
  panel: "{p('livekit_panel')}"         # matrix-node reads live call numbers with this
room:
  auto_create: false            # only the call-ticket services create call rooms
  empty_timeout: 300
webhook:
  api_key: peerchat             # LiveKit signs its notifications with one key: the call-ticket services' key
  urls:
{hooks}
"""


def panel_servers(gs: list[dict]) -> dict:
    ph = panel_host()
    return {
        # Set: the panel also answers at https://<public_name> through Caddy (127.0.0.1), with the sign-in lockout.
        **({"public_name": ph} if ph else {}),
        "bind": "127.0.0.1", "port": 8090, "session_hours": 8,
        # Who signs in to the panel: its own operator account (mx.py operator), never a Matrix account. It manages
        # every group with that group's admin key (tokens/<group>), so no group's password opens the panel.
        "operator_file": "/run/panel-operator/panel_operator",
        "servers_store": "/data/panel-servers",
        # Making a new group from the panel (mx.py create-requests does it as root). What the form offers.
        "node": {"create_dir": "/run/create", "certs_dir": "/run/certs", "ip": node_ip(), "public_ip": public_ip(), "rtc_host": RTC_HOST,
                 "ip_name": next_ip_name({g["domain"] for g in gs}), "max_groups": MAX_GROUPS,
                 "groups": [g["name"] for g in gs], "taken": sorted({g["domain"] for g in gs} | {RTC_HOST, ph or ""} - {""})},
        "defaults": {"calls_enabled": True, "livekit_url": "http://127.0.0.1:7880", "livekit_api_key": "panel",
                     "livekit_secret_file": "/run/private/livekit_panel", "federation_enabled": False,
                     "federation_dir": "/run/federation", "data_path": "/data"},
        "servers": [{"id": g["name"], "server_name": g["domain"], "synapse_url": f"http://127.0.0.1:{g['synapse_port']}",
                     "rtc_jwt_url": f"http://127.0.0.1:{g['jwt_port']}", "admin_token_file": f"/run/tokens/{g['name']}",
                     "db_path": f"/data/{g['name']}.db"} for g in gs],
    }


def write_in_place(path: Path, text: str, mode: int = 0o644):
    """Rewrites the file itself (same inode), not a new one renamed over it: Docker mounts single files by inode,
    so a container keeps seeing the old file after a rename."""
    with open(path, "a+") as f:
        f.seek(0)
        if f.read() == text:
            return
        f.seek(0)
        f.truncate()
        f.write(text)
    os.chmod(path, mode)


def sync():
    """Rewrites the shared files from the groups. Works with no groups yet (a new node): Caddy then serves the panel
    and calls only."""
    gs = groups()
    federation_dirs()
    create_dirs()
    certs_dirs()
    # The admin keys first: the panel picks up a new group as soon as panel-servers.json lists it.
    tokens = NODE / "private" / "tokens"
    tokens.mkdir(mode=0o700, exist_ok=True)
    os.chown(tokens, PANEL_UID, PANEL_UID)
    os.chmod(tokens, 0o700)
    for old in tokens.iterdir():
        if old.name not in {g["name"] for g in gs}:
            old.unlink()
    for g in gs:
        t = tokens / g["name"]
        shutil.copy(g["dir"] / "private" / "panel_admin_token", t)
        os.chown(t, PANEL_UID, PANEL_UID)   # only the panel's user (and root) can read the admin keys
        os.chmod(t, 0o600)
    write_in_place(NODE / "Caddyfile", caddyfile(gs))
    write_in_place(NODE / "panel-servers.json", json.dumps(panel_servers(gs), indent=2) + "\n")
    cert = turn_cert()
    if cert:
        write_in_place(NODE / "livekit.yaml", livekit_yaml(gs, cert))
        print(f"Synced {len(gs)} group(s): Caddyfile, livekit.yaml, panel-servers.json")
    else:
        print(f"Synced {len(gs)} group(s): Caddyfile, panel-servers.json (livekit.yaml waits for the {RTC_HOST} certificate)")


# ---- federation, chosen in the panel ----

def read_request(path: Path) -> dict | None:
    """The panel's request file, read carefully: the panel's user owns that folder, so no links, no huge files."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not (st.st_mode & 0o170000 == 0o100000) or st.st_size > 256 * 1024:
            raise ValueError("not a plain file of a sensible size")
        data = json.loads(f.read())
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    return data


SERVER_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+(:\d{1,5})?$")


def wanted_allow_list(req: dict, own: str) -> tuple[bool, list[str]]:
    servers = req.get("servers") or []
    if not isinstance(servers, list) or len(servers) > FED_MAX:
        raise ValueError(f"the server list must be a list of at most {FED_MAX}")
    allowed = set()
    for s in servers:
        if not isinstance(s, dict):
            raise ValueError("a server entry isn't an object")
        name = s.get("name")
        if not isinstance(name, str) or len(name) > 253 or not SERVER_RE.match(name):
            raise ValueError(f"not a server name: {str(name)[:80]!r}")
        if name == own:
            raise ValueError("a server can't list itself")
        if s.get("enabled") is True:
            allowed.add(name)
    return req.get("enabled") is True, sorted(allowed)


def federation_yaml(text: str, allowed: list[str]) -> str:
    """homeserver.yaml with this allow-list, and the federation listener on only when the list isn't empty."""
    wl, n = re.subn(r"^federation_domain_whitelist:.*(\n[ \t]+-.*)*", "federation_domain_whitelist: " + json.dumps(allowed),
                    text, count=1, flags=re.M)
    if n != 1:
        raise ValueError("homeserver.yaml has no federation_domain_whitelist line")
    m = re.search(r"^(\s*- names: \[)([^\]]*)(\])", wl, flags=re.M)
    if not m:
        raise ValueError("homeserver.yaml has no listener '- names: [...]' line")
    names = [x.strip() for x in m.group(2).split(",") if x.strip() and x.strip() != "federation"]
    if allowed:
        names.append("federation")
    return wl[:m.start()] + m.group(1) + ", ".join(names) + m.group(3) + wl[m.end():]


def synapse_healthy(port: int, wait: int) -> bool:
    end = time.time() + wait
    while time.time() < end:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as r:
                if r.status == 200:
                    return True
        except OSError:
            pass
        time.sleep(3)
    return False


def write_applied(name: str, data: dict):
    out = FED / "applied" / f"{name}.json"
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1) + "\n")
    os.chmod(tmp, 0o644)
    os.replace(tmp, out)


def restart_synapse(g: dict) -> bool:
    try:
        subprocess.run(["docker", "compose", "restart", "synapse"], cwd=g["dir"], capture_output=True, timeout=180)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return synapse_healthy(g["synapse_port"], 180)


def federation_apply(g: dict, force: bool = False) -> bool:
    """Applies one group's saved request if it's new. Returns True if it did something."""
    name = g["name"]
    try:
        old = json.loads((FED / "applied" / f"{name}.json").read_text())
    except (OSError, ValueError):
        old = {}
    base = {"enabled": bool(old.get("enabled")), "allowed": list(old.get("allowed") or []),
            "applied_ts": old.get("applied_ts")}
    try:
        req = read_request(FED / "requests" / f"{name}.json")
    except (OSError, ValueError) as e:
        req, bad = {}, f"couldn't read the panel's request: {e}"
    else:
        bad = None
    if req is None or (bad and old.get("error") == bad[:300]):
        return False
    stamp = req.get("requested_ts")
    if not force and old.get("request_ts") == stamp and not bad:
        return False

    def failed(msg):
        write_applied(name, {**base, "request_ts": stamp, "error": msg[:300]})
        print(f"{name}: federation NOT changed: {msg}")
        return True

    if bad:
        return failed(bad)
    try:
        enabled, allowed = wanted_allow_list(req, g["domain"])
    except ValueError as e:
        return failed(str(e))
    live = allowed if enabled else []
    hs = g["dir"] / "synapse" / "homeserver.yaml"
    before = hs.read_text()
    try:
        after = federation_yaml(before, live)
    except ValueError as e:
        return failed(str(e))
    if after != before:
        backup = hs.with_name("homeserver.yaml.before-federation")
        shutil.copy2(hs, backup)
        tmp = hs.with_name("homeserver.yaml.new")
        tmp.write_text(after)
        os.chown(tmp, SYNAPSE_UID, SYNAPSE_UID)
        os.chmod(tmp, 0o600)
        os.replace(tmp, hs)
        if not restart_synapse(g):
            os.replace(backup, hs)
            restart_synapse(g)
            return failed("Synapse didn't start with the new settings, so the old ones are back")
    write_applied(name, {"enabled": bool(live), "allowed": live, "applied_ts": int(time.time() * 1000),
                         "request_ts": stamp, "error": None})
    print(f"{name}: federation " + (f"on with {', '.join(live)}" if live else "off"))
    return True


def federation(only: str | None = None, force: bool = False):
    federation_dirs()
    gs = [g for g in groups() if only is None or g["name"] == only]
    if only and not gs:
        die(f"no group {only}")
    # One at a time: mx.py connect and the path unit can both start this for the same change.
    with open(FED / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        # A change saved while this runs doesn't start the path unit again, so look until nothing new is left.
        for _ in range(5):
            if not any([federation_apply(g, force) for g in gs]):
                break
            force = False


# ---- connect: the same allow-list as the panel's Federation page, from the command line, plus checks ----

def clean_server(raw: str) -> str:
    name = raw.strip().lower().rstrip(".")
    name = name[8:] if name.startswith("https://") else name
    name = name.split("/")[0]
    if len(name) > 253 or not SERVER_RE.match(name):
        die(f"{raw!r} isn't a Matrix server name, e.g. chat.example.org")
    return name


def fetch_json(url: str, token: str | None = None, timeout: int = 15) -> tuple[int, dict | None, str]:
    """(HTTP status, JSON body or None, short error). Status 0: no answer at all."""
    headers = {"User-Agent": "matrix-federation-check"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status, raw = r.status, r.read(64 * 1024)
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read(64 * 1024)
    except (OSError, ValueError) as e:
        return 0, None, str(getattr(e, "reason", e))[:200]
    try:
        body = json.loads(raw)
    except ValueError:
        body = None
    return status, body if isinstance(body, dict) else None, ""


def probe_server(server: str) -> bool:
    """Can this server be reached the way Synapse reaches it? Prints each step. Tells nothing about its allow-list."""
    host = server
    if is_ip_name(server):   # the Matrix spec: no .well-known for an IP address, port 8448 unless one is given
        host = server if split_name(server)[1] else f"{server}:{IP_FED_PORT}"
        print(f"  note {server} is an IP address, so Matrix servers go straight to {host}")
    elif ":" not in server:
        st, body, err = fetch_json(f"https://{server}/.well-known/matrix/server")
        if st == 200 and body and isinstance(body.get("m.server"), str):
            host = body["m.server"]
            print(f"  ok   https://{server}/.well-known/matrix/server says {host}")
        else:
            host = f"{server}:8448"
            print(f"  note no .well-known/matrix/server ({err or st}), so Matrix servers will try {host}")
    st, body, err = fetch_json(f"https://{host}/_matrix/federation/v1/version")
    if st != 200 or not body:
        print(f"  FAIL no Matrix federation at https://{host} ({err or f'HTTP {st}'}). Is it installed, with "
              f"DNS and HTTPS working, and the federation listener on?")
        return False
    sw = body.get("server") or {}
    print(f"  ok   https://{host} runs {sw.get('name', '?')} {sw.get('version', '')}".rstrip())
    st, body, err = fetch_json(f"https://{host}/_matrix/key/v2/server")
    if st != 200 or not body:
        print(f"  FAIL it doesn't hand out its signing key ({err or f'HTTP {st}'})")
        return False
    if body.get("server_name") != server:
        print(f"  FAIL it says it's {body.get('server_name')!r}, not {server}: wrong name or wrong delegation")
        return False
    print(f"  ok   its signing key is for {server}")
    return True


def probe_both_ways(g: dict, server: str) -> str:
    """Asks this group's Synapse to look up a made-up user on SERVER, a signed request that SERVER's allow-list must
    let through. Returns "both", "they-refuse", or "unreachable"."""
    port, token = g["synapse_port"], (g["dir"] / "private" / "panel_admin_token").read_text().strip()
    if not token:
        print("  skip no admin key for this group yet (mx.py token)")
        return "unreachable"
    # Synapse waits longer and longer before retrying a server that failed; start afresh (404 if it never tried).
    req = urllib.request.Request(f"http://127.0.0.1:{port}/_synapse/admin/v1/federation/destinations/"
                                 f"{urllib.parse.quote(server)}/reset_connection", b"{}",
                                 {"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=15).close()
    except (OSError, ValueError):
        pass
    user = urllib.parse.quote(f"@federation-check:{server}")
    st, body, err = fetch_json(f"http://127.0.0.1:{port}/_matrix/client/v3/profile/{user}", token, timeout=60)
    msg = (body or {}).get("error") or err or ""
    if st in (200, 404):
        print(f"  ok   {server} answers {g['domain']}: federation works both ways")
        return "both"
    if st == 403:
        print(f"  WAIT {server} refuses {g['domain']} ({msg[:120]}): it hasn't allowed {g['domain']} yet")
        return "they-refuse"
    print(f"  FAIL {g['domain']} couldn't reach {server} (HTTP {st or '-'}: {msg[:120]})")
    return "unreachable"


def write_request(name: str, req: dict):
    """Saves a wanted list exactly where the panel does, so the panel shows (and can change) it."""
    folder = FED / "requests"
    tmp = folder / f".{name}.mx.tmp"
    tmp.write_text(json.dumps(req, indent=1))
    os.chown(tmp, PANEL_UID, PANEL_UID)
    os.chmod(tmp, 0o600)
    os.replace(tmp, folder / f"{name}.json")


def connect(group: str, raw: str, on: bool = True, note: str | None = None, check_only: bool = False):
    g = next((x for x in groups() if x["name"] == group), None) or die(f"no group {group} (mx.py list)")
    server = clean_server(raw)
    if server == g["domain"]:
        die("a server can't federate with itself")
    federation_dirs()
    if on or check_only:
        print(f"Checking {server} from outside:")
        probe_server(server)
    if not check_only:
        req = read_request(FED / "requests" / f"{group}.json")
        if req is None:   # never saved in the panel: start from what runs now
            try:
                old = json.loads((FED / "applied" / f"{group}.json").read_text())
            except (OSError, ValueError):
                old = {}
            req = {"enabled": bool(old.get("enabled")),
                   "servers": [{"name": s, "enabled": True} for s in old.get("allowed") or []]}
        servers = req.setdefault("servers", [])
        found = next((s for s in servers if isinstance(s, dict) and s.get("name") == server), None)
        if on:
            if found:
                found["enabled"] = True
            else:
                servers.append({"name": server, "enabled": True, "note": (note or "")[:120] or None,
                                "added_by": "mx.py connect (root)", "added_ts": int(time.time() * 1000)})
            req["enabled"] = True
        elif found:
            found["enabled"] = False
        else:
            print(f"{group}: {server} isn't on its list; nothing to do")
            return
        req["requested_ts"], req["requested_by"] = int(time.time() * 1000), "mx.py (root)"
        write_request(group, req)
        print(f"{group}: saved (the panel's Federation page shows it too). Applying, about a minute...")
        federation(group)
        try:
            applied = json.loads((FED / "applied" / f"{group}.json").read_text())
        except (OSError, ValueError):
            applied = {}
        if applied.get("error"):
            die(f"{group}: not applied: {applied['error']}")
        if not on:
            return
    try:
        live = json.loads((FED / "applied" / f"{group}.json").read_text())
    except (OSError, ValueError):
        live = {}
    if server not in (live.get("allowed") or []) or not live.get("enabled"):
        print(f"  note {g['domain']} doesn't allow {server} yet:  mx.py connect {group} {server}")
        return
    if "autocreate_auto_join_rooms_federated: false" not in (g["dir"] / "synapse" / "homeserver.yaml").read_text():
        print(f"  warn {group}'s Everyone room (PeerChat's People tab) is public and federating: people on {server} "
              f"can join it by its address. Make it invite-only in the panel if you don't fully trust them.")
    print(f"Checking both directions:")
    result = probe_both_ways(g, server)   # even if the outside check failed: Synapse also tries DNS SRV records
    if result != "both":
        print(f"\nOn {server}, its admin allows {g['domain']} back with:\n"
              f"  python3 partner.py connect {g['domain']}          (a server set up with partner.py)\n"
              f"  or adds \"{g['domain']}\" to federation_domain_whitelist in homeserver.yaml and restarts Synapse\n"
              f"Then check again here:  mx.py check {group} {server}")


# Ports meant to be reachable from outside (the same list as install-node.sh's firewall). Everything else must
# listen on loopback only, so nothing depends on ufw alone (or on a VPN added later not bypassing it).
PUBLIC_TCP = {22, 80, 443, 7881, 5349, PANEL_IP_PORT, IP_FED_PORT, *IP_PORTS}
PUBLIC_UDP = {3478, *range(50100, 50201), *range(50300, 50401)}
PRIVATE = {8090: "matrix-node", 7880: "LiveKit API", 5432: "PostgreSQL",
           **{p: "a group's Synapse" for p in range(8101, 8200)}, **{p: "a group's call tickets" for p in range(8201, 8300)}}


def exposure() -> int:
    """Lists every listening socket on an address other than loopback that isn't meant to be public."""
    out = run_out(["ss", "-Hlntup"])
    bad = 0
    for line in out.splitlines():
        f = line.split()
        if len(f) < 5:
            continue
        proto, local = f[0], f[4]
        addr, _, port = local.rpartition(":")
        addr = addr.strip("[]").split("%")[0]
        if not port.isdigit() or addr.startswith("127.") or addr == "::1":
            continue
        port = int(port)
        if port in (PUBLIC_TCP if proto == "tcp" else PUBLIC_UDP):
            continue
        if proto == "udp" and port >= 32768:   # outgoing/ephemeral UDP sockets (DNS, WireGuard, STUN)
            continue
        what = PRIVATE.get(port, "")
        proc = f[6] if len(f) > 6 else ""
        print(f"{'PROBLEM' if what else 'check'}: {proto} {addr or '*'}:{port} {what} {proc}".rstrip())
        bad += bool(what)
    nb = run_out(["ip", "-o", "-4", "addr", "show", "dev", "wt0"]).split()
    if nb:
        print(f"NetBird is on this machine ({nb[3]}): anything listed above is reachable by its peers.")
    bad += access_checks(bool(nb))
    ph = panel_host()
    if ph:
        print(f"check: the panel is open at https://{ph} (mx.py panel-host). Its front door is the operator password "
              "and the sign-in lockout, not SSH. Turn it off with: mx.py panel-host off")
    print(("Nothing on this node lets anyone past SSH to the Matrix services." if ph else
           "Nothing on this node lets anyone past SSH to the panel or the Matrix services.") if not bad
          else f"{bad} problem(s) found.")
    return 1 if bad else 0


def run_out(cmd: list[str]) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def access_checks(netbird: bool) -> int:
    """The other ways to the panel besides a listening socket: Docker's old loopback bugs, the kernel letting other
    interfaces reach 127.0.0.1, SSH logins (SSH is the panel's front door), and NetBird's own SSH server if NetBird is ever installed."""
    bad = 0

    def problem(msg):
        nonlocal bad
        bad += 1
        print("PROBLEM: " + msg)

    # Docker before 28 let machines on the same network reach ports published on 127.0.0.1, and unpublished
    # container ports, by routing straight to the server.
    v = run_out(["docker", "version", "-f", "{{.Server.Version}}"]).strip()
    if not v:
        print("check: couldn't read Docker's version")
    elif not v.split(".")[0].isdigit() or int(v.split(".")[0]) < 28:
        problem(f"Docker {v}: older than 28, so LAN or VPN neighbours can reach 127.0.0.1 ports. Upgrade Docker.")

    # route_localnet=1 makes the kernel accept packets for 127.0.0.1 arriving on that interface (the public or
    # LAN network, a container's network), which would reach the panel.
    for f in sorted(Path("/proc/sys/net/ipv4/conf").glob("*/route_localnet")):
        if f.parent.name != "lo" and f.read_text().strip() == "1":
            problem(f"net.ipv4.conf.{f.parent.name}.route_localnet=1: 127.0.0.1 is reachable through {f.parent.name}")

    # SSH is the way in to the panel, so only keys, and root only with a key.
    cfg = {}
    for line in run_out(["sshd", "-T"]).splitlines():
        k, _, val = line.partition(" ")
        cfg[k] = val.strip()
    if not cfg:
        print("check: couldn't read the SSH server's settings (sshd -T)")
    else:
        if cfg.get("passwordauthentication") == "yes":
            problem("SSH accepts passwords: set PasswordAuthentication no (keys only)")
        if cfg.get("kbdinteractiveauthentication") == "yes":
            problem("SSH accepts keyboard-interactive logins: set KbdInteractiveAuthentication no")
        if cfg.get("permitrootlogin") == "yes":
            problem("SSH lets root sign in with a password: set PermitRootLogin prohibit-password")

    # Everyone who can SSH in can tunnel to the panel; everyone in the docker group is root in all but name.
    homes = [Path("/root")] + sorted(p for p in Path("/home").glob("*") if p.is_dir())
    keyed = []
    for h in homes:
        try:
            if (h / ".ssh" / "authorized_keys").read_text().strip():
                keyed.append(h.name)
        except OSError:
            pass
    print("info: accounts with SSH keys (each can open the panel): " + (", ".join(keyed) or "none"))
    docker_members = next((l.split(":")[3] for l in Path("/etc/group").read_text().splitlines()
                           if l.startswith("docker:")), "")
    if docker_members:
        print(f"info: in the docker group (can read every key on this node): {docker_members}")

    # NetBird's own SSH server is a second way in that skips the node's sshd settings above.
    if netbird:
        conf = Path("/etc/netbird/config.json")
        try:
            ssh_on = json.loads(conf.read_text()).get("ServerSSHAllowed")
        except (OSError, ValueError):
            ssh_on = None
        if ssh_on:
            problem("NetBird's SSH server is on: its peers can get a shell here. Turn it off: "
                    "netbird down && netbird up --allow-server-ssh=false")
        elif ssh_on is None:
            print(f"check: couldn't read {conf}; make sure NetBird's SSH server is off (netbird status -d)")
    return bad


# ---- a new node, and Matrix servers made from the panel ----

def node_setup(args: list[str]):
    """Writes node.json for a new node: its public IPv4 address, where calls go, where the panel opens."""
    opts = {"--ip": None, "--panel-host": None, "--rtc-host": None}
    it = iter(args)
    for a in it:
        if a not in opts:
            die(f"unknown option {a} (--ip IP, --panel-host NAME, --rtc-host NAME)")
        opts[a] = (next(it, "") or die(f"{a} needs a value")).strip().lower()
    conf = node_conf()
    ip = opts["--ip"] or conf.get("ip") or detected_ip()
    if not ip or not is_ipv4(ip):
        die("couldn't find this machine's IPv4 address: give it with --ip 203.0.113.5")
    if not ipaddress.IPv4Address(ip).is_global:
        die(f"{ip} is a private address (is this machine behind a router?). Give its public address with --ip, and "
            "forward ports 80, 443, 3478, 5349, 7881, 8443, 8448-8459 and 50100-50400/udp to it.")
    used = [g["domain"] for g in groups() if is_ip_name(g["domain"])]
    if conf.get("ip") and ip != conf["ip"] and used:
        die(f"servers here are named by {conf['ip']} ({', '.join(used)}); their names can't change to {ip}")
    rtc = opts["--rtc-host"] or conf.get("rtc_host") or ip
    if rtc != ip and (is_ipv4(split_name(rtc)[0]) or not DOMAIN_RE.match(rtc)):
        die(f"--rtc-host: a domain name (DNS pointing here), or leave it out to use {ip}")
    NODE_FILE.write_text(json.dumps({"ip": ip, "rtc_host": rtc}, indent=1) + "\n")
    os.chmod(NODE_FILE, 0o644)
    global RTC_HOST
    RTC_HOST = os.environ.get("MX_RTC_HOST") or rtc
    print(f"Node address {ip}; calls at {rtc}")
    ph = opts["--panel-host"] or panel_host() or "ip"
    set_panel_host(ph, then_sync=False)


def firewall_ports() -> list[str]:
    """ufw rules beyond the ones every node has: only on a node with an IP address for servers (node.json)."""
    if not node_ip():
        return []
    return [f"{PANEL_IP_PORT}/tcp", f"{IP_FED_PORT}/tcp", f"{IP_PORTS[0]}:{IP_PORTS[-1]}/tcp"]


def livekit_cert():
    """LiveKit reads its TURN certificate only when it starts, and an IP address's certificate lasts six days. Restarts
    LiveKit when Caddy has renewed it (calls reconnect by themselves)."""
    cert = turn_cert()
    vol = caddy_volume()
    if not cert or not vol:
        return
    try:
        digest = hashlib.sha256(Path(vol + cert[0][len("/caddy"):]).read_bytes()).hexdigest()
    except OSError:
        return
    mark = NODE / "private" / "turn_cert.sha256"
    old = mark.read_text().strip() if mark.exists() else None
    if old == digest:
        return
    if old is not None:
        r = subprocess.run(["docker", "compose", "restart", "livekit"], cwd=NODE, capture_output=True, text=True)
        if r.returncode:
            die("couldn't restart LiveKit: " + (r.stderr or "").strip()[-200:])
        print("LiveKit restarted with the renewed certificate")
    mark.write_text(digest + "\n")


OBTAINED = ("certificate obtained successfully", "certificate renewed successfully")
FAILED = ("could not get certificate from issuer", "will retry", "job failed", "challenge failed",
          "renewing certificate", "obtaining certificate")   # the last two only count with an error


def caddy_cert_events(since: str = "72h") -> dict:
    """The last thing Caddy's log says about each name's certificate: {name: {state, ts, error}}."""
    r = subprocess.run(["docker", "compose", "logs", "--no-log-prefix", "--since", since, "caddy"], cwd=NODE,
                       capture_output=True, text=True)
    out: dict[str, dict] = {}
    for line in (r.stdout or "").splitlines():
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict) or not str(ev.get("logger", "")).startswith("tls"):
            continue
        msg, err = str(ev.get("msg", "")), ev.get("error")
        name = ev.get("identifier")
        if not name and isinstance(err, str) and err.startswith("["):
            name = err[1:err.find("]")] if "]" in err else None
        if not isinstance(name, str) or not name or len(name) > 253:
            continue
        name = name.lower()
        ts = int(float(ev.get("ts") or 0) * 1000)
        if msg in OBTAINED:
            state = "obtained"
        elif msg in FAILED and (err or ev.get("problem")):
            state = "failed"
            prob = ev.get("problem")
            if isinstance(prob, dict) and prob.get("detail"):
                err = f"{prob.get('type', '')} {prob['detail']}".strip()
        else:
            continue
        if ts >= out.get(name, {}).get("ts", 0):
            out[name] = {"state": state, "ts": ts, "error": str(err or "")[:500] if state == "failed" else None}
    return out


def write_certs_status(data: dict):
    out = CERTS / "status" / "status.json"
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1) + "\n")
    os.chmod(tmp, 0o644)
    os.replace(tmp, out)


def certs_status() -> dict:
    try:
        data = json.loads((CERTS / "status" / "status.json").read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def certs():
    """For the panel's Certificates page: Caddy's last word on each certificate, and a retry asked for there."""
    certs_dirs()
    with open(CERTS / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        old = certs_status()
        try:
            req = read_request(CERTS / "requests" / "request.json") or {}
        except (OSError, ValueError) as e:
            print(f"Ignoring the panel's certificates request: {e}")
            req = {}
        base = {"request_ts": old.get("request_ts"), "retried_ts": old.get("retried_ts")}
        now = int(time.time() * 1000)
        new = req.get("requested_ts") and req.get("requested_ts") != old.get("request_ts")
        if new and req.get("action") == "retry":
            base["request_ts"] = req["requested_ts"]
            if now - (old.get("retried_ts") or 0) < CERTS_RETRY_GAP * 1000:
                print("Certificates: a retry ran less than 5 minutes ago; not restarting Caddy again yet.")
            else:
                write_certs_status({**old, **base, "updated_ts": now})   # the panel stops showing "retrying"
                r = subprocess.run(["docker", "compose", "restart", "caddy"], cwd=NODE, capture_output=True, text=True)
                if r.returncode:
                    die("couldn't restart Caddy: " + (r.stderr or "").strip()[-200:])
                base["retried_ts"] = now
                print("Caddy restarted: it asks again for every missing certificate. Checking its log in a minute.")
                time.sleep(60)
        elif new:
            base["request_ts"] = req["requested_ts"]
        events = caddy_cert_events()
        write_certs_status({**base, "updated_ts": int(time.time() * 1000), "names": events})
        failing = sorted(n for n, e in events.items() if e["state"] == "failed")
        print(f"Certificates: {len(failing)} failing in Caddy's log" + (": " + ", ".join(failing) if failing else ""))


def write_status(name: str, data: dict):
    out = CREATE / "status" / f"{name}.json"
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1) + "\n")
    os.chmod(tmp, 0o644)
    os.replace(tmp, out)


def read_status(name: str) -> dict:
    try:
        data = json.loads((CREATE / "status" / f"{name}.json").read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def create_one(name: str, req: dict) -> bool:
    """Makes one group the panel asked for (new-group.sh), reporting each step in create/status/<name>.json."""
    stamp = req.get("requested_ts")
    base = {"id": name, "request_ts": stamp, "requested_by": str(req.get("requested_by") or "")[:100],
            "server_name": None, "started_ts": int(time.time() * 1000)}

    def failed(msg, tail=None):
        write_status(name, {**base, "state": "failed", "step": None, "error": msg[:400], "log": tail or [],
                            "finished_ts": int(time.time() * 1000)})
        print(f"{name}: NOT created: {msg}")
        return True

    if not NAME_RE.match(name) or req.get("id") != name:
        return failed("the id must be lower-case letters, digits and dashes, starting with a letter")
    sname = req.get("server_name")
    if not isinstance(sname, str) or len(sname) > 200:
        return failed("no server name")
    sname = sname.strip().lower()
    base["server_name"] = sname
    gs = groups()
    mine = next((g for g in gs if g["name"] == name), None)
    if mine and mine["domain"] != sname:
        return failed(f"there's already a server {name} here ({mine['domain']}); pick another id")
    if any(g["domain"] == sname for g in gs if g["name"] != name):
        return failed(f"{sname} already belongs to another server here")
    if not mine and len(gs) >= MAX_GROUPS:
        return failed(f"this node holds at most {MAX_GROUPS} servers")
    problem = server_name_problem(sname) or dns_problem(sname)
    if problem:
        return failed(problem)
    log = CREATE / "logs" / f"{name}.log"
    write_status(name, {**base, "state": "working", "step": "Starting", "error": None, "log": []})
    tail: list[str] = []
    with open(log, "w") as out:
        p = subprocess.Popen([str(NODE / "new-group.sh"), name, sname], cwd=NODE, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, env={**os.environ, "MX_FROM_PANEL": "1"})
        for line in p.stdout:
            out.write(line)
            line = line.rstrip()
            if line:
                tail = (tail + [line[:200]])[-8:]
            if line.startswith("==> "):
                write_status(name, {**base, "state": "working", "step": line[4:][:200], "error": None, "log": []})
        rc = p.wait()
    os.chmod(log, 0o600)
    if rc:
        return failed(f"setting it up stopped (new-group.sh exit {rc}); the last lines are below, and "
                      f"{log} on the server has it all. Fix the problem and try again: it picks up where it stopped.", tail)
    write_status(name, {**base, "state": "done", "step": None, "error": None, "log": [],
                        "finished_ts": int(time.time() * 1000)})
    print(f"{name}: created {sname}")
    return True


def create_requests():
    """The Matrix servers asked for in the panel, one at a time. Started by matrix-create.path."""
    create_dirs()
    with open(CREATE / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for _ in range(10):   # one asked for while another was being made doesn't start the path unit again
            did = False
            for f in sorted((CREATE / "requests").glob("*.json")):
                name = f.stem
                if not NAME_RE.match(name):
                    continue
                try:
                    req = read_request(f)
                except (OSError, ValueError) as e:
                    req = {"requested_ts": f"unreadable-{int(f.stat().st_mtime)}", "bad": str(e)}
                if req is None or read_status(name).get("request_ts") == req.get("requested_ts"):
                    continue
                did = True
                if req.get("bad"):
                    write_status(name, {"id": name, "request_ts": req["requested_ts"], "state": "failed",
                                        "error": f"couldn't read the panel's request: {req['bad']}"[:400], "log": []})
                    continue
                create_one(name, req)
            if not did:
                break


def main():
    if os.geteuid() != 0:
        die("run as root")
    a = sys.argv[1:]
    if a and a[0] == "node-setup":
        node_setup(a[1:])
    elif len(a) == 3 and a[0] == "server-name":
        print(resolve_server_name(a[1], a[2]))
    elif a == ["create-requests"]:
        create_requests()
    elif a == ["livekit-cert"]:
        livekit_cert()
    elif a == ["certs"]:
        certs()
    elif a == ["firewall-ports"]:
        print("\n".join(firewall_ports()))
    elif a == ["rtc-host"]:
        print(RTC_HOST)
    elif a == ["node-secrets"]:
        node_secrets()
    elif a == ["operator", "password"]:
        operator_password()
    elif a and a[0] == "operator" and a[1:] in ([], ["new"], ["set"]):
        operator(a[1] if a[1:] else "")
        if not a[1:]:
            line = read_operator()
            print(f"Panel operator: username {line[0] if line else OPERATOR}. Password: matrix-login")
    elif len(a) == 3 and a[0] == "new-group":
        new_group(a[1], a[2])
    elif len(a) == 2 and a[0] == "token":
        token(a[1])
    elif a == ["sync"]:
        sync()
    elif a and a[0] == "panel-host" and len(a) <= 2:
        set_panel_host(a[1] if a[1:] else None)
    elif a and a[0] == "federation" and len(a) <= 3:
        rest = [x for x in a[1:] if x != "--force"]
        if len(rest) > 1:
            print(__doc__)
            sys.exit(2)
        federation(rest[0] if rest else None, "--force" in a[1:])
    elif a and a[0] in ("connect", "disconnect", "check") and len(a) in (3, 5):
        note = None
        if len(a) == 5:
            if a[0] != "connect" or a[3] != "--note":
                print(__doc__)
                sys.exit(2)
            note = a[4]
        connect(a[1], a[2], on=a[0] == "connect", note=note, check_only=a[0] == "check")
    elif a == ["exposure"]:
        sys.exit(exposure())
    elif a == ["list"]:
        for g in groups():
            print(f"{g['name']:12} {g['domain']:28} synapse 127.0.0.1:{g['synapse_port']}  calls 127.0.0.1:{g['jwt_port']}")
    else:
        print(__doc__)
        sys.exit(2)


if __name__ == "__main__":
    main()
