import threading
from contextlib import contextmanager

from django.contrib import messages
from django.db import transaction
from django.db.models.signals import post_save
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext_lazy as _
from extras.ui.panels import CustomFieldsPanel, TagsPanel
from netbox.object_actions import (
    AddObject,
    BulkDelete,
    BulkEdit,
    BulkExport,
    BulkImport,
    DeleteObject,
    EditObject,
    ObjectAction,
)
from netbox.ui import actions, attrs, layout, panels
from netbox.views import generic
from netbox.views.generic.base import BaseMultiObjectView, BaseObjectView
from utilities.exceptions import PermissionsViolation
from utilities.permissions import get_permission_for_model
from utilities.query import count_related
from utilities.views import GetReturnURLMixin, ViewTab, register_model_view

from . import filtersets, forms, tables
from .jobs import ManualSyncJob
from .mappings import mapping_fields, open_plans, open_suggestions
from .models import (
    DriftFinding,
    Infrastructure,
    IXPManagerInstance,
    Member,
    MemberConnection,
    MemberContact,
    MemberTypeMapping,
    PeeringLAN,
    Switch,
    SwitchPort,
    TagMapping,
)


def selected(request, queryset):
    """The objects a list action applies to: the checked rows, or with "select all" every object that matches the
    filters of the list (NetBox passes them in the query string, as for bulk edit)."""
    if request.POST.get("_all"):
        filterset = getattr(filtersets, f"{queryset.model.__name__}FilterSet", None)
        if filterset is not None:
            return filterset(request.GET, queryset, request=request).qs
    return queryset.filter(pk__in=request.POST.getlist("pk"))


@contextmanager
def permitted_changes(user):
    """Check every object this thread creates inside the block against the user's add permission, with its
    constraints (a permission limited to a VRF, a tenant group ...), as NetBox's own edit views do. Raises
    PermissionsViolation, so the caller's transaction rolls everything back."""
    new_objects, thread = [], threading.get_ident()

    def receiver(sender, instance, created, **kwargs):
        if created and threading.get_ident() == thread:
            new_objects.append(instance)

    post_save.connect(receiver, weak=False)
    try:
        yield
    finally:
        post_save.disconnect(receiver)
    for obj in new_objects:
        if hasattr(type(obj).objects, "restrict") and not (
            type(obj).objects.restrict(user, "add").filter(pk=obj.pk).exists()
        ):
            raise PermissionsViolation(f"{obj._meta.verbose_name} {obj}")


class MapObject(EditObject):
    label = _("Map")


class AcceptSuggestions(ObjectAction):
    name = "map_accept"
    label = _("Review suggestions")
    multi = True
    permissions_required = {"change"}
    template_name = "netbox_ixpmanager/buttons/map_accept.html"


class CreateMapped(ObjectAction):
    name = "map_create"
    label = _("Create and map")
    multi = True
    permissions_required = {"change"}
    template_name = "netbox_ixpmanager/buttons/map_create.html"


# objects written by the sync: only their mappings (and tags) are edited in the UI; deleting is allowed
SYNCED_LIST_ACTIONS = (BulkExport, AcceptSuggestions, CreateMapped, BulkEdit, BulkDelete)
SYNCED_OBJECT_ACTIONS = (MapObject, DeleteObject)


def _table(model, filter_name, exclude=()):
    return panels.ObjectsTablePanel(
        model=f"netbox_ixpmanager.{model}",
        filters={filter_name: lambda ctx: ctx["object"].pk},
        exclude_columns=list(exclude),
    )


#
# IXP Manager instances
#

class InstancePanel(panels.ObjectAttributesPanel):
    name = attrs.TextAttr("name")
    base_url = attrs.TextAttr("base_url", label=_("Base URL"), copy_button=True)
    api_key_file = attrs.TextAttr("api_key_file", label=_("API key file"), style="font-monospace")
    verify_tls = attrs.BooleanAttr("verify_tls", label=_("Verify TLS"))
    tenant = attrs.RelatedObjectAttr("tenant", linkify=True)
    description = attrs.TextAttr("description")


class InstanceSyncPanel(panels.ObjectAttributesPanel):
    sync_enabled = attrs.BooleanAttr("sync_enabled", label=_("Periodic sync"))
    sync_interval = attrs.NumericAttr("sync_interval", label=_("Interval (minutes)"))
    access_level = attrs.ChoiceAttr("access_level", label=_("Access level"))
    last_synced = attrs.DateTimeAttr("last_synced", label=_("Last synced"))
    contacts_setting = attrs.TextAttr("contacts_setting", label=_("Contacts (plugin setting)"))


