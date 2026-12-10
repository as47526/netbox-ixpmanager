import django_tables2 as tables
from django.utils.html import format_html_join
from django.utils.safestring import mark_safe
from django.utils.translation import gettext_lazy as _
from netbox.tables import NetBoxTable, PrimaryModelTable, columns

from .models import (
    DriftFinding,
    Infrastructure,
    IXPManagerInstance,
    Member,
    MemberConnection,
    MemberContact,
    MemberTypeMapping,
    PeeringLAN,
    Switch,
    SwitchPort,
    TagMapping,
)

__all__ = (
    "DriftFindingTable",
    "IXPManagerInstanceTable",
    "InfrastructureTable",
    "MemberConnectionTable",
    "MemberContactTable",
    "MemberTable",
    "MemberTypeMappingTable",
    "PeeringLANTable",
    "SwitchPortTable",
    "SwitchTable",
    "TagMappingTable",
)

PLUGIN = "plugins:netbox_ixpmanager"
IXPM_TAGS = '{% include "netbox_ixpmanager/inc/ixpm_tags.html" with value=record.ixpm_tags %}'
SYNCED_COLUMNS = ("status", "tags", "created", "last_updated")


class SuggestionsColumn(tables.Column):
    """Suggestions for the open mappings of a row (computed per row; nothing is applied without a confirmation)."""

    def __init__(self, **kwargs):
        super().__init__(empty_values=(), orderable=False, verbose_name=_("Suggestions"), **kwargs)

    def render(self, record, table):
        from .mappings import open_suggestions

        user = _table_user(table)
        found = open_suggestions(record, user) if user is not None else []
        if not found:
            return "\u2014"
        return format_html_join(
            mark_safe("<br>"), "{}: {}", (
                (mf.label, format_html_join(", ", '<a href="{}">{}</a> <span class="text-muted">({})</span>', (
                    (s.target.get_absolute_url(), s.target, s.reason) for s in suggestions
                ))) for mf, suggestions in found
            ),
        )

    def value(self, record, table):
        from .mappings import open_suggestions

        user = _table_user(table)  # the export has no template context; without a user it lists nothing
        found = open_suggestions(record, user) if user is not None else []
        return "; ".join(f"{mf.label}: " + ", ".join(str(s.target) for s in suggestions) for mf, suggestions in found)


def _table_user(table):
    """The user a table is shown or exported for: from the template context, else from configure()."""
    request = getattr(table, "context", {}).get("request") if hasattr(table, "context") else None
    return getattr(request, "user", None) or getattr(table, "_ixpm_user", None)


class UserTableMixin:
    """Keeps the request's user (configure() runs for the list page and the export), so the suggestions column is
    limited to what that user may view, also in a CSV export."""

    def configure(self, request):
        self._ixpm_user = request.user
        return super().configure(request)


class SyncedTable(NetBoxTable):
    """Objects written by the sync without mappings: no edit view."""

    actions = columns.ActionsColumn(actions=("delete", "changelog"))


class MappedTable(UserTableMixin, SyncedTable):
    """Objects written by the sync with mappings: the edit view changes only the mappings."""

    actions = columns.ActionsColumn(actions=("edit", "delete", "changelog"))
    suggestions = SuggestionsColumn()


class IXPManagerInstanceTable(PrimaryModelTable):
    name = tables.Column(verbose_name=_("Name"), linkify=True)
    base_url = tables.Column(verbose_name=_("Base URL"))
    tenant = tables.Column(verbose_name=_("Tenant"), linkify=True)
    verify_tls = columns.BooleanColumn(verbose_name=_("Verify TLS"))
    sync_enabled = columns.BooleanColumn(verbose_name=_("Periodic sync"))
    access_level = columns.ChoiceFieldColumn(verbose_name=_("Access level"))
    last_synced = columns.DateTimeColumn(verbose_name=_("Last synced"))
    member_count = columns.LinkedCountColumn(
        viewname=f"{PLUGIN}:member_list", url_params={"instance_id": "pk"}, verbose_name=_("Members")
    )
    tags = columns.TagColumn(url_name=f"{PLUGIN}:ixpmanagerinstance_list")

    class Meta(PrimaryModelTable.Meta):
        model = IXPManagerInstance
        fields = (
            "pk", "id", "name", "base_url", "api_key_file", "verify_tls", "tenant", "sync_enabled", "sync_interval",
            "access_level", "last_synced", "member_count", "description", "comments", "tags", "created", "last_updated",
        )
        default_columns = ("name", "base_url", "tenant", "access_level", "sync_enabled", "last_synced", "member_count")


