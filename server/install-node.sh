#!/usr/bin/env bash
# Sets up (or updates) the shared part of the Matrix node in /opt/matrix on Ubuntu 26.04: packages, Docker, firewall,
# Caddy, LiveKit and matrix-node. Works on a node with no groups yet: it gets everything ready, and the panel starts
# with the first group (new-group.sh NAME DOMAIN). Run as root. Safe to run again. Prints no secrets, except the
# panel's operator password at the end.
set -euo pipefail
umask 077
cd /opt/matrix
step() { echo "==> $*"; }
RTC_HOST=$(python3 mx.py rtc-host)   # node.json (mx.py node-setup), or rtc.boxi.io on the first node

# ---- 1. packages and security updates ----
step "System packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq ca-certificates curl ufw unattended-upgrades python3 >/dev/null
systemctl enable --now unattended-upgrades >/dev/null 2>&1 || true

# ---- 2. Docker from Docker's own repository ----
if ! command -v docker >/dev/null; then
  step "Installing Docker"
  for p in docker.io docker-compose docker-compose-v2 podman-docker containerd runc; do apt-get remove -y -qq $p >/dev/null 2>&1 || true; done
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  . /etc/os-release
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${UBUNTU_CODENAME:-$VERSION_CODENAME} stable" > /etc/apt/sources.list.d/docker.list
  apt-get update -qq
  apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin >/dev/null
  systemctl enable --now docker >/dev/null
fi
docker --version
# Docker before 28 let LAN/VPN neighbours reach ports published on 127.0.0.1 (each group's Synapse).
DV=$(docker version -f '{{.Server.Version}}' 2>/dev/null || echo 0)
[ "${DV%%.*}" -ge 28 ] 2>/dev/null || { echo "Docker $DV is older than 28: upgrade it first (apt-get install --only-upgrade docker-ce)"; exit 1; }

# ---- 3. firewall ----
step "Firewall"
ufw allow 22/tcp comment 'SSH' >/dev/null
ufw allow 80/tcp comment 'HTTP (certificates)' >/dev/null
ufw allow 443/tcp comment 'HTTPS' >/dev/null
ufw allow 7881/tcp comment 'LiveKit media TCP' >/dev/null
ufw allow 50100:50200/udp comment 'LiveKit media UDP' >/dev/null
ufw allow 3478/udp comment 'TURN' >/dev/null
ufw allow 5349/tcp comment 'TURN over TLS' >/dev/null
ufw allow 50300:50400/udp comment 'TURN relay' >/dev/null
# A node with an IP address for servers (node.json): the panel on :8443 and IP-named servers on 8448-8459.
for p in $(python3 mx.py firewall-ports); do ufw allow "$p" comment 'matrix-node (IP address)' >/dev/null; done
ufw --force enable >/dev/null
ufw status | head -1

# ---- 4. the node's keys ----
step "Node keys"
chmod 700 /opt/matrix
python3 mx.py node-secrets
install -m 755 matrix-login /usr/local/bin/matrix-login   # shows the panel's sign-in, from any folder

# ---- 5. Caddy (with no groups yet it serves only calls, and the panel if it has a public name) ----
# Not "GROUPS": bash keeps that name for itself (the user's group ids) and ignores what's assigned to it.
SERVERS=$(python3 mx.py list)
python3 mx.py sync
step "Caddy"
docker compose pull -q
docker compose up -d caddy
docker compose restart caddy >/dev/null

# ---- 6. LiveKit, once Caddy has the rtc certificate (TURN over TLS uses it) ----
step "Waiting for the $RTC_HOST certificate"
for i in $(seq 1 60); do
  python3 mx.py sync | grep -q "livekit.yaml," && break; sleep 5
done
[ -s livekit.yaml ] || { echo "No certificate for $RTC_HOST yet"; docker compose logs --tail 40 caddy; exit 1; }
docker compose up -d --force-recreate livekit
echo "LiveKit started"

# ---- 7. the panel (it needs at least one group to manage) ----
step "matrix-node"
if [ -n "$SERVERS" ]; then
  docker compose up -d --build --force-recreate matrix-node
else
  docker compose build -q matrix-node
  echo "Panel built. It starts with the first Matrix server."
fi

