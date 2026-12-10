"""GraphQL queries: one object by id and a list per model, like NetBox's own (plugin setting graphql_schema)."""

import strawberry
import strawberry_django

from .types import *


@strawberry.type(name="Query")
class IXPManagerQuery:
    ixpm_instance: IXPManagerInstanceType = strawberry_django.field()
    ixpm_instance_list: list[IXPManagerInstanceType] = strawberry_django.field()
    ixpm_infrastructure: InfrastructureType = strawberry_django.field()
    ixpm_infrastructure_list: list[InfrastructureType] = strawberry_django.field()
    ixpm_peering_lan: PeeringLANType = strawberry_django.field()
    ixpm_peering_lan_list: list[PeeringLANType] = strawberry_django.field()
    ixpm_switch: SwitchType = strawberry_django.field()
    ixpm_switch_list: list[SwitchType] = strawberry_django.field()
    ixpm_member: MemberType = strawberry_django.field()
    ixpm_member_list: list[MemberType] = strawberry_django.field()
    ixpm_connection: MemberConnectionType = strawberry_django.field()
    ixpm_connection_list: list[MemberConnectionType] = strawberry_django.field()
    ixpm_switch_port: SwitchPortType = strawberry_django.field()
    ixpm_switch_port_list: list[SwitchPortType] = strawberry_django.field()
    ixpm_contact: MemberContactType = strawberry_django.field()
    ixpm_contact_list: list[MemberContactType] = strawberry_django.field()
    ixpm_tag_mapping: TagMappingType = strawberry_django.field()
    ixpm_tag_mapping_list: list[TagMappingType] = strawberry_django.field()
    ixpm_member_type_mapping: MemberTypeMappingType = strawberry_django.field()
    ixpm_member_type_mapping_list: list[MemberTypeMappingType] = strawberry_django.field()
    ixpm_drift_finding: DriftFindingType = strawberry_django.field()
    ixpm_drift_finding_list: list[DriftFindingType] = strawberry_django.field()


schema = [IXPManagerQuery]