class InfrastructureTable(SyncedTable):
    shortname = tables.Column(verbose_name=_("Short name"), linkify=True)
    instance = tables.Column(verbose_name=_("Instance"), linkify=True)
    status = columns.ChoiceFieldColumn(verbose_name=_("Status"))
    tags = columns.TagColumn(url_name=f"{PLUGIN}:infrastructure_list")

    class Meta(NetBoxTable.Meta):
        model = Infrastructure
        fields = ("pk", "id", "shortname", "name", "instance", "ixp_id", "ixf_id", "country", "peeringdb_id") + SYNCED_COLUMNS
        default_columns = ("shortname", "name", "instance", "ixf_id", "peeringdb_id", "status")


class PeeringLANTable(MappedTable):
    name = tables.Column(verbose_name=_("Name"), linkify=True)
    infrastructure = tables.Column(verbose_name=_("Infrastructure"), linkify=True)
    ipv4_netbox_prefix = tables.Column(verbose_name=_("IPv4 prefix object"), linkify=True)
    ipv6_netbox_prefix = tables.Column(verbose_name=_("IPv6 prefix object"), linkify=True)
    netbox_vlan = tables.Column(verbose_name=_("VLAN"), linkify=True)
    status = columns.ChoiceFieldColumn(verbose_name=_("Status"))
    connection_count = columns.LinkedCountColumn(
        viewname=f"{PLUGIN}:memberconnection_list", url_params={"peering_lan_id": "pk"}, verbose_name=_("Connections")
    )
    tags = columns.TagColumn(url_name=f"{PLUGIN}:peeringlan_list")

    class Meta(NetBoxTable.Meta):
        model = PeeringLAN
        fields = (
            "pk", "id", "name", "infrastructure", "vid", "vlan_id", "ipv4_prefix", "ipv6_prefix", "hostnames_read",
            "connection_count",
            "ipv4_netbox_prefix", "ipv6_netbox_prefix", "netbox_vlan", "suggestions",
        ) + SYNCED_COLUMNS
        default_columns = (
            "name", "infrastructure", "vid", "ipv4_prefix", "ipv6_prefix", "netbox_vlan", "connection_count",
            "suggestions",
            "status",
        )


class SwitchTable(MappedTable):
    name = tables.Column(verbose_name=_("Name"), linkify=True)
    infrastructure = tables.Column(verbose_name=_("Infrastructure"), linkify=True)
    site = tables.Column(verbose_name=_("Site (PeeringDB)"), linkify=True, orderable=False)
    device = tables.Column(verbose_name=_("Device"), linkify=True)
    mapping_ignored = columns.BooleanColumn(verbose_name=_("Not mapped"))
    last_polled = columns.DateTimeColumn(verbose_name=_("Last polled"), timespec="minutes")
    port_count = columns.LinkedCountColumn(
        viewname=f"{PLUGIN}:switchport_list", url_params={"switch_id": "pk"}, verbose_name=_("Ports")
    )
    connection_count = columns.LinkedCountColumn(
        viewname=f"{PLUGIN}:memberconnection_list", url_params={"switch_id": "pk"}, verbose_name=_("Connections")
    )
    status = columns.ChoiceFieldColumn(verbose_name=_("Status"))
    tags = columns.TagColumn(url_name=f"{PLUGIN}:switch_list")

    class Meta(NetBoxTable.Meta):
        model = Switch
        fields = (
            "pk", "id", "name", "infrastructure", "switch_id", "colo", "city", "pdb_facility_id", "site",
            "manufacturer", "model", "software", "hostname", "management_ip", "last_polled", "port_count",
            "connection_count", "device", "mapping_ignored", "suggestions",
        ) + SYNCED_COLUMNS
        default_columns = (
            "name", "colo", "site", "model", "connection_count", "device", "mapping_ignored", "suggestions", "status",
        )