class InstanceCreatePanel(panels.ObjectAttributesPanel):
    create_tenants = attrs.BooleanAttr("create_tenants", label=_("Tenants"))
    create_asns = attrs.BooleanAttr("create_asns", label=_("ASNs"))
    asn_rir = attrs.RelatedObjectAttr("asn_rir", linkify=True, label=_("RIR for new ASNs"))
    create_ip_addresses = attrs.BooleanAttr("create_ip_addresses", label=_("IP addresses"))
    create_circuits = attrs.BooleanAttr("create_circuits", label=_("Circuits"))
    circuit_provider = attrs.RelatedObjectAttr("circuit_provider", linkify=True, label=_("Circuit provider"))
    circuit_type = attrs.RelatedObjectAttr("circuit_type", linkify=True, label=_("Circuit type"))
    create_contacts = attrs.BooleanAttr("create_contacts", label=_("Contacts"))
    contact_role = attrs.RelatedObjectAttr("contact_role", linkify=True, label=_("Contact role"))


class MappingPanel(panels.ObjectPanel):
    """The mappings of a synced object: the NetBox object, or the open suggestions and what could be created."""

    template_name = "netbox_ixpmanager/panels/mapping.html"
    title = _("Mapping")

    def get_context(self, context):
        ctx = super().get_context(context)
        obj, request = ctx["object"], ctx["request"]
        user = getattr(request, "user", None)
        suggestions = dict(open_suggestions(obj, user))
        plans = {mf.name: plan for mf, plan in open_plans(obj, user)}
        ctx["rows"] = [
            {
                "label": mf.label,
                "target": getattr(obj, mf.name),
                "suggestions": suggestions.get(mf, []),
                "plan": plans.get(mf.name),
            }
            for mf in mapping_fields(type(obj))
        ]
        ctx["ignored"] = getattr(obj, "mapping_ignored", False)
        if isinstance(obj, SwitchPort):
            ctx["ignored"] = obj.switch.mapping_ignored
            if obj.switch.device_id is None:
                ctx["hint"] = _("Suggestions follow once the switch is mapped to a device.")
        return ctx


@register_model_view(IXPManagerInstance, "list", path="", detail=False)
class IXPManagerInstanceListView(generic.ObjectListView):
    queryset = IXPManagerInstance.objects.annotate(member_count=count_related(Member, "instance"))
    filterset = filtersets.IXPManagerInstanceFilterSet
    filterset_form = forms.IXPManagerInstanceFilterForm
    table = tables.IXPManagerInstanceTable
    actions = (AddObject, BulkExport, BulkDelete)


@register_model_view(IXPManagerInstance)
class IXPManagerInstanceView(generic.ObjectView):
    queryset = IXPManagerInstance.objects.all()
    layout = layout.SimpleLayout(
        left_panels=[InstancePanel(), InstanceSyncPanel(title=_("Sync")), TagsPanel()],
        right_panels=[
            InstanceCreatePanel(title=_("Mappers may create")),
            panels.ObjectsTablePanel(
                model="netbox_ixpmanager.TagMapping", title=_("Tag mappings"),
                filters={"instance_id": lambda ctx: ctx["object"].pk}, exclude_columns=["instance"],
                actions=[actions.AddObject(
                    "netbox_ixpmanager.TagMapping", url_params={"instance": lambda ctx: ctx["object"].pk}
                )],
            ),
            panels.ObjectsTablePanel(
                model="netbox_ixpmanager.MemberTypeMapping", title=_("Member type mappings"),
                filters={"instance_id": lambda ctx: ctx["object"].pk}, exclude_columns=["instance"],
                actions=[actions.AddObject(
                    "netbox_ixpmanager.MemberTypeMapping", url_params={"instance": lambda ctx: ctx["object"].pk}
                )],
            ),
            panels.CommentsPanel(), CustomFieldsPanel(),
        ],
        bottom_panels=[
            panels.ObjectsTablePanel(
                model="netbox_ixpmanager.DriftFinding", title=_("Drift findings (not resolved)"),
                filters={"instance_id": lambda ctx: ctx["object"].pk, "resolved": "false"},
                exclude_columns=["instance"],
            ),
            _table("Infrastructure", "instance_id", exclude=("instance",)),
            _table("Member", "instance_id", exclude=("instance",)),
        ],
    )


# per model with mappings: path to the instance, which objects count (filter and list parameters), and which of
# them are left open on purpose (field and list parameter)
MAPPED_MODELS = {
    Switch: ("infrastructure__instance", {}, "", ("mapping_ignored", "mapping_ignored")),
    SwitchPort: ("switch__infrastructure__instance", {"in_use": True}, "&in_use=true",
                 ("switch__mapping_ignored", "switch_mapping_ignored")),
    PeeringLAN: ("infrastructure__instance", {}, "", None),
    Member: ("instance", {}, "", None),
    MemberConnection: ("member__instance", {}, "", None),
    MemberContact: ("instance", {}, "", None),
}


