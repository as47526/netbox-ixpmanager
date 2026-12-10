from circuits.api.serializers import CircuitSerializer, CircuitTypeSerializer, ProviderSerializer
from dcim.api.serializers import DeviceSerializer, InterfaceSerializer
from django.utils import timezone
from extras.api.serializers import TagSerializer
from ipam.api.serializers import ASNSerializer, IPAddressSerializer, PrefixSerializer, RIRSerializer, VLANSerializer
from netbox.api.fields import ChoiceField, ContentTypeField
from netbox.api.gfk_fields import GFKSerializerField
from netbox.api.serializers import NetBoxModelSerializer, PrimaryModelSerializer
from rest_framework import serializers as drf
from tenancy.api.serializers import ContactRoleSerializer, ContactSerializer, TenantGroupSerializer, TenantSerializer
from users.api.serializers import UserSerializer

from ..choices import (
    AccessLevelChoices,
    ContactSourceChoices,
    DriftKindChoices,
    DriftSeverityChoices,
    DriftStatusChoices,
    SyncStatusChoices,
)
from ..models import (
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
    "DriftFindingSerializer",
    "IXPManagerInstanceSerializer",
    "InfrastructureSerializer",
    "MemberConnectionSerializer",
    "MemberContactSerializer",
    "MemberSerializer",
    "MemberTypeMappingSerializer",
    "PeeringLANSerializer",
    "SwitchPortSerializer",
    "SwitchSerializer",
    "TagMappingSerializer",
)

SYNCED = ("status", "tags", "custom_fields", "created", "last_updated")


def _mapping(serializer):
    """A mapping field: writable with PATCH (id or attributes of the NetBox object), null clears it."""
    return serializer(nested=True, required=False, allow_null=True)


class SyncedSerializer(NetBoxModelSerializer):
    """Everything the sync writes is read-only; a PATCH changes only mappings, tags and custom fields."""

    MAPPING_FIELDS: tuple[str, ...] = ()

    def get_fields(self):
        fields = super().get_fields()
        for name, field in fields.items():
            if name not in self.MAPPING_FIELDS + ("tags", "custom_fields"):
                field.read_only = True
        return fields


class IXPManagerInstanceSerializer(PrimaryModelSerializer):
    tenant = TenantSerializer(nested=True, required=False, allow_null=True)
    access_level = ChoiceField(choices=AccessLevelChoices, read_only=True)
    asn_rir = RIRSerializer(nested=True, required=False, allow_null=True)
    circuit_provider = ProviderSerializer(nested=True, required=False, allow_null=True)
    circuit_type = CircuitTypeSerializer(nested=True, required=False, allow_null=True)
    contact_role = ContactRoleSerializer(nested=True, required=False, allow_null=True)

    class Meta:
        model = IXPManagerInstance
        fields = (
            "id", "url", "display_url", "display", "name", "base_url", "api_key_file", "verify_tls", "tenant",
            "sync_enabled", "sync_interval", "access_level", "last_synced", "create_tenants", "create_asns", "asn_rir",
            "create_ip_addresses", "create_circuits", "circuit_provider", "circuit_type", "create_contacts",
            "contact_role", "description", "owner", "comments", "tags", "custom_fields", "created", "last_updated",
        )
        read_only_fields = ("last_synced",)
        brief_fields = ("id", "url", "display", "name", "description")


class InfrastructureSerializer(SyncedSerializer):
    instance = IXPManagerInstanceSerializer(nested=True, read_only=True)
    status = ChoiceField(choices=SyncStatusChoices, read_only=True)

    class Meta:
        model = Infrastructure
        fields = ("id", "url", "display_url", "display", "instance", "ixp_id", "ixf_id", "shortname", "name",
                  "country", "peeringdb_id") + SYNCED
        brief_fields = ("id", "url", "display", "shortname", "ixf_id")


