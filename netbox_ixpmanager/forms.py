from circuits.models import Circuit, CircuitType, Provider
from dcim.choices import InterfaceSpeedChoices
from dcim.models import Device, Interface
from django import forms
from django.utils.translation import gettext_lazy as _
from extras.models import Tag
from ipam.models import ASN, RIR, VLAN, IPAddress, Prefix
from netbox.forms import (
    NetBoxModelBulkEditForm,
    NetBoxModelFilterSetForm,
    NetBoxModelForm,
    NetBoxModelImportForm,
    PrimaryModelFilterSetForm,
    PrimaryModelForm,
)
from tenancy.models import Contact, ContactRole, Tenant, TenantGroup
from utilities.forms import BOOLEAN_WITH_BLANK_CHOICES
from utilities.forms.fields import (
    CSVModelChoiceField,
    DynamicModelChoiceField,
    DynamicModelMultipleChoiceField,
    TagFilterField,
)
from utilities.forms.rendering import FieldSet
from utilities.forms.widgets import NumberWithOptions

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
    "IXPManagerInstanceFilterForm",
    "IXPManagerInstanceForm",
    "InfrastructureFilterForm",
    "MemberBulkEditForm",
    "MemberConnectionBulkEditForm",
    "MemberConnectionFilterForm",
    "MemberConnectionMappingForm",
    "MemberContactBulkEditForm",
    "MemberContactFilterForm",
    "MemberContactMappingForm",
    "MemberFilterForm",
    "MemberMappingForm",
    "MemberTypeMappingFilterForm",
    "MemberTypeMappingForm",
    "MemberTypeMappingImportForm",
    "PeeringLANBulkEditForm",
    "PeeringLANFilterForm",
    "PeeringLANMappingForm",
    "SwitchBulkEditForm",
    "SwitchFilterForm",
    "SwitchMappingForm",
    "SwitchPortBulkEditForm",
    "SwitchPortFilterForm",
    "SwitchPortMappingForm",
    "TagMappingFilterForm",
    "TagMappingForm",
    "TagMappingImportForm",
)


def _yes_no(label):
    return forms.NullBooleanField(label=label, required=False, widget=forms.Select(choices=BOOLEAN_WITH_BLANK_CHOICES))


class IXPManagerInstanceForm(PrimaryModelForm):
    tenant = DynamicModelChoiceField(label=_("Tenant"), queryset=Tenant.objects.all(), required=False)
    asn_rir = DynamicModelChoiceField(label=_("RIR for new ASNs"), queryset=RIR.objects.all(), required=False)
    circuit_provider = DynamicModelChoiceField(label=_("Circuit provider"), queryset=Provider.objects.all(), required=False)
    circuit_type = DynamicModelChoiceField(label=_("Circuit type"), queryset=CircuitType.objects.all(), required=False)
    contact_role = DynamicModelChoiceField(label=_("Contact role"), queryset=ContactRole.objects.all(), required=False)

    fieldsets = (
        FieldSet("name", "base_url", "api_key_file", "verify_tls", "tenant", "description", "tags", name=_("Instance")),
        FieldSet("sync_enabled", "sync_interval", name=_("Sync")),
        FieldSet(
            "create_tenants", "create_asns", "asn_rir", "create_ip_addresses", "create_circuits", "circuit_provider",
            "circuit_type", "create_contacts", "contact_role",
            name=_("Mappers may create (each new object still needs a confirmation)"),
        ),
    )

    class Meta:
        model = IXPManagerInstance
        fields = (
            "name", "base_url", "api_key_file", "verify_tls", "tenant", "sync_enabled", "sync_interval",
            "create_tenants", "create_asns", "asn_rir", "create_ip_addresses", "create_circuits", "circuit_provider",
            "circuit_type", "create_contacts", "contact_role", "description", "owner", "comments", "tags",
        )


#
# Mappings: only the fields a user sets on objects written by the sync
#

class SwitchMappingForm(NetBoxModelForm):
    device = DynamicModelChoiceField(label=_("Device"), queryset=Device.objects.all(), required=False)

    fieldsets = (FieldSet("device", "mapping_ignored", "tags", name=_("Mapping")),)

    class Meta:
        model = Switch
        fields = ("device", "mapping_ignored", "tags")

    def clean(self):
        super().clean()
        if self.cleaned_data.get("device") and self.cleaned_data.get("mapping_ignored"):
            raise forms.ValidationError(_("A switch with a device cannot be marked as not mapped."))


