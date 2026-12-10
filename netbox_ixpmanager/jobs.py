"""Background job: sync one IXP Manager instance, periodically or on demand, optionally as dry run."""

import uuid

from core.choices import JobStatusChoices
from core.exceptions import JobFailed
from core.models import Job
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from netbox.jobs import JobRunner
from netbox.plugins import get_plugin_config
from utilities.request import NetBoxFakeRequest, apply_request_processors

from .client import ACCESS_PUBLIC, ACCESS_SUPERUSER, IXPManagerError, SchemaError, parse_ixf

JOB_TIMEOUT = 1800  # seconds; RQ's default of 300 is short for a superuser fetch of a large IX


class SyncJob(JobRunner):
    """The periodic sync of an instance (Instance.schedule_sync keeps one chain of these)."""

    class Meta:
        name = "IXP Manager sync"

    @classmethod
    def enqueue(cls, *args, **kwargs):
        # NetBox passes no timeout when it schedules the next run of a periodic job: every enqueue sets it here
        kwargs.setdefault("job_timeout", JOB_TIMEOUT)
        return super().enqueue(*args, **kwargs)

    def run(self, *args, dry_run=False, **kwargs):
        try:
            self.sync(dry_run=dry_run)
        finally:
            if self.job.interval and not self._chain_continues():
                self.job.interval = None  # NetBox schedules no next run

    def _chain_continues(self):
        """A periodic run schedules the next one only while its instance exists, syncs periodically with this
        interval, the job was not deleted meanwhile and no other periodic job of the instance waits."""
        from .models import IXPManagerInstance

        instance = IXPManagerInstance.objects.filter(pk=self.job.object_id).first()
        if instance is None or not instance.sync_enabled or instance.sync_interval != self.job.interval:
            return False
        if not Job.objects.filter(pk=self.job.pk).exists():
            return False
        waiting = type(self).get_jobs(instance).filter(
            status__in=(JobStatusChoices.STATUS_PENDING, JobStatusChoices.STATUS_SCHEDULED), interval__isnull=False
        )
        return not waiting.exclude(pk=self.job.pk).exists()

    def sync(self, dry_run=False):
        from . import drift
        from .choices import ContactsSettingChoices
        from .details import fetch_details
        from .models import IXPManagerInstance
        from .sync import Synchronizer

        instance = self.job.object
        if not isinstance(instance, IXPManagerInstance):
            self.job.error = "the job is not attached to an IXP Manager instance"
            raise JobFailed()
        try:
            client = instance.get_client()
            level = client.access_level()
            export = parse_ixf(client.ixf_export(with_tags=level != ACCESS_PUBLIC))
        except (IXPManagerError, SchemaError) as exc:
            self.job.error = str(exc)
            self.logger.error(str(exc))
            raise JobFailed() from None
        if not export.members and instance.members.filter(status="active").exists():
            # an empty export would mark every member and connection removed, and the next run would undo it
            self.job.error = "the export lists no members; nothing changed"
            self.logger.error(self.job.error)
            raise JobFailed()
        self.logger.info(f"{instance}: access level {level}, IX-F {export.version}, {len(export.members)} members")
        details = None
        if level == ACCESS_SUPERUSER:
            # all requests before the transaction; users only when the setting contacts keeps them
            details = fetch_details(client, export, users=instance.contacts_setting == ContactsSettingChoices.ALL)
            self.logger.info(
                f"Superuser data: {len(details.switches)} switch details, "
                f"{sum(len(p) for p in details.ports.values() if p is not None)} ports, "
                f"{len(details.port_customers)} port customers"
                + (f", {len(details.users)} users" if details.users is not None else "")
            )
        else:
            self.logger.info("Ports and switch details need a superuser key; without it the plugin reads the export only")
        sync_args = {"level": level, "details": details}

        if dry_run:
            with transaction.atomic():
                IXPManagerInstance.objects.select_for_update().get(pk=instance.pk)
                result = Synchronizer(instance, export, dry_run=True, **sync_args).run()
                result.drift = drift.run(instance, level)
                transaction.set_rollback(True)
        else:
            with apply_request_processors(self._request()), transaction.atomic():
                IXPManagerInstance.objects.select_for_update().get(pk=instance.pk)  # one sync per instance at a time
                result = Synchronizer(instance, export, **sync_args).run()
                result.drift = drift.run(instance, level)  # in the same transaction: a failed run leaves no findings
            # plain update: no changelog entry for every run
            IXPManagerInstance.objects.filter(pk=instance.pk).update(access_level=level, last_synced=timezone.now())

        result.warnings[:0] = details.warnings if details is not None else []
        for warning in result.warnings:
            self.logger.warning(warning)
        self.logger.info(result.summary())
        self.job.data = result.as_dict()

    def _request(self):
        """A request for the changelog: the user who queued the job, else the plugin's service user."""
        return NetBoxFakeRequest({
            "META": {}, "COOKIES": {}, "POST": {}, "GET": {}, "FILES": {},
            "user": self.job.user or self._service_user(),
            "method": "POST", "path": "", "path_info": "", "id": uuid.uuid4(),
        })

    def _service_user(self):
        username = get_plugin_config("netbox_ixpmanager", "sync_user")
        user, created = get_user_model().objects.get_or_create(username=username, defaults={"is_active": False})
        if created:
            user.set_unusable_password()
            user.save()
            self.logger.info(f"Created the inactive service user {username} for changelog entries of periodic syncs")
        return user


class ManualSyncJob(SyncJob):
    """A single sync or dry run that a user queues (buttons on the instance). Its own job name keeps it apart from
    the periodic chain, which NetBox's job helpers identify by name."""

    class Meta:
        name = "IXP Manager sync (manual)"
