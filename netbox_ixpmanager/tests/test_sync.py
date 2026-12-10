"""Sync engine, job and key file against the anonymized ExampleIX export (tests/fixtures in the repository)."""

import collections
import copy
import json
import tempfile
import uuid
from pathlib import Path
from unittest import mock

from core.models import Job, ObjectChange
from django.contrib.auth import get_user_model
from django.db import transaction
from django.test import TestCase, override_settings
from utilities.request import NetBoxFakeRequest, apply_request_processors

from netbox_ixpmanager.choices import SyncStatusChoices
from netbox_ixpmanager.client import IXPManagerError, parse_ixf
from netbox_ixpmanager.jobs import SyncJob
from netbox_ixpmanager.models import Infrastructure, IXPManagerInstance, Member, MemberConnection, PeeringLAN, Switch
from netbox_ixpmanager.sync import Synchronizer, _ports

FIXTURE = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "example-ix-key" / "ixf-1.0.json"
RAW = json.loads(FIXTURE.read_text())


def export(raw=None):
    return parse_ixf(raw or RAW)


def counts(instance):
    return {
        "infrastructure": Infrastructure.objects.filter(instance=instance).count(),
        "peeringlan": PeeringLAN.objects.filter(infrastructure__instance=instance).count(),
        "switch": Switch.objects.filter(infrastructure__instance=instance).count(),
        "member": Member.objects.filter(instance=instance).count(),
        "memberconnection": MemberConnection.objects.filter(member__instance=instance).count(),
    }


class FakeClient:
    def __init__(self, raw=None, level="superuser", error=None):
        self.raw, self.level, self.error = raw or RAW, level, error
        self.calls = []

    def access_level(self):
        if self.error:
            raise self.error
        return self.level

    def ixf_export(self, *, with_tags=True):
        self.calls.append(with_tags)
        return copy.deepcopy(self.raw)

    # superuser endpoints (test_superuser.py reads them from the fixtures)
    def switch_detail(self, name):
        return {"hostname": f"{name}.example.net"}

    def switch_ports(self, switch_id):
        return []

    def switch_port_customer(self, port_id):
        return None

    def users(self):
        return []

    def switch_vlans(self, name):
        return []

    def dns_arpa(self, vlan_id, protocol):
        return []


class ContactsOff:
    """Keep the tests independent of the development setting contacts (dev/configuration/plugins.py)."""

    contacts = "none"

    def setUp(self):
        super().setUp()
        from netbox.plugins import get_plugin_config

        def config(plugin, name, *args):
            return self.contacts if name == "contacts" else get_plugin_config(plugin, name, *args)

        patcher = mock.patch("netbox_ixpmanager.models.get_plugin_config", side_effect=config)
        patcher.start()
        self.addCleanup(patcher.stop)


