#!/usr/bin/env python3
"""A small private Matrix server that federates only with the servers you name. For someone outside our node (a
friend's group, a partner organisation) who wants their own server connected to one of ours. Run as root on the
partner's machine (Ubuntu 24.04 or 26.04). Standard library only. Prints no secrets, except the invites you ask for.

  partner.py install DOMAIN     set up Synapse, PostgreSQL and Caddy (HTTPS) in /opt/matrix-partner for DOMAIN.
                                Private: sign-up needs an invite, and no federation until you connect a server.
  partner.py connect SERVER     allow SERVER (e.g. alpha.example.org), restart Synapse, and check both directions
  partner.py disconnect SERVER  stop federating with SERVER
  partner.py check SERVER       only the checks, no change. Works without install too, to test any server.
  partner.py list               the servers this one federates with
  partner.py invite [USES]      make a sign-up invite (default: 1 use, 7 days)

Already run Synapse? Skip install and add the other server to federation_domain_whitelist in your homeserver.yaml
yourself (see README.md next to this file); `partner.py check SERVER` still works from any machine.
"""
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HOME = Path(os.environ.get("PARTNER_HOME", "/opt/matrix-partner"))
SYNAPSE_UID = 991
POSTGRES_UID = 70
PORT = 8008
SERVER_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+(:\d{1,5})?$")
DOMAIN_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")
MAX_SERVERS = 200


def die(msg):
    sys.exit("partner.py: " + msg)


def step(msg):
    print(f"==> {msg}", flush=True)


def run(cmd, **kw):
    return subprocess.run(cmd, check=True, **kw)


# ---- files the install writes ----

COMPOSE = """\
# A private Matrix server: Synapse + PostgreSQL, with Caddy for HTTPS. Made by partner.py install.
name: matrix-partner

services:
  postgres:
    image: postgres:17-alpine
    restart: unless-stopped
    environment:
      POSTGRES_USER: synapse
      POSTGRES_DB: synapse
      POSTGRES_PASSWORD_FILE: /run/private/pg_password
      POSTGRES_INITDB_ARGS: "--encoding=UTF8 --lc-collate=C --lc-ctype=C"
    volumes:
      - pg-data:/var/lib/postgresql/data
      - ./private/pg_password:/run/private/pg_password:ro
    healthcheck:
      test: ["CMD", "pg_isready", "-U", "synapse"]
      interval: 10s
      retries: 10

  synapse:
    image: matrixdotorg/synapse:latest
    restart: unless-stopped
    environment:
      SYNAPSE_CONFIG_PATH: /data/homeserver.yaml
    volumes:
      - ./synapse:/data
    ports:
      - "127.0.0.1:8008:8008"   # only Caddy, on this machine, reaches it
    depends_on:
      postgres:
        condition: service_healthy

  caddy:
    image: caddy:2
    restart: unless-stopped
    network_mode: host
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile:ro
      - caddy-data:/data
      - caddy-config:/config

volumes:
  pg-data:
  caddy-data:
  caddy-config:
"""

CADDYFILE = """\
# Made by partner.py install.
{{
\tadmin off
}}

{domain} {{
\thandle /.well-known/matrix/server {{
\t\theader Content-Type application/json
\t\trespond `{{"m.server":"{domain}:443"}}`
\t}}
\thandle /.well-known/matrix/client {{
\t\theader Content-Type application/json
\t\theader Access-Control-Allow-Origin *
\t\trespond `{{"m.homeserver":{{"base_url":"https://{domain}"}}}}`
\t}}
\thandle /_matrix/* {{
\t\treverse_proxy 127.0.0.1:{port}
\t}}
\thandle /_synapse/client/* {{
\t\treverse_proxy 127.0.0.1:{port}
\t}}
\thandle {{
\t\trespond 404
\t}}
}}
"""