class SwitchPortMappingForm(NetBoxModelForm):
    interface = DynamicModelChoiceField(label=_("Interface"), queryset=Interface.objects.all(), required=False)

    fieldsets = (FieldSet("interface", "tags", name=_("Mapping")),)

    class Meta:
        model = SwitchPort
        fields = ("interface", "tags")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        switch = getattr(self.instance, "switch", None) if self.instance.pk else None
        if switch is not None and switch.device_id:  # offer the interfaces of the switch's device
            self.fields["interface"].widget.add_query_param("device_id", switch.device_id)


class PeeringLANMappingForm(NetBoxModelForm):
    ipv4_netbox_prefix = DynamicModelChoiceField(
        label=_("IPv4 prefix object"), queryset=Prefix.objects.all(), required=False, query_params={"family": 4}
    )
    ipv6_netbox_prefix = DynamicModelChoiceField(
        label=_("IPv6 prefix object"), queryset=Prefix.objects.all(), required=False, query_params={"family": 6}
    )
    netbox_vlan = DynamicModelChoiceField(label=_("VLAN"), queryset=VLAN.objects.all(), required=False)

    fieldsets = (FieldSet("ipv4_netbox_prefix", "ipv6_netbox_prefix", "netbox_vlan", "tags", name=_("Mapping")),)

    class Meta:
        model = PeeringLAN
        fields = ("ipv4_netbox_prefix", "ipv6_netbox_prefix", "netbox_vlan", "tags")


class MemberMappingForm(NetBoxModelForm):
    tenant = DynamicModelChoiceField(label=_("Tenant"), queryset=Tenant.objects.all(), required=False)
    netbox_asn = DynamicModelChoiceField(label=_("ASN object"), queryset=ASN.objects.all(), required=False)

    fieldsets = (FieldSet("tenant", "netbox_asn", "tags", name=_("Mapping")),)

    class Meta:
        model = Member
        fields = ("tenant", "netbox_asn", "tags")


class MemberConnectionMappingForm(NetBoxModelForm):
    ipv4_netbox_address = DynamicModelChoiceField(
        label=_("IPv4 address object"), queryset=IPAddress.objects.all(), required=False, query_params={"family": 4}
    )
    ipv6_netbox_address = DynamicModelChoiceField(
        label=_("IPv6 address object"), queryset=IPAddress.objects.all(), required=False, query_params={"family": 6}
    )
    circuit = DynamicModelChoiceField(label=_("Circuit"), queryset=Circuit.objects.all(), required=False)

    fieldsets = (FieldSet("ipv4_netbox_address", "ipv6_netbox_address", "circuit", "tags", name=_("Mapping")),)

    class Meta:
        model = MemberConnection
        fields = ("ipv4_netbox_address", "ipv6_netbox_address", "circuit", "tags")


class MemberContactMappingForm(NetBoxModelForm):
    contact = DynamicModelChoiceField(label=_("Contact"), queryset=Contact.objects.all(), required=False)

    fieldsets = (FieldSet("contact", "tags", name=_("Mapping")),)

    class Meta:
        model = MemberContact
        fields = ("contact", "tags")


class SwitchBulkEditForm(NetBoxModelBulkEditForm):
    model = Switch
    device = DynamicModelChoiceField(label=_("Device"), queryset=Device.objects.all(), required=False)
    mapping_ignored = _yes_no(_("Not mapped"))
    fieldsets = (FieldSet("device", "mapping_ignored", name=_("Mapping")),)
    nullable_fields = ("device",)


class SwitchPortBulkEditForm(NetBoxModelBulkEditForm):
    model = SwitchPort
    interface = DynamicModelChoiceField(label=_("Interface"), queryset=Interface.objects.all(), required=False)
    fieldsets = (FieldSet("interface", name=_("Mapping")),)
    nullable_fields = ("interface",)


class MemberContactBulkEditForm(NetBoxModelBulkEditForm):
    model = MemberContact
    contact = DynamicModelChoiceField(label=_("Contact"), queryset=Contact.objects.all(), required=False)
    fieldsets = (FieldSet("contact", name=_("Mapping")),)
    nullable_fields = ("contact",)