class SwitchPortTable(MappedTable):
    name = tables.Column(verbose_name=_("Name"), linkify=True)
    switch = tables.Column(verbose_name=_("Switch"), linkify=True)
    in_use = columns.BooleanColumn(verbose_name=_("In use"))
    member = tables.Column(verbose_name=_("Member"), linkify=True)
    connection = tables.Column(verbose_name=_("Connection"), linkify=True)
    device = tables.Column(verbose_name=_("Device"), accessor="switch__device", linkify=True)
    interface = tables.Column(verbose_name=_("Interface"), linkify=True)
    status = columns.ChoiceFieldColumn(verbose_name=_("Status"))
    tags = columns.TagColumn(url_name=f"{PLUGIN}:switchport_list")

    class Meta(NetBoxTable.Meta):
        model = SwitchPort
        fields = (
            "pk", "id", "name", "switch", "port_id", "port_type", "in_use", "customer_name", "member", "connection",
            "device", "interface", "suggestions",
        ) + SYNCED_COLUMNS
        default_columns = ("name", "switch", "in_use", "member", "connection", "device", "interface", "suggestions", "status")


class MemberContactTable(MappedTable):
    name = tables.Column(verbose_name=_("Name"), linkify=True)
    instance = tables.Column(verbose_name=_("Instance"), linkify=True)
    source = columns.ChoiceFieldColumn(verbose_name=_("Source"))
    member = tables.Column(verbose_name=_("Member"), linkify=True)
    email = tables.Column(verbose_name=_("E-mail"))
    contact = tables.Column(verbose_name=_("Contact"), linkify=True)
    status = columns.ChoiceFieldColumn(verbose_name=_("Status"))
    tags = columns.TagColumn(url_name=f"{PLUGIN}:membercontact_list")

    class Meta(NetBoxTable.Meta):
        model = MemberContact
        fields = (
            "pk", "id", "name", "instance", "source", "member", "email", "phone", "hours", "contact", "suggestions",
        ) + SYNCED_COLUMNS
        default_columns = ("name", "source", "member", "email", "phone", "contact", "suggestions", "status")


class MemberTable(MappedTable):
    asn = tables.Column(verbose_name=_("ASN"), linkify=True)
    name = tables.Column(verbose_name=_("Name"), linkify=True)
    instance = tables.Column(verbose_name=_("Instance"), linkify=True)
    member_since = columns.DateTimeColumn(verbose_name=_("Member since"), timespec="minutes")
    in_manrs = columns.BooleanColumn(verbose_name=_("MANRS"))
    is_reseller = columns.BooleanColumn(verbose_name=_("Reseller"))
    is_resold = columns.BooleanColumn(verbose_name=_("Resold"))
    ixpm_tags = columns.TemplateColumn(
        template_code=IXPM_TAGS, verbose_name=_("IXP Manager tags"), orderable=False
    )
    tenant = tables.Column(verbose_name=_("Tenant"), linkify=True)
    netbox_asn = tables.Column(verbose_name=_("ASN object"), linkify=True)
    customer_id = tables.Column(verbose_name=_("Customer ID"))
    status = columns.ChoiceFieldColumn(verbose_name=_("Status"))
    connection_count = columns.LinkedCountColumn(
        viewname=f"{PLUGIN}:memberconnection_list", url_params={"member_id": "pk"}, verbose_name=_("Connections")
    )
    tags = columns.TagColumn(url_name=f"{PLUGIN}:member_list")

    class Meta(NetBoxTable.Meta):
        model = Member
        fields = (
            "pk", "id", "asn", "name", "instance", "member_type", "peering_policy", "website", "member_since",
            "in_manrs", "is_reseller", "is_resold", "ixpm_tags", "customer_id", "connection_count", "tenant", "netbox_asn",
            "suggestions",
        ) + SYNCED_COLUMNS
        default_columns = (
            "asn", "name", "member_type", "ixpm_tags", "connection_count", "tenant", "netbox_asn", "suggestions",
            "status",
        )