HOMESERVER = """\
# A private Matrix server made by partner.py: invite-only, encrypted by default, federating only with the servers
# allowed by `partner.py connect`.
server_name: "{domain}"
public_baseurl: "https://{domain}/"
pid_file: /data/homeserver.pid
signing_key_path: /data/{domain}.signing.key
log_config: /data/log.config
media_store_path: /data/media_store
report_stats: false
enable_metrics: false

listeners:
  - port: 8008
    type: http
    tls: false
    x_forwarded: true
    bind_addresses: ["0.0.0.0"]
    resources:
      # "federation" is added here by partner.py connect only while at least one server is allowed.
      - names: [client]
        compress: false

database:
  name: psycopg2
  args:
    user: synapse
    password: "{pg}"
    dbname: synapse
    host: postgres
    cp_min: 5
    cp_max: 10

registration_shared_secret: "{reg}"
macaroon_secret_key: "{mac}"
form_secret: "{form}"

# Who can join: invite only (partner.py invite). Never set one of these without the other.
enable_registration: true
registration_requires_token: true

# Federation: an allow-list. partner.py connect rewrites this line; every server not on it is refused both ways.
federation_domain_whitelist: []
trusted_key_servers: []
suppress_key_server_warning: true
allow_public_rooms_over_federation: false
allow_public_rooms_without_auth: false

require_auth_for_profile_requests: true
url_preview_enabled: false
presence:
  enabled: false
user_directory:
  enabled: true
  search_all_users: false

encryption_enabled_by_default_for_room_type: all
max_upload_size: 100M
"""

LOG_CONFIG = """\
version: 1
formatters:
  precise:
    format: '%(asctime)s - %(name)s - %(lineno)d - %(levelname)s - %(message)s'
handlers:
  console:
    class: logging.StreamHandler
    formatter: precise
loggers:
  synapse.storage.SQL:
    level: WARNING
root:
  level: INFO
  handlers: [console]
disable_existing_loggers: false
"""


def gen(path: Path, nbytes: int) -> str:
    if not path.exists() or not path.read_text().strip():
        path.write_text(secrets.token_urlsafe(nbytes) + "\n")
    os.chmod(path, 0o600)
    return path.read_text().strip()


def domain_of() -> str:
    try:
        return (HOME / "domain").read_text().strip()
    except OSError:
        die(f"no server here yet ({HOME}): run  partner.py install DOMAIN  first")


def compose(*args, **kw):
    return run(["docker", "compose", *args], cwd=HOME, **kw)


def healthy(wait: int) -> bool:
    end = time.time() + wait
    while time.time() < end:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=5) as r:
                if r.status == 200:
                    return True
        except OSError:
            pass
        time.sleep(3)
    return False


