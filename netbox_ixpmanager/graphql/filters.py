"""GraphQL filters: the fields a user filters by in the lists (filtersets.py), with the lookups of NetBox."""

from typing import Annotated

import strawberry
import strawberry_django
from netbox.graphql.filters import NetBoxModelFilter, PrimaryModelFilter, register_filter
from strawberry.scalars import ID
from strawberry_django import DatetimeFilterLookup, FilterLookup, StrFilterLookup

from .. import models

__all__ = (
    "DriftFindingFilter", "IXPManagerInstanceFilter", "InfrastructureFilter", "MemberConnectionFilter",
    "MemberContactFilter", "MemberFilter", "MemberTypeMappingFilter", "PeeringLANFilter", "SwitchFilter",
    "SwitchPortFilter", "TagMappingFilter",
)

IntLookup = Annotated["IntegerLookup", strawberry.lazy("netbox.graphql.filter_lookups")]  # noqa: F821
BigIntLookup = Annotated["BigIntegerLookup", strawberry.lazy("netbox.graphql.filter_lookups")]  # noqa: F821


class SyncedFilterMixin:
    status: StrFilterLookup | None = strawberry_django.filter_field()


@register_filter(models.IXPManagerInstance, lookups=True, name="IXPMInstanceFilter")
class IXPManagerInstanceFilter(PrimaryModelFilter):
    name: StrFilterLookup | None = strawberry_django.filter_field()
    base_url: StrFilterLookup | None = strawberry_django.filter_field()
    sync_enabled: FilterLookup[bool] | None = strawberry_django.filter_field()
    access_level: StrFilterLookup | None = strawberry_django.filter_field()
    last_synced: DatetimeFilterLookup | None = strawberry_django.filter_field()
    tenant_id: ID | None = strawberry_django.filter_field()


@register_filter(models.Infrastructure, lookups=True, name="IXPMInfrastructureFilter")
class InfrastructureFilter(SyncedFilterMixin, NetBoxModelFilter):
    instance_id: ID | None = strawberry_django.filter_field()
    shortname: StrFilterLookup | None = strawberry_django.filter_field()
    name: StrFilterLookup | None = strawberry_django.filter_field()
    ixp_id: IntLookup | None = strawberry_django.filter_field()


@register_filter(models.PeeringLAN, lookups=True, name="IXPMPeeringLANFilter")
class PeeringLANFilter(SyncedFilterMixin, NetBoxModelFilter):
    infrastructure_id: ID | None = strawberry_django.filter_field()
    name: StrFilterLookup | None = strawberry_django.filter_field()
    vlan_id: IntLookup | None = strawberry_django.filter_field()
    vid: IntLookup | None = strawberry_django.filter_field()
    netbox_vlan_id: ID | None = strawberry_django.filter_field()


@register_filter(models.Switch, lookups=True, name="IXPMSwitchFilter")
class SwitchFilter(SyncedFilterMixin, NetBoxModelFilter):
    infrastructure_id: ID | None = strawberry_django.filter_field()
    name: StrFilterLookup | None = strawberry_django.filter_field()
    hostname: StrFilterLookup | None = strawberry_django.filter_field()
    model: StrFilterLookup | None = strawberry_django.filter_field()
    device_id: ID | None = strawberry_django.filter_field()
    mapping_ignored: FilterLookup[bool] | None = strawberry_django.filter_field()


@register_filter(models.Member, lookups=True, name="IXPMMemberFilter")
class MemberFilter(SyncedFilterMixin, NetBoxModelFilter):
    instance_id: ID | None = strawberry_django.filter_field()
    asn: BigIntLookup | None = strawberry_django.filter_field()
    name: StrFilterLookup | None = strawberry_django.filter_field()
    member_type: StrFilterLookup | None = strawberry_django.filter_field()
    tenant_id: ID | None = strawberry_django.filter_field()
    netbox_asn_id: ID | None = strawberry_django.filter_field()