@register_model_view(IXPManagerInstance, "mappings", path="mappings")
class IXPManagerInstanceMappingsView(generic.ObjectView):
    """Per mapping: how many active objects are mapped and how many are open, with links to the open ones."""

    queryset = IXPManagerInstance.objects.all()
    template_name = "netbox_ixpmanager/ixpmanagerinstance_mappings.html"
    tab = ViewTab(label=_("Mappings"), weight=500)

    def get_extra_context(self, request, instance):
        rows = []
        for model, (scope, counted, counted_params, ignore) in MAPPED_MODELS.items():
            active = model.objects.restrict(request.user, "view").filter(**{scope: instance, "status": "active"}, **counted)
            meta = model._meta
            for mf in mapping_fields(model):
                open_qs = active.filter(**{f"{mf.name}__isnull": True})
                params = f"instance_id={instance.pk}&status=active{counted_params}&{mf.name}_mapped=false"
                ignored = 0
                if ignore is not None:
                    field, param = ignore
                    ignored = open_qs.filter(**{field: True}).count()
                    open_qs = open_qs.filter(**{field: False})
                    params += f"&{param}=false"
                rows.append({
                    "model": meta.verbose_name_plural,
                    "label": mf.label,
                    "total": active.count(),
                    "mapped": active.filter(**{f"{mf.name}__isnull": False}).count(),
                    "ignored": ignored,
                    "open": open_qs.count(),
                    "url": f"plugins:netbox_ixpmanager:{meta.model_name}_list",
                    "params": params,
                })
        return {"rows": rows}


@register_model_view(IXPManagerInstance, "add", detail=False)
@register_model_view(IXPManagerInstance, "edit")
class IXPManagerInstanceEditView(generic.ObjectEditView):
    queryset = IXPManagerInstance.objects.all()
    form = forms.IXPManagerInstanceForm


@register_model_view(IXPManagerInstance, "delete")
class IXPManagerInstanceDeleteView(generic.ObjectDeleteView):
    queryset = IXPManagerInstance.objects.all()


@register_model_view(IXPManagerInstance, "bulk_delete", path="delete", detail=False)
class IXPManagerInstanceBulkDeleteView(generic.BulkDeleteView):
    queryset = IXPManagerInstance.objects.all()
    filterset = filtersets.IXPManagerInstanceFilterSet
    table = tables.IXPManagerInstanceTable


@register_model_view(IXPManagerInstance, "sync")
class IXPManagerInstanceSyncView(GetReturnURLMixin, BaseObjectView):
    """POST: queue a sync (dry_run=true: a dry run whose changes are rolled back)."""

    queryset = IXPManagerInstance.objects.all()

    def get_required_permission(self):
        return "netbox_ixpmanager.sync_ixpmanagerinstance"

    def get(self, request, pk):
        return redirect(get_object_or_404(self.queryset, pk=pk).get_absolute_url())

    def post(self, request, pk):
        instance = get_object_or_404(self.queryset, pk=pk)
        dry_run = request.POST.get("dry_run") == "true"
        job = ManualSyncJob.enqueue(instance=instance, user=request.user, dry_run=dry_run)
        text = _("Queued job #{id}: dry run of {instance}") if dry_run else _("Queued job #{id}: sync of {instance}")
        messages.success(request, text.format(id=job.pk, instance=instance))
        return redirect(self.get_return_url(request, instance))


#
# Objects written by the sync
#

class SyncedDetailView(generic.ObjectView):
    template_name = "generic/object.html"
    actions = SYNCED_OBJECT_ACTIONS


