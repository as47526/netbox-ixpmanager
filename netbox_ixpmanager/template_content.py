"""Panels on NetBox objects that a plugin object is mapped to (device, tenant, ASN, prefix, VLAN, IP, circuit), and
the drift findings of an object that is not resolved yet."""

from django.contrib.contenttypes.models import ContentType
from netbox.plugins import PluginTemplateExtension

from .choices import DriftStatusChoices
from .mappings import MAPPINGS


def _links(obj, user):
    """(label, plugin object) for every mapping that points at obj, as far as the user may view the plugin object."""
    label = f"{obj._meta.app_label}.{obj._meta.model_name}"
    out = []
    for model, fields in MAPPINGS.items():
        for mf in fields:
            target = mf.target_model._meta
            if f"{target.app_label}.{target.model_name}" == label:
                for linked in model.objects.restrict(user, "view").filter(**{mf.name: obj}):
                    out.append((model._meta.verbose_name, linked))
    return out


class LinkedObjects(PluginTemplateExtension):
    models = sorted({
        f"{mf.target_model._meta.app_label}.{mf.target_model._meta.model_name}"
        for fields in MAPPINGS.values() for mf in fields
    })

    def right_page(self):
        links = _links(self.context["object"], self.context["request"].user)
        if not links:
            return ""
        return self.render("netbox_ixpmanager/inc/linked_objects.html", extra_context={"links": links})


class DriftFindings(PluginTemplateExtension):
    """Objects a check can find something about: the synced objects with mappings, NetBox IP addresses, and the
    PTR records of netbox-dns and BGP peers of netbox-routing (no panel where those plugins are not installed)."""

    models = sorted({f"netbox_ixpmanager.{m._meta.model_name}" for m in MAPPINGS}
                    | {"ipam.ipaddress", "netbox_dns.record", "netbox_routing.bgppeer"})

    def right_page(self):
        from .models import DriftFinding

        obj = self.context["object"]
        request = self.context.get("request")
        if request is not None and not request.user.has_perm("netbox_ixpmanager.view_driftfinding"):
            return ""
        ct = ContentType.objects.get_for_model(obj)
        findings = DriftFinding.objects.filter(object_type=ct, object_id=obj.pk).exclude(
            status=DriftStatusChoices.RESOLVED
        )
        if request is not None:
            findings = findings.restrict(request.user, "view")
        if not findings:
            return ""
        return self.render("netbox_ixpmanager/inc/drift_findings.html",
                           extra_context={"findings": findings, "object_type_id": ct.pk})


template_extensions = [LinkedObjects, DriftFindings]
