"""Behaviour fixed after the code review before the first public release, one test case per area."""

import copy
import uuid
from unittest import mock

from core.choices import JobStatusChoices
from core.exceptions import JobFailed
from core.models import Job, ObjectType
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from extras.models import Tag
from ipam.models import IPAddress
from tenancy.models import Tenant
from users.models import ObjectPermission

from netbox_ixpmanager.choices import SyncStatusChoices
from netbox_ixpmanager.details import Details
from netbox_ixpmanager.jobs import ManualSyncJob, SyncJob
from netbox_ixpmanager.models import (
    DriftFinding,
    IXPManagerInstance,
    Member,
    MemberConnection,
    Switch,
    SwitchPort,
    TagMapping,
)
from netbox_ixpmanager.sync import Synchronizer
from netbox_ixpmanager.tables import MemberTable

from .test_mappings import plugin_config
from .test_sync import RAW, FakeClient, export

P = "plugins:netbox_ixpmanager"
ACTIVE, REMOVED = SyncStatusChoices.ACTIVE, SyncStatusChoices.REMOVED
WAITING = (JobStatusChoices.STATUS_PENDING, JobStatusChoices.STATUS_SCHEDULED)


def new_instance(**kwargs):
    return IXPManagerInstance.objects.create(
        name="ExampleIX", base_url="https://ixpm.example.net", **{"sync_enabled": False, **kwargs}
    )


def run(instance, raw, **kwargs):
    return Synchronizer(instance, export(raw), contacts="none", **kwargs).run()


class SyncIdentityTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.instance = new_instance()

    def test_an_address_that_moves_to_another_member_is_a_new_connection(self):
        raw = copy.deepcopy(RAW)
        run(self.instance, raw)
        a, b = raw["member_list"][0], raw["member_list"][1]
        address = a["connection_list"][0]["vlan_list"][0]["ipv4"]["address"]
        old = MemberConnection.objects.get(ipv4_address=address)
        ip = IPAddress.objects.create(address=f"{address}/26")
        MemberConnection.objects.filter(pk=old.pk).update(ipv4_netbox_address=ip)
        b["connection_list"].append(a["connection_list"].pop(0))  # the IX gives A's addresses to B
        run(self.instance, raw)
        old.refresh_from_db()
        new = MemberConnection.objects.get(ipv4_address=address, status=ACTIVE)
        self.assertEqual((old.member.asn, old.status, old.ipv4_netbox_address), (a["asnum"], REMOVED, ip))
        self.assertNotEqual(new.pk, old.pk)
        self.assertEqual((new.member.asn, new.ipv4_netbox_address), (b["asnum"], None))

    def test_a_new_ipv6_address_keeps_the_connection_and_its_mappings(self):
        raw = copy.deepcopy(RAW)
        run(self.instance, raw)
        att = next(v for m in raw["member_list"] for c in m["connection_list"] for v in c["vlan_list"]
                   if v.get("ipv4") and v.get("ipv6"))
        conn = MemberConnection.objects.get(ipv4_address=att["ipv4"]["address"])
        ip = IPAddress.objects.create(address=f"{att['ipv4']['address']}/26")
        MemberConnection.objects.filter(pk=conn.pk).update(ipv4_netbox_address=ip)
        count = MemberConnection.objects.count()
        att["ipv6"]["address"] = "2001:db8::fffe"
        run(self.instance, raw)
        conn.refresh_from_db()
        self.assertEqual((conn.status, conn.ipv6_address, conn.ipv4_netbox_address), (ACTIVE, "2001:db8::fffe", ip))
        self.assertTrue(conn.key.endswith("|2001:db8::fffe"))
        self.assertEqual(MemberConnection.objects.count(), count)

    def test_ports_of_a_removed_switch_are_removed(self):
        raw = copy.deepcopy(RAW)
        used = {i["switch_id"] for m in raw["member_list"] for c in m["connection_list"] for i in c["if_list"]}
        spare = next(s for s in raw["ixp_list"][0]["switch"] if s["id"] not in used)
        ports = {spare["id"]: [{"id": 9001, "name": "port1", "type": "Peering", "pi_id": 1}]}
        run(self.instance, raw, level="superuser", details=Details(ports=ports))
        port = SwitchPort.objects.get(port_id=9001)
        self.assertEqual(port.status, ACTIVE)
        raw["ixp_list"][0]["switch"].remove(spare)
        run(self.instance, raw, level="superuser", details=Details())  # ports of no switch read
        port.refresh_from_db()
        self.assertEqual((port.switch.status, port.status), (REMOVED, REMOVED))

    def test_a_public_run_keeps_flags_and_mapped_tags(self):
        tag = Tag.objects.create(name="routeserver", slug="routeserver")
        TagMapping.objects.create(instance=self.instance, ixpm_tag="routeserver", tag=tag)
        raw = copy.deepcopy(RAW)
        m = raw["member_list"][0]
        m["ixp_manager"].update(tags={"routeserver": "Route server"}, in_manrs=True)
        run(self.instance, raw)
        for member in raw["member_list"]:
            member.pop("ixp_manager")
        run(self.instance, raw)
        member = Member.objects.get(asn=m["asnum"])
        self.assertEqual((member.in_manrs, member.ixpm_tags), (True, {"routeserver": "Route server"}))
        self.assertIn(tag, member.tags.all())

    def test_terabit_connections_fit(self):
        raw = copy.deepcopy(RAW)
        conn = raw["member_list"][0]["connection_list"][0]
        conn["if_list"] = [dict(conn["if_list"][0], if_speed=400000) for _ in range(6)]
        run(self.instance, raw)
        address = conn["vlan_list"][0]["ipv4"]["address"]
        self.assertEqual(MemberConnection.objects.get(ipv4_address=address).speed, 2_400_000_000)


class JobTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.instance = new_instance(sync_interval=60)

    def job(self, interval=None, name=SyncJob.name, status="running"):
        return Job.objects.create(
            object=self.instance, name=name, job_id=uuid.uuid4(), status=status, interval=interval
        )

    def run_job(self, job, client):
        with mock.patch.object(IXPManagerInstance, "get_client", return_value=client):
            SyncJob(job).run()

    def periodic(self, interval=None):
        jobs = SyncJob.get_jobs(self.instance).filter(status__in=WAITING, interval__isnull=False)
        return jobs.filter(interval=interval) if interval else jobs

    def test_an_empty_export_changes_nothing(self):
        run(self.instance, copy.deepcopy(RAW))
        raw = copy.deepcopy(RAW)
        raw["member_list"] = []
        with self.assertRaises(JobFailed):
            self.run_job(self.job(), FakeClient(raw=raw, level="user"))
        self.assertFalse(Member.objects.filter(status=REMOVED).exists())

    def test_one_periodic_chain_and_manual_jobs_stay(self):
        self.instance.sync_enabled = True
        self.instance.schedule_sync()
        self.assertEqual(self.periodic(60).count(), 1)
        manual = ManualSyncJob.enqueue(instance=self.instance, user=None, dry_run=True)
        running = self.job(interval=60)
        self.instance.schedule_sync()  # what saving the instance does
        self.assertTrue(Job.objects.filter(pk=manual.pk).exists())
        self.assertTrue(Job.objects.filter(pk=running.pk).exists())
        self.assertEqual(self.periodic().count(), 1)
        self.instance.sync_interval = 30
        self.instance.schedule_sync()
        self.assertEqual((self.periodic(30).count(), self.periodic(60).count()), (1, 0))
        self.instance.sync_enabled = False
        self.instance.schedule_sync()
        self.assertFalse(self.periodic().exists())
        self.assertTrue(Job.objects.filter(pk=running.pk).exists())  # a running job is never deleted

    def test_a_periodic_run_ends_its_chain_when_the_instance_changed(self):
        for enabled, interval, other_waiting, continues in (
            (True, 60, False, True), (False, 60, False, False), (True, 30, False, False), (True, 60, True, False),
        ):
            with self.subTest(enabled=enabled, interval=interval, other_waiting=other_waiting):
                Job.objects.all().delete()
                IXPManagerInstance.objects.filter(pk=self.instance.pk).update(
                    sync_enabled=enabled, sync_interval=interval)
                if other_waiting:
                    self.job(interval=60, status=JobStatusChoices.STATUS_SCHEDULED)
                job = self.job(interval=60)
                self.run_job(job, FakeClient(level="user"))
                self.assertEqual(job.interval, 60 if continues else None)

    def test_a_job_of_a_deleted_instance_ends_its_chain(self):
        job = self.job(interval=60)
        Job.objects.filter(pk=job.pk).update(object_id=10**9)
        job.refresh_from_db()
        with self.assertRaises(JobFailed):
            SyncJob(job).run()
        self.assertIsNone(job.interval)


class PermissionTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.instance = new_instance(create_ip_addresses=True)
        run(cls.instance, copy.deepcopy(RAW))
        cls.user = get_user_model().objects.create(username="mapper")

    def setUp(self):
        self.client.force_login(self.user)
        patcher = mock.patch("netbox_ixpmanager.models.get_plugin_config", side_effect=plugin_config)
        patcher.start()
        self.addCleanup(patcher.stop)

    def grant(self, model, actions, constraints=None):
        perm = ObjectPermission.objects.create(name=f"{model._meta.model_name} {actions}", actions=actions,
                                               constraints=constraints)
        perm.object_types.add(ObjectType.objects.get_for_model(model))
        perm.users.add(self.user)

    def test_create_and_map_keeps_to_the_constraints_of_the_add_permission(self):
        self.grant(MemberConnection, ["view", "change"])
        self.grant(IPAddress, ["view", "add"], constraints={"vrf__name": "customers"})
        conn = MemberConnection.objects.filter(ipv4_address__isnull=False).first()
        count = IPAddress.objects.count()
        response = self.client.post(reverse(f"{P}:memberconnection_map_create"),
                                    {"create": [f"{conn.pk}:ipv4_netbox_address"], "_apply": ""}, follow=True)
        self.assertContains(response, "outside your permissions")
        conn.refresh_from_db()
        self.assertEqual((IPAddress.objects.count(), conn.ipv4_netbox_address), (count, None))

    def test_mapping_panel_and_suggestions_need_the_view_permission(self):
        self.grant(Tenant, ["view"])
        tenant = Tenant.objects.create(name="Member 001", slug="member-001")
        member = Member.objects.order_by("asn").first()
        Member.objects.filter(pk=member.pk).update(tenant=tenant)
        page = self.client.get(tenant.get_absolute_url()).content.decode()
        self.assertNotIn(member.get_absolute_url(), page)  # no view permission on members
        table = MemberTable(Member.objects.all())
        self.assertEqual(table.columns["suggestions"].column.value(member, table), "")  # no user: nothing listed

    def test_select_all_acknowledges_every_matching_finding(self):
        self.grant(DriftFinding, ["view", "change"])
        now = timezone.now()
        ct = ContentType.objects.get_for_model(Member)
        findings = [
            DriftFinding.objects.create(instance=self.instance, kind="removed_but_mapped", severity=severity,
                                        object_type=ct, object_id=m.pk, object_repr=str(m), message="x",
                                        first_seen=now, last_seen=now)
            for m, severity in zip(Member.objects.order_by("pk")[:3], ("high", "high", "low"), strict=True)
        ]
        url = reverse(f"{P}:driftfinding_acknowledge") + "?severity=high"
        self.client.post(url, {"_all": "on", "pk": [findings[0].pk], "_acknowledge": ""})
        status = [DriftFinding.objects.get(pk=f.pk).status for f in findings]
        self.assertEqual(status, ["acknowledged", "acknowledged", "open"])


class StaleObjectTypeTestCase(TestCase):
    def test_findings_of_a_model_that_is_gone(self):
        """Another plugin was uninstalled while findings about its objects exist: lists and API still work."""
        user = get_user_model().objects.create(username="admin", is_superuser=True)
        self.client.force_login(user)
        instance = new_instance()
        now = timezone.now()
        gone = ContentType.objects.create(app_label="removedplugin", model="thing")
        member_ct = ContentType.objects.get_for_model(IXPManagerInstance)
        for ct, pk in ((gone, 1), (member_ct, instance.pk)):
            DriftFinding.objects.create(instance=instance, kind="removed_but_mapped", severity="low", object_type=ct,
                                        object_id=pk, object_repr="x", message="x", first_seen=now, last_seen=now)
        self.assertIsNone(DriftFinding.objects.get(object_type=gone).related_object)
        self.assertEqual(DriftFinding.objects.get(object_type=member_ct).related_object, instance)
        self.assertEqual(self.client.get(reverse(f"{P}:driftfinding_list")).status_code, 200)
        response = self.client.get("/api/plugins/ixpmanager/drift-findings/")
        self.assertEqual((response.status_code, response.json()["count"]), (200, 2))


class SyncPermissionTestCase(TestCase):
    def test_sync_is_an_action_in_the_permission_form(self):
        from netbox.registry import registry

        actions = {a.name for a in registry["model_actions"]["netbox_ixpmanager.ixpmanagerinstance"]}
        self.assertIn("sync", actions)


class JobDataTestCase(TestCase):
    def test_contacts_appear_by_key_only(self):
        instance = new_instance()
        result = Synchronizer(instance, export(copy.deepcopy(RAW)), contacts="roles").run()
        lines = [c for c in result.changes if " contact " in c]
        self.assertTrue(lines)
        self.assertFalse([c for c in lines if "@" in c or "Member" in c])
        self.assertTrue(all("export-" in c for c in lines))
        # the switch list is unaffected
        self.assertTrue(Switch.objects.exists())