class PeeringLANBulkEditForm(NetBoxModelBulkEditForm):
    model = PeeringLAN
    netbox_vlan = DynamicModelChoiceField(label=_("VLAN"), queryset=VLAN.objects.all(), required=False)
    fieldsets = (FieldSet("netbox_vlan", name=_("Mapping")),)
    nullable_fields = ("netbox_vlan", "ipv4_netbox_prefix", "ipv6_netbox_prefix")


class MemberBulkEditForm(NetBoxModelBulkEditForm):
    model = Member
    tenant = DynamicModelChoiceField(label=_("Tenant"), queryset=Tenant.objects.all(), required=False)
    fieldsets = (FieldSet("tenant", name=_("Mapping")),)
    nullable_fields = ("tenant", "netbox_asn")


class MemberConnectionBulkEditForm(NetBoxModelBulkEditForm):
    model = MemberConnection
    circuit = DynamicModelChoiceField(label=_("Circuit"), queryset=Circuit.objects.all(), required=False)
    fieldsets = (FieldSet("circuit", name=_("Mapping")),)
    nullable_fields = ("circuit", "ipv4_netbox_address", "ipv6_netbox_address")


#
# Tag and member type mappings (instance settings)
#

class TagMappingForm(NetBoxModelForm):
    instance = DynamicModelChoiceField(label=_("IXP Manager instance"), queryset=IXPManagerInstance.objects.all())
    tag = DynamicModelChoiceField(label=_("NetBox tag"), queryset=Tag.objects.all())

    fieldsets = (FieldSet("instance", "ixpm_tag", "tag", name=_("Tag mapping")),)

    class Meta:
        model = TagMapping
        fields = ("instance", "ixpm_tag", "tag")


class MemberTypeMappingForm(NetBoxModelForm):
    instance = DynamicModelChoiceField(label=_("IXP Manager instance"), queryset=IXPManagerInstance.objects.all())
    tenant_group = DynamicModelChoiceField(label=_("Tenant group"), queryset=TenantGroup.objects.all())

    fieldsets = (FieldSet("instance", "member_type", "tenant_group", name=_("Member type mapping")),)

    class Meta:
        model = MemberTypeMapping
        fields = ("instance", "member_type", "tenant_group")


class TagMappingImportForm(NetBoxModelImportForm):
    instance = CSVModelChoiceField(label=_("Instance"), queryset=IXPManagerInstance.objects.all(), to_field_name="name")
    tag = CSVModelChoiceField(label=_("Tag"), queryset=Tag.objects.all(), to_field_name="slug")

    class Meta:
        model = TagMapping
        fields = ("instance", "ixpm_tag", "tag")


class MemberTypeMappingImportForm(NetBoxModelImportForm):
    instance = CSVModelChoiceField(label=_("Instance"), queryset=IXPManagerInstance.objects.all(), to_field_name="name")
    tenant_group = CSVModelChoiceField(label=_("Tenant group"), queryset=TenantGroup.objects.all(), to_field_name="slug")

    class Meta:
        model = MemberTypeMapping
        fields = ("instance", "member_type", "tenant_group")


class IXPManagerInstanceFilterForm(PrimaryModelFilterSetForm):
    model = IXPManagerInstance
    fieldsets = (
        FieldSet("q", "filter_id", "tag"),
        FieldSet("access_level", "sync_enabled", "tenant_id", name=_("Attributes")),
    )
    access_level = forms.MultipleChoiceField(label=_("Access level"), choices=AccessLevelChoices, required=False)
    sync_enabled = forms.NullBooleanField(
        label=_("Periodic sync"), required=False, widget=forms.Select(choices=BOOLEAN_WITH_BLANK_CHOICES)
    )
    tenant_id = DynamicModelMultipleChoiceField(label=_("Tenant"), queryset=Tenant.objects.all(), required=False)
    tag = TagFilterField(model)


class SyncedModelFilterForm(NetBoxModelFilterSetForm):
    instance_id = DynamicModelMultipleChoiceField(
        label=_("IXP Manager instance"), queryset=IXPManagerInstance.objects.all(), required=False
    )
    status = forms.MultipleChoiceField(label=_("Status"), choices=SyncStatusChoices, required=False)


class InfrastructureFilterForm(SyncedModelFilterForm):
    model = Infrastructure
    fieldsets = (FieldSet("q", "filter_id", "tag"), FieldSet("instance_id", "status", name=_("Attributes")))
    tag = TagFilterField(model)


