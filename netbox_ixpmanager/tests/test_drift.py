"""Drift findings: the checks, the life of a finding, the job, views, REST and the panel on objects."""

import uuid
from unittest import mock, skipUnless

from circuits.models import Circuit, CircuitType, Provider
from core.models import Job, ObjectChange
from dcim.models import Device, DeviceRole, DeviceType, Interface, Manufacturer, Site
from django.apps import apps
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from ipam.models import ASN, RIR, VLAN, IPAddress, Prefix
from utilities.request import NetBoxFakeRequest, apply_request_processors

from netbox_ixpmanager import drift
from netbox_ixpmanager.jobs import SyncJob
from netbox_ixpmanager.models import (
    DriftFinding,
    IXPManagerInstance,
    MemberConnection,
    PeeringLAN,
    Switch,
    SwitchPort,
)

from .test_superuser import FixtureClient, sync
from .test_sync import ContactsOff

P = "plugins:netbox_ixpmanager"


def kinds(instance, status=None):
    qs = DriftFinding.objects.filter(instance=instance)
    if status:
        qs = qs.filter(status=status)
    return sorted((f.kind, f.object_repr, f.severity) for f in qs)


def of_kind(instance, kind):
    return DriftFinding.objects.filter(instance=instance, kind=kind).exclude(status="resolved")


def free_address(lan):
    """A host address of the peering LAN that no connection has."""
    used = {str(a) for a in MemberConnection.objects.values_list("ipv4_address", flat=True) if a}
    return next(str(a) for a in lan.ipv4_prefix.iter_hosts() if str(a) not in used)


def a_device(name="r1.dc1"):
    manufacturer, _ = Manufacturer.objects.get_or_create(name="Juniper", slug="juniper")
    mx, _ = DeviceType.objects.get_or_create(manufacturer=manufacturer, model="MX240", slug="mx240")
    role, _ = DeviceRole.objects.get_or_create(name="Router", slug="router", color="00ff00")
    site, _ = Site.objects.get_or_create(name="Datacenter 1", slug="dc1")
    return Device.objects.create(name=name, site=site, device_type=mx, role=role)