class MemberConnectionTable(MappedTable):
    id = tables.Column(verbose_name=_("ID"), linkify=True)
    member = tables.Column(verbose_name=_("Member"), linkify=True)
    peering_lan = tables.Column(verbose_name=_("Peering LAN"), linkify=True)
    ipv4_routeserver = columns.BooleanColumn(verbose_name=_("RS v4"))
    ipv6_routeserver = columns.BooleanColumn(verbose_name=_("RS v6"))
    mac_addresses = columns.ArrayColumn(verbose_name=_("MAC addresses"))
    switches = columns.ManyToManyColumn(verbose_name=_("Switches"), linkify_item=True)
    port_count = tables.Column(verbose_name=_("Ports"))
    port_speed = columns.TemplateColumn(template_code='{% load helpers %}{{ value|humanize_speed }}', verbose_name=_("Port speed"))
    speed = columns.TemplateColumn(template_code='{% load helpers %}{{ value|humanize_speed }}', verbose_name=_("Speed"))
    ipv4_netbox_address = tables.Column(verbose_name=_("IPv4 address object"), linkify=True)
    ipv6_netbox_address = tables.Column(verbose_name=_("IPv6 address object"), linkify=True)
    circuit = tables.Column(verbose_name=_("Circuit"), linkify=True)
    status = columns.ChoiceFieldColumn(verbose_name=_("Status"))
    tags = columns.TagColumn(url_name=f"{PLUGIN}:memberconnection_list")

    class Meta(NetBoxTable.Meta):
        model = MemberConnection
        fields = (
            "pk", "id", "member", "peering_lan", "state", "ipv4_address", "ipv6_address", "ipv4_hostname",
            "ipv6_hostname", "ipv4_routeserver",
            "ipv6_routeserver", "ipv4_max_prefix", "ipv6_max_prefix", "as_macro", "mac_addresses", "switches",
            "port_count", "port_speed", "speed", "ipv4_netbox_address", "ipv6_netbox_address", "circuit", "suggestions",
        ) + SYNCED_COLUMNS
        default_columns = (
            "id", "member", "ipv4_address", "ipv6_address", "switches", "speed", "ipv4_netbox_address",
            "ipv6_netbox_address", "circuit", "suggestions", "status",
        )


class TagMappingTable(NetBoxTable):
    ixpm_tag = tables.Column(verbose_name=_("IXP Manager tag"), linkify=True)
    instance = tables.Column(verbose_name=_("Instance"), linkify=True)
    tag = columns.TemplateColumn(
        template_code='{% load helpers %}{% tag value %}', verbose_name=_("NetBox tag"), order_by="tag__name"
    )

    class Meta(NetBoxTable.Meta):
        model = TagMapping
        fields = ("pk", "id", "instance", "ixpm_tag", "tag", "created", "last_updated")
        default_columns = ("ixpm_tag", "tag", "instance")


class MemberTypeMappingTable(NetBoxTable):
    member_type = tables.Column(verbose_name=_("Member type"), linkify=True)
    instance = tables.Column(verbose_name=_("Instance"), linkify=True)
    tenant_group = tables.Column(verbose_name=_("Tenant group"), linkify=True)

    class Meta(NetBoxTable.Meta):
        model = MemberTypeMapping
        fields = ("pk", "id", "instance", "member_type", "tenant_group", "created", "last_updated")
        default_columns = ("member_type", "tenant_group", "instance")


class DriftFindingTable(NetBoxTable):
    id = tables.Column(verbose_name=_("ID"), linkify=True)
    severity = columns.ChoiceFieldColumn(verbose_name=_("Severity"))
    kind = tables.Column(verbose_name=_("Kind"), linkify=True)
    object_type = columns.ContentTypeColumn(verbose_name=_("Object type"))
    related_object = columns.TemplateColumn(
        template_code=(
            '{% if record.related_object %}<a href="{{ record.related_object.get_absolute_url }}">'
            '{{ record.related_object }}</a>{% else %}{{ record.object_repr }}{% endif %}'
        ),
        verbose_name=_("Object"), order_by="object_repr",
    )
    message = tables.Column(verbose_name=_("Message"))
    status = columns.ChoiceFieldColumn(verbose_name=_("Status"))
    instance = tables.Column(verbose_name=_("Instance"), linkify=True)
    first_seen = columns.DateTimeColumn(verbose_name=_("First seen"), timespec="minutes")
    last_seen = columns.DateTimeColumn(verbose_name=_("Last seen"), timespec="minutes")
    resolved_at = columns.DateTimeColumn(verbose_name=_("Resolved"), timespec="minutes")
    acknowledged_by = tables.Column(verbose_name=_("Acknowledged by"))
    acknowledged_at = columns.DateTimeColumn(verbose_name=_("Acknowledged"), timespec="minutes")
    tags = columns.TagColumn(url_name=f"{PLUGIN}:driftfinding_list")
    actions = columns.ActionsColumn(actions=("delete", "changelog"))  # written by the checks: no edit view

    class Meta(NetBoxTable.Meta):
        model = DriftFinding
        fields = (
            "pk", "id", "severity", "kind", "object_type", "related_object", "message", "status", "instance",
            "first_seen", "last_seen", "resolved_at", "acknowledged_by", "acknowledged_at", "tags", "created",
            "last_updated",
        )
        default_columns = ("severity", "kind", "related_object", "message", "status", "first_seen", "last_seen")

