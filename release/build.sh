#!/usr/bin/env bash
# release/build.sh VERSION      e.g.  release/build.sh 1.0.0
#
# Makes release/vVERSION/matrix-node-vVERSION.sh: one self-contained installer for a Matrix node. It carries the panel
# (Dockerfile + panel/) and the node scripts (server/), and sets a machine up to the point of adding Matrix servers.
# Also adds its checksum to release/vVERSION/SHA256SUMS (next to the Android app's). Nothing secret goes in it:
# every key and password is made on the server when the installer runs.
set -euo pipefail
VERSION=${1:?usage: release/build.sh VERSION   (e.g. 1.0.0)}
VERSION=${VERSION#v}
[[ $VERSION =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "VERSION looks like 1.0.0" >&2; exit 2; }

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(dirname "$HERE")
OUT_DIR=${BUILD_OUT_DIR:-$HERE/v$VERSION}   # deploy.sh builds a throwaway copy elsewhere
OUT=$OUT_DIR/matrix-node-v$VERSION.sh
for f in Dockerfile panel/__main__.py server/compose.yaml server/install-node.sh server/mx.py server/new-group.sh \
         server/group-template; do
  [ -e "$REPO/$f" ] || { echo "missing: $f" >&2; exit 1; }
done

STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT
mkdir -p "$STAGE/node/matrix-node"
# The node's own files (they go straight into /opt/matrix) ...
cp -a "$REPO/server/." "$STAGE/node/"
# ... and the panel's source, which compose.yaml builds as ./matrix-node.
cp -a "$REPO/Dockerfile" "$REPO/README.md" "$REPO/panel" "$STAGE/node/matrix-node/"
find "$STAGE" \( -name __pycache__ -o -name '*.pyc' -o -name '.pytest_cache' \) -prune -exec rm -rf {} +
echo "$VERSION" > "$STAGE/node/VERSION"

mkdir -p "$OUT_DIR"
{
  sed "s/@VERSION@/$VERSION/g" <<'INSTALLER'
#!/usr/bin/env bash
# matrix-node v@VERSION@: sets up a Matrix node on Ubuntu (24.04 or newer), up to the point of adding Matrix servers.
#
#   sudo bash matrix-node-v@VERSION@.sh [--panel-host panel.example.org] [--rtc-host rtc.example.org] [--ip 203.0.113.5]
#
#   --panel-host NAME  open the panel (and the phone app's connection) at https://NAME on port 443: a domain whose DNS
#                      points at this machine. Left out: https://<this machine's IP>:8443. "off": SSH tunnel only.
#   --rtc-host NAME    where calls go for every Matrix server on this node: a domain pointing here. Left out: this
#                      machine's IP address. (DNS names must not be proxied, e.g. Cloudflare "DNS only".)
#   --ip IP            this machine's public IPv4 address, if it can't be detected.
# Settings are kept after the first run; give an option again to change it.
#
# What it does: installs Docker and the firewall, puts the node in /opt/matrix, makes the node's keys and the panel's
# operator account, starts Caddy (HTTPS) and LiveKit (calls), and builds the panel. Then add Matrix servers with
#   cd /opt/matrix && ./new-group.sh NAME DOMAIN
# which also starts the panel. On a node that's already set up it upgrades it instead: it backs up /opt/matrix's
# files to /root, swaps in the new ones and re-runs the setup. Keys, accounts and data are kept. Safe to run again.
set -euo pipefail
VERSION=@VERSION@
DEST=/opt/matrix
RTC= PANEL= IP=
while [ $# -gt 0 ]; do
  case "$1" in
    --rtc-host) RTC=${2:?--rtc-host needs a name}; shift 2 ;;
    --panel-host) PANEL=${2:?--panel-host needs a name}; shift 2 ;;
    --ip) IP=${2:?--ip needs an address}; shift 2 ;;
    -h|--help) sed -n '2,18p' "$0"; exit 0 ;;
    *) echo "unknown option $1 (see --help)" >&2; exit 2 ;;
  esac
