import django_filters
from circuits.models import Circuit
from dcim.models import Device, Interface
from django.db.models import Q
from django.utils.translation import gettext_lazy as _
from extras.models import Tag
from ipam.models import ASN, VLAN
from netbox.filtersets import NetBoxModelFilterSet, PrimaryModelFilterSet
from tenancy.models import Contact, Tenant, TenantGroup

from .choices import (
    AccessLevelChoices,
    ContactSourceChoices,
    DriftKindChoices,
    DriftSeverityChoices,
    DriftStatusChoices,
    SyncStatusChoices,
)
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
    "DriftFindingFilterSet",
    "IXPManagerInstanceFilterSet",
    "InfrastructureFilterSet",
    "MemberConnectionFilterSet",
    "MemberContactFilterSet",
    "MemberFilterSet",
    "MemberTypeMappingFilterSet",
    "PeeringLANFilterSet",
    "SwitchFilterSet",
    "SwitchPortFilterSet",
    "TagMappingFilterSet",
)


def _mapped(field_name, label):
    """?<field>_mapped=true: the mapping is set; false: it is still open."""
    return django_filters.BooleanFilter(field_name=field_name, lookup_expr="isnull", exclude=True, label=label)


def _targets(field_name, queryset, label):
    return django_filters.ModelMultipleChoiceFilter(field_name=field_name, queryset=queryset, label=label)


def _instances(field_name="instance"):
    return django_filters.ModelMultipleChoiceFilter(
        field_name=field_name, queryset=IXPManagerInstance.objects.all(), label=_("IXP Manager instance (ID)")
    )


class IXPManagerInstanceFilterSet(PrimaryModelFilterSet):
    tenant_id = django_filters.ModelMultipleChoiceFilter(queryset=Tenant.objects.all(), label=_("Tenant (ID)"))
    access_level = django_filters.MultipleChoiceFilter(choices=AccessLevelChoices)

    class Meta:
        model = IXPManagerInstance
        fields = ("id", "name", "base_url", "api_key_file", "verify_tls", "sync_enabled", "sync_interval", "description")

    def search(self, queryset, name, value):
        if not value.strip():
            return queryset
        return queryset.filter(Q(name__icontains=value) | Q(base_url__icontains=value) | Q(description__icontains=value))


class SyncedModelFilterSet(NetBoxModelFilterSet):
    status = django_filters.MultipleChoiceFilter(choices=SyncStatusChoices)


class InfrastructureFilterSet(SyncedModelFilterSet):
    instance_id = _instances()

    class Meta:
        model = Infrastructure
        fields = ("id", "ixp_id", "ixf_id", "shortname", "name", "country", "peeringdb_id")

    def search(self, queryset, name, value):
        if not value.strip():
            return queryset
        return queryset.filter(Q(shortname__icontains=value) | Q(name__icontains=value))


class PeeringLANFilterSet(SyncedModelFilterSet):
    instance_id = _instances("infrastructure__instance")
    infrastructure_id = django_filters.ModelMultipleChoiceFilter(queryset=Infrastructure.objects.all())
    netbox_vlan_id = _targets("netbox_vlan", VLAN.objects.all(), _("VLAN (ID)"))
    ipv4_netbox_prefix_id = django_filters.NumberFilter(field_name="ipv4_netbox_prefix", label=_("IPv4 prefix (ID)"))
    ipv6_netbox_prefix_id = django_filters.NumberFilter(field_name="ipv6_netbox_prefix", label=_("IPv6 prefix (ID)"))
    netbox_vlan_mapped = _mapped("netbox_vlan", _("VLAN mapped"))
    ipv4_netbox_prefix_mapped = _mapped("ipv4_netbox_prefix", _("IPv4 prefix mapped"))
    ipv6_netbox_prefix_mapped = _mapped("ipv6_netbox_prefix", _("IPv6 prefix mapped"))

    class Meta:
        model = PeeringLAN
        fields = ("id", "vlan_id", "vid", "name", "hostnames_read")

    def search(self, queryset, name, value):
        if not value.strip():
            return queryset
        return queryset.filter(name__icontains=value)