class PeeringLANFilterForm(SyncedModelFilterForm):
    model = PeeringLAN
    fieldsets = (
        FieldSet("q", "filter_id", "tag"),
        FieldSet("instance_id", "status", name=_("Attributes")),
        FieldSet(
            "ipv4_netbox_prefix_mapped", "ipv6_netbox_prefix_mapped", "netbox_vlan_mapped", "netbox_vlan_id",
            name=_("Mapping"),
        ),
    )
    ipv4_netbox_prefix_mapped = _yes_no(_("IPv4 prefix mapped"))
    ipv6_netbox_prefix_mapped = _yes_no(_("IPv6 prefix mapped"))
    netbox_vlan_mapped = _yes_no(_("VLAN mapped"))
    netbox_vlan_id = DynamicModelMultipleChoiceField(label=_("VLAN"), queryset=VLAN.objects.all(), required=False)
    tag = TagFilterField(model)


class SwitchFilterForm(SyncedModelFilterForm):
    model = Switch
    fieldsets = (
        FieldSet("q", "filter_id", "tag"),
        FieldSet("instance_id", "status", name=_("Attributes")),
        FieldSet("device_mapped", "mapping_ignored", "device_id", name=_("Mapping")),
    )
    device_mapped = _yes_no(_("Device mapped"))
    mapping_ignored = _yes_no(_("Not mapped"))
    device_id = DynamicModelMultipleChoiceField(label=_("Device"), queryset=Device.objects.all(), required=False)
    tag = TagFilterField(model)


class SwitchPortFilterForm(SyncedModelFilterForm):
    model = SwitchPort
    fieldsets = (
        FieldSet("q", "filter_id", "tag"),
        FieldSet("instance_id", "status", "switch_id", "in_use", "member_id", name=_("Attributes")),
        FieldSet("interface_mapped", "switch_mapping_ignored", "device_id", name=_("Mapping")),
    )
    switch_id = DynamicModelMultipleChoiceField(label=_("Switch"), queryset=Switch.objects.all(), required=False)
    member_id = DynamicModelMultipleChoiceField(label=_("Member"), queryset=Member.objects.all(), required=False)
    in_use = _yes_no(_("In use"))
    interface_mapped = _yes_no(_("Interface mapped"))
    switch_mapping_ignored = _yes_no(_("Switch not mapped"))
    device_id = DynamicModelMultipleChoiceField(label=_("Device"), queryset=Device.objects.all(), required=False)
    tag = TagFilterField(model)


class MemberContactFilterForm(SyncedModelFilterForm):
    model = MemberContact
    fieldsets = (
        FieldSet("q", "filter_id", "tag"),
        FieldSet("instance_id", "status", "source", "member_id", name=_("Attributes")),
        FieldSet("contact_mapped", "contact_id", name=_("Mapping")),
    )
    source = forms.MultipleChoiceField(label=_("Source"), choices=ContactSourceChoices, required=False)
    member_id = DynamicModelMultipleChoiceField(label=_("Member"), queryset=Member.objects.all(), required=False)
    contact_mapped = _yes_no(_("Contact mapped"))
    contact_id = DynamicModelMultipleChoiceField(label=_("Contact"), queryset=Contact.objects.all(), required=False)
    tag = TagFilterField(model)


class MemberFilterForm(SyncedModelFilterForm):
    model = Member
    fieldsets = (
        FieldSet("q", "filter_id", "tag"),
        FieldSet("instance_id", "status", name=_("Attributes")),
        FieldSet("in_manrs", "is_reseller", "is_resold", "ixpm_tag", name=_("IXP Manager")),
        FieldSet("tenant_mapped", "netbox_asn_mapped", "tenant_id", name=_("Mapping")),
    )
    tenant_mapped = _yes_no(_("Tenant mapped"))
    netbox_asn_mapped = _yes_no(_("ASN object mapped"))
    tenant_id = DynamicModelMultipleChoiceField(label=_("Tenant"), queryset=Tenant.objects.all(), required=False)
    in_manrs = forms.NullBooleanField(label=_("MANRS"), required=False, widget=forms.Select(choices=BOOLEAN_WITH_BLANK_CHOICES))
    is_reseller = forms.NullBooleanField(label=_("Reseller"), required=False, widget=forms.Select(choices=BOOLEAN_WITH_BLANK_CHOICES))
    is_resold = forms.NullBooleanField(label=_("Resold"), required=False, widget=forms.Select(choices=BOOLEAN_WITH_BLANK_CHOICES))
    ixpm_tag = forms.CharField(label=_("IXP Manager tag"), required=False)
    tag = TagFilterField(model)