class MappingActionView(GetReturnURLMixin, BaseMultiObjectView):
    """Bulk action on selected synced objects, always in two steps: show what would happen, then apply what the
    user confirms. accept: map to a suggested NetBox object; create: create the NetBox object and map it."""

    template_name = "netbox_ixpmanager/mapping_confirm.html"
    mode = "accept"

    def get_required_permission(self):
        return get_permission_for_model(self.queryset.model, "change")

    def get(self, request):
        return redirect(self.get_return_url(request))

    def post(self, request):
        if "_apply" in request.POST:
            try:
                with transaction.atomic():
                    done, skipped = self.apply(request)
            except PermissionsViolation as exc:
                messages.error(request, _("Nothing was changed: {object} would be outside your permissions.").format(
                    object=exc))
                return redirect(self.get_return_url(request))
            messages.success(request, _("{done} mapped, {skipped} skipped").format(done=done, skipped=skipped))
            return redirect(self.get_return_url(request))
        objects = selected(request, self.queryset)
        rows = []
        for obj in objects:
            if self.mode == "accept":
                for mf, suggestions in open_suggestions(obj, request.user):
                    rows.append({"object": obj, "field": mf, "suggestions": suggestions,
                                 "name": f"map-{obj.pk}-{mf.name}",
                                 "preselect": suggestions[0].target.pk if len(suggestions) == 1 else None})
            else:
                for mf, plan in open_plans(obj, request.user):
                    rows.append({"object": obj, "field": mf, "plan": plan, "value": f"{obj.pk}:{mf.name}"})
        return render(request, self.template_name, {
            "model": self.queryset.model,
            "mode": self.mode,
            "rows": rows,
            "selected": len(objects),
            "return_url": self.get_return_url(request),
        })

    def apply(self, request):
        fields = {mf.name: mf for mf in mapping_fields(self.queryset.model)}
        done = skipped = 0
        if self.mode == "accept":
            for key, value in request.POST.items():
                if not key.startswith("map-") or not value:
                    continue
                _prefix, pk, name = key.split("-", 2)
                mf, obj = fields.get(name), self.queryset.filter(pk=pk).first() if pk.isdigit() else None
                if mf is None or obj is None or getattr(obj, f"{name}_id") is not None:
                    skipped += 1
                    continue
                target = next((s.target for s in mf.suggest(obj, request.user) if str(s.target.pk) == value), None)
                if target is None:  # no longer suggested, or never was
                    skipped += 1
                    continue
                self._set(obj, name, target, request.user)
                done += 1
        else:
            wanted = {}
            for value in request.POST.getlist("create"):
                pk, _sep, name = value.partition(":")
                if pk.isdigit() and name in fields:
                    wanted.setdefault(int(pk), set()).add(name)
            requested = sum(len(names) for names in wanted.values())
            for obj in self.queryset.filter(pk__in=wanted):
                # open_plans() checks the instance option and the user's add permission again, and keeps the mapping
                # order, so a new tenant is mapped before the ASN, IP address or circuit that takes it over
                for mf in mapping_fields(type(obj)):
                    if mf.name not in wanted[obj.pk]:
                        continue
                    plan = dict((m.name, p) for m, p in open_plans(obj, request.user)).get(mf.name)
                    if plan is not None:
                        with permitted_changes(request.user):
                            target = plan.create()
                        self._set(obj, mf.name, target, request.user)
                        done += 1
            skipped = requested - done
        return done, skipped

    @staticmethod
    def _set(obj, name, target, user):
        obj.snapshot()
        setattr(obj, name, target)
        obj.full_clean()
        obj.save()
        # the change must stay inside the user's change permission (its constraints may name the mapped field)
        if not type(obj).objects.restrict(user, "change").filter(pk=obj.pk).exists():
            raise PermissionsViolation(f"{obj._meta.verbose_name} {obj}")


def _synced_views(model, filterset, filterset_form, table, mapping_form, bulk_edit_form, queryset=None):
    """List, mapping edit, bulk edit, suggestion, create and delete views of a model written by the sync."""
    qs = queryset if queryset is not None else model.objects.all()

    @register_model_view(model, "list", path="", detail=False)
    class ListView(generic.ObjectListView):
        queryset = qs
        actions = SYNCED_LIST_ACTIONS

    ListView.filterset, ListView.filterset_form, ListView.table = filterset, filterset_form, table

    @register_model_view(model, "edit")
    class EditView(generic.ObjectEditView):
        queryset = model.objects.all()
        form = mapping_form

    @register_model_view(model, "bulk_edit", path="edit", detail=False)
    class BulkEditView(generic.BulkEditView):
        queryset = model.objects.all()
        form = bulk_edit_form

    BulkEditView.filterset, BulkEditView.table = filterset, table

    @register_model_view(model, "map_accept", path="map/accept", detail=False)
    class AcceptView(MappingActionView):
        queryset = model.objects.all()
        mode = "accept"

    @register_model_view(model, "map_create", path="map/create", detail=False)
    class CreateView(MappingActionView):
        queryset = model.objects.all()
        mode = "create"

    @register_model_view(model, "delete")
    class DeleteView(generic.ObjectDeleteView):
        queryset = model.objects.all()

    @register_model_view(model, "bulk_delete", path="delete", detail=False)
    class BulkDeleteView(generic.BulkDeleteView):
        queryset = model.objects.all()

    BulkDeleteView.filterset, BulkDeleteView.table = filterset, table
    return ListView, EditView, BulkEditView, AcceptView, CreateView, DeleteView, BulkDeleteView