class SyncTestCase(ContactsOff, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.instance = IXPManagerInstance.objects.create(
            name="ExampleIX", base_url="https://ixpm.example.net", sync_enabled=False
        )

    def test_first_sync_creates_everything(self):
        result = Synchronizer(self.instance, export()).run()
        self.assertEqual(counts(self.instance), {
            "infrastructure": 1, "peeringlan": 1, "switch": 11, "member": 23, "memberconnection": 29,
        })
        self.assertEqual(result.counts["member"]["created"], 23)
        lan = PeeringLAN.objects.get()
        self.assertEqual(lan.name, "ExampleIX Peering LAN")
        conn = MemberConnection.objects.filter(ipv4_address__isnull=False).first()
        self.assertTrue(str(conn.ipv4_address).startswith("198.18."))
        self.assertIsNotNone(Member.objects.first().member_since)
        # ports of the export: switch and speed (Kbps like NetBox) as own fields
        self.assertEqual(MemberConnection.objects.filter(port_count=1).count(), 29)
        on_40g = MemberConnection.objects.filter(switches__name="sw10-01.dc1", port_speed=40_000_000)
        self.assertEqual(on_40g.count(), 1)  # the example from the issue: one 40G port on switch 1
        self.assertEqual({c.speed for c in on_40g}, {40_000_000})
        self.assertEqual(list(on_40g[0].switches.values_list("switch_id", flat=True)), [1])
        self.assertEqual(MemberConnection.objects.filter(port_speed=40_000_000).count(), 3)
        self.assertEqual(
            sorted(set(MemberConnection.objects.values_list("port_speed", flat=True))),
            [1_000_000, 10_000_000, 40_000_000, 100_000_000],
        )
        sw = Switch.objects.get(name="sw10-01.dc1")
        self.assertEqual(sw.connections.count(), MemberConnection.objects.filter(switches=sw).count())

    def test_ports_of_a_connection(self):
        port = collections.namedtuple("Port", "switch_id if_speed")
        a, b = Switch(pk=1, name="a"), Switch(pk=2, name="b")
        switches = {1: a, 2: b}
        lag = _ports([port(1, 10000), port(1, 10000)], switches)
        self.assertEqual(lag, {"switches": {a}, "port_count": 2, "port_speed": 10_000_000, "speed": 20_000_000})
        mixed = _ports([port(1, 10000), port(2, 1000)], switches)
        self.assertEqual(mixed, {"switches": {a, b}, "port_count": 2, "port_speed": None, "speed": 11_000_000})
        unknown = _ports([port(1, None), port(9, 1000)], switches)  # switch 9 is not in the export
        self.assertEqual(unknown, {"switches": {a}, "port_count": 2, "port_speed": None, "speed": None})
        self.assertEqual(_ports([], switches), {"switches": set(), "port_count": 0, "port_speed": None, "speed": None})

    def test_a_connection_that_moves_switch_is_updated(self):
        Synchronizer(self.instance, export()).run()
        data = json.loads(FIXTURE.read_text())
        conn = data["member_list"][0]["connection_list"][0]
        old = conn["if_list"][0]["switch_id"]
        new = next(s["id"] for s in data["ixp_list"][0]["switch"] if s["id"] != old)
        conn["if_list"][0]["switch_id"] = new
        result = Synchronizer(self.instance, parse_ixf(data)).run()
        self.assertEqual(result.counts["memberconnection"]["updated"], 1)
        self.assertTrue(any(c.endswith("(switches)") for c in result.changes), result.changes)
        moved = MemberConnection.objects.get(switches__switch_id=new, member__asn=data["member_list"][0]["asnum"],
                                             ipv4_address=conn["vlan_list"][0]["ipv4"]["address"])
        self.assertEqual(list(moved.switches.values_list("switch_id", flat=True)), [new])

    def test_second_sync_changes_nothing(self):
        Synchronizer(self.instance, export()).run()
        result = Synchronizer(self.instance, export()).run()
        for model, c in result.counts.items():
            self.assertLessEqual(set(c), {"unchanged"}, model)  # empty: no switch ports or contacts in this run
        self.assertEqual(result.changes, [])

    def test_dry_run_rolls_back(self):
        with transaction.atomic():
            result = Synchronizer(self.instance, export(), dry_run=True).run()
            transaction.set_rollback(True)
        self.assertEqual(result.counts["member"]["created"], 23)
        self.assertEqual(sum(counts(self.instance).values()), 0)

    def test_changed_and_removed_member(self):
        Synchronizer(self.instance, export()).run()
        raw = copy.deepcopy(RAW)
        gone = raw["member_list"].pop()
        raw["member_list"][0]["name"] = "Renamed Member"
        result = Synchronizer(self.instance, export(raw)).run()
        self.assertEqual(result.counts["member"]["updated"], 1)
        self.assertEqual(result.counts["member"]["removed"], 1)
        renamed = Member.objects.get(asn=RAW["member_list"][0]["asnum"])
        self.assertEqual(renamed.name, "Renamed Member")  # same object, renamed, not removed and created
        removed = Member.objects.get(asn=gone["asnum"], name=gone["name"])
        self.assertEqual(removed.status, SyncStatusChoices.REMOVED)
        self.assertTrue(all(c.status == SyncStatusChoices.REMOVED for c in removed.connections.all()))
        # it comes back: active again
        result = Synchronizer(self.instance, export()).run()
        removed.refresh_from_db()
        self.assertEqual(removed.status, SyncStatusChoices.ACTIVE)

    def test_ixp_manager_flags_and_tags(self):
        Synchronizer(self.instance, export()).run()
        self.assertEqual(Member.objects.filter(is_reseller=True).count(), 4)
        self.assertEqual(Member.objects.filter(in_manrs=True).count(), 2)
        tagged = Member.objects.filter(ixpm_tags__has_key="iptransitservice").get()
        self.assertEqual(tagged.ixpm_tags["iptransitservice"], "IP Transit Service")
        self.assertEqual(Member.objects.filter(ixpm_tags={}).count(), 21)  # [] in the export: no tags

    def test_public_export_leaves_flags_unknown(self):
        public = json.loads((FIXTURE.parents[1] / "example-ix-public" / "ixf-1.0.json").read_text())
        Synchronizer(self.instance, export(public)).run()
        self.assertFalse(Member.objects.exclude(in_manrs__isnull=True).exists())

    def test_one_asn_twice(self):
        """IXP Manager exports the IX's own services as separate members with the same ASN."""
        Synchronizer(self.instance, export()).run()
        twice = [m["asnum"] for m in RAW["member_list"]]
        asn = next(a for a in twice if twice.count(a) > 1)
        self.assertEqual(Member.objects.filter(asn=asn).count(), 2)

    def test_changelog_only_for_real_runs(self):
        user = get_user_model().objects.create(username="tester")
        request = NetBoxFakeRequest({
            "META": {}, "COOKIES": {}, "POST": {}, "GET": {}, "FILES": {}, "user": user,
            "method": "POST", "path": "", "path_info": "", "id": uuid.uuid4(),
        })
        with transaction.atomic():
            Synchronizer(self.instance, export(), dry_run=True).run()
            transaction.set_rollback(True)
        self.assertEqual(ObjectChange.objects.count(), 0)
        with apply_request_processors(request):
            Synchronizer(self.instance, export()).run()
        changes = ObjectChange.objects.filter(user=user)
        self.assertEqual(changes.count(), 1 + 1 + 11 + 23 + 29)


class SyncJobTestCase(ContactsOff, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.instance = IXPManagerInstance.objects.create(
            name="ExampleIX", base_url="https://ixpm.example.net", sync_enabled=False
        )

    def run_job(self, client, **kwargs):
        job = Job.objects.create(
            object=self.instance, name="test", job_id=uuid.uuid4(), status="running"
        )
        with mock.patch.object(IXPManagerInstance, "get_client", return_value=client):
            SyncJob(job).run(**kwargs)
        return job

    def test_jobs_can_be_attached(self):
        from netbox.models.features import has_feature

        self.assertTrue(has_feature(IXPManagerInstance, "jobs"))
        job = Job(object=self.instance, name="x", job_id=uuid.uuid4())
        job.full_clean()

    def test_job_syncs_and_records_level(self):
        job = self.run_job(FakeClient(level="user"))
        self.instance.refresh_from_db()
        self.assertEqual(self.instance.access_level, "user")
        self.assertIsNotNone(self.instance.last_synced)
        self.assertEqual(job.data["counts"]["member"]["created"], 23)
        self.assertEqual(Member.objects.count(), 23)
        # changelog entries belong to the inactive service user
        service = get_user_model().objects.get(username="ixpm-sync")
        self.assertFalse(service.is_active)
        self.assertTrue(ObjectChange.objects.filter(user=service).exists())

    def test_dry_run_job_writes_nothing(self):
        job = self.run_job(FakeClient(), dry_run=True)
        self.assertTrue(job.data["dry_run"])
        self.assertEqual(Member.objects.count(), 0)
        self.instance.refresh_from_db()
        self.assertIsNone(self.instance.last_synced)

    def test_public_view_asks_without_tags(self):
        client = FakeClient(level="public")
        self.run_job(client)
        self.assertEqual(client.calls, [False])

    def test_client_error_fails_the_job(self):
        from core.exceptions import JobFailed

        with self.assertRaises(JobFailed):
            self.run_job(FakeClient(error=IXPManagerError("GET api/v4/test: HTTP 403")))
        self.assertEqual(Member.objects.count(), 0)


class KeyFileTestCase(TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        settings = {"netbox_ixpmanager": {
            "api_key_dir": self.dir.name, "api_key_urls": {"exampleix.key": "https://ixpm.example.net/"},
        }}
        patcher = override_settings(PLUGINS_CONFIG=settings)
        patcher.enable()
        self.addCleanup(patcher.disable)
        self.instance = IXPManagerInstance(name="x", base_url="https://ixpm.example.net", api_key_file="exampleix.key")

    def write(self, content):
        Path(self.dir.name, "exampleix.key").write_bytes(content)

    def test_reads_the_key(self):
        self.write(b"k3yValue\n")
        self.assertEqual(self.instance.read_api_key(), "k3yValue")

    def test_no_file_name_means_public(self):
        self.instance.api_key_file = ""
        self.assertIsNone(self.instance.read_api_key())

    def test_bad_content_is_refused_without_showing_it(self):
        self.write(b"vault_key: k3yValue\n")
        with self.assertRaises(IXPManagerError) as ctx:
            self.instance.read_api_key()
        self.assertNotIn("k3yValue", str(ctx.exception))

    def test_missing_file(self):
        with self.assertRaisesRegex(IXPManagerError, "No such file"):
            self.instance.read_api_key()

    def test_a_key_goes_only_to_its_bound_url(self):
        """Someone who may edit an instance must not be able to send its key to another server."""
        from django.core.exceptions import ValidationError

        self.write(b"k3yValue\n")
        self.instance.base_url = "HTTPS://IXPM.example.net"  # same URL: case of scheme and host, trailing slash
        self.assertEqual(self.instance.read_api_key(), "k3yValue")
        for url in ("https://attacker.example", "http://ixpm.example.net", "https://ixpm.example.net:8443",
                    "https://ixpm.example.net/other"):
            self.instance.base_url = url
            with self.assertRaisesRegex(IXPManagerError, "may only be used with"):
                self.instance.read_api_key()
            with self.assertRaises(ValidationError):
                self.instance.full_clean()
        self.instance.base_url, self.instance.api_key_file = "https://ixpm.example.net", "unbound.key"
        Path(self.dir.name, "unbound.key").write_bytes(b"k3yValue\n")
        with self.assertRaisesRegex(IXPManagerError, "not bound"):
            self.instance.read_api_key()

    def test_file_name_must_not_be_a_path(self):
        from django.core.exceptions import ValidationError

        for bad in ("../netbox/configuration.py", "/etc/passwd", "a/b", ".hidden"):
            self.instance.api_key_file = bad
            with self.assertRaises(ValidationError):
                self.instance.full_clean()
            with self.assertRaises(IXPManagerError):
                self.instance.read_api_key()