class MemberConnectionFilterForm(SyncedModelFilterForm):
    model = MemberConnection
    fieldsets = (
        FieldSet("q", "filter_id", "tag"),
        FieldSet("instance_id", "status", "ipv4_routeserver", "ipv6_routeserver", name=_("Attributes")),
        FieldSet("switch_id", "port_speed", "speed", name=_("Ports")),
        FieldSet(
            "ipv4_netbox_address_mapped", "ipv6_netbox_address_mapped", "circuit_mapped", "circuit_id",
            name=_("Mapping"),
        ),
    )
    ipv4_netbox_address_mapped = _yes_no(_("IPv4 address mapped"))
    ipv6_netbox_address_mapped = _yes_no(_("IPv6 address mapped"))
    circuit_mapped = _yes_no(_("Circuit mapped"))
    circuit_id = DynamicModelMultipleChoiceField(label=_("Circuit"), queryset=Circuit.objects.all(), required=False)
    switch_id = DynamicModelMultipleChoiceField(label=_("Switch"), queryset=Switch.objects.all(), required=False)
    port_speed = forms.IntegerField(
        label=_("Port speed (Kbps)"), required=False, widget=NumberWithOptions(options=InterfaceSpeedChoices)
    )
    speed = forms.IntegerField(
        label=_("Speed (Kbps)"), required=False, widget=NumberWithOptions(options=InterfaceSpeedChoices)
    )
    ipv4_routeserver = forms.NullBooleanField(
        label=_("IPv4 route server client"), required=False, widget=forms.Select(choices=BOOLEAN_WITH_BLANK_CHOICES)
    )
    ipv6_routeserver = forms.NullBooleanField(
        label=_("IPv6 route server client"), required=False, widget=forms.Select(choices=BOOLEAN_WITH_BLANK_CHOICES)
    )
    tag = TagFilterField(model)


class TagMappingFilterForm(NetBoxModelFilterSetForm):
    model = TagMapping
    fieldsets = (FieldSet("q", "filter_id"), FieldSet("instance_id", "tag_id", name=_("Attributes")))
    instance_id = DynamicModelMultipleChoiceField(
        label=_("IXP Manager instance"), queryset=IXPManagerInstance.objects.all(), required=False
    )
    tag_id = DynamicModelMultipleChoiceField(label=_("NetBox tag"), queryset=Tag.objects.all(), required=False)


class MemberTypeMappingFilterForm(NetBoxModelFilterSetForm):
    model = MemberTypeMapping
    fieldsets = (FieldSet("q", "filter_id"), FieldSet("instance_id", "tenant_group_id", name=_("Attributes")))
    instance_id = DynamicModelMultipleChoiceField(
        label=_("IXP Manager instance"), queryset=IXPManagerInstance.objects.all(), required=False
    )
    tenant_group_id = DynamicModelMultipleChoiceField(
        label=_("Tenant group"), queryset=TenantGroup.objects.all(), required=False
    )


class DriftFindingFilterForm(NetBoxModelFilterSetForm):
    model = DriftFinding
    fieldsets = (
        FieldSet("q", "filter_id", "tag"),
        FieldSet("instance_id", "status", "resolved", "severity", "kind", "object_type", name=_("Attributes")),
    )
    instance_id = DynamicModelMultipleChoiceField(
        label=_("IXP Manager instance"), queryset=IXPManagerInstance.objects.all(), required=False
    )
    status = forms.MultipleChoiceField(label=_("Status"), choices=DriftStatusChoices, required=False)
    resolved = forms.NullBooleanField(
        label=_("Resolved"), required=False, widget=forms.Select(choices=BOOLEAN_WITH_BLANK_CHOICES)
    )
    severity = forms.MultipleChoiceField(label=_("Severity"), choices=DriftSeverityChoices, required=False)
    kind = forms.MultipleChoiceField(label=_("Kind"), choices=DriftKindChoices, required=False)
    object_type = forms.CharField(label=_("Object type"), required=False, help_text=_("app_label.model"))
    tag = TagFilterField(model)