class InfrastructurePanel(panels.ObjectAttributesPanel):
    instance = attrs.RelatedObjectAttr("instance", linkify=True)
    shortname = attrs.TextAttr("shortname", label=_("Short name"))
    name = attrs.TextAttr("name")
    ixp_id = attrs.NumericAttr("ixp_id", label=_("IXP ID"))
    ixf_id = attrs.NumericAttr("ixf_id", label=_("IX-F ID"))
    peeringdb_id = attrs.NumericAttr("peeringdb_id", label=_("PeeringDB ID"))
    country = attrs.TextAttr("country")
    status = attrs.ChoiceAttr("status")


@register_model_view(Infrastructure, "list", path="", detail=False)
class InfrastructureListView(generic.ObjectListView):
    queryset = Infrastructure.objects.all()
    filterset = filtersets.InfrastructureFilterSet
    filterset_form = forms.InfrastructureFilterForm
    table = tables.InfrastructureTable
    actions = (BulkExport, BulkDelete)


@register_model_view(Infrastructure, "delete")
class InfrastructureDeleteView(generic.ObjectDeleteView):
    queryset = Infrastructure.objects.all()


@register_model_view(Infrastructure, "bulk_delete", path="delete", detail=False)
class InfrastructureBulkDeleteView(generic.BulkDeleteView):
    queryset = Infrastructure.objects.all()
    filterset = filtersets.InfrastructureFilterSet
    table = tables.InfrastructureTable


@register_model_view(Infrastructure)
class InfrastructureView(SyncedDetailView):
    queryset = Infrastructure.objects.all()
    actions = (DeleteObject,)
    layout = layout.SimpleLayout(
        left_panels=[InfrastructurePanel(), TagsPanel()],
        right_panels=[CustomFieldsPanel()],
        bottom_panels=[
            _table("PeeringLAN", "infrastructure_id", exclude=("infrastructure",)),
            _table("Switch", "infrastructure_id", exclude=("infrastructure",)),
        ],
    )


class PeeringLANPanel(panels.ObjectAttributesPanel):
    infrastructure = attrs.RelatedObjectAttr("infrastructure", linkify=True)
    name = attrs.TextAttr("name")
    vid = attrs.NumericAttr("vid", label=_("VID (802.1Q)"))
    vlan_id = attrs.NumericAttr("vlan_id", label=_("IX-F VLAN ID"))
    ipv4_prefix = attrs.TextAttr("ipv4_prefix", label=_("IPv4 prefix"), style="font-monospace", copy_button=True)
    ipv6_prefix = attrs.TextAttr("ipv6_prefix", label=_("IPv6 prefix"), style="font-monospace", copy_button=True)
    hostnames_read = attrs.BooleanAttr("hostnames_read", label=_("Hostnames read"))
    status = attrs.ChoiceAttr("status")


_synced_views(
    PeeringLAN, filtersets.PeeringLANFilterSet, forms.PeeringLANFilterForm, tables.PeeringLANTable,
    forms.PeeringLANMappingForm, forms.PeeringLANBulkEditForm,
    PeeringLAN.objects.annotate(connection_count=count_related(MemberConnection, "peering_lan")),
)


@register_model_view(PeeringLAN)
class PeeringLANView(SyncedDetailView):
    queryset = PeeringLAN.objects.all()
    layout = layout.SimpleLayout(
        left_panels=[PeeringLANPanel(), TagsPanel()],
        right_panels=[MappingPanel(), CustomFieldsPanel()],
        bottom_panels=[_table("MemberConnection", "peering_lan_id", exclude=("peering_lan",))],
    )


class SwitchPanel(panels.ObjectAttributesPanel):
    infrastructure = attrs.RelatedObjectAttr("infrastructure", linkify=True)
    name = attrs.TextAttr("name", style="font-monospace", copy_button=True)
    switch_id = attrs.NumericAttr("switch_id", label=_("Switch ID"))
    colo = attrs.TextAttr("colo", label=_("Colocation"))
    city = attrs.TextAttr("city")
    manufacturer = attrs.TextAttr("manufacturer")
    model = attrs.TextAttr("model")
    software = attrs.TextAttr("software")
    pdb_facility_id = attrs.NumericAttr("pdb_facility_id", label=_("PeeringDB facility"))
    site = attrs.RelatedObjectAttr("site", linkify=True, label=_("Site (PeeringDB facility)"))
    hostname = attrs.TextAttr("hostname", style="font-monospace", copy_button=True)
    management_ip = attrs.TextAttr("management_ip", label=_("Management IP"), style="font-monospace", copy_button=True)
    last_polled = attrs.DateTimeAttr("last_polled", label=_("Last polled"), spec="minutes")
    status = attrs.ChoiceAttr("status")


