"""Global search: members by name, ASN and AS macro, connections by address and hostname, switches, ports, LANs."""

from netbox.search import SearchIndex

from . import models


class InstanceIndex(SearchIndex):
    model = models.IXPManagerInstance
    fields = (("name", 100), ("base_url", 300), ("description", 500), ("comments", 5000))
    display_attrs = ("base_url", "access_level", "description")


class InfrastructureIndex(SearchIndex):
    model = models.Infrastructure
    fields = (("shortname", 100), ("name", 110))
    display_attrs = ("instance", "status")


class PeeringLANIndex(SearchIndex):
    model = models.PeeringLAN
    fields = (("name", 100), ("vlan_id", 300))
    display_attrs = ("infrastructure", "status")


class SwitchIndex(SearchIndex):
    model = models.Switch
    fields = (("name", 100), ("hostname", 110), ("management_ip", 120), ("colo", 500))
    display_attrs = ("infrastructure", "device", "status")


class SwitchPortIndex(SearchIndex):
    model = models.SwitchPort
    fields = (("name", 100), ("customer_name", 300))
    display_attrs = ("switch", "customer_name", "interface", "status")


class MemberIndex(SearchIndex):
    model = models.Member
    fields = (("name", 100), ("asn", 110), ("website", 1000))
    display_attrs = ("instance", "asn", "tenant", "status")


class MemberConnectionIndex(SearchIndex):
    model = models.MemberConnection
    fields = (
        ("ipv4_address", 100), ("ipv6_address", 100), ("ipv4_hostname", 150), ("ipv6_hostname", 150),
        ("as_macro", 300),
    )
    display_attrs = ("member", "peering_lan", "ipv4_address", "ipv6_address", "status")


class MemberContactIndex(SearchIndex):
    model = models.MemberContact
    fields = (("name", 100), ("email", 110))
    display_attrs = ("member", "source", "contact", "status")


indexes = (
    InstanceIndex, InfrastructureIndex, PeeringLANIndex, SwitchIndex, SwitchPortIndex, MemberIndex,
    MemberConnectionIndex, MemberContactIndex,
)