class SwitchFilterSet(SyncedModelFilterSet):
    instance_id = _instances("infrastructure__instance")
    infrastructure_id = django_filters.ModelMultipleChoiceFilter(queryset=Infrastructure.objects.all())
    device_id = _targets("device", Device.objects.all(), _("Device (ID)"))
    device_mapped = _mapped("device", _("Device mapped"))

    class Meta:
        model = Switch
        fields = (
            "id", "switch_id", "name", "colo", "city", "manufacturer", "model", "pdb_facility_id", "hostname",
            "management_ip", "mapping_ignored",
        )

    def search(self, queryset, name, value):
        if not value.strip():
            return queryset
        return queryset.filter(
            Q(name__icontains=value) | Q(colo__icontains=value) | Q(model__icontains=value) | Q(hostname__icontains=value)
        )


class SwitchPortFilterSet(SyncedModelFilterSet):
    instance_id = _instances("switch__infrastructure__instance")
    switch_id = django_filters.ModelMultipleChoiceFilter(queryset=Switch.objects.all(), label=_("Switch (ID)"))
    member_id = django_filters.ModelMultipleChoiceFilter(queryset=Member.objects.all(), label=_("Member (ID)"))
    connection_id = django_filters.ModelMultipleChoiceFilter(
        queryset=MemberConnection.objects.all(), label=_("Connection (ID)")
    )
    device_id = _targets("switch__device", Device.objects.all(), _("Device of the switch (ID)"))
    switch_mapping_ignored = django_filters.BooleanFilter(field_name="switch__mapping_ignored", label=_("Switch not mapped"))
    interface_id = _targets("interface", Interface.objects.all(), _("Interface (ID)"))
    interface_mapped = _mapped("interface", _("Interface mapped"))

    class Meta:
        model = SwitchPort
        fields = ("id", "port_id", "name", "port_type", "in_use", "customer_name")

    def search(self, queryset, name, value):
        if not value.strip():
            return queryset
        return queryset.filter(
            Q(name__icontains=value) | Q(customer_name__icontains=value) | Q(switch__name__icontains=value)
        )


class MemberFilterSet(SyncedModelFilterSet):
    instance_id = _instances()

    ixpm_tag = django_filters.CharFilter(method="filter_ixpm_tag", label=_("IXP Manager tag"))
    customer_id = django_filters.NumberFilter(label=_("IXP Manager customer ID"))
    tenant_id = _targets("tenant", Tenant.objects.all(), _("Tenant (ID)"))
    netbox_asn_id = _targets("netbox_asn", ASN.objects.all(), _("ASN object (ID)"))
    tenant_mapped = _mapped("tenant", _("Tenant mapped"))
    netbox_asn_mapped = _mapped("netbox_asn", _("ASN object mapped"))

    class Meta:
        model = Member
        fields = ("id", "asn", "name", "member_type", "peering_policy", "in_manrs", "is_reseller", "is_resold")

    def filter_ixpm_tag(self, queryset, name, value):
        return queryset.filter(ixpm_tags__has_key=value.strip()) if value.strip() else queryset

    def search(self, queryset, name, value):
        value = value.strip()
        if not value:
            return queryset
        q = Q(name__icontains=value)
        digits = value.upper().removeprefix("AS")
        if digits.isdigit():
            q |= Q(asn=int(digits))
        return queryset.filter(q)