_synced_views(
    Switch, filtersets.SwitchFilterSet, forms.SwitchFilterForm, tables.SwitchTable,
    forms.SwitchMappingForm, forms.SwitchBulkEditForm,
    Switch.objects.annotate(
        port_count=count_related(SwitchPort, "switch"), connection_count=count_related(MemberConnection, "switches"),
    ),
)


@register_model_view(Switch)
class SwitchView(SyncedDetailView):
    queryset = Switch.objects.all()
    layout = layout.SimpleLayout(
        left_panels=[SwitchPanel(), TagsPanel()],
        right_panels=[MappingPanel(), CustomFieldsPanel()],
        bottom_panels=[
            _table("MemberConnection", "switch_id", exclude=("switches",)),
            _table("SwitchPort", "switch_id", exclude=("switch", "device")),
        ],
    )


class SwitchPortPanel(panels.ObjectAttributesPanel):
    switch = attrs.RelatedObjectAttr("switch", linkify=True)
    name = attrs.TextAttr("name", style="font-monospace", copy_button=True)
    port_id = attrs.NumericAttr("port_id", label=_("Port ID"))
    port_type = attrs.TextAttr("port_type", label=_("Type"))
    in_use = attrs.BooleanAttr("in_use", label=_("In use"))
    customer_name = attrs.TextAttr("customer_name", label=_("Customer (IXP Manager)"))
    member = attrs.RelatedObjectAttr("member", linkify=True)
    connection = attrs.RelatedObjectAttr("connection", linkify=True)
    status = attrs.ChoiceAttr("status")


_synced_views(
    SwitchPort, filtersets.SwitchPortFilterSet, forms.SwitchPortFilterForm, tables.SwitchPortTable,
    forms.SwitchPortMappingForm, forms.SwitchPortBulkEditForm,
)


@register_model_view(SwitchPort)
class SwitchPortView(SyncedDetailView):
    queryset = SwitchPort.objects.all()
    layout = layout.SimpleLayout(left_panels=[SwitchPortPanel(), TagsPanel()], right_panels=[MappingPanel(), CustomFieldsPanel()])


class MemberPanel(panels.ObjectAttributesPanel):
    instance = attrs.RelatedObjectAttr("instance", linkify=True)
    asn = attrs.NumericAttr("asn", label=_("ASN"))
    name = attrs.TextAttr("name")
    member_type = attrs.TextAttr("member_type", label=_("Member type"))
    peering_policy = attrs.TextAttr("peering_policy", label=_("Peering policy"))
    website = attrs.TextAttr("website")
    member_since = attrs.DateTimeAttr("member_since", label=_("Member since"), spec="minutes")
    in_manrs = attrs.BooleanAttr("in_manrs", label=_("MANRS"))
    is_reseller = attrs.BooleanAttr("is_reseller", label=_("Reseller"))
    is_resold = attrs.BooleanAttr("is_resold", label=_("Resold"))
    ixpm_tags = attrs.TemplatedAttr(
        "ixpm_tags", label=_("IXP Manager tags"), template_name="netbox_ixpmanager/inc/ixpm_tags.html"
    )
    customer_id = attrs.NumericAttr("customer_id", label=_("Customer ID"))
    status = attrs.ChoiceAttr("status")


_synced_views(
    Member, filtersets.MemberFilterSet, forms.MemberFilterForm, tables.MemberTable,
    forms.MemberMappingForm, forms.MemberBulkEditForm,
    Member.objects.annotate(connection_count=count_related(MemberConnection, "member")),
)


@register_model_view(Member)
class MemberView(SyncedDetailView):
    queryset = Member.objects.all()
    layout = layout.SimpleLayout(
        left_panels=[MemberPanel(), TagsPanel()],
        right_panels=[MappingPanel(), CustomFieldsPanel()],
        bottom_panels=[
            _table("MemberConnection", "member_id", exclude=("member",)),
            _table("SwitchPort", "member_id", exclude=("member",)),
            _table("MemberContact", "member_id", exclude=("member", "instance")),
        ],
    )


