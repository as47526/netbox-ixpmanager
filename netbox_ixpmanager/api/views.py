from netbox.api.viewsets import NetBoxModelViewSet, NetBoxReadOnlyModelViewSet

from .. import filtersets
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
from . import serializers


class MappedViewSet(NetBoxModelViewSet):
    """Objects written by the sync: read, PATCH of the mappings (single or bulk), DELETE; no POST or PUT."""

    http_method_names = ["get", "patch", "delete", "head", "options"]


class IXPManagerInstanceViewSet(NetBoxModelViewSet):
    queryset = IXPManagerInstance.objects.all()
    serializer_class = serializers.IXPManagerInstanceSerializer
    filterset_class = filtersets.IXPManagerInstanceFilterSet


# infrastructures have no mappings: read-only
class InfrastructureViewSet(NetBoxReadOnlyModelViewSet):
    queryset = Infrastructure.objects.all()
    serializer_class = serializers.InfrastructureSerializer
    filterset_class = filtersets.InfrastructureFilterSet


class PeeringLANViewSet(MappedViewSet):
    queryset = PeeringLAN.objects.all()
    serializer_class = serializers.PeeringLANSerializer
    filterset_class = filtersets.PeeringLANFilterSet


class SwitchViewSet(MappedViewSet):
    queryset = Switch.objects.all()
    serializer_class = serializers.SwitchSerializer
    filterset_class = filtersets.SwitchFilterSet


class MemberViewSet(MappedViewSet):
    queryset = Member.objects.all()
    serializer_class = serializers.MemberSerializer
    filterset_class = filtersets.MemberFilterSet


class MemberConnectionViewSet(MappedViewSet):
    queryset = MemberConnection.objects.all()
    serializer_class = serializers.MemberConnectionSerializer
    filterset_class = filtersets.MemberConnectionFilterSet


class SwitchPortViewSet(MappedViewSet):
    queryset = SwitchPort.objects.all()
    serializer_class = serializers.SwitchPortSerializer
    filterset_class = filtersets.SwitchPortFilterSet


class MemberContactViewSet(MappedViewSet):
    queryset = MemberContact.objects.all()
    serializer_class = serializers.MemberContactSerializer
    filterset_class = filtersets.MemberContactFilterSet


class TagMappingViewSet(NetBoxModelViewSet):
    queryset = TagMapping.objects.all()
    serializer_class = serializers.TagMappingSerializer
    filterset_class = filtersets.TagMappingFilterSet


class MemberTypeMappingViewSet(NetBoxModelViewSet):
    queryset = MemberTypeMapping.objects.all()
    serializer_class = serializers.MemberTypeMappingSerializer
    filterset_class = filtersets.MemberTypeMappingFilterSet


class DriftFindingViewSet(NetBoxModelViewSet):
    """Read, PATCH of status (acknowledge), tags and custom fields, DELETE; the checks create the findings."""

    queryset = DriftFinding.objects.prefetch_related("related_object", "tags")
    serializer_class = serializers.DriftFindingSerializer
    filterset_class = filtersets.DriftFindingFilterSet
    http_method_names = ["get", "patch", "delete", "head", "options"]