# ---- 8. LiveKit reads its TURN certificate only when it starts: every 6 hours, restart it if Caddy renewed it
# (an IP address's certificate lasts six days, a domain's 90) ----
python3 mx.py livekit-cert   # remember the current certificate
cat > /etc/systemd/system/livekit-cert-reload.service <<'EOF'
[Unit]
Description=Restart LiveKit if Caddy renewed its TURN certificate; report certificate problems
[Service]
Type=oneshot
WorkingDirectory=/opt/matrix
ExecStart=/usr/bin/python3 /opt/matrix/mx.py livekit-cert
# and read Caddy's log for certificates it couldn't get, for the panel's Certificates page
ExecStart=/usr/bin/python3 /opt/matrix/mx.py certs
EOF
cat > /etc/systemd/system/livekit-cert-reload.timer <<'EOF'
[Unit]
Description=Check LiveKit's TURN certificate every 6 hours
[Timer]
OnBootSec=10min
OnUnitActiveSec=6h
Persistent=true
[Install]
WantedBy=timers.target
EOF
# ---- 9. federation changes saved in the panel: root applies them (the panel can't restart Synapse itself) ----
cat > /etc/systemd/system/matrix-federation.service <<'UNIT'
[Unit]
Description=Apply the federation changes saved in matrix-node
[Service]
Type=oneshot
WorkingDirectory=/opt/matrix
ExecStart=/usr/bin/python3 /opt/matrix/mx.py federation
UNIT
cat > /etc/systemd/system/matrix-federation.path <<'UNIT'
[Unit]
Description=Watch for federation changes saved in matrix-node
[Path]
PathChanged=/opt/matrix/federation/requests
Unit=matrix-federation.service
[Install]
WantedBy=paths.target
UNIT
# ---- 10. a certificate retry asked for on the panel's Certificates page: root restarts Caddy ----
cat > /etc/systemd/system/matrix-certs.service <<'UNIT'
[Unit]
Description=Retry certificates as asked in matrix-node, and report what Caddy's log says
[Service]
Type=oneshot
WorkingDirectory=/opt/matrix
ExecStart=/usr/bin/python3 /opt/matrix/mx.py certs
UNIT
cat > /etc/systemd/system/matrix-certs.path <<'UNIT'
[Unit]
Description=Watch for certificate retries asked for in matrix-node
[Path]
PathChanged=/opt/matrix/certs/requests
Unit=matrix-certs.service
[Install]
WantedBy=paths.target
UNIT
# ---- 11. a new Matrix server asked for on the panel's "Add a server" page: root makes it (new-group.sh) ----
cat > /etc/systemd/system/matrix-create.service <<'UNIT'
[Unit]
Description=Make the Matrix servers asked for in matrix-node
After=docker.service network-online.target
[Service]
Type=oneshot
WorkingDirectory=/opt/matrix
ExecStart=/usr/bin/python3 /opt/matrix/mx.py create-requests
UNIT
cat > /etc/systemd/system/matrix-create.path <<'UNIT'
[Unit]
Description=Watch for new Matrix servers asked for in matrix-node
[Path]
PathChanged=/opt/matrix/create/requests
Unit=matrix-create.service
[Install]
WantedBy=paths.target
UNIT
systemctl daemon-reload
systemctl enable livekit-cert-reload.timer >/dev/null
systemctl restart livekit-cert-reload.timer
systemctl enable --now matrix-federation.path >/dev/null
systemctl enable --now matrix-create.path >/dev/null
python3 mx.py federation   # anything saved while the watcher was off
systemctl enable --now matrix-certs.path >/dev/null
python3 mx.py certs >/dev/null || true   # the Certificates page's first report

step "Done"
if [ "${MX_INSTALLER:-}" != 1 ]; then   # the release installer says this itself, at its own end
  [ -n "$SERVERS" ] || echo "The node is ready for its first Matrix server:  cd /opt/matrix && ./new-group.sh NAME DOMAIN"
  # The panel's sign-in: username admin and its random password. Not an error if it was changed in the panel since.
  matrix-login || true
  echo "Show this again any time with: matrix-login"
fi
docker compose ps --format 'table {{.Service}}\t{{.Status}}'
step "What's reachable from outside this machine"
python3 mx.py exposure || echo "Fix the PROBLEM line(s) above before using the node."