class MemberConnectionPanel(panels.ObjectAttributesPanel):
    member = attrs.RelatedObjectAttr("member", linkify=True)
    peering_lan = attrs.RelatedObjectAttr("peering_lan", linkify=True, label=_("Peering LAN"))
    state = attrs.TextAttr("state")
    ipv4_address = attrs.TextAttr("ipv4_address", label=_("IPv4 address"), style="font-monospace", copy_button=True)
    ipv6_address = attrs.TextAttr("ipv6_address", label=_("IPv6 address"), style="font-monospace", copy_button=True)
    ipv4_hostname = attrs.TextAttr("ipv4_hostname", label=_("IPv4 hostname"), style="font-monospace", copy_button=True)
    ipv6_hostname = attrs.TextAttr("ipv6_hostname", label=_("IPv6 hostname"), style="font-monospace", copy_button=True)
    ipv4_routeserver = attrs.BooleanAttr("ipv4_routeserver", label=_("IPv4 route server client"))
    ipv6_routeserver = attrs.BooleanAttr("ipv6_routeserver", label=_("IPv6 route server client"))
    ipv4_max_prefix = attrs.NumericAttr("ipv4_max_prefix", label=_("IPv4 max prefixes"))
    ipv6_max_prefix = attrs.NumericAttr("ipv6_max_prefix", label=_("IPv6 max prefixes"))
    as_macro = attrs.TextAttr("as_macro", label=_("AS macro"), style="font-monospace")
    mac_addresses = attrs.ArrayAttr("mac_addresses", label=_("MAC addresses"))
    switches = attrs.RelatedObjectListAttr("switches", linkify=True)
    ports = attrs.TemplatedAttr(
        "port_count", label=_("Ports"), template_name="netbox_ixpmanager/inc/connection_ports.html"
    )
    status = attrs.ChoiceAttr("status")


_synced_views(
    MemberConnection, filtersets.MemberConnectionFilterSet, forms.MemberConnectionFilterForm,
    tables.MemberConnectionTable, forms.MemberConnectionMappingForm, forms.MemberConnectionBulkEditForm,
)


@register_model_view(MemberConnection)
class MemberConnectionView(SyncedDetailView):
    queryset = MemberConnection.objects.all()
    layout = layout.SimpleLayout(
        left_panels=[MemberConnectionPanel(), TagsPanel()],
        right_panels=[MappingPanel(), CustomFieldsPanel()],
        bottom_panels=[_table("SwitchPort", "connection_id", exclude=("connection", "member"))],
    )


class MemberContactPanel(panels.ObjectAttributesPanel):
    instance = attrs.RelatedObjectAttr("instance", linkify=True)
    source = attrs.ChoiceAttr("source")
    member = attrs.RelatedObjectAttr("member", linkify=True)
    name = attrs.TextAttr("name")
    email = attrs.TextAttr("email", label=_("E-mail"), copy_button=True)
    phone = attrs.TextAttr("phone", copy_button=True)
    hours = attrs.TextAttr("hours")
    status = attrs.ChoiceAttr("status")


_synced_views(
    MemberContact, filtersets.MemberContactFilterSet, forms.MemberContactFilterForm, tables.MemberContactTable,
    forms.MemberContactMappingForm, forms.MemberContactBulkEditForm,
)


@register_model_view(MemberContact)
class MemberContactView(SyncedDetailView):
    queryset = MemberContact.objects.all()
    layout = layout.SimpleLayout(
        left_panels=[MemberContactPanel(), TagsPanel()], right_panels=[MappingPanel(), CustomFieldsPanel()]
    )


#
# Tag and member type mappings (instance settings)
#

def _settings_views(model, filterset, filterset_form, table, form, import_form, panel):
    @register_model_view(model, "list", path="", detail=False)
    class ListView(generic.ObjectListView):
        queryset = model.objects.all()
        actions = (AddObject, BulkImport, BulkExport, BulkDelete)

    ListView.filterset, ListView.filterset_form, ListView.table = filterset, filterset_form, table

    @register_model_view(model)
    class DetailView(generic.ObjectView):
        queryset = model.objects.all()
        layout = layout.SimpleLayout(left_panels=[panel()], right_panels=[TagsPanel()])

    @register_model_view(model, "add", detail=False)
    @register_model_view(model, "edit")
    class EditView(generic.ObjectEditView):
        queryset = model.objects.all()

    EditView.form = form

    @register_model_view(model, "bulk_import", path="import", detail=False)
    class ImportView(generic.BulkImportView):
        queryset = model.objects.all()

    ImportView.model_form = import_form

    @register_model_view(model, "delete")
    class DeleteView(generic.ObjectDeleteView):
        queryset = model.objects.all()

    @register_model_view(model, "bulk_delete", path="delete", detail=False)
    class BulkDeleteView(generic.BulkDeleteView):
        queryset = model.objects.all()

    BulkDeleteView.filterset, BulkDeleteView.table = filterset, table


class TagMappingPanel(panels.ObjectAttributesPanel):
    instance = attrs.RelatedObjectAttr("instance", linkify=True)
    ixpm_tag = attrs.TextAttr("ixpm_tag", label=_("IXP Manager tag"))
    tag = attrs.RelatedObjectAttr("tag", linkify=True, label=_("NetBox tag"))