def install(domain: str):
    if not DOMAIN_RE.match(domain):
        die(f"not a domain name: {domain}")
    if (HOME / "domain").exists() and domain_of() != domain:
        die(f"this machine is already {domain_of()}; a Matrix server's name can't change")
    print(f"Before this: point {domain}'s DNS at this machine (no proxy; on Cloudflare \"DNS only\"). The name is part "
          f"of every user ID (@name:{domain}) and can't be changed later.")

    step("System packages")
    env = {**os.environ, "DEBIAN_FRONTEND": "noninteractive"}
    run(["apt-get", "update", "-qq"], env=env)
    run(["apt-get", "install", "-y", "-qq", "ca-certificates", "curl", "ufw", "unattended-upgrades"], env=env,
        stdout=subprocess.DEVNULL)
    if not shutil.which("docker"):
        step("Installing Docker (from Docker's own repository)")
        run(["install", "-m", "0755", "-d", "/etc/apt/keyrings"])
        run(["curl", "-fsSL", "https://download.docker.com/linux/ubuntu/gpg", "-o", "/etc/apt/keyrings/docker.asc"])
        os.chmod("/etc/apt/keyrings/docker.asc", 0o644)
        arch = subprocess.run(["dpkg", "--print-architecture"], capture_output=True, text=True, check=True).stdout.strip()
        rel = dict(line.split("=", 1) for line in Path("/etc/os-release").read_text().splitlines() if "=" in line)
        code = (rel.get("UBUNTU_CODENAME") or rel.get("VERSION_CODENAME") or "").strip('"')
        Path("/etc/apt/sources.list.d/docker.list").write_text(
            f"deb [arch={arch} signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu {code} stable\n")
        run(["apt-get", "update", "-qq"], env=env)
        run(["apt-get", "install", "-y", "-qq", "docker-ce", "docker-ce-cli", "containerd.io", "docker-buildx-plugin",
             "docker-compose-plugin"], env=env, stdout=subprocess.DEVNULL)
        run(["systemctl", "enable", "--now", "docker"], stdout=subprocess.DEVNULL)
    ver = subprocess.run(["docker", "version", "-f", "{{.Server.Version}}"], capture_output=True, text=True).stdout
    if int((ver.strip() or "0").split(".")[0]) < 28:
        die(f"Docker {ver.strip() or '?'} is older than 28 (it let the network reach ports kept on 127.0.0.1): upgrade it")

    step("Firewall: SSH, HTTP (certificates) and HTTPS only")
    for port, why in (("22/tcp", "SSH"), ("80/tcp", "HTTP (certificates)"), ("443/tcp", "HTTPS")):
        run(["ufw", "allow", port, "comment", why], stdout=subprocess.DEVNULL)
    run(["ufw", "--force", "enable"], stdout=subprocess.DEVNULL)

    step(f"Settings in {HOME}")
    os.umask(0o077)
    HOME.mkdir(mode=0o700, exist_ok=True)
    priv = HOME / "private"
    priv.mkdir(mode=0o700, exist_ok=True)
    (HOME / "domain").write_text(domain + "\n")
    (HOME / "compose.yaml").write_text(COMPOSE)
    (HOME / "Caddyfile").write_text(CADDYFILE.format(domain=domain, port=PORT))
    os.chmod(HOME / "Caddyfile", 0o644)
    vals = {"pg": gen(priv / "pg_password", 32), "reg": gen(priv / "registration_secret", 48),
            "mac": gen(priv / "macaroon_secret", 48), "form": gen(priv / "form_secret", 48)}
    gen(priv / "admin_password", 18)
    os.chown(priv / "pg_password", POSTGRES_UID, POSTGRES_UID)
    syn = HOME / "synapse"
    (syn / "media_store").mkdir(parents=True, exist_ok=True)
    hs = syn / "homeserver.yaml"
    kept = allowed_now(hs.read_text()) if hs.exists() else []   # running install again keeps the connections
    text = HOMESERVER.format(domain=domain, **vals)
    hs.write_text(federation_yaml(text, kept) if kept else text)
    (syn / "log.config").write_text(LOG_CONFIG)
    for root, dirs, files in os.walk(syn):
        for x in dirs + files:
            os.chown(os.path.join(root, x), SYNAPSE_UID, SYNAPSE_UID)
    os.chown(syn, SYNAPSE_UID, SYNAPSE_UID)

    step("Starting Synapse, PostgreSQL and Caddy")
    compose("pull", "-q")
    if not (syn / f"{domain}.signing.key").exists():
        compose("run", "--rm", "-q", "--entrypoint", "python", "synapse", "-m", "synapse.app.homeserver",
                "-c", "/data/homeserver.yaml", "--generate-keys", stdout=subprocess.DEVNULL)
        for x in syn.iterdir():
            os.chown(x, SYNAPSE_UID, SYNAPSE_UID)
    compose("up", "-d")
    compose("restart", "synapse", "caddy", stdout=subprocess.DEVNULL)   # pick up changes on a re-run
    if not healthy(180):
        compose("logs", "--tail", "40", "synapse")
        die("Synapse did not start")
    print("Synapse is up")

    step("Admin account")
    with open(priv / "admin_password", "rb") as pw:
        r = subprocess.run(["docker", "compose", "exec", "-T", "synapse", "register_new_matrix_user", "-c",
                            "/data/homeserver.yaml", "-u", "admin", "--password-file", "/dev/stdin", "--admin",
                            "--exists-ok", "http://localhost:8008"], cwd=HOME, stdin=pw, capture_output=True, text=True)
    if r.returncode:
        die("couldn't create the admin account: " + " ".join(l for l in r.stderr.splitlines()[-5:]
                                                             if "password" not in l.lower()))
    print(f"@admin:{domain} is a server admin. Its password is in {priv / 'admin_password'}")
    step(f"Done: https://{domain}")
    print("Federation is off. To connect a server:  partner.py connect SERVER\n"
          "To let someone sign up:  partner.py invite")