class DriftCheckTestCase(ContactsOff, TestCase):
    contacts = "none"

    @classmethod
    def setUpTestData(cls):
        cls.instance = IXPManagerInstance.objects.create(
            name="ExampleIX", base_url="https://ixpm.example.net", sync_enabled=False
        )
        sync(cls.instance)
        manufacturer = Manufacturer.objects.create(name="Juniper", slug="juniper")
        qfx = DeviceType.objects.create(manufacturer=manufacturer, model="QFX5200-32C", slug="qfx5200-32c")
        role = DeviceRole.objects.create(name="Core", slug="core", color="ff0000")
        site = Site.objects.create(name="Datacenter 1", slug="dc1")
        cls.core = Device.objects.create(name="CORE100-03-DC1", site=site, device_type=qfx, role=role)
        cls.other = Device.objects.create(name="CORE100-01-DC1", site=site, device_type=qfx, role=role)
        cls.lan = PeeringLAN.objects.get()

    def test_switches_without_device(self):
        drift.run(self.instance, "superuser")
        found = of_kind(self.instance, "switch_not_mapped")
        self.assertEqual(found.count(), 11)
        with_members = Switch.objects.filter(connections__status="active").distinct().count()
        self.assertEqual(found.filter(severity="high").count(), with_members)
        self.assertEqual(found.filter(severity="low").count(), 11 - with_members)
        # mapped or ignored on purpose (a vSwitch): resolved, the ignored one becomes info
        sw = Switch.objects.get(name="sw100-01.dc1")
        sw.device = self.core
        sw.save()
        Switch.objects.filter(name="v-sw01.dc1").update(mapping_ignored=True)
        counts = drift.run(self.instance, "superuser")
        self.assertEqual(counts["resolved"], 2)
        self.assertEqual(of_kind(self.instance, "switch_not_mapped").count(), 9)
        self.assertEqual([f.object_repr for f in of_kind(self.instance, "switch_not_mapped_on_purpose")],
                         ["v-sw01.dc1"])

    def test_ports(self):
        sw = Switch.objects.get(name="sw100-01.dc1")
        sw.device = self.core
        sw.save()
        port = SwitchPort.objects.get(switch=sw, port_id=120)
        speed = port.connection.port_speed
        iface = Interface.objects.create(device=self.core, name="et-0/0/1", type="virtual", speed=speed * 10,
                                         enabled=False)
        port.interface = iface
        port.save()
        drift.run(self.instance, "superuser")
        found = {f.kind: f for f in DriftFinding.objects.filter(object_id=port.pk, object_type__model="switchport")}
        self.assertEqual(set(found), {"interface_disabled", "interface_not_cabled", "speed_mismatch"})
        self.assertEqual(found["interface_disabled"].severity, "high")
        self.assertIn("CORE100-03-DC1 et-0/0/1", found["interface_not_cabled"].message)

        iface.enabled, iface.mark_connected, iface.speed = True, True, speed
        iface.save()
        drift.run(self.instance, "superuser")
        self.assertFalse(DriftFinding.objects.filter(object_id=port.pk, object_type__model="switchport")
                         .exclude(status="resolved").exists())

        # mapped to an interface of another device (e.g. the switch was mapped again)
        port.interface = Interface.objects.create(device=self.other, name="et-0/0/1", type="virtual",
                                                  mark_connected=True, speed=speed)
        port.save()
        drift.run(self.instance, "superuser")
        self.assertEqual([f.severity for f in of_kind(self.instance, "interface_other_device")], ["high"])

    def test_peering_lan(self):
        v4 = Prefix.objects.create(prefix=str(self.lan.ipv4_prefix))
        known = MemberConnection.objects.filter(peering_lan=self.lan, ipv4_address__isnull=False).first()
        net = self.lan.ipv4_prefix
        free = next(str(a) for a in net.iter_hosts() if not MemberConnection.objects.filter(ipv4_address=str(a)).exists())
        IPAddress.objects.create(address=f"{known.ipv4_address}/{net.prefixlen}")  # IXP Manager knows it
        stranger = IPAddress.objects.create(address=f"{free}/{net.prefixlen}")
        outside = IPAddress.objects.create(address=f"10.9.9.9/{net.prefixlen}")  # outside the LAN
        self.lan.ipv4_netbox_prefix = v4
        self.lan.netbox_vlan = VLAN.objects.create(vid=601, name="wrong")
        self.lan.vid = 600
        self.lan.save()
        drift.run(self.instance, "superuser")
        self.assertEqual([f.object_id for f in of_kind(self.instance, "address_not_in_ixpm")], [stranger.pk])
        self.assertEqual([f.severity for f in of_kind(self.instance, "vid_mismatch")], ["high"])
        self.assertFalse(of_kind(self.instance, "prefix_mismatch").exists())

        self.lan.ipv4_netbox_prefix = Prefix.objects.create(prefix="10.9.9.0/24")
        self.lan.netbox_vlan = VLAN.objects.create(vid=600, name="right")
        self.lan.save()
        counts = drift.run(self.instance, "superuser")
        self.assertIn(str(net), of_kind(self.instance, "prefix_mismatch").get().message)
        self.assertFalse(of_kind(self.instance, "vid_mismatch").exists())
        self.assertEqual(counts["resolved"], 2)  # the VID, and the stranger: outside the prefix mapped now
        self.assertEqual([f.object_id for f in of_kind(self.instance, "address_not_in_ixpm")], [outside.pk])

    def test_connections(self):
        conn = MemberConnection.objects.filter(ipv4_address__isnull=False, speed__isnull=False).first()
        conn.ipv4_netbox_address = IPAddress.objects.create(address="10.1.1.1/24")
        provider = Provider.objects.create(name="ExampleIX", slug="exampleix")
        ctype = CircuitType.objects.create(name="IX port", slug="ix-port")
        conn.circuit = Circuit.objects.create(cid="X1", provider=provider, type=ctype, commit_rate=conn.speed * 2)
        conn.save()
        drift.run(self.instance, "superuser")
        self.assertIn(f"IXP Manager {conn.ipv4_address}, NetBox 10.1.1.1/24",
                      of_kind(self.instance, "address_mismatch").get().message)
        self.assertEqual(of_kind(self.instance, "circuit_speed_mismatch").get().object_id, conn.pk)

    def test_macs(self):
        from dcim.models import MACAddress

        conn = next(c for c in MemberConnection.objects.filter(ipv4_address__isnull=False) if len(c.mac_addresses) == 1)
        mac = conn.mac_addresses[0]
        lag = Interface.objects.create(device=self.core, name="ae0", type="lag")
        unit = Interface.objects.create(device=self.core, name="ae0.600", type="virtual", parent=lag)
        conn.ipv4_netbox_address = IPAddress.objects.create(
            address=f"{conn.ipv4_address}/{self.lan.ipv4_prefix.prefixlen}", assigned_object=unit
        )
        conn.save()
        drift.run(self.instance, "superuser")
        self.assertFalse(of_kind(self.instance, "mac_mismatch").exists())  # no MAC in NetBox there: not tracked
        MACAddress.objects.create(mac_address="02:00:00:ff:ff:01", assigned_object=lag)  # the parent counts too
        drift.run(self.instance, "superuser")
        finding = of_kind(self.instance, "mac_mismatch").get()
        self.assertEqual(finding.object_id, conn.pk)
        self.assertIn(f"IXP Manager {mac} not on CORE100-03-DC1 ae0.600 (NetBox: 02:00:00:ff:ff:01)", finding.message)
        MACAddress.objects.create(mac_address=mac.upper(), assigned_object=unit)
        drift.run(self.instance, "superuser")
        self.assertFalse(of_kind(self.instance, "mac_mismatch").exists())

    def test_removed_but_mapped_and_access_level(self):
        sw = Switch.objects.get(name="sw100-01.dc1")
        Switch.objects.filter(pk=sw.pk).update(device=self.core, status="removed")
        drift.run(self.instance, "user")
        removed = of_kind(self.instance, "removed_but_mapped").get()
        self.assertEqual((removed.severity, removed.object_id), ("low", sw.pk))
        self.assertIn("CORE100-03-DC1", removed.message)
        self.assertEqual(of_kind(self.instance, "access_limited").get().severity, "info")
        drift.run(self.instance, "superuser")
        self.assertFalse(of_kind(self.instance, "access_limited").exists())