class PeeringLANSerializer(SyncedSerializer):
    MAPPING_FIELDS = ("ipv4_netbox_prefix", "ipv6_netbox_prefix", "netbox_vlan")
    infrastructure = InfrastructureSerializer(nested=True, read_only=True)
    status = ChoiceField(choices=SyncStatusChoices, read_only=True)
    ipv4_netbox_prefix = _mapping(PrefixSerializer)
    ipv6_netbox_prefix = _mapping(PrefixSerializer)
    netbox_vlan = _mapping(VLANSerializer)

    class Meta:
        model = PeeringLAN
        fields = ("id", "url", "display_url", "display", "infrastructure", "vlan_id", "vid", "name", "ipv4_prefix",
                  "ipv6_prefix", "hostnames_read", "ipv4_netbox_prefix", "ipv6_netbox_prefix", "netbox_vlan") + SYNCED
        brief_fields = ("id", "url", "display", "name", "vlan_id", "vid")


class SwitchSerializer(SyncedSerializer):
    MAPPING_FIELDS = ("device", "mapping_ignored")
    infrastructure = InfrastructureSerializer(nested=True, read_only=True)
    status = ChoiceField(choices=SyncStatusChoices, read_only=True)
    device = _mapping(DeviceSerializer)

    class Meta:
        model = Switch
        fields = ("id", "url", "display_url", "display", "infrastructure", "switch_id", "name", "colo", "city",
                  "manufacturer", "model", "software", "pdb_facility_id", "hostname", "management_ip", "last_polled",
                  "device", "mapping_ignored") + SYNCED
        brief_fields = ("id", "url", "display", "name", "switch_id")


class MemberSerializer(SyncedSerializer):
    MAPPING_FIELDS = ("tenant", "netbox_asn")
    instance = IXPManagerInstanceSerializer(nested=True, read_only=True)
    status = ChoiceField(choices=SyncStatusChoices, read_only=True)
    tenant = _mapping(TenantSerializer)
    netbox_asn = _mapping(ASNSerializer)

    class Meta:
        model = Member
        fields = ("id", "url", "display_url", "display", "instance", "asn", "name", "member_type", "peering_policy",
                  "website", "member_since", "in_manrs", "is_reseller", "is_resold", "ixpm_tags", "customer_id",
                  "tenant", "netbox_asn") + SYNCED
        brief_fields = ("id", "url", "display", "asn", "name")


class MemberConnectionSerializer(SyncedSerializer):
    MAPPING_FIELDS = ("ipv4_netbox_address", "ipv6_netbox_address", "circuit")
    member = MemberSerializer(nested=True, read_only=True)
    peering_lan = PeeringLANSerializer(nested=True, read_only=True)
    status = ChoiceField(choices=SyncStatusChoices, read_only=True)
    ipv4_netbox_address = _mapping(IPAddressSerializer)
    ipv6_netbox_address = _mapping(IPAddressSerializer)
    circuit = _mapping(CircuitSerializer)
    switches = SwitchSerializer(nested=True, many=True, read_only=True)

    class Meta:
        model = MemberConnection
        fields = ("id", "url", "display_url", "display", "member", "peering_lan", "key", "state", "ipv4_address",
                  "ipv6_address", "ipv4_routeserver", "ipv6_routeserver", "ipv4_max_prefix", "ipv6_max_prefix",
                  "as_macro", "ipv4_hostname", "ipv6_hostname", "mac_addresses", "switches", "port_count",
                  "port_speed", "speed", "ipv4_netbox_address", "ipv6_netbox_address", "circuit") + SYNCED
        brief_fields = ("id", "url", "display", "ipv4_address", "ipv6_address")


class SwitchPortSerializer(SyncedSerializer):
    MAPPING_FIELDS = ("interface",)
    switch = SwitchSerializer(nested=True, read_only=True)
    member = MemberSerializer(nested=True, read_only=True)
    connection = MemberConnectionSerializer(nested=True, read_only=True)
    status = ChoiceField(choices=SyncStatusChoices, read_only=True)
    interface = _mapping(InterfaceSerializer)

    class Meta:
        model = SwitchPort
        fields = ("id", "url", "display_url", "display", "switch", "port_id", "name", "port_type", "in_use",
                  "customer_name", "member", "connection", "interface") + SYNCED
        brief_fields = ("id", "url", "display", "name", "port_id")


