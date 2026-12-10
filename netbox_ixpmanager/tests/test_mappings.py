"""Mappers: suggestions, two-step confirmation, creation behind the instance options, tags, API and panels."""

import copy
from unittest import mock

from circuits.models import Circuit, CircuitTermination, CircuitType, Provider
from core.models import ObjectType
from dcim.models import Device, DeviceRole, DeviceType, Manufacturer, Site
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from extras.models import CustomField, Tag
from ipam.models import ASN, RIR, VLAN, IPAddress, Prefix
from tenancy.models import Tenant, TenantGroup

from netbox_ixpmanager.mappings import company_key, open_plans, open_suggestions
from netbox_ixpmanager.models import (
    IXPManagerInstance,
    Member,
    MemberConnection,
    MemberTypeMapping,
    PeeringLAN,
    Switch,
    TagMapping,
)
from netbox_ixpmanager.sync import Synchronizer

from .test_sync import RAW, export

P = "plugins:netbox_ixpmanager"
SETTINGS = {
    "site_peeringdb_field": "PeeringDB_Facility", "api_key_dir": "/nonexistent", "http_timeout": 5, "contacts": "none",
    "api_key_urls": {},
}


def plugin_config(_plugin, name):
    return SETTINGS[name]


def targets(obj, field, user=None):
    return [(s.target, str(s.reason)) for mf, found in open_suggestions(obj, user) if mf.name == field for s in found]


class MappingTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create(username="admin", is_superuser=True)
        cls.instance = IXPManagerInstance.objects.create(
            name="ExampleIX", base_url="https://ixpm.example.net", sync_enabled=False
        )
        Synchronizer(cls.instance, export()).run()
        manufacturer = Manufacturer.objects.create(name="Juniper", slug="juniper")
        cls.qfx = DeviceType.objects.create(manufacturer=manufacturer, model="QFX5200-32C", slug="qfx5200-32c")
        cls.role = DeviceRole.objects.create(name="Core", slug="core", color="ff0000")
        field = CustomField.objects.create(name="PeeringDB_Facility", type="url")
        field.object_types.set([ObjectType.objects.get_for_model(Site)])
        cls.dc1 = Site.objects.create(
            name="Datacenter 1", slug="dc1", custom_field_data={"PeeringDB_Facility": "https://www.peeringdb.com/fac/101"}
        )
        cls.member1 = Member.objects.get(instance=cls.instance, asn=4200000001)
        cls.member2 = Member.objects.get(instance=cls.instance, asn=4200000002)
        cls.rir = RIR.objects.create(name="RIPE", slug="ripe")

    def setUp(self):
        self.client.force_login(self.user)
        patcher = mock.patch("netbox_ixpmanager.models.get_plugin_config", side_effect=plugin_config)
        patcher.start()
        self.addCleanup(patcher.stop)

    def device(self, name, site=None, device_type=None):
        return Device.objects.create(
            name=name, site=site or self.dc1, device_type=device_type or self.qfx, role=self.role
        )

    # suggestions

    def test_switch_suggestions_by_name_and_by_model_at_the_facility_site(self):
        ex = DeviceType.objects.create(manufacturer=self.qfx.manufacturer, model="EX4550-32F", slug="ex4550")
        by_name = self.device("sw10-01.dc1", device_type=ex)
        core = self.device("CORE100-03-DC1")
        sw10 = Switch.objects.get(name="sw10-01.dc1")
        sw100 = Switch.objects.get(name="sw100-01.dc1")
        self.assertEqual(sw100.site, self.dc1)
        self.assertEqual(targets(sw10, "device"), [(by_name, "same name")])
        self.assertEqual(targets(sw100, "device"), [(core, "same model at the site of the PeeringDB facility")])
        # a device mapped to another switch is no longer offered; an ignored switch gets nothing
        sw10.device = core
        sw10.save()
        self.assertEqual(targets(sw100, "device"), [])
        sw10.device, sw10.mapping_ignored = None, True
        sw10.save()
        self.assertEqual(targets(sw10, "device"), [])

    def test_member_suggestions(self):
        owner = Tenant.objects.create(name="Owner", slug="owner")
        same = Tenant.objects.create(name="Member 002", slug="member-002")
        similar = Tenant.objects.create(name="Member 002 GmbH", slug="member-002-gmbh")
        asn = ASN.objects.create(asn=4200000002, rir=self.rir, tenant=owner)
        self.assertEqual(company_key("Member 002 GmbH & Co. KG"), "member 002")
        self.assertEqual(targets(self.member2, "tenant"), [
            (owner, "tenant of the ASN object"), (same, "same name"), (similar, "similar name"),
        ])
        self.assertEqual(targets(self.member2, "netbox_asn"), [(asn, "same number")])
        self.assertEqual(targets(self.member1, "tenant"), [])

    def test_lan_and_connection_suggestions(self):
        lan = PeeringLAN.objects.get()
        vlan = VLAN.objects.create(vid=600, name="Peering")
        prefix = Prefix.objects.create(prefix="198.18.0.0/26", vlan=vlan)
        self.assertEqual(targets(lan, "ipv4_netbox_prefix"), [(prefix, "same prefix")])
        self.assertEqual(targets(lan, "netbox_vlan"), [])  # VID unknown (no superuser key): only through a prefix
        other = VLAN.objects.create(vid=600, name="Peering elsewhere")
        lan.vid = 600
        lan.save()
        self.assertEqual(targets(lan, "netbox_vlan"), [(vlan, "same VID"), (other, "same VID")])
        lan.ipv4_netbox_prefix = prefix
        lan.save()
        self.assertEqual(targets(lan, "netbox_vlan"), [(vlan, "VLAN of the mapped prefix"), (other, "same VID")])
        address = IPAddress.objects.create(address="198.18.0.13/26")
        conn = MemberConnection.objects.get(member=self.member1)
        self.assertEqual(targets(conn, "ipv4_netbox_address"), [(address, "same address")])

    def test_circuit_suggestion_needs_provider_and_member_tenant(self):
        provider = Provider.objects.create(name="ExampleIX", slug="exampleix")
        ctype = CircuitType.objects.create(name="IXP Peering Network", slug="ixp")
        tenant = Tenant.objects.create(name="T1", slug="t1")
        circuit = Circuit.objects.create(cid="X1", provider=provider, type=ctype, tenant=tenant)
        conn = MemberConnection.objects.get(member=self.member1)
        self.assertEqual(targets(conn, "circuit"), [])
        self.instance.circuit_provider, self.instance.circuit_type = provider, ctype
        self.instance.save()
        self.member1.tenant = tenant
        self.member1.save()
        conn.refresh_from_db()
        self.assertEqual(targets(conn, "circuit"), [(circuit, "provider and tenant of the member")])

    # the sync and deleted targets

    def test_sync_never_sets_or_clears_mappings_and_a_deleted_target_clears_one(self):
        tenant = Tenant.objects.create(name="Member 002", slug="member-002")  # an exact match is not mapped
        other = Tenant.objects.create(name="Other", slug="other")
        self.member1.tenant = other
        self.member1.save()
        Synchronizer(self.instance, export()).run()
        self.member1.refresh_from_db()
        self.member2.refresh_from_db()
        self.assertEqual((self.member1.tenant, self.member2.tenant), (other, None))
        other.delete()
        self.member1.refresh_from_db()
        self.assertIsNone(self.member1.tenant)
        self.assertTrue(tenant.pk)

    # two-step confirmation

    def test_accept_shows_first_and_maps_only_what_is_confirmed(self):
        tenant = Tenant.objects.create(name="Member 002", slug="member-002")
        stranger = Tenant.objects.create(name="Stranger", slug="stranger")
        url = reverse(f"{P}:member_map_accept")
        response = self.client.post(url, {"pk": [self.member1.pk, self.member2.pk], "_accept": ""})
        self.assertContains(response, f'name="map-{self.member2.pk}-tenant"')
        self.member2.refresh_from_db()
        self.assertIsNone(self.member2.tenant)
        # a target that is not a suggestion is refused
        self.client.post(url, {f"map-{self.member2.pk}-tenant": stranger.pk, "_apply": ""})
        self.member2.refresh_from_db()
        self.assertIsNone(self.member2.tenant)
        self.client.post(url, {f"map-{self.member2.pk}-tenant": tenant.pk, "_apply": ""})
        self.member2.refresh_from_db()
        self.assertEqual(self.member2.tenant, tenant)

    def test_create_needs_the_option_and_applies_groups_tags_and_order(self):
        url = reverse(f"{P}:member_map_create")
        response = self.client.post(url, {"pk": [self.member2.pk], "_create": ""})
        self.assertContains(response, "Nothing to create")
        group = TenantGroup.objects.create(name="IX members", slug="ix-members")
        MemberTypeMapping.objects.create(instance=self.instance, member_type="peering", tenant_group=group)
        tagged = next(m for m in RAW["member_list"] if "iptransitservice" in (m["ixp_manager"].get("tags") or {}))
        member = Member.objects.get(instance=self.instance, asn=tagged["asnum"], name=tagged["name"])
        tag = Tag.objects.create(name="transit", slug="transit")
        TagMapping.objects.create(instance=self.instance, ixpm_tag="iptransitservice", tag=tag)
        self.instance.create_tenants = self.instance.create_asns = True
        self.instance.asn_rir = self.rir
        self.instance.save()
        response = self.client.post(url, {"pk": [member.pk], "_create": ""})
        self.assertContains(response, f'value="{member.pk}:tenant"')
        self.assertContains(response, f'value="{member.pk}:netbox_asn"')
        self.assertFalse(Tenant.objects.filter(name=member.name).exists())
        self.client.post(url, {"create": [f"{member.pk}:tenant", f"{member.pk}:netbox_asn"], "_apply": ""})
        member.refresh_from_db()
        self.assertEqual(member.tenant.name, member.name)
        self.assertEqual(member.tenant.group, group if member.member_type == "peering" else None)
        self.assertEqual(list(member.tenant.tags.all()), [tag])
        self.assertEqual((member.netbox_asn.asn, member.netbox_asn.rir, member.netbox_asn.tenant),
                         (member.asn, self.rir, member.tenant))

    def test_create_ip_addresses_and_circuits(self):
        provider = Provider.objects.create(name="ExampleIX", slug="exampleix")
        ctype = CircuitType.objects.create(name="IXP Peering Network", slug="ixp")
        self.instance.create_ip_addresses = self.instance.create_circuits = True
        self.instance.circuit_provider, self.instance.circuit_type = provider, ctype
        self.instance.save()
        dc4 = Site.objects.create(name="Datacenter 4", slug="dc4")
        Switch.objects.filter(name="v-sw01.dc4").update(device=self.device("vsw", site=dc4))
        conn = MemberConnection.objects.filter(member=self.member1).get()  # one 10G port on v-sw01.dc4
        plans = {mf.name for mf, _plan in open_plans(conn, self.user)}
        self.assertEqual(plans, {"ipv4_netbox_address", "ipv6_netbox_address", "circuit"})
        url = reverse(f"{P}:memberconnection_map_create")
        self.client.post(url, {"create": [f"{conn.pk}:ipv4_netbox_address", f"{conn.pk}:circuit"], "_apply": ""})
        conn.refresh_from_db()
        self.assertEqual(str(conn.ipv4_netbox_address.address), "198.18.0.13/26")
        self.assertIsNone(conn.ipv6_netbox_address)  # not ticked
        self.assertEqual((conn.circuit.provider, conn.circuit.type, conn.circuit.commit_rate), (provider, ctype, 10000000))
        termination = CircuitTermination.objects.get(circuit=conn.circuit)
        self.assertEqual((termination.term_side, termination.termination), ("A", dc4))

    def test_no_plans_without_the_add_permission(self):
        self.instance.create_tenants = True
        self.instance.save()
        nobody = get_user_model().objects.create(username="viewer")
        self.assertEqual(open_plans(self.member2, nobody), [])
        self.assertEqual([mf.name for mf, _plan in open_plans(self.member2, self.user)], ["tenant"])

    def test_instance_options_need_their_objects(self):
        self.instance.create_circuits = True
        with self.assertRaises(ValidationError):
            self.instance.full_clean()
        self.instance.create_circuits, self.instance.create_asns = False, True
        with self.assertRaises(ValidationError):
            self.instance.full_clean()

    # tags from the tag mappings

    def test_sync_applies_mapped_tags_and_keeps_others(self):
        tag = Tag.objects.create(name="transit", slug="transit")
        own = Tag.objects.create(name="own", slug="own")
        TagMapping.objects.create(instance=self.instance, ixpm_tag="iptransitservice", tag=tag)
        Synchronizer(self.instance, export()).run()
        tagged = Member.objects.filter(tags=tag)
        self.assertEqual(tagged.count(), 1)
        member = tagged.get()
        member.tags.add(own)
        raw = copy.deepcopy(RAW)
        for m in raw["member_list"]:
            if m["asnum"] == member.asn:
                m["ixp_manager"]["tags"] = []
        result = Synchronizer(self.instance, export(raw)).run()
        self.assertEqual(result.counts["member"]["tagged"], 1)
        self.assertEqual(list(member.tags.all()), [own])

    # forms, pages, API

    def test_edit_bulk_edit_tab_panel_and_api(self):
        tenant = Tenant.objects.create(name="T1", slug="t1")
        response = self.client.post(reverse(f"{P}:member_edit", kwargs={"pk": self.member1.pk}), {"tenant": tenant.pk})
        self.assertEqual(response.status_code, 302)
        self.member1.refresh_from_db()
        self.assertEqual(self.member1.tenant, tenant)
        self.assertContains(self.client.get(tenant.get_absolute_url()), self.member1.name)
        self.client.post(reverse(f"{P}:member_bulk_edit"), {
            "pk": [self.member1.pk], "_nullify": ["tenant"], "_apply": "",
        })
        self.member1.refresh_from_db()
        self.assertIsNone(self.member1.tenant)
        response = self.client.patch(
            f"/api/plugins/ixpmanager/members/{self.member1.pk}/", {"tenant": tenant.pk}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 200, response.content[:300])
        self.member1.refresh_from_db()
        self.assertEqual(self.member1.tenant, tenant)
        response = self.client.get(reverse(f"{P}:ixpmanagerinstance_mappings", kwargs={"pk": self.instance.pk}))
        self.assertContains(response, "tenant_mapped=false")
        for name in ("switch", "peeringlan", "member", "memberconnection"):
            obj = {"switch": Switch, "peeringlan": PeeringLAN, "member": Member, "memberconnection": MemberConnection}[name]
            first = obj.objects.first()
            self.assertEqual(self.client.get(reverse(f"{P}:{name}_edit", kwargs={"pk": first.pk})).status_code, 200)
            self.assertEqual(self.client.get(first.get_absolute_url()).status_code, 200)
        for name in ("tagmapping", "membertypemapping"):
            self.assertEqual(self.client.get(reverse(f"{P}:{name}_list")).status_code, 200)
            self.assertEqual(self.client.get(reverse(f"{P}:{name}_add")).status_code, 200)
