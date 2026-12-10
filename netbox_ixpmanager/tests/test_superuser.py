"""Phase 2b: switch details, switch ports and contacts from the superuser data, and their mappers."""

import copy
import json
import uuid
from pathlib import Path
from unittest import mock

from core.models import Job
from dcim.models import Device, DeviceRole, DeviceType, Interface, Manufacturer, Site
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from ipam.models import IPAddress
from tenancy.models import Contact, ContactAssignment, ContactRole, Tenant

from netbox_ixpmanager.client import ResponseError
from netbox_ixpmanager.client.api import USER_FIELDS
from netbox_ixpmanager.details import fetch_details
from netbox_ixpmanager.jobs import SyncJob
from netbox_ixpmanager.mappings import interface_speed, names_member, open_plans
from netbox_ixpmanager.models import (
    IXPManagerInstance,
    Member,
    MemberContact,
    PeeringLAN,
    Switch,
    SwitchPort,
)
from netbox_ixpmanager.sync import Synchronizer

from .test_mappings import plugin_config, targets
from .test_sync import RAW, ContactsOff, export

FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures"
KEYED = FIXTURES / "example-ix-key"
P = "plugins:netbox_ixpmanager"


class FixtureClient:
    """The superuser endpoints of IXPManagerClient, answered from the anonymized fixtures."""

    def __init__(self, broken_ports=(), real_users=False):
        self.users_read = False
        self.vlans_read = []
        self.real_users = real_users
        self.index = {e["path"].split("?")[0]: e for e in json.loads((KEYED / "index.json").read_text())["endpoints"]}
        self.broken_ports = broken_ports

    def switch_detail(self, name):
        return json.loads((KEYED / f"provisioner-switch-{name}.json").read_text())["switch"]

    def switch_vlans(self, name):
        self.vlans_read.append(name)
        vlans = json.loads((KEYED / f"provisioner-vlans-{name}.json").read_text())["vlans"]
        return [{k: v.get(k) for k in ("name", "tag", "private")} for v in vlans]

    def dns_arpa(self, vlan_id, protocol):
        entry = self.index.get(f"admin/api/v4/dns/arpa/{vlan_id}/{protocol}")
        if entry is None or entry["status"] != 200:
            raise ResponseError(f"GET admin/api/v4/dns/arpa/{vlan_id}/{protocol}: HTTP 404")
        return [{k: e.get(k) for k in ("address", "hostname", "enabled")}
                for e in json.loads((KEYED / entry["name"]).read_text())]

    def switch_ports(self, switch_id):
        entry = self.index.get(f"admin/api/v4/switch/{switch_id}/ports")
        if entry is None or entry["status"] != 200 or switch_id in self.broken_ports:
            raise ResponseError(f"GET admin/api/v4/switch/{switch_id}/ports: HTTP 500")
        return list(json.loads((KEYED / entry["name"]).read_text())["ports"].values())

    def switch_port_customer(self, port_id):
        customer = json.loads((KEYED / f"switch-port-customer-{port_id}.json").read_text())["customer"]
        return customer if customer and customer.get("id") else None

    def access_level(self):
        return "superuser"

    def ixf_export(self, *, with_tags=True):
        return copy.deepcopy(RAW)

    def users(self):
        """The synthetic list (edge cases, password hashes like IXP Manager) or the anonymized one from ExampleIX."""
        self.users_read = True
        path = KEYED / "users.json" if self.real_users else FIXTURES / "users-synthetic.json"
        return [{k: u.get(k) for k in USER_FIELDS} for u in json.loads(path.read_text())]


def sync(instance, contacts="none", level="superuser", details=True, **kw):
    data = fetch_details(FixtureClient(**kw), export(), users=contacts == "all") if details else None
    return Synchronizer(instance, export(), level=level, details=data, contacts=contacts).run()


class SuperuserSyncTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.instance = IXPManagerInstance.objects.create(
            name="ExampleIX", base_url="https://ixpm.example.net", sync_enabled=False
        )

    def test_ports_customers_and_switch_details(self):
        result = sync(self.instance)
        self.assertEqual(dict(result.counts["member"]), {"created": 23})  # customer id in the same step
        ports = SwitchPort.objects.filter(switch__infrastructure__instance=self.instance)
        self.assertEqual(ports.count(), 104)
        self.assertEqual(ports.filter(in_use=True).count(), 29)
        # every port in use leads to its member, and here to exactly one connection of that member on the switch
        self.assertEqual(ports.filter(in_use=True, member__isnull=False, connection__isnull=False).count(), 29)
        self.assertEqual(Member.objects.filter(customer_id__isnull=False).count(), 23)
        port = ports.get(port_id=120)
        self.assertEqual((port.name, port.member.name, port.customer_name), ("sw100-01.dc1.port6", "Member 012", "Member 012"))
        self.assertEqual(str(port.connection.ipv4_address), "198.18.0.28")
        dc3 = Switch.objects.get(name="sw10-01.dc3")
        self.assertEqual((str(dc3.management_ip), dc3.hostname), ("203.0.113.1", "203.0.113.1"))
        self.assertIsNotNone(dc3.last_polled)
        self.assertEqual(Switch.objects.get(name="sw100-01.dc1").hostname, "sw100-01.dc1.ixp.example.net")
        lan = PeeringLAN.objects.get()
        self.assertEqual((lan.vlan_id, lan.vid), (1, 600))  # IXP Manager's id in the export, the 802.1Q tag on the switches
        sync(self.instance, details=False)
        self.assertEqual(PeeringLAN.objects.get().vid, 600)  # a run without superuser data keeps it

    def test_vlan_tags(self):
        exp = export()
        ixp = exp.ixps[0]
        renamed = FixtureClient()
        renamed.switch_vlans = lambda name: [{"name": "PRIVATE", "tag": 601, "private": True},
                                             {"name": "other name", "tag": 700, "private": False}]
        self.assertEqual(fetch_details(renamed, exp, users=False).vlan_tags, {(ixp.ixp_id, 1): 700})  # the only public one
        two = FixtureClient()
        two.switch_vlans = lambda name: [{"name": "a", "tag": 700, "private": False}, {"name": "b", "tag": 800, "private": False}]
        details = fetch_details(two, exp, users=False)
        self.assertEqual(details.vlan_tags, {})
        self.assertTrue(any("802.1Q tag not found" in w for w in details.warnings))
        broken, answering = FixtureClient(), FixtureClient()

        def first_switch_fails(name):
            if name == ixp.switches[0].name:
                raise ResponseError("HTTP 500")
            return answering.switch_vlans(name)

        broken.switch_vlans = first_switch_fails
        details = fetch_details(broken, exp, users=False)
        self.assertEqual(details.vlan_tags, {(ixp.ixp_id, 1): 600})  # the next switch answers
        self.assertTrue(any("VLANs not read" in w for w in details.warnings))

    def test_second_run_changes_nothing(self):
        sync(self.instance, contacts="all")
        result = sync(self.instance, contacts="all")
        for model, c in result.counts.items():
            self.assertLessEqual(set(c), {"unchanged"}, model)

    def test_ports_not_read_stay_and_ports_gone_are_removed(self):
        sync(self.instance)
        sw = Switch.objects.get(switch_id=9)
        before = sw.ports.count()
        sync(self.instance, broken_ports=(9,))  # HTTP 500 this time: nothing removed
        self.assertEqual(sw.ports.filter(status="active").count(), before)
        sync(self.instance, details=False, level="user")  # no superuser data: ports and details stay
        self.assertEqual(sw.ports.filter(status="active").count(), before)
        self.assertEqual(Switch.objects.get(switch_id=4).hostname, "203.0.113.1")
        SwitchPort.objects.create(switch=sw, port_id=9999, name="gone")
        sync(self.instance)
        self.assertEqual(SwitchPort.objects.get(port_id=9999).status, "removed")

    def test_contacts_follow_the_setting(self):
        sync(self.instance, contacts="none")
        self.assertFalse(MemberContact.objects.exists())
        sync(self.instance, contacts="roles")
        contacts = MemberContact.objects.filter(instance=self.instance)
        self.assertEqual(contacts.filter(source="export").count(), 23)
        c = contacts.get(member__asn=4200000001)
        self.assertEqual((c.email, c.phone, c.hours), ("contact-001@example.net", "+49 000 000001", "24x7"))

        sync(self.instance, contacts="all")
        users = contacts.filter(source="user")
        self.assertEqual(sorted(users.values_list("key", flat=True)), ["user-1", "user-10", "user-11"])  # 12 disabled
        self.assertEqual(users.get(key="user-10").member.name, "Member 003")
        self.assertIsNone(users.get(key="user-1").member)  # the IX's own customer has no member
        self.assertEqual(users.get(key="user-10").phone, "+49 000 100010")

        # a public run cannot see role addresses: they stay; the setting roles deletes the user contacts
        sync(self.instance, contacts="roles", level="public", details=False)
        self.assertEqual(contacts.filter(source="export", status="active").count(), 23)
        self.assertFalse(contacts.filter(source="user").exists())
        sync(self.instance, contacts="none")
        self.assertFalse(contacts.exists())

    def test_anonymized_users(self):
        sync(self.instance, contacts="all", real_users=True)
        users = MemberContact.objects.filter(instance=self.instance, source="user")
        self.assertEqual(users.count(), 30)
        self.assertEqual(users.filter(member__isnull=False).count(), 29)  # one user of the IX's own customer
        self.assertEqual(users.filter(member__name="Member 002").count(), 8)
        self.assertFalse(users.filter(name="").exists())
        # 13 users share the e-mail of a member's role address: one NetBox contact can serve both
        role_emails = set(MemberContact.objects.filter(source="export").values_list("email", flat=True))
        self.assertEqual(users.filter(email__in=role_emails).count(), 13)

    def test_users_without_superuser_data_stay(self):
        sync(self.instance, contacts="all")
        result = sync(self.instance, contacts="all", level="user", details=False)
        self.assertEqual(MemberContact.objects.filter(source="user", status="active").count(), 3)
        self.assertTrue(any("superuser" in w for w in result.warnings))


