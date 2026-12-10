#!/bin/sh
# Run the plugin's Django tests inside NetBox, in CI (.github/workflows/ci.yml) or in any container with Python,
# PostgreSQL and Redis reachable (DB_HOST, REDIS_HOST, default localhost).
#   NETBOX_REF       NetBox tag to test against (default v4.7.7)
#   EXTRA_PACKAGES   pip requirements of optional plugins, e.g. "netbox-plugin-dns==1.7.4 netbox-routing==0.5.1"
#   EXTRA_PLUGINS    their modules, e.g. "netbox_dns netbox_routing"
set -eu
here=$(cd "$(dirname "$0")/../.." && pwd)
ref=${NETBOX_REF:-v4.7.7}
netbox=${NETBOX_DIR:-$here/.netbox}

[ -d "$netbox/.git" ] || git clone --quiet --depth 1 --branch "$ref" https://github.com/netbox-community/netbox.git "$netbox"
python -m pip install --quiet --upgrade pip
python -m pip install --quiet -r "$netbox/requirements.txt"
python -m pip install --quiet -e "$here" ${EXTRA_PACKAGES:-}
cp "$here/.github/ci/configuration.py" "$netbox/netbox/netbox/configuration.py"
cd "$netbox/netbox"
python manage.py check
python manage.py makemigrations netbox_ixpmanager --check --dry-run
python manage.py test netbox_ixpmanager --parallel 1 --noinput
