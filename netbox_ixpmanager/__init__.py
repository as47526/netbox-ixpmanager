"""NetBox plugin netbox-ixpmanager: members, peering LANs and ports from IXP Manager, drift against NetBox.

The API client (netbox_ixpmanager.client) needs neither Django nor NetBox. The plugin configuration is only
defined when NetBox can be imported, so the client and its tests also work outside NetBox.
"""

__version__ = "0.2.0b1"

try:
    from netbox.plugins import PluginConfig
except ImportError:  # outside NetBox
    PluginConfig = None

if PluginConfig is not None:

    class IXPManagerConfig(PluginConfig):
        name = "netbox_ixpmanager"
        verbose_name = "IXP Manager"
        description = "Import from IXP Manager and drift report against NetBox"
        version = __version__
        author = "handily networks GmbH"
        base_url = "ixpmanager"
        min_version = "4.7.0"
        max_version = "4.7.99"
        graphql_schema = "graphql.schema.schema"
        default_settings = {
            "http_timeout": 30,
            # API keys are files in this directory (one key per file); an instance names only the file
            "api_key_dir": "/etc/netbox/ixpmanager",
            # {key file: base URL}: a key file is used only for the IXP Manager it is bound to here
            "api_key_urls": {},
            # inactive user that owns changelog entries of periodic syncs; created when missing
            "sync_user": "ixpm-sync",
            # custom field on dcim.Site with the PeeringDB facility (id or URL .../fac/<id>); empty: no site lookup
            "site_peeringdb_field": "",
            # contacts from IXP Manager: "none", "roles" (role addresses such as NOC, peering) or "all" (also persons)
            "contacts": "none",
        }

    config = IXPManagerConfig