@skipUnless(apps.is_installed("netbox_dns"), "needs netbox-dns")
class ReverseDnsDriftTestCase(ContactsOff, TestCase):
    contacts = "none"

    @classmethod
    def setUpTestData(cls):
        cls.instance = IXPManagerInstance.objects.create(
            name="ExampleIX", base_url="https://ixpm.example.net", sync_enabled=False
        )
        sync(cls.instance)
        cls.lan = PeeringLAN.objects.get()

    def zone(self, view, first_label=None, name=None):
        from netbox_dns.models import NameServer, Zone

        ns, _ = NameServer.objects.get_or_create(name="ns1.example.net")
        if name is None:
            name = ".".join(reversed(str(self.lan.ipv4_prefix.network).split(".")[:3])) + ".in-addr.arpa"
            if first_label:  # a classless zone (RFC 2317) for the /26
                name = f"{first_label}.{name}"
        return Zone.objects.create(name=name, view=view, soa_mname=ns, soa_rname="hostmaster.example.net")

    def conns(self):
        return MemberConnection.objects.filter(ipv4_address__isnull=False).exclude(ipv4_hostname="").order_by("pk")

    def test_ptr_records(self):
        from netbox_dns.models import Record, View

        self.assertTrue(self.lan.hostnames_read)
        right, wrong, missing, nameless = self.conns()[:4]
        zone = self.zone(View.get_default_view())

        def ptr(addr, value, zone=zone):
            return Record.objects.create(zone=zone, name=str(addr).split(".")[-1], type="PTR", value=value)

        ptr(right.ipv4_address, right.ipv4_hostname.upper() + ".")  # case and the final dot do not matter
        ptr(wrong.ipv4_address, "old-name.example.net")
        MemberConnection.objects.filter(pk=nameless.pk).update(ipv4_hostname="")
        ptr(nameless.ipv4_address, "nameless.example.net")
        stranger = ptr(free_address(self.lan), "stranger.example.net")
        drift.run(self.instance, "superuser")
        mismatch = {f.object_id: f.message for f in of_kind(self.instance, "ptr_mismatch")}
        self.assertNotIn(right.pk, mismatch)
        self.assertNotIn(nameless.pk, mismatch)
        self.assertEqual(mismatch[wrong.pk], f"{wrong.ipv4_address}: PTR old-name.example.net, IXP Manager {wrong.ipv4_hostname}")
        self.assertEqual(mismatch[missing.pk], f"{missing.ipv4_address}: no PTR record, IXP Manager {missing.ipv4_hostname}")
        # IPv6: NetBox has no reverse zone for that prefix, so nothing is compared there
        self.assertFalse(any(":" in m.split(": ")[0] for m in mismatch.values()))
        self.assertEqual(len(mismatch), self.conns().count() - 1)  # all but right (nameless has no hostname now)
        unknown = {f.object_id: f.message for f in of_kind(self.instance, "ptr_not_in_ixpm")}
        self.assertEqual(len(unknown), 2)
        self.assertIn("no connection has this address", unknown[stranger.pk])
        self.assertTrue(any("has no hostname" in m for m in unknown.values()))

        # a second view with the same reverse zone: compared once NetBox holds a PTR of the LAN there
        extern = self.zone(View.objects.create(name="extern"))
        drift.run(self.instance, "superuser")
        self.assertNotIn("extern", of_kind(self.instance, "ptr_mismatch").get(object_id=wrong.pk).message)
        ptr(wrong.ipv4_address, wrong.ipv4_hostname, zone=extern)
        drift.run(self.instance, "superuser")
        self.assertEqual(of_kind(self.instance, "ptr_mismatch").get(object_id=right.pk).message,
                         f"{right.ipv4_address}: no PTR record (view extern), IXP Manager {right.ipv4_hostname}")

        # hostnames never read (no superuser run): no reverse DNS findings
        PeeringLAN.objects.update(hostnames_read=False)
        drift.run(self.instance, "user")
        self.assertFalse(DriftFinding.objects.filter(kind__startswith="ptr_").exclude(status="resolved").exists())


    def test_classless_zone_and_ipv6_without_records(self):
        """A common setup: the /26 in a classless zone named 0-63.x.y.z (netbox-dns derives no address there),
        and a large IPv6 reverse zone that covers the LAN without holding any of its PTR records."""
        from netbox_dns.models import Record, View

        view = View.get_default_view()
        zone = self.zone(view, first_label="0-63")
        self.zone(view, name="8.b.d.0.1.0.0.2.ip6.arpa")
        right, wrong = self.conns()[:2]
        for conn, value in ((right, right.ipv4_hostname), (wrong, "old-name.example.net")):
            rec = Record.objects.create(zone=zone, name=str(conn.ipv4_address).split(".")[-1], type="PTR", value=value)
            self.assertIsNone(rec.ip_address)
        drift.run(self.instance, "superuser")
        mismatch = {f.object_id: f.message for f in of_kind(self.instance, "ptr_mismatch")}
        self.assertEqual(mismatch[wrong.pk], f"{wrong.ipv4_address}: PTR old-name.example.net, IXP Manager {wrong.ipv4_hostname}")
        self.assertNotIn(right.pk, mismatch)
        self.assertEqual(len(mismatch), self.conns().count() - 1)  # the others have no PTR record
        self.assertFalse(any(":" in m.split(": ")[0] for m in mismatch.values()))  # no IPv6 PTR of the LAN at all


