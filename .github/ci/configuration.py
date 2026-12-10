# NetBox configuration for the plugin's tests in CI (.github/ci/netbox-tests.sh). Not for production.
import os

ALLOWED_HOSTS = ["*"]
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": "netbox",
        "USER": "netbox",
        "PASSWORD": "netbox",
        "HOST": os.environ.get("DB_HOST", "localhost"),
        "PORT": "",
    }
}
REDIS = {
    "tasks": {"HOST": os.environ.get("REDIS_HOST", "localhost"), "PORT": 6379, "DATABASE": 0, "SSL": False},
    "caching": {"HOST": os.environ.get("REDIS_HOST", "localhost"), "PORT": 6379, "DATABASE": 1, "SSL": False},
}
SECRET_KEY = "ci-only-secret-key-not-used-anywhere-else-0123456789abcdef"
API_TOKEN_PEPPERS = {1: "ci-only-pepper-not-used-anywhere-else-0123456789abcdef"}

# the optional plugins the drift checks compare against: EXTRA_PLUGINS="netbox_dns netbox_routing"
PLUGINS = ["netbox_ixpmanager", *os.environ.get("EXTRA_PLUGINS", "").split()]
PLUGINS_CONFIG = {
    "netbox_ixpmanager": {
        "site_peeringdb_field": "PeeringDB_Facility",
        "contacts": "all",
    },
}
