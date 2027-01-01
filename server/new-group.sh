#!/usr/bin/env bash
# Adds a group (its own Matrix server) to this node, or updates one:  ./new-group.sh NAME DOMAIN
#   e.g. ./new-group.sh alpha alpha.boxi.io   (DOMAIN's DNS must point at this machine, not proxied)
#   or   ./new-group.sh main ip               (no domain: named by this node's IP address; see mx.py server-name)
# The panel's "Create a Matrix server" runs this too (mx.py create-requests, with MX_FROM_PANEL=1).
# Makes /opt/matrix-groups/NAME, starts its Synapse, PostgreSQL and call-ticket service, creates @admin:DOMAIN,
# then updates the shared Caddy, LiveKit and panel. Run as root from /opt/matrix. Safe to run again. Prints no secrets.
set -euo pipefail
umask 077
[ $# -eq 2 ] || { echo "usage: $0 NAME DOMAIN"; exit 2; }
NAME=$1
cd /opt/matrix
step() { echo "==> $*"; }
DOMAIN=$(python3 mx.py server-name "$NAME" "$2")

step "Group $NAME ($DOMAIN)"
python3 mx.py node-secrets >/dev/null
python3 mx.py new-group "$NAME" "$DOMAIN"
G=/opt/matrix-groups/$NAME
PORT=$(grep '^SYNAPSE_PORT=' "$G/.env" | cut -d= -f2)

cd "$G"
if [ ! -s "synapse/$DOMAIN.signing.key" ]; then
  docker compose run --rm -q --entrypoint python synapse -m synapse.app.homeserver -c /data/homeserver.yaml --generate-keys >/dev/null
  chown -R 991:991 synapse
fi
step "Starting its Synapse, PostgreSQL and call-ticket service"
docker compose pull -q
docker compose up -d
docker compose restart synapse >/dev/null   # pick up config changes on a re-run
for i in $(seq 1 60); do curl -fsS "http://127.0.0.1:$PORT/health" >/dev/null 2>&1 && break; sleep 3; done
curl -fsS "http://127.0.0.1:$PORT/health" >/dev/null && echo "Synapse is up" || { echo "Synapse did not start"; docker compose logs --tail 40 synapse; exit 1; }

step "Admin account"
if ! docker compose exec -T synapse register_new_matrix_user -c /data/homeserver.yaml -u admin --password-file /dev/stdin --admin --exists-ok http://localhost:8008 < private/admin_password >/dev/null 2>/tmp/reg.err; then
  echo "Couldn't create the admin account:"; grep -v -i password /tmp/reg.err | tail -5; rm -f /tmp/reg.err; exit 1
fi
rm -f /tmp/reg.err
echo "@admin:$DOMAIN exists and is a server admin"
python3 /opt/matrix/mx.py token "$NAME"

step "Updating the shared Caddy, LiveKit and panel"
cd /opt/matrix
python3 mx.py sync
if docker compose ps --status running --services 2>/dev/null | grep -q '^caddy$'; then
  docker compose restart caddy >/dev/null
  [ -s livekit.yaml ] && docker compose up -d --force-recreate livekit >/dev/null
  if [ "${MX_FROM_PANEL:-}" = 1 ]; then
    echo "Caddy and LiveKit now know about $NAME; the panel picks it up by itself"   # no restart: nobody is signed out
  else
    docker compose up -d --build --force-recreate matrix-node >/dev/null
    echo "Caddy, LiveKit and the panel now know about $NAME"
  fi
else
  ./install-node.sh
fi
step "Done: $NAME is https://$DOMAIN"
case "$DOMAIN" in
  [0-9]*) echo "People sign in to $DOMAIN in their Matrix app (user IDs look like @mary:$DOMAIN)." ;;
esac
