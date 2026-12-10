"""Global search finds members by name and ASN and connections by address and hostname."""

from core.models import ObjectType
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from netbox.search.backends import search_backend
from users.models import ObjectPermission

from ..models import Infrastructure, IXPManagerInstance, Member, MemberConnection, PeeringLAN


class SearchTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        instance = IXPManagerInstance.objects.create(name="ix", base_url="https://ixpm.example.net", sync_enabled=False)
        infra = Infrastructure.objects.create(instance=instance, ixp_id=1, shortname="IX")
        lan = PeeringLAN.objects.create(infrastructure=infra, vlan_id=1, name="Peering LAN")
        cls.member = Member.objects.create(instance=instance, asn=64511, name="Example Carrier")
        cls.connection = MemberConnection.objects.create(
            member=cls.member, peering_lan=lan, key="c1", ipv4_address="198.51.100.7",
            ipv4_hostname="example-carrier.ix.example.net",
        )
        # NetBox indexes after the commit, through the worker when one runs; here directly
        search_backend.cache([cls.member])
        search_backend.cache([cls.connection])

    def found(self, query):
        return {(type(r.object), r.object.pk) for r in search_backend.search(query, user=None)}

    def test_member_and_connection(self):
        self.assertIn((Member, self.member.pk), self.found("Example Carrier"))
        self.assertIn((Member, self.member.pk), self.found("64511"))
        self.assertIn((MemberConnection, self.connection.pk), self.found("198.51.100.7"))
        self.assertIn((MemberConnection, self.connection.pk), self.found("example-carrier.ix"))

    def test_search_page(self):
        user = get_user_model().objects.create_user("viewer")
        perm = ObjectPermission.objects.create(name="view members", actions=["view"])
        perm.object_types.add(ObjectType.objects.get_for_model(Member))
        perm.users.add(user)
        self.client.force_login(user)
        response = self.client.get(reverse("search"), {"q": "64511"})
        self.assertContains(response, self.member.get_absolute_url())
        self.assertNotContains(response, self.connection.get_absolute_url())  # no permission
