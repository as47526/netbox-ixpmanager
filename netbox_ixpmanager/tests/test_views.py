"""Pages and REST API answer for every model; the sync button queues a job."""

from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from netbox_ixpmanager.models import Infrastructure, IXPManagerInstance, Member, MemberConnection, PeeringLAN, Switch
from netbox_ixpmanager.sync import Synchronizer

from .test_sync import export

P = "plugins:netbox_ixpmanager"
MODELS = (IXPManagerInstance, Infrastructure, PeeringLAN, Switch, Member, MemberConnection)
API = {
    IXPManagerInstance: "instances", Infrastructure: "infrastructures", PeeringLAN: "peering-lans",
    Switch: "switches", Member: "members", MemberConnection: "connections",
}


class ViewTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create(username="admin", is_superuser=True)
        cls.instance = IXPManagerInstance.objects.create(
            name="ExampleIX", base_url="https://ixpm.example.net", sync_enabled=False
        )
        Synchronizer(cls.instance, export()).run()

    def setUp(self):
        self.client.force_login(self.user)

    def test_list_and_detail_pages(self):
        for model in MODELS:
            name = model._meta.model_name
            with self.subTest(model=name):
                self.assertEqual(self.client.get(reverse(f"{P}:{name}_list")).status_code, 200)
                obj = model.objects.first()
                response = self.client.get(obj.get_absolute_url())
                self.assertEqual(response.status_code, 200)
                self.assertEqual(self.client.get(reverse(f"{P}:{name}_changelog", args=[obj.pk])).status_code, 200)

    def test_instance_page_has_sync_buttons(self):
        content = self.client.get(self.instance.get_absolute_url()).content.decode()
        self.assertIn(reverse(f"{P}:ixpmanagerinstance_sync", args=[self.instance.pk]), content)
        self.assertIn("Dry run", content)

    def test_sync_button_queues_a_job(self):
        with mock.patch("netbox_ixpmanager.views.ManualSyncJob.enqueue") as enqueue:
            enqueue.return_value = mock.Mock(pk=7)
            url = reverse(f"{P}:ixpmanagerinstance_sync", args=[self.instance.pk])
            response = self.client.post(url, {"dry_run": "true"})
        self.assertEqual(response.status_code, 302)
        enqueue.assert_called_once_with(instance=self.instance, user=self.user, dry_run=True)

    def test_add_form(self):
        self.assertEqual(self.client.get(reverse(f"{P}:ixpmanagerinstance_add")).status_code, 200)

    def test_rest_api(self):
        for model, path in API.items():
            with self.subTest(model=path):
                response = self.client.get(f"/api/plugins/ixpmanager/{path}/")
                self.assertEqual(response.status_code, 200, response.content[:200])
                self.assertEqual(response.json()["count"], model.objects.count())
        # synced objects: PATCH changes only mappings, synced fields stay; no POST
        member = Member.objects.first()
        response = self.client.patch(
            f"/api/plugins/ixpmanager/members/{member.pk}/", {"name": "x"}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 200, response.content[:200])
        member.refresh_from_db()
        self.assertNotEqual(member.name, "x")
        response = self.client.post("/api/plugins/ixpmanager/members/", {"asn": 1}, content_type="application/json")
        self.assertEqual(response.status_code, 405)