# ---- the allow-list in homeserver.yaml ----

def allowed_now(text: str) -> list[str]:
    m = re.search(r"^federation_domain_whitelist:[ \t]*(.*)((?:\n[ \t]+-.*)*)", text, flags=re.M)
    if not m:
        raise ValueError("homeserver.yaml has no federation_domain_whitelist line")
    if m.group(1).strip().startswith("["):
        return list(json.loads(m.group(1)))
    return [x.strip().lstrip("-").strip().strip("\"'") for x in m.group(2).splitlines() if x.strip()]


def federation_yaml(text: str, allowed: list[str]) -> str:
    """homeserver.yaml with this allow-list, and the federation listener on only while the list isn't empty."""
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


def set_allowed(allowed: list[str]) -> bool:
    """Writes the list and restarts Synapse; puts the old file back if Synapse won't start. True if it changed."""
    hs = HOME / "synapse" / "homeserver.yaml"
    before = hs.read_text()
    after = federation_yaml(before, sorted(set(allowed)))
    if after == before:
        return False
    backup = hs.with_name("homeserver.yaml.before-federation")
    shutil.copy2(hs, backup)
    tmp = hs.with_name("homeserver.yaml.new")
    tmp.write_text(after)
    os.chown(tmp, SYNAPSE_UID, SYNAPSE_UID)
    os.chmod(tmp, 0o600)
    os.replace(tmp, hs)
    print("Restarting Synapse (about a minute)...", flush=True)
    compose("restart", "synapse", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if not healthy(180):
        os.replace(backup, hs)
        compose("restart", "synapse", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        healthy(180)
        die("Synapse didn't start with the new settings, so the old ones are back")
    return True


# ---- checks (the same as mx.py's on our node) ----

def clean_server(raw: str) -> str:
    name = raw.strip().lower().rstrip(".")
    name = name[8:] if name.startswith("https://") else name
    name = name.split("/")[0]
    if len(name) > 253 or not SERVER_RE.match(name):
        die(f"{raw!r} isn't a Matrix server name, e.g. chat.example.org")
    return name


def fetch_json(url: str, token: str | None = None, data: bytes | None = None, timeout: int = 15):
    """(HTTP status, JSON body or None, short error). Status 0: no answer at all."""
    headers = {"User-Agent": "matrix-federation-check"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data, headers)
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
    host = server
    if ":" not in server:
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
              f"DNS and HTTPS working, and does it allow at least one server?")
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


def admin_token() -> str:
    body = json.dumps({"type": "m.login.password", "identifier": {"type": "m.id.user", "user": "admin"},
                       "password": (HOME / "private" / "admin_password").read_text().strip(),
                       "initial_device_display_name": "partner.py"}).encode()
    st, resp, err = fetch_json(f"http://127.0.0.1:{PORT}/_matrix/client/v3/login", data=body, timeout=30)
    if st != 200 or not resp or "access_token" not in resp:
        die(f"couldn't sign in as @admin on this server ({err or f'HTTP {st}'})")
    return resp["access_token"]


def logout(token: str):
    fetch_json(f"http://127.0.0.1:{PORT}/_matrix/client/v3/logout", token, data=b"{}")


def probe_both_ways(domain: str, server: str) -> str:
    token = admin_token()
    try:
        fetch_json(f"http://127.0.0.1:{PORT}/_synapse/admin/v1/federation/destinations/"
                   f"{urllib.parse.quote(server)}/reset_connection", token, data=b"{}")
        user = urllib.parse.quote(f"@federation-check:{server}")
        st, body, err = fetch_json(f"http://127.0.0.1:{PORT}/_matrix/client/v3/profile/{user}", token, timeout=60)
    finally:
        logout(token)
    msg = (body or {}).get("error") or err or ""
    if st in (200, 404):
        print(f"  ok   {server} answers {domain}: federation works both ways")
        return "both"
    if st == 403:
        print(f"  WAIT {server} refuses {domain} ({msg[:120]}): its admin hasn't allowed {domain} yet")
        return "they-refuse"
    print(f"  FAIL {domain} couldn't reach {server} (HTTP {st or '-'}: {msg[:120]})")
    return "unreachable"


def connect(raw: str, on: bool, check_only: bool = False):
    server = clean_server(raw)
    installed = (HOME / "domain").exists()
    domain = domain_of() if installed or not check_only else None
    if server == domain:
        die("a server can't federate with itself")
    if on or check_only:
        print(f"Checking {server} from outside:")
        probe_server(server)
    if not installed:
        return
    hs = HOME / "synapse" / "homeserver.yaml"
    allowed = allowed_now(hs.read_text())
    if not check_only:
        if on:
            if len(allowed) >= MAX_SERVERS and server not in allowed:
                die(f"at most {MAX_SERVERS} servers")
            allowed = allowed + [server]
        else:
            if server not in allowed:
                print(f"{server} isn't connected; nothing to do")
                return
            allowed = [s for s in allowed if s != server]
        changed = set_allowed(allowed)
        print(f"{domain} {'now allows' if on else 'no longer federates with'} {server}" + ("" if changed else " (already)"))
        if not on:
            return
    if server not in allowed:
        print(f"  note {domain} doesn't allow {server}:  partner.py connect {server}")
        return
    print("Checking both directions:")
    if probe_both_ways(domain, server) != "both":
        print(f"\n{server}'s admin allows {domain} back (on our node: mx.py connect GROUP {domain}),\n"
              f"then check again here:  partner.py check {server}")


def invite(uses: int):
    domain = domain_of()
    token = admin_token()
    try:
        body = json.dumps({"uses_allowed": uses, "expiry_time": int((time.time() + 7 * 86400) * 1000)}).encode()
        st, resp, err = fetch_json(f"http://127.0.0.1:{PORT}/_synapse/admin/v1/registration_tokens/new", token, data=body)
    finally:
        logout(token)
    if st != 200 or not resp:
        die(f"couldn't make an invite ({err or f'HTTP {st}'})")
    print(f"Invite for https://{domain}: {resp['token']}  ({uses} use{'s' if uses != 1 else ''}, 7 days)")


def main():
    a = sys.argv[1:]
    if a[:1] == ["check"] and len(a) == 2 and not (HOME / "domain").exists():
        connect(a[1], on=False, check_only=True)   # testing another server needs no root and no install
        return
    if os.geteuid() != 0:
        die("run as root")
    if len(a) == 2 and a[0] == "install":
        install(a[1].strip().lower())
    elif len(a) == 2 and a[0] in ("connect", "disconnect", "check"):
        connect(a[1], on=a[0] == "connect", check_only=a[0] == "check")
    elif a == ["list"]:
        domain_of()
        allowed = allowed_now((HOME / "synapse" / "homeserver.yaml").read_text())
        print("\n".join(allowed) if allowed else "No servers: federation is off")
    elif a[:1] == ["invite"] and len(a) <= 2 and (len(a) == 1 or a[1].isdigit()):
        invite(max(1, min(100, int(a[1]) if len(a) == 2 else 1)))
    else:
        print(__doc__)
        sys.exit(2)


if __name__ == "__main__":
    main()