@register_filter(models.MemberConnection, lookups=True, name="IXPMMemberConnectionFilter")
class MemberConnectionFilter(SyncedFilterMixin, NetBoxModelFilter):
    member: Annotated["MemberFilter", strawberry.lazy("netbox_ixpmanager.graphql.filters")] | None = (
        strawberry_django.filter_field()
    )
    member_id: ID | None = strawberry_django.filter_field()
    peering_lan_id: ID | None = strawberry_django.filter_field()
    ipv4_address: StrFilterLookup | None = strawberry_django.filter_field()
    ipv6_address: StrFilterLookup | None = strawberry_django.filter_field()
    ipv4_hostname: StrFilterLookup | None = strawberry_django.filter_field()
    ipv6_hostname: StrFilterLookup | None = strawberry_django.filter_field()
    ipv4_routeserver: FilterLookup[bool] | None = strawberry_django.filter_field()
    ipv6_routeserver: FilterLookup[bool] | None = strawberry_django.filter_field()
    as_macro: StrFilterLookup | None = strawberry_django.filter_field()
    speed: IntLookup | None = strawberry_django.filter_field()
    circuit_id: ID | None = strawberry_django.filter_field()


@register_filter(models.SwitchPort, lookups=True, name="IXPMSwitchPortFilter")
class SwitchPortFilter(SyncedFilterMixin, NetBoxModelFilter):
    switch_id: ID | None = strawberry_django.filter_field()
    name: StrFilterLookup | None = strawberry_django.filter_field()
    in_use: FilterLookup[bool] | None = strawberry_django.filter_field()
    member_id: ID | None = strawberry_django.filter_field()
    connection_id: ID | None = strawberry_django.filter_field()
    interface_id: ID | None = strawberry_django.filter_field()


@register_filter(models.MemberContact, lookups=True, name="IXPMMemberContactFilter")
class MemberContactFilter(SyncedFilterMixin, NetBoxModelFilter):
    instance_id: ID | None = strawberry_django.filter_field()
    member_id: ID | None = strawberry_django.filter_field()
    source: StrFilterLookup | None = strawberry_django.filter_field()
    name: StrFilterLookup | None = strawberry_django.filter_field()
    email: StrFilterLookup | None = strawberry_django.filter_field()
    contact_id: ID | None = strawberry_django.filter_field()


@register_filter(models.TagMapping, lookups=True, name="IXPMTagMappingFilter")
class TagMappingFilter(NetBoxModelFilter):
    instance_id: ID | None = strawberry_django.filter_field()
    ixpm_tag: StrFilterLookup | None = strawberry_django.filter_field()
    tag_id: ID | None = strawberry_django.filter_field()


@register_filter(models.MemberTypeMapping, lookups=True, name="IXPMMemberTypeMappingFilter")
class MemberTypeMappingFilter(NetBoxModelFilter):
    instance_id: ID | None = strawberry_django.filter_field()
    member_type: StrFilterLookup | None = strawberry_django.filter_field()
    tenant_group_id: ID | None = strawberry_django.filter_field()


@register_filter(models.DriftFinding, lookups=True, name="IXPMDriftFindingFilter")
class DriftFindingFilter(NetBoxModelFilter):
    instance_id: ID | None = strawberry_django.filter_field()
    kind: StrFilterLookup | None = strawberry_django.filter_field()
    severity: StrFilterLookup | None = strawberry_django.filter_field()
    status: StrFilterLookup | None = strawberry_django.filter_field()
    object_type_id: ID | None = strawberry_django.filter_field()
    object_id: ID | None = strawberry_django.filter_field()
    object_repr: StrFilterLookup | None = strawberry_django.filter_field()
    first_seen: DatetimeFilterLookup | None = strawberry_django.filter_field()
    last_seen: DatetimeFilterLookup | None = strawberry_django.filter_field()
    resolved_at: DatetimeFilterLookup | None = strawberry_django.filter_field()
    acknowledged_by_id: ID | None = strawberry_django.filter_field()
