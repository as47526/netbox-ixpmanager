"""GraphQL types of all plugin models; the fields are those of the REST API. A drift finding names its object by
object type and id (GraphQL has no type for "any object"). Type and filter names start with IXPM: GraphQL names are
global, and two plugins with the same type name stop NetBox from starting."""

from typing import Annotated

import strawberry
from netbox.graphql.scalars import BigInt
from netbox.graphql.types import NetBoxObjectType, PrimaryObjectType, register_type
from strawberry.scalars import JSON

from .. import models
from .filters import *

__all__ = (
    "DriftFindingType", "IXPManagerInstanceType", "InfrastructureType", "MemberConnectionType", "MemberContactType",
    "MemberType", "MemberTypeMappingType", "PeeringLANType", "SwitchPortType", "SwitchType", "TagMappingType",
)

LAZY = "netbox_ixpmanager.graphql.types"


@register_type(models.IXPManagerInstance, fields="__all__", filters=IXPManagerInstanceFilter, pagination=True, name="IXPMInstanceType")
class IXPManagerInstanceType(PrimaryObjectType):
    tenant: Annotated["TenantType", strawberry.lazy("tenancy.graphql.types")] | None
    asn_rir: Annotated["RIRType", strawberry.lazy("ipam.graphql.types")] | None
    circuit_provider: Annotated["ProviderType", strawberry.lazy("circuits.graphql.types")] | None
    circuit_type: Annotated["CircuitTypeType", strawberry.lazy("circuits.graphql.types")] | None
    contact_role: Annotated["ContactRoleType", strawberry.lazy("tenancy.graphql.types")] | None
    infrastructures: list[Annotated["InfrastructureType", strawberry.lazy(LAZY)]]
    members: list[Annotated["MemberType", strawberry.lazy(LAZY)]]
    drift_findings: list[Annotated["DriftFindingType", strawberry.lazy(LAZY)]]


@register_type(models.Infrastructure, fields="__all__", filters=InfrastructureFilter, pagination=True, name="IXPMInfrastructureType")
class InfrastructureType(NetBoxObjectType):
    instance: Annotated["IXPManagerInstanceType", strawberry.lazy(LAZY)]
    peering_lans: list[Annotated["PeeringLANType", strawberry.lazy(LAZY)]]
    switches: list[Annotated["SwitchType", strawberry.lazy(LAZY)]]


@register_type(models.PeeringLAN, fields="__all__", filters=PeeringLANFilter, pagination=True, name="IXPMPeeringLANType")
class PeeringLANType(NetBoxObjectType):
    infrastructure: Annotated["InfrastructureType", strawberry.lazy(LAZY)]
    ipv4_prefix: str | None
    ipv6_prefix: str | None
    netbox_vlan: Annotated["VLANType", strawberry.lazy("ipam.graphql.types")] | None
    ipv4_netbox_prefix: Annotated["PrefixType", strawberry.lazy("ipam.graphql.types")] | None
    ipv6_netbox_prefix: Annotated["PrefixType", strawberry.lazy("ipam.graphql.types")] | None
    connections: list[Annotated["MemberConnectionType", strawberry.lazy(LAZY)]]


@register_type(models.Switch, fields="__all__", filters=SwitchFilter, pagination=True, name="IXPMSwitchType")
class SwitchType(NetBoxObjectType):
    infrastructure: Annotated["InfrastructureType", strawberry.lazy(LAZY)]
    device: Annotated["DeviceType", strawberry.lazy("dcim.graphql.types")] | None
    ports: list[Annotated["SwitchPortType", strawberry.lazy(LAZY)]]
    connections: list[Annotated["MemberConnectionType", strawberry.lazy(LAZY)]]


@register_type(models.Member, fields="__all__", filters=MemberFilter, pagination=True, name="IXPMMemberType")
class MemberType(NetBoxObjectType):
    instance: Annotated["IXPManagerInstanceType", strawberry.lazy(LAZY)]
    asn: BigInt
    ixpm_tags: JSON
    tenant: Annotated["TenantType", strawberry.lazy("tenancy.graphql.types")] | None
    netbox_asn: Annotated["ASNType", strawberry.lazy("ipam.graphql.types")] | None
    connections: list[Annotated["MemberConnectionType", strawberry.lazy(LAZY)]]
    contacts: list[Annotated["MemberContactType", strawberry.lazy(LAZY)]]


@register_type(models.MemberConnection, fields="__all__", filters=MemberConnectionFilter, pagination=True, name="IXPMMemberConnectionType")
class MemberConnectionType(NetBoxObjectType):
    member: Annotated["MemberType", strawberry.lazy(LAZY)]
    peering_lan: Annotated["PeeringLANType", strawberry.lazy(LAZY)]
    mac_addresses: list[str]
    switches: list[Annotated["SwitchType", strawberry.lazy(LAZY)]]
    circuit: Annotated["CircuitType", strawberry.lazy("circuits.graphql.types")] | None
    ipv4_netbox_address: Annotated["IPAddressType", strawberry.lazy("ipam.graphql.types")] | None
    ipv6_netbox_address: Annotated["IPAddressType", strawberry.lazy("ipam.graphql.types")] | None


@register_type(models.SwitchPort, fields="__all__", filters=SwitchPortFilter, pagination=True, name="IXPMSwitchPortType")
class SwitchPortType(NetBoxObjectType):
    switch: Annotated["SwitchType", strawberry.lazy(LAZY)]
    member: Annotated["MemberType", strawberry.lazy(LAZY)] | None
    connection: Annotated["MemberConnectionType", strawberry.lazy(LAZY)] | None
    interface: Annotated["InterfaceType", strawberry.lazy("dcim.graphql.types")] | None


@register_type(models.MemberContact, fields="__all__", filters=MemberContactFilter, pagination=True, name="IXPMMemberContactType")
class MemberContactType(NetBoxObjectType):
    instance: Annotated["IXPManagerInstanceType", strawberry.lazy(LAZY)]
    member: Annotated["MemberType", strawberry.lazy(LAZY)] | None
    contact: Annotated["ContactType", strawberry.lazy("tenancy.graphql.types")] | None


@register_type(models.TagMapping, fields="__all__", filters=TagMappingFilter, pagination=True, name="IXPMTagMappingType")
class TagMappingType(NetBoxObjectType):
    instance: Annotated["IXPManagerInstanceType", strawberry.lazy(LAZY)]
    tag: Annotated["TagType", strawberry.lazy("extras.graphql.types")]


@register_type(models.MemberTypeMapping, fields="__all__", filters=MemberTypeMappingFilter, pagination=True, name="IXPMMemberTypeMappingType")
class MemberTypeMappingType(NetBoxObjectType):
    instance: Annotated["IXPManagerInstanceType", strawberry.lazy(LAZY)]
    tenant_group: Annotated["TenantGroupType", strawberry.lazy("tenancy.graphql.types")]


@register_type(models.DriftFinding, exclude=["related_object"], filters=DriftFindingFilter, pagination=True, name="IXPMDriftFindingType")
class DriftFindingType(NetBoxObjectType):
    instance: Annotated["IXPManagerInstanceType", strawberry.lazy(LAZY)]
    object_type: Annotated["ContentTypeType", strawberry.lazy("netbox.graphql.types")]
    object_id: BigInt
    acknowledged_by: Annotated["UserType", strawberry.lazy("users.graphql.types")] | None
