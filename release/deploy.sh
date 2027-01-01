#!/usr/bin/env bash
# release/deploy.sh [--server svr15] [--skip-tests]
#
# Deploys matrix-node (the panel) and the node files from ../matrix-server to /opt/matrix on the Matrix node, then
# re-runs install-node.sh there (rebuilds the panel, restarts Caddy and LiveKit). Safe to run again.
#
#  1. runs the panel's tests (skip with --skip-tests)
#  2. backs up the node's current files to /root/matrix-node-backup-<time>.tgz
#  3. uploads everything to staging folders, then swaps them in place (so a failed upload changes nothing)
#  4. removes the old "matrix-panel" container and folder if they're still there (the name before the rename)
#  5. runs install-node.sh, hiding the operator password line
#
# Signs in with the SSH tools in $DEPLOY_TOOLS (default /work/tools/deploy), which read the server's logins file
# themselves. Nothing secret is stored in or printed by this script. The panel's data volume is left alone.
set -euo pipefail

SERVER=svr15
TESTS=1
while [ $# -gt 0 ]; do
  case "$1" in
    --server) SERVER=${2:?--server needs a name}; shift 2 ;;
    --skip-tests) TESTS=0; shift ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac
done

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(dirname "$HERE")                     # matrix-node
NODE_SRC=$(dirname "$REPO")/matrix-server   # install-node.sh, mx.py, compose.yaml ...
TOOLS=${DEPLOY_TOOLS:-/work/tools/deploy}
DEST=/opt/matrix
step() { echo "==> $*"; }

for f in "$REPO/Dockerfile" "$REPO/panel/__main__.py" "$NODE_SRC/compose.yaml" "$NODE_SRC/install-node.sh" \
         "$NODE_SRC/mx.py" "$NODE_SRC/new-group.sh" "$NODE_SRC/group-template" "$TOOLS/ssh-put.py" "$TOOLS/ssh-run.py"; do
  [ -e "$f" ] || { echo "missing: $f" >&2; exit 1; }
done
grep -q '^  matrix-node:' "$NODE_SRC/compose.yaml" || { echo "compose.yaml has no matrix-node service" >&2; exit 1; }

put() { python3 "$TOOLS/ssh-put.py" --server "$SERVER" "$@"; }
run() { python3 "$TOOLS/ssh-run.py" --server "$SERVER" -- "$1"; }

if [ "$TESTS" = 1 ]; then
  step "Tests"
  (cd "$REPO" && python3 -m unittest discover -s tests -q)
fi

step "Backing up $SERVER:$DEST"
run "set -e; cd $DEST; f=/root/matrix-node-backup-\$(date +%Y%m%d-%H%M%S).tgz
  tar czf \$f \$(ls -d compose.yaml mx.py install-node.sh new-group.sh README.md group-template panel-servers.json \
    panel_host matrix-node matrix-panel 2>/dev/null); echo \"saved \$f\""

step "Uploading to staging folders"
run "rm -rf $DEST/.stage-panel $DEST/.stage-node"
put "$REPO" "$DEST/.stage-panel" --exclude android --exclude release --exclude tests --exclude .venv --exclude private
for f in compose.yaml mx.py install-node.sh new-group.sh README.md; do
  put "$NODE_SRC/$f" "$DEST/.stage-node/$f"
done
put "$NODE_SRC/group-template" "$DEST/.stage-node/group-template"

step "Swapping in the new files and running install-node.sh"
SCRIPT=$(mktemp)
trap 'rm -f "$SCRIPT"' EXIT
cat > "$SCRIPT" <<EOF
set -euo pipefail
cd $DEST
[ -f .stage-panel/Dockerfile ] && [ -f .stage-node/compose.yaml ] || { echo "staging is incomplete"; exit 1; }
# The panel's container from before the rename to matrix-node, if any: stop it so the port is free.
old=\$(docker ps -aq --filter label=com.docker.compose.project=matrix --filter label=com.docker.compose.service=matrix-panel)
[ -n "\$old" ] && docker rm -f \$old >/dev/null && echo "removed the old matrix-panel container"
docker image rm matrix-matrix-panel >/dev/null 2>&1 && echo "removed the old matrix-panel image" || true
rm -rf matrix-panel matrix-node group-template
mv .stage-panel matrix-node
cp -a .stage-node/. .
rm -rf .stage-node
chmod 755 mx.py install-node.sh new-group.sh
set +e
bash install-node.sh 2>&1 | grep -v '^Password:'
rc=\${PIPESTATUS[0]}
set -e
[ "\$rc" = 0 ] || { echo "install-node.sh failed (exit \$rc)"; exit "\$rc"; }
echo "==> Checking the panel answers"
for i in \$(seq 1 20); do
  code=\$(curl -sS -o /dev/null -w '%{http_code}' http://127.0.0.1:8090/ 2>/dev/null || true)
  case "\$code" in [1-5][0-9][0-9]) echo "panel is up on 127.0.0.1:8090 (HTTP \$code)"; exit 0 ;; esac
  sleep 2
done
echo "panel didn't answer on 127.0.0.1:8090"; docker compose logs --tail 30 matrix-node; exit 1
EOF
python3 "$TOOLS/ssh-run.py" --server "$SERVER" --script "$SCRIPT"
step "Deployed to $SERVER"