@skipUnless(apps.is_installed("netbox_routing"), "needs netbox-routing")
class BgpDriftTestCase(ContactsOff, TestCase):
    contacts = "none"

    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create(username="admin", is_superuser=True)
        cls.instance = IXPManagerInstance.objects.create(
            name="ExampleIX", base_url="https://ixpm.example.net", sync_enabled=False
        )
        sync(cls.instance)
        cls.lan = PeeringLAN.objects.get()

    def test_bgp_peers(self):
        from netbox_routing.models import BGPPeer, BGPRouter, BGPScope

        rir = RIR.objects.create(name="RIPE", slug="ripe")

        def asn(number):
            return ASN.objects.get_or_create(asn=number, defaults={"rir": rir})[0]

        scope = BGPScope.objects.create(router=BGPRouter.objects.create(name="r1", assigned_object=a_device(), asn=asn(64500)))
        plen = self.lan.ipv4_prefix.prefixlen

        def peer(addr, number):
            ip = IPAddress.objects.create(address=f"{addr}/{plen}")
            return BGPPeer.objects.create(scope=scope, peer=ip, remote_as=asn(number))

        good, bad, gone = MemberConnection.objects.filter(ipv4_address__isnull=False).select_related("member")[:3]
        peer(good.ipv4_address, good.member.asn)
        wrong = peer(bad.ipv4_address, 64999)
        stranger = peer(free_address(self.lan), 64998)
        MemberConnection.objects.filter(pk=gone.pk).update(status="removed")
        old = peer(gone.ipv4_address, gone.member.asn)
        BGPPeer.objects.create(scope=scope, peer=IPAddress.objects.create(address="192.0.2.1/24"), remote_as=asn(64997))
        drift.run(self.instance, "superuser")
        finding = of_kind(self.instance, "bgp_asn_mismatch").get()
        self.assertEqual(finding.object_id, wrong.pk)
        self.assertIn(f"with remote AS64999, IXP Manager: {bad.member} AS{bad.member.asn}", finding.message)
        unknown = {f.object_id: f.message for f in of_kind(self.instance, "bgp_peer_not_in_ixpm")}
        self.assertEqual(set(unknown), {stranger.pk, old.pk})  # 192.0.2.1 is outside the peering LAN
        self.assertIn(f"the connection of {gone.member} was removed", unknown[old.pk])
        self.assertIn(" on r1 ", unknown[stranger.pk])
        # the panel on the BGP peer of netbox-routing
        self.client.force_login(self.user)
        self.assertIn("IXP Manager drift", self.client.get(wrong.get_absolute_url()).content.decode())