class SuperuserJobTestCase(ContactsOff, TestCase):
    contacts = "all"

    @classmethod
    def setUpTestData(cls):
        cls.instance = IXPManagerInstance.objects.create(
            name="ExampleIX", base_url="https://ixpm.example.net", sync_enabled=False
        )

    def run_job(self, client, **kwargs):
        job = Job.objects.create(object=self.instance, name="test", job_id=uuid.uuid4(), status="running")
        with mock.patch.object(IXPManagerInstance, "get_client", return_value=client):
            SyncJob(job).run(**kwargs)
        return job

    def test_job_reads_the_superuser_data(self):
        client = FixtureClient()
        job = self.run_job(client)
        self.assertTrue(client.users_read)
        self.assertEqual(job.data["counts"]["switchport"]["created"], 104)
        self.assertEqual(job.data["counts"]["membercontact"]["created"], 23 + 3)
        self.assertEqual(len([w for w in job.data["warnings"] if "ports not read" in w]), 2)
        self.assertNotIn("SYNTHETIC", json.dumps(job.data))

    def test_users_only_with_the_setting_all(self):
        self.contacts = "roles"
        client = FixtureClient()
        job = self.run_job(client, dry_run=True)
        self.assertFalse(client.users_read)
        self.assertEqual(job.data["counts"]["membercontact"]["created"], 23)
        self.assertFalse(MemberContact.objects.exists())  # dry run


class SuperuserMappingTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create(username="admin", is_superuser=True)
        cls.instance = IXPManagerInstance.objects.create(
            name="ExampleIX", base_url="https://ixpm.example.net", sync_enabled=False
        )
        sync(cls.instance, contacts="all")
        manufacturer = Manufacturer.objects.create(name="Juniper", slug="juniper")
        cls.qfx = DeviceType.objects.create(manufacturer=manufacturer, model="QFX5200-32C", slug="qfx5200-32c")
        cls.role = DeviceRole.objects.create(name="Core", slug="core", color="ff0000")
        cls.site = Site.objects.create(name="Datacenter 1", slug="dc1")
        cls.core = Device.objects.create(name="CORE100-03-DC1", site=cls.site, device_type=cls.qfx, role=cls.role)
        cls.sw = Switch.objects.get(name="sw100-01.dc1")
        cls.port = SwitchPort.objects.get(port_id=120)  # Member 012, 40G

    def setUp(self):
        self.client.force_login(self.user)
        patcher = mock.patch("netbox_ixpmanager.models.get_plugin_config", side_effect=plugin_config)
        patcher.start()
        self.addCleanup(patcher.stop)

    def interface(self, name, description="", type="100gbase-x-qsfp28", device=None):
        return Interface.objects.create(device=device or self.core, name=name, description=description, type=type)

    def test_switch_suggestions_by_management_ip_and_hostname(self):
        dc3 = Switch.objects.get(name="sw10-01.dc3")
        other = Device.objects.create(name="CORE10-01-DC3", site=self.site, device_type=self.qfx, role=self.role)
        mgmt = self.interface("em0", device=other)
        IPAddress.objects.create(address="203.0.113.1/24", assigned_object=mgmt)
        self.assertEqual(targets(dc3, "device"), [(other, "same management IP")])
        iface = self.interface("em0")
        ip = IPAddress.objects.create(address="192.0.2.9/24", dns_name="sw100-01.dc1.ixp.example.net",
                                      assigned_object=iface)
        self.core.primary_ip4 = ip
        self.core.save()
        self.assertEqual(targets(self.sw, "device"), [(self.core, "same hostname")])

    def test_port_suggestions_need_the_device_and_name_the_member(self):
        named = self.interface("et-0/0/6", "ExampleIX: Member 012 (AS4200000012)", "40gbase-x-qsfpp")
        wrong_speed = self.interface("et-0/0/9", "Member 012 spare", "100gbase-x-qsfp28")
        self.interface("et-0/0/7", "Member 0120")  # another member, not a word match
        self.assertEqual(targets(self.port, "interface"), [])  # the switch has no device yet
        self.sw.device = self.core
        self.sw.save()
        self.port.refresh_from_db()
        self.assertEqual(targets(self.port, "interface"), [
            (named, "description names the member, same speed"), (wrong_speed, "description names the member"),
        ])
        by_name = self.interface("sw100-01.dc1.port6")
        self.assertEqual(targets(self.port, "interface")[0], (by_name, "same name"))
        # an interface mapped to another port is no longer offered
        other = SwitchPort.objects.get(port_id=121)
        other.interface = named
        other.save()
        self.assertNotIn(named, [t for t, _ in targets(self.port, "interface")])

    def test_helpers(self):
        member = Member.objects.get(name="Member 012")
        self.assertTrue(names_member("ExampleIX Member 012 GmbH", member))
        self.assertTrue(names_member("peering as4200000012", member))
        self.assertFalse(names_member("Member 0120", member))
        self.assertEqual(interface_speed(Interface(type="10gbase-x-sfpp")), 10_000_000)
        self.assertEqual(interface_speed(Interface(type="1000base-t")), 1_000_000)
        self.assertEqual(interface_speed(Interface(type="virtual", speed=25000000)), 25_000_000)
        self.assertIsNone(interface_speed(Interface(type="virtual")))

    def test_contact_suggestions_and_creation(self):
        existing = Contact.objects.create(name="Peering Member 001", email="CONTACT-001@example.net")
        role_address = MemberContact.objects.get(key=f"export-{Member.objects.get(asn=4200000001).pk}")
        bernd = MemberContact.objects.get(key="user-11")
        self.assertEqual(targets(role_address, "contact"), [(existing, "same e-mail")])
        self.assertEqual(targets(bernd, "contact"), [(existing, "same e-mail")])
        anna = MemberContact.objects.get(key="user-10")
        self.assertEqual(open_plans(anna, self.user), [])  # option off
        role = ContactRole.objects.create(name="NOC", slug="noc")
        self.instance.create_contacts = True
        with self.assertRaises(ValidationError):
            self.instance.full_clean()
        self.instance.contact_role = role
        self.instance.full_clean()
        self.instance.save()
        anna.member.tenant = Tenant.objects.create(name="Member 003", slug="member-003")
        anna.member.save()
        anna.refresh_from_db()
        self.assertEqual(open_plans(role_address, self.user), [])  # an existing contact is a suggestion instead
        url = reverse(f"{P}:membercontact_map_create")
        page = self.client.post(url, {"pk": [anna.pk]})
        self.assertContains(page, "Contact Anna Example (anna@member003.example; assigned to Member 003 as NOC)")
        self.client.post(url, {"pk": [anna.pk], "create": [f"{anna.pk}:contact"], "_apply": "1"})
        anna.refresh_from_db()
        self.assertEqual((anna.contact.email, anna.contact.phone), ("anna@member003.example", "+49 000 100010"))
        self.assertTrue(ContactAssignment.objects.filter(contact=anna.contact, role=role,
                                                         object_id=anna.member.tenant.pk).exists())

    def test_accept_port_suggestion_and_pages(self):
        self.sw.device = self.core
        self.sw.save()
        named = self.interface("et-0/0/6", "Member 012", "40gbase-x-qsfpp")
        url = reverse(f"{P}:switchport_map_accept")
        self.client.post(url, {"pk": [self.port.pk], f"map-{self.port.pk}-interface": named.pk, "_apply": "1"})
        self.port.refresh_from_db()
        self.assertEqual(self.port.interface, named)
        for name in ("switchport_list", "membercontact_list"):
            self.assertEqual(self.client.get(reverse(f"{P}:{name}")).status_code, 200, name)
        contact = MemberContact.objects.get(key="user-10")
        for obj in (self.port, contact, self.sw, contact.member, self.instance):
            self.assertEqual(self.client.get(obj.get_absolute_url()).status_code, 200, obj)
        self.assertContains(self.client.get(named.get_absolute_url()), self.port.name)  # panel on the interface
        tab = self.client.get(reverse(f"{P}:ixpmanagerinstance_mappings", kwargs={"pk": self.instance.pk}))
        self.assertContains(tab, "in_use=true&amp;interface_mapped=false&amp;switch_mapping_ignored=false")
        edit = self.client.get(reverse(f"{P}:switchport_edit", kwargs={"pk": self.port.pk}))
        self.assertContains(edit, f"&quot;queryParam&quot;:&quot;device_id&quot;,&quot;queryValue&quot;:[{self.core.pk}]")

    def test_api(self):
        self.sw.device = self.core
        self.sw.save()
        named = self.interface("et-0/0/6", "Member 012")
        url = f"/api/plugins/ixpmanager/switch-ports/{self.port.pk}/"
        resp = self.client.patch(url, {"interface": named.pk, "name": "x"}, content_type="application/json")
        self.assertEqual(resp.status_code, 200)
        self.port.refresh_from_db()
        self.assertEqual((self.port.interface, self.port.name), (named, "sw100-01.dc1.port6"))
        resp = self.client.get("/api/plugins/ixpmanager/contacts/", {"source": "user"})
        self.assertEqual(resp.json()["count"], 3)
        self.assertNotIn("password", resp.content.decode())
