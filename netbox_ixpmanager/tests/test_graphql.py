"""GraphQL: every model can be queried, with filters, relations to NetBox objects and the drift findings."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from netbox_ixpmanager import drift
from netbox_ixpmanager.models import IXPManagerInstance, Member, Switch

from .test_superuser import sync
from .test_sync import ContactsOff


class GraphQLTestCase(ContactsOff, TestCase):
    contacts = "none"

    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create(username="admin", is_superuser=True)
        cls.instance = IXPManagerInstance.objects.create(
            name="ExampleIX", base_url="https://ixpm.example.net", sync_enabled=False
        )
        sync(cls.instance)
        drift.run(cls.instance, "superuser")

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def query(self, text):
        r = self.client.post(reverse("graphql"), {"query": text}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:500])
        data = r.json()
        self.assertNotIn("errors", data, data.get("errors"))
        return data["data"]

    def test_every_list(self):
        for name in ("instance", "infrastructure", "peering_lan", "switch", "member", "connection", "switch_port",
                     "contact", "tag_mapping", "member_type_mapping", "drift_finding"):
            self.assertIsInstance(self.query(f"{{ ixpm_{name}_list {{ id display }} }}")[f"ixpm_{name}_list"], list)

    def test_type_names_are_prefixed(self):
        """GraphQL names are global: a name another plugin also uses stops NetBox from starting."""
        names = {t["name"] for t in self.query("{ __schema { types { name } } }")["__schema"]["types"]}
        for name in ("Member", "Switch", "PeeringLAN", "DriftFinding", "Instance"):
            self.assertIn(f"IXPM{name}Type", names)
            self.assertIn(f"IXPM{name}Filter", names)
        self.assertFalse({"MemberType", "SwitchType", "DriftFindingType", "IXPManagerInstanceType"} & names)

    def test_member_with_connections(self):
        member = Member.objects.filter(connections__ipv4_hostname__gt="").first()
        data = self.query(f"""{{ ixpm_member_list(filters: {{asn: {{filter_lookup: {{exact: {member.asn}}}}}}}) {{
            name asn connections {{ ipv4_address ipv4_hostname mac_addresses speed
                                     switches {{ name }} peering_lan {{ vid ipv4_prefix hostnames_read }} }} }} }}""")
        found = data["ixpm_member_list"]
        self.assertEqual([m["name"] for m in found], [member.name])
        conn = found[0]["connections"][0]
        self.assertEqual(conn["peering_lan"], {"vid": 600, "ipv4_prefix": "198.18.0.0/26", "hostnames_read": True})
        self.assertTrue(conn["ipv4_hostname"].endswith(".ixp.example.net"))
        self.assertTrue(conn["switches"] and isinstance(conn["mac_addresses"], list))

    def test_drift_findings(self):
        data = self.query("""{ ixpm_drift_finding_list(filters: {severity: {exact: "high"}}) {
            kind severity status object_id object_repr object_type { app_label model } instance { name } } }""")
        found = data["ixpm_drift_finding_list"]
        with_members = Switch.objects.filter(connections__status="active").distinct().count()
        self.assertEqual(len(found), with_members)
        self.assertEqual(found[0]["object_type"], {"app_label": "netbox_ixpmanager", "model": "switch"})
        self.assertEqual((found[0]["kind"], found[0]["instance"]["name"]), ("switch_not_mapped", "ExampleIX"))