class MemberContactSerializer(SyncedSerializer):
    MAPPING_FIELDS = ("contact",)
    instance = IXPManagerInstanceSerializer(nested=True, read_only=True)
    source = ChoiceField(choices=ContactSourceChoices, read_only=True)
    member = MemberSerializer(nested=True, read_only=True)
    status = ChoiceField(choices=SyncStatusChoices, read_only=True)
    contact = _mapping(ContactSerializer)

    class Meta:
        model = MemberContact
        fields = ("id", "url", "display_url", "display", "instance", "source", "key", "member", "name", "email",
                  "phone", "hours", "contact") + SYNCED
        brief_fields = ("id", "url", "display", "name", "email")


class TagMappingSerializer(NetBoxModelSerializer):
    instance = IXPManagerInstanceSerializer(nested=True)
    tag = TagSerializer(nested=True)

    class Meta:
        model = TagMapping
        fields = ("id", "url", "display_url", "display", "instance", "ixpm_tag", "tag", "tags", "custom_fields",
                  "created", "last_updated")
        brief_fields = ("id", "url", "display", "ixpm_tag")


class MemberTypeMappingSerializer(NetBoxModelSerializer):
    instance = IXPManagerInstanceSerializer(nested=True)
    tenant_group = TenantGroupSerializer(nested=True)

    class Meta:
        model = MemberTypeMapping
        fields = ("id", "url", "display_url", "display", "instance", "member_type", "tenant_group", "tags",
                  "custom_fields", "created", "last_updated")
        brief_fields = ("id", "url", "display", "member_type")


class DriftFindingSerializer(NetBoxModelSerializer):
    """Written by the drift checks; a PATCH changes only status (open <-> acknowledged), tags and custom fields."""

    instance = IXPManagerInstanceSerializer(nested=True, read_only=True)
    kind = ChoiceField(choices=DriftKindChoices, read_only=True)
    severity = ChoiceField(choices=DriftSeverityChoices, read_only=True)
    status = ChoiceField(choices=DriftStatusChoices, required=False)
    object_type = ContentTypeField(read_only=True)
    related_object = GFKSerializerField(read_only=True, allow_missing_serializer=True)
    acknowledged_by = UserSerializer(nested=True, read_only=True)

    class Meta:
        model = DriftFinding
        fields = ("id", "url", "display_url", "display", "instance", "kind", "severity", "status", "object_type",
                  "object_id", "related_object", "object_repr", "message", "first_seen", "last_seen", "resolved_at",
                  "acknowledged_by", "acknowledged_at", "tags", "custom_fields", "created", "last_updated")
        read_only_fields = ("object_id", "object_repr", "message", "first_seen", "last_seen", "resolved_at",
                            "acknowledged_at")
        brief_fields = ("id", "url", "display", "kind", "severity", "status")

    def validate_status(self, value):
        # runs before validate(), which already sets the new values on the instance: remember the change here
        current = self.instance.status if self.instance is not None else None
        if value != current and (
            value not in (DriftStatusChoices.OPEN, DriftStatusChoices.ACKNOWLEDGED) or current == DriftStatusChoices.RESOLVED
        ):
            raise drf.ValidationError("only open and acknowledged can be set, and not on a resolved finding")
        self._status_changed = value != current
        return value

    def update(self, instance, validated_data):
        status = validated_data.get("status")
        if status is not None and getattr(self, "_status_changed", False):
            if status == DriftStatusChoices.ACKNOWLEDGED:
                request = self.context.get("request")
                validated_data["acknowledged_by"] = getattr(request, "user", None)
                validated_data["acknowledged_at"] = timezone.now()
            else:
                validated_data["acknowledged_by"] = validated_data["acknowledged_at"] = None
        return super().update(instance, validated_data)

