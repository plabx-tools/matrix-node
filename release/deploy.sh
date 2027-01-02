#!/usr/bin/env bash
# release/deploy.sh [--server svr15] [--skip-tests] [--version X.Y.Z] [-- INSTALLER OPTIONS]
#
# Deploys matrix-node to a Matrix node over SSH: the same installer as a release (release/build.sh), uploaded and run
# as root. On a new machine that sets the node up with its first Matrix server; on a node that's already
# set up it upgrades it (backup in /root, keys and data kept).
#
#   release/deploy.sh                                   this working tree, to svr15
#   release/deploy.sh --version 1.0.0                   the released release/v1.0.0/matrix-node-v1.0.0.sh
#   release/deploy.sh --server svr30                     a new node, on its IP address (no domain)
#   release/deploy.sh --server svr30 -- --server-name chat.example.org --panel-host panel.example.org
#
#  1. runs the panel's tests (skip with --skip-tests; not run with --version)
#  2. builds the installer from this working tree (or takes the released one)
#  3. uploads it to /root and runs it; the operator password line is removed on the server, so it never leaves it
#
# Signs in with the SSH tools in $DEPLOY_TOOLS (default /work/tools/deploy), which read the server's logins file
# themselves. Nothing secret is stored in or printed by this script.
set -euo pipefail

SERVER=svr15
TESTS=1
VERSION=
while [ $# -gt 0 ]; do
  case "$1" in
    --server) SERVER=${2:?--server needs a name}; shift 2 ;;
    --skip-tests) TESTS=0; shift ;;
    --version) VERSION=${2:?--version needs X.Y.Z}; VERSION=${VERSION#v}; shift 2 ;;
    --) shift; break ;;
    -h|--help) sed -n '2,19p' "$0"; exit 0 ;;
    *) echo "unknown option $1 (installer options go after --)" >&2; exit 2 ;;
  esac
done
ARGS=("$@")

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(dirname "$HERE")
TOOLS=${DEPLOY_TOOLS:-/work/tools/deploy}
step() { echo "==> $*"; }
for f in "$TOOLS/ssh-put.py" "$TOOLS/ssh-run.py"; do [ -e "$f" ] || { echo "missing: $f" >&2; exit 1; }; done
for a in "${ARGS[@]}"; do [[ $a =~ ^[A-Za-z0-9.:_-]+$ ]] || { echo "unexpected installer option: $a" >&2; exit 2; }; done

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
if [ -n "$VERSION" ]; then
  INSTALLER=$HERE/v$VERSION/matrix-node-v$VERSION.sh
  [ -f "$INSTALLER" ] || { echo "no $INSTALLER: build it with release/build.sh $VERSION" >&2; exit 1; }
else
  if [ "$TESTS" = 1 ]; then
    step "Tests"
    (cd "$REPO" && python3 -m unittest discover -s tests -t . -q)
  fi
  step "Building the installer from this working tree"
  BUILD_OUT_DIR=$TMP bash "$HERE/build.sh" 0.0.0 >/dev/null
  mv "$TMP/matrix-node-v0.0.0.sh" "$TMP/matrix-node-dev.sh"
  sed -i 's/^VERSION=0\.0\.0$/VERSION=dev/' "$TMP/matrix-node-dev.sh"
  INSTALLER=$TMP/matrix-node-dev.sh
fi

step "Uploading $(basename "$INSTALLER") to $SERVER"
python3 "$TOOLS/ssh-put.py" --server "$SERVER" "$INSTALLER" /root/matrix-node-install.sh >/dev/null

step "Running it on $SERVER"
cat > "$TMP/run.sh" <<EOF
set -uo pipefail
bash /root/matrix-node-install.sh ${ARGS[*]} 2>&1 | grep -v '^Password:'
rc=\${PIPESTATUS[0]}
rm -f /root/matrix-node-install.sh
[ "\$rc" = 0 ] || { echo "the installer stopped (exit \$rc)"; exit "\$rc"; }
if ls /opt/matrix-groups/*/.env >/dev/null 2>&1; then
  for i in \$(seq 1 20); do
    code=\$(curl -sS -o /dev/null -w '%{http_code}' http://127.0.0.1:8090/ 2>/dev/null || true)
    case "\$code" in [1-5][0-9][0-9]) echo "panel is up on 127.0.0.1:8090 (HTTP \$code)"; exit 0 ;; esac
    sleep 2
  done
  echo "panel didn't answer on 127.0.0.1:8090"; cd /opt/matrix && docker compose logs --tail 30 matrix-node; exit 1
fi
echo "No Matrix servers yet. Add one on the node:  cd /opt/matrix && ./new-group.sh NAME DOMAIN"
EOF
python3 "$TOOLS/ssh-run.py" --server "$SERVER" --script "$TMP/run.sh"
step "Deployed to $SERVER"
echo "The panel's address, username and password: SSH in to $SERVER and run  sudo matrix-login"
