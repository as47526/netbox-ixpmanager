#!/usr/bin/env bash
# dev/manage.sh <manage.py arguments>   run manage.py in the development NetBox
# dev/manage.sh restart                 restart NetBox and worker after code changes
# dev/manage.sh seed                    add NetBox objects to try the mappers with (dev/seed.py, idempotent)
# dev/manage.sh down                    stop the pod (data stays in the volumes nbix-postgres, nbix-media)
# dev/manage.sh destroy                 remove pod and volumes
set -euo pipefail
case "${1:-}" in
  restart) podman restart nbix-netbox nbix-worker >/dev/null && echo restarted ;;
  seed) echo 'exec(open("/opt/netbox-ixpmanager/dev/seed.py").read())' \
          | podman exec -i -w /opt/netbox/netbox nbix-netbox /opt/netbox/venv/bin/python manage.py nbshell 2>&1 \
          | grep -o "SEED.*" ;;
  down) podman pod stop nbix >/dev/null && echo stopped ;;
  destroy) podman pod rm -f nbix >/dev/null; podman volume rm -f nbix-postgres nbix-media >/dev/null; echo removed ;;
  *) exec podman exec -i -w /opt/netbox/netbox nbix-netbox /opt/netbox/venv/bin/python manage.py "$@" ;;
esac
