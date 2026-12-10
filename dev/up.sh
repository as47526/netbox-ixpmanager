#!/usr/bin/env bash
# Development NetBox for netbox-ixpmanager: podman pod "nbix" with Postgres, Redis, NetBox and an RQ worker.
# The plugin is mounted from this repository (PYTHONPATH), so code changes need only a restart of the NetBox
# and worker containers (dev/manage.sh restart). Only 127.0.0.1:${NBIX_PORT:-8471} is published.
# Secrets of this throwaway instance are generated once into dev/.env (mode 0600, not committed).
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
repo=$(dirname "$here")
BASE_IMAGE=${BASE_IMAGE:-docker.io/netboxcommunity/netbox:v4.7.7}
# NetBox with netbox-dns and netbox-routing (dev/Containerfile), built once; remove the image to rebuild it
NETBOX_IMAGE=${NETBOX_IMAGE:-localhost/nbix-netbox:v4.7.7-plugins}
POSTGRES_IMAGE=${POSTGRES_IMAGE:-docker.io/library/postgres:17-alpine}
REDIS_IMAGE=${REDIS_IMAGE:-docker.io/library/redis:8-alpine}
PORT=${NBIX_PORT:-8471}
env_file=$here/.env

if [ ! -f "$env_file" ]; then
  rnd() { python3 -c "import secrets; print(secrets.token_urlsafe($1))"; }
  (umask 077; cat > "$env_file" <<ENV
DB_HOST=127.0.0.1
DB_NAME=netbox
DB_USER=netbox
DB_PASSWORD=$(rnd 24)
REDIS_HOST=127.0.0.1
REDIS_DATABASE=0
REDIS_CACHE_HOST=127.0.0.1
REDIS_CACHE_DATABASE=1
SECRET_KEY=$(rnd 48)
API_TOKEN_PEPPER_1=$(rnd 48)
SUPERUSER_NAME=admin
SUPERUSER_EMAIL=admin@example.net
SUPERUSER_PASSWORD=$(rnd 12)
PYTHONPATH=/opt/netbox-ixpmanager
MAX_DB_WAIT_TIME=120
ENV
  )
  echo "created $env_file (admin password: grep SUPERUSER_PASSWORD $env_file)"
fi
DB_PASSWORD=$(sed -n 's/^DB_PASSWORD=//p' "$env_file")

if ! podman image exists "$NETBOX_IMAGE"; then
  podman build -q -t "$NETBOX_IMAGE" --build-arg NETBOX_IMAGE="$BASE_IMAGE" -f "$here/Containerfile" "$here" >/dev/null
  echo "built $NETBOX_IMAGE"
fi
if ! podman pod exists nbix; then
  podman pod create --name nbix -p "127.0.0.1:${PORT}:8080" >/dev/null
fi
run() {  # name, then podman run arguments
  local name=$1; shift
  if podman container exists "$name"; then
    podman start "$name" >/dev/null
  else
    podman run -d --pod nbix --name "$name" "$@" >/dev/null
  fi
  echo "started $name"
}
run nbix-postgres -e POSTGRES_DB=netbox -e POSTGRES_USER=netbox -e POSTGRES_PASSWORD="$DB_PASSWORD" \
  -v nbix-postgres:/var/lib/postgresql/data "$POSTGRES_IMAGE"
run nbix-redis "$REDIS_IMAGE"
common=(--env-file "$env_file" -v "$repo:/opt/netbox-ixpmanager:z"
        -v "$here/configuration/plugins.py:/etc/netbox/config/plugins.py:ro,z")
run nbix-netbox "${common[@]}" -v nbix-media:/opt/netbox/netbox/media "$NETBOX_IMAGE"
# the worker skips the entrypoint (migrations run in nbix-netbox); jobs fail until NetBox is migrated
run nbix-worker "${common[@]}" --entrypoint /usr/bin/tini "$NETBOX_IMAGE" -- \
  /opt/netbox/venv/bin/python /opt/netbox/netbox/manage.py rqworker high default low
# a fake IXP Manager inside the pod (http://127.0.0.1:8090) that answers from dev/real (if there) or the fixtures;
# the key files in dev/.keys (setting api_key_dir) select the access level: dev-user, dev-superuser
mkdir -p "$here/.keys"
for level in user superuser; do printf 'dev-%s\n' "$level" > "$here/.keys/dev-$level"; done
run nbix-fakeixpm -v "$repo:/opt/netbox-ixpmanager:ro,z" --entrypoint /opt/netbox/venv/bin/python "$NETBOX_IMAGE" \
  /opt/netbox-ixpmanager/dev/fake_ixpm.py 8090
echo "NetBox: http://127.0.0.1:${PORT}/ (first start migrates, takes a few minutes: podman logs -f nbix-netbox)"