done
step() { echo "==> $*"; }
[ "$(id -u)" = 0 ] || { echo "Run it as root: sudo bash $0 ..." >&2; exit 1; }
grep -qi ubuntu /etc/os-release 2>/dev/null || { echo "This installer is for Ubuntu." >&2; exit 1; }

# A new machine gets its node settings (node.json) the first time. The first node (svr15), set up before there was
# an installer, has groups but no node.json: it keeps its settings unless an option asks for a change.
NEW=
[ ! -f "$DEST/node.json" ] && ! ls /opt/matrix-groups/*/.env >/dev/null 2>&1 && NEW=1

step "matrix-node v$VERSION"
export DEBIAN_FRONTEND=noninteractive
command -v python3 >/dev/null && command -v curl >/dev/null || {
  apt-get update -qq && apt-get install -y -qq python3 curl ca-certificates >/dev/null; }

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
sed '1,/^__PAYLOAD_BELOW__$/d' "$0" | base64 -d | tar xzf - -C "$WORK"
[ -f "$WORK/node/mx.py" ] && [ -f "$WORK/node/matrix-node/Dockerfile" ] || { echo "The installer is damaged." >&2; exit 1; }

mkdir -p "$DEST"
chmod 700 "$DEST"
cd "$DEST"
if [ -f compose.yaml ]; then
  step "Backing up the node's current files"
  b=/root/matrix-node-backup-$(date +%Y%m%d-%H%M%S).tgz
  tar czf "$b" $(ls -d compose.yaml mx.py install-node.sh new-group.sh README.md VERSION group-template partner \
    matrix-node matrix-panel panel-servers.json panel_host node.json 2>/dev/null)
  echo "saved $b"
  # The panel's container from before it was renamed matrix-node, if any: stop it so its port is free.
  if command -v docker >/dev/null; then
    old=$(docker ps -aq --filter label=com.docker.compose.project=matrix --filter label=com.docker.compose.service=matrix-panel)
    [ -n "$old" ] && docker rm -f $old >/dev/null && echo "removed the old matrix-panel container"
    docker image rm matrix-matrix-panel >/dev/null 2>&1 && echo "removed the old matrix-panel image" || true
  fi
fi

step "Putting the node's files in $DEST"
# Only the program files change. Kept: private/ (keys, accounts), the generated Caddyfile, livekit.yaml and
# panel-servers.json, node.json, panel_host, federation/, create/ and certs/, and every group in /opt/matrix-groups.
rm -rf matrix-panel matrix-node group-template partner
cp -a "$WORK/node/." .
chown -R root:root "$DEST/matrix-node" "$DEST/group-template"
chmod 755 mx.py install-node.sh new-group.sh

if [ -n "$NEW$RTC$PANEL$IP" ]; then
  step "This node's settings"
  args=()
  [ -n "$RTC" ] && args+=(--rtc-host "$RTC")
  [ -n "$PANEL" ] && args+=(--panel-host "$PANEL")
  [ -n "$IP" ] && args+=(--ip "$IP")
  python3 mx.py node-setup ${args[@]+"${args[@]}"}
fi

bash install-node.sh
ph=$(cat panel_host 2>/dev/null || true)
echo
echo "Panel: ${ph:+https://$ph  (also for the matrix-node phone app), or }an SSH tunnel to 127.0.0.1:8090"
echo "Add a Matrix server:  cd /opt/matrix && ./new-group.sh NAME DOMAIN    (or NAME ip, named by this machine's address)"
exit 0
__PAYLOAD_BELOW__
INSTALLER
  tar czf - -C "$STAGE" node | base64 -w 76
} > "$OUT"
chmod 755 "$OUT"

cd "$OUT_DIR"
name=$(basename "$OUT")
touch SHA256SUMS
grep -v "  $name\$" SHA256SUMS > SHA256SUMS.new || true
sha256sum "$name" >> SHA256SUMS.new
sort -k2 SHA256SUMS.new > SHA256SUMS
rm -f SHA256SUMS.new
echo "Built $OUT ($(du -h "$name" | cut -f1))"
