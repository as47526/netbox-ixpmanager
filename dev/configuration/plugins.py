# Mounted as /etc/netbox/config/plugins.py into the development NetBox (dev/up.sh).
# netbox_dns and netbox_routing (dev/Containerfile): the drift checks of reverse DNS and BGP sessions
PLUGINS = ["netbox_ixpmanager", "netbox_dns", "netbox_routing"]
PLUGINS_CONFIG = {
    "netbox_ixpmanager": {
        "site_peeringdb_field": "PeeringDB_Facility",
        # key files for the fake IXP Manager (dev/up.sh): dev-user, dev-superuser
        "api_key_dir": "/opt/netbox-ixpmanager/dev/.keys",
        # every key file is bound to the IXP Manager it belongs to: here the fake one of the pod
        "api_key_urls": {"dev-user": "http://127.0.0.1:8090", "dev-superuser": "http://127.0.0.1:8090"},
        "contacts": "all",
    },
}

# development instance only: allows manage.py makemigrations
DEVELOPER = True