class MemberTypeMappingPanel(panels.ObjectAttributesPanel):
    instance = attrs.RelatedObjectAttr("instance", linkify=True)
    member_type = attrs.TextAttr("member_type", label=_("Member type"))
    tenant_group = attrs.RelatedObjectAttr("tenant_group", linkify=True, label=_("Tenant group"))


_settings_views(
    TagMapping, filtersets.TagMappingFilterSet, forms.TagMappingFilterForm, tables.TagMappingTable,
    forms.TagMappingForm, forms.TagMappingImportForm, TagMappingPanel,
)
_settings_views(
    MemberTypeMapping, filtersets.MemberTypeMappingFilterSet, forms.MemberTypeMappingFilterForm,
    tables.MemberTypeMappingTable, forms.MemberTypeMappingForm, forms.MemberTypeMappingImportForm,
    MemberTypeMappingPanel,
)


#
# Drift findings
#

class AcknowledgeFindings(ObjectAction):
    name = "acknowledge"
    label = _("Acknowledge")
    multi = True
    permissions_required = {"change"}
    template_name = "netbox_ixpmanager/buttons/acknowledge.html"


class ReopenFindings(ObjectAction):
    name = "acknowledge"
    label = _("Undo acknowledge")
    multi = True
    permissions_required = {"change"}
    template_name = "netbox_ixpmanager/buttons/reopen.html"


@register_model_view(DriftFinding, "list", path="", detail=False)
class DriftFindingListView(generic.ObjectListView):
    queryset = DriftFinding.objects.select_related("instance", "object_type", "acknowledged_by").prefetch_related(
        "related_object", "tags"
    )
    filterset = filtersets.DriftFindingFilterSet
    filterset_form = forms.DriftFindingFilterForm
    table = tables.DriftFindingTable
    actions = (BulkExport, AcknowledgeFindings, ReopenFindings, BulkDelete)


class DriftFindingPanel(panels.ObjectAttributesPanel):
    instance = attrs.RelatedObjectAttr("instance", linkify=True)
    severity = attrs.ChoiceAttr("severity")
    kind = attrs.ChoiceAttr("kind")
    related_object = attrs.RelatedObjectAttr("related_object", label=_("Object"), linkify=True)
    object_repr = attrs.TextAttr("object_repr", label=_("Object (when last seen)"))
    message = attrs.TextAttr("message")
    status = attrs.ChoiceAttr("status")
    first_seen = attrs.DateTimeAttr("first_seen", label=_("First seen"), spec="minutes")
    last_seen = attrs.DateTimeAttr("last_seen", label=_("Last seen"), spec="minutes")
    resolved_at = attrs.DateTimeAttr("resolved_at", label=_("Resolved"), spec="minutes")
    acknowledged_by = attrs.TextAttr("acknowledged_by", label=_("Acknowledged by"))
    acknowledged_at = attrs.DateTimeAttr("acknowledged_at", label=_("Acknowledged"), spec="minutes")


@register_model_view(DriftFinding)
class DriftFindingView(generic.ObjectView):
    queryset = DriftFinding.objects.all()
    template_name = "netbox_ixpmanager/driftfinding.html"
    actions = (DeleteObject,)
    layout = layout.SimpleLayout(left_panels=[DriftFindingPanel(), TagsPanel()], right_panels=[CustomFieldsPanel()])


@register_model_view(DriftFinding, "acknowledge", path="acknowledge", detail=False)
class DriftFindingAcknowledgeView(GetReturnURLMixin, BaseMultiObjectView):
    """POST pk=...: _acknowledge sets open findings to acknowledged, _reopen sets acknowledged ones back to open."""

    queryset = DriftFinding.objects.all()

    def get_required_permission(self):
        return get_permission_for_model(DriftFinding, "change")

    def get(self, request):
        return redirect(self.get_return_url(request))

    def post(self, request):
        reopen = "_reopen" in request.POST
        done = 0
        with transaction.atomic():
            for finding in selected(request, self.queryset):
                done += finding.reopen() if reopen else finding.acknowledge(request.user)
        text = _("{n} findings open again") if reopen else _("{n} findings acknowledged")
        messages.success(request, text.format(n=done))
        return redirect(self.get_return_url(request))


@register_model_view(DriftFinding, "delete")
class DriftFindingDeleteView(generic.ObjectDeleteView):
    queryset = DriftFinding.objects.all()


@register_model_view(DriftFinding, "bulk_delete", path="delete", detail=False)
class DriftFindingBulkDeleteView(generic.BulkDeleteView):
    queryset = DriftFinding.objects.all()
    filterset = filtersets.DriftFindingFilterSet
    table = tables.DriftFindingTable