class DriftLifecycleTestCase(ContactsOff, TestCase):
    contacts = "none"

    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create(username="admin", is_superuser=True)
        cls.instance = IXPManagerInstance.objects.create(
            name="ExampleIX", base_url="https://ixpm.example.net", sync_enabled=False
        )
        sync(cls.instance)

    def setUp(self):
        self.client.force_login(self.user)

    def request(self):
        return NetBoxFakeRequest({"META": {}, "COOKIES": {}, "POST": {}, "GET": {}, "FILES": {}, "user": self.user,
                                  "method": "POST", "path": "", "path_info": "", "id": uuid.uuid4()})

    def test_open_acknowledge_resolve_and_come_back(self):
        with apply_request_processors(self.request()):
            first = drift.run(self.instance, "superuser")
        self.assertEqual((first["opened"], first["open"]), (11, 11))
        self.assertEqual(ObjectChange.objects.filter(changed_object_type__model="driftfinding", action="create").count(), 11)
        finding = of_kind(self.instance, "switch_not_mapped").get(object_repr="sw100-01.dc1")
        seen = finding.last_seen
        with apply_request_processors(self.request()):
            self.assertTrue(finding.acknowledge(self.user))
            self.assertFalse(finding.acknowledge(self.user))  # already acknowledged
        with apply_request_processors(self.request()):
            again = drift.run(self.instance, "superuser")
        self.assertEqual((again.get("opened", 0), again["unchanged"], again["acknowledged"]), (0, 11, 1))
        finding.refresh_from_db()
        self.assertEqual(finding.status, "acknowledged")  # stays acknowledged while it is seen
        self.assertGreater(finding.last_seen, seen)
        self.assertEqual(ObjectChange.objects.filter(changed_object_type__model="driftfinding").count(), 12)  # +ack

        # mapped: resolved; unmapped again: a new finding, so "object created" fires again
        sw = Switch.objects.get(name="sw100-01.dc1")
        Switch.objects.filter(pk=sw.pk).update(mapping_ignored=True)
        drift.run(self.instance, "superuser")
        finding.refresh_from_db()
        self.assertEqual(finding.status, "resolved")
        self.assertIsNotNone(finding.resolved_at)
        Switch.objects.filter(pk=sw.pk).update(mapping_ignored=False)
        drift.run(self.instance, "superuser")
        history = DriftFinding.objects.filter(kind="switch_not_mapped", object_id=sw.pk).order_by("pk")
        self.assertEqual([f.status for f in history], ["resolved", "open"])

    def test_views_rest_and_panel(self):
        drift.run(self.instance, "superuser")
        finding = of_kind(self.instance, "switch_not_mapped").get(object_repr="sw100-01.dc1")
        self.assertEqual(self.client.get(reverse(f"{P}:driftfinding_list") + "?resolved=false&severity=high").status_code, 200)
        page = self.client.get(finding.get_absolute_url()).content.decode()
        self.assertIn("Acknowledge", page)
        self.assertIn("no NetBox device mapped", page)
        sw_page = self.client.get(Switch.objects.get(pk=finding.object_id).get_absolute_url()).content.decode()
        self.assertIn("IXP Manager drift", sw_page)
        instance_page = self.client.get(self.instance.get_absolute_url()).content.decode()
        self.assertIn("Drift findings (not resolved)", instance_page)

        url = reverse(f"{P}:driftfinding_acknowledge")
        self.client.post(url, {"pk": [finding.pk], "_acknowledge": ""})
        finding.refresh_from_db()
        self.assertEqual((finding.status, finding.acknowledged_by), ("acknowledged", self.user))
        self.client.post(url, {"pk": [finding.pk], "_reopen": ""})
        finding.refresh_from_db()
        self.assertEqual((finding.status, finding.acknowledged_by), ("open", None))

        api = reverse("plugins-api:netbox_ixpmanager-api:driftfinding-detail", kwargs={"pk": finding.pk})
        r = self.client.patch(api, {"status": "acknowledged"}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()["status"]["value"], r.json()["acknowledged_by"]["username"]), ("acknowledged", "admin"))
        self.assertEqual(r.json()["related_object"]["name"], "sw100-01.dc1")
        r = self.client.patch(api, {"status": "resolved"}, content_type="application/json")
        self.assertEqual(r.status_code, 400)
        r = self.client.patch(api, {"message": "x", "severity": "info"}, content_type="application/json")
        finding.refresh_from_db()
        self.assertEqual((finding.severity, finding.message[:2]), ("high", "no"))  # read-only fields stay
        self.assertEqual(self.client.post(reverse("plugins-api:netbox_ixpmanager-api:driftfinding-list"), {}).status_code, 405)


class DriftJobTestCase(ContactsOff, TestCase):
    contacts = "none"

    @classmethod
    def setUpTestData(cls):
        cls.instance = IXPManagerInstance.objects.create(
            name="ExampleIX", base_url="https://ixpm.example.net", sync_enabled=False
        )

    def run_job(self, **kwargs):
        job = Job.objects.create(object=self.instance, name="test", job_id=uuid.uuid4(), status="running")
        with mock.patch.object(IXPManagerInstance, "get_client", return_value=FixtureClient()):
            SyncJob(job).run(**kwargs)
        return job

    def test_job_runs_the_checks(self):
        job = self.run_job(dry_run=True)
        self.assertEqual(job.data["drift"]["opened"], 11)
        self.assertFalse(DriftFinding.objects.exists())  # rolled back with the dry run
        job = self.run_job()
        self.assertEqual(job.data["drift"]["opened"], 11)
        self.assertEqual(DriftFinding.objects.count(), 11)
        self.assertTrue(ObjectChange.objects.filter(changed_object_type__model="driftfinding").exists())
        job = self.run_job()
        self.assertEqual((job.data["drift"].get("opened", 0), job.data["drift"]["unchanged"]), (0, 11))