class MemberConnectionFilterSet(SyncedModelFilterSet):
    instance_id = _instances("member__instance")
    member_id = django_filters.ModelMultipleChoiceFilter(queryset=Member.objects.all())
    peering_lan_id = django_filters.ModelMultipleChoiceFilter(queryset=PeeringLAN.objects.all())
    asn = django_filters.NumberFilter(field_name="member__asn")
    circuit_id = _targets("circuit", Circuit.objects.all(), _("Circuit (ID)"))
    ipv4_netbox_address_id = django_filters.NumberFilter(field_name="ipv4_netbox_address", label=_("IPv4 address (ID)"))
    ipv6_netbox_address_id = django_filters.NumberFilter(field_name="ipv6_netbox_address", label=_("IPv6 address (ID)"))
    switch_id = django_filters.ModelMultipleChoiceFilter(
        field_name="switches", queryset=Switch.objects.all(), label=_("Switch (ID)")
    )
    switch = django_filters.ModelMultipleChoiceFilter(
        field_name="switches__name", queryset=Switch.objects.all(), to_field_name="name", label=_("Switch (name)")
    )
    circuit_mapped = _mapped("circuit", _("Circuit mapped"))
    ipv4_netbox_address_mapped = _mapped("ipv4_netbox_address", _("IPv4 address mapped"))
    ipv6_netbox_address_mapped = _mapped("ipv6_netbox_address", _("IPv6 address mapped"))

    class Meta:
        model = MemberConnection
        fields = (
            "id", "state", "ipv4_address", "ipv6_address", "ipv4_hostname", "ipv6_hostname", "ipv4_routeserver",
            "ipv6_routeserver", "as_macro", "port_count", "port_speed", "speed",
        )

    def search(self, queryset, name, value):
        value = value.strip()
        if not value:
            return queryset
        return queryset.filter(
            Q(member__name__icontains=value) | Q(as_macro__icontains=value) | Q(key__icontains=value)
            | Q(ipv4_hostname__icontains=value) | Q(ipv6_hostname__icontains=value)
            | Q(mac_addresses__contains=[value.lower()])
        )


class MemberContactFilterSet(SyncedModelFilterSet):
    instance_id = _instances()
    member_id = django_filters.ModelMultipleChoiceFilter(queryset=Member.objects.all(), label=_("Member (ID)"))
    source = django_filters.MultipleChoiceFilter(choices=ContactSourceChoices)
    contact_id = _targets("contact", Contact.objects.all(), _("Contact (ID)"))
    contact_mapped = _mapped("contact", _("Contact mapped"))

    class Meta:
        model = MemberContact
        fields = ("id", "name", "email", "phone")

    def search(self, queryset, name, value):
        if not value.strip():
            return queryset
        return queryset.filter(
            Q(name__icontains=value) | Q(email__icontains=value) | Q(phone__icontains=value)
            | Q(member__name__icontains=value)
        )


class TagMappingFilterSet(NetBoxModelFilterSet):
    instance_id = _instances()
    tag_id = _targets("tag", Tag.objects.all(), _("NetBox tag (ID)"))

    class Meta:
        model = TagMapping
        fields = ("id", "ixpm_tag")

    def search(self, queryset, name, value):
        return queryset.filter(ixpm_tag__icontains=value.strip()) if value.strip() else queryset


class MemberTypeMappingFilterSet(NetBoxModelFilterSet):
    instance_id = _instances()
    tenant_group_id = _targets("tenant_group", TenantGroup.objects.all(), _("Tenant group (ID)"))

    class Meta:
        model = MemberTypeMapping
        fields = ("id", "member_type")

    def search(self, queryset, name, value):
        return queryset.filter(member_type__icontains=value.strip()) if value.strip() else queryset


class DriftFindingFilterSet(NetBoxModelFilterSet):
    instance_id = _instances()
    kind = django_filters.MultipleChoiceFilter(choices=DriftKindChoices)
    severity = django_filters.MultipleChoiceFilter(choices=DriftSeverityChoices)
    status = django_filters.MultipleChoiceFilter(choices=DriftStatusChoices)
    resolved = django_filters.BooleanFilter(method="filter_resolved", label=_("Resolved"))
    object_type_id = django_filters.NumberFilter(field_name="object_type")
    object_type = django_filters.CharFilter(method="filter_object_type", label=_("Object type (app_label.model)"))
    acknowledged_by_id = django_filters.NumberFilter(field_name="acknowledged_by")

    class Meta:
        model = DriftFinding
        fields = ("id", "object_id", "first_seen", "last_seen", "resolved_at", "acknowledged_at")

    def filter_resolved(self, queryset, name, value):
        if value is None:
            return queryset
        q = Q(status=DriftStatusChoices.RESOLVED)
        return queryset.filter(q) if value else queryset.exclude(q)

    def filter_object_type(self, queryset, name, value):
        app_label, _sep, model = value.strip().lower().partition(".")
        return queryset.filter(object_type__app_label=app_label, object_type__model=model)

    def search(self, queryset, name, value):
        value = value.strip()
        if not value:
            return queryset
        return queryset.filter(Q(message__icontains=value) | Q(object_repr__icontains=value))

