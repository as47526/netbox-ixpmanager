"""Mappings between plugin objects and NetBox objects.

A mapping is a foreign key on a plugin object (Switch.device, Member.tenant, ...) that only a user sets: in the
edit form, by bulk edit, through the REST API or by confirming a suggestion. The sync never sets or clears one,
and a deleted NetBox object clears it (SET_NULL). Suggestions and planned creations are shown for review and
apply only to what the user confirms; nothing is mapped automatically (design decision 14).
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from django.db.models import Model, Q
from django.utils.text import slugify
from django.utils.translation import gettext_lazy as _
from utilities.templatetags.helpers import humanize_speed

from .choices import ContactSourceChoices
from .models import (
    Member,
    MemberConnection,
    MemberContact,
    MemberTypeMapping,
    PeeringLAN,
    Switch,
    SwitchPort,
    TagMapping,
)

LEGAL_FORMS = {
    "ab", "ag", "as", "bv", "co", "company", "corp", "corporation", "ev", "gbr", "gmbh", "haftungsbeschrankt",
    "inc", "kg", "kgaa", "limited", "llc", "ltd", "mbh", "ohg", "oy", "plc", "sa", "sarl", "sas", "se", "spa",
    "srl", "ug",
}


@dataclass(frozen=True)
class Suggestion:
    target: Model
    reason: str


@dataclass(frozen=True)
class Plan:
    """A NetBox object the plugin would create for a mapping, described for the confirmation page."""

    text: str
    create: Callable[[], Model]


MAX_INT32 = 2_147_483_647


@dataclass(frozen=True)
class MappingField:
    model: type
    name: str
    suggest: Callable[[Any, Any], list[Suggestion]]
    plan: Callable[[Any], Plan | None] | None = None
    option: str | None = None  # instance field that must be on before the plugin creates objects for this mapping
    extra_add: tuple[str, ...] = ()  # further add permissions the creation needs, such as circuit terminations

    @property
    def field(self):
        return self.model._meta.get_field(self.name)

    @property
    def label(self):
        return self.field.verbose_name

    @property
    def target_model(self):
        return self.field.related_model


def instance_of(obj):
    if isinstance(obj, (Member, MemberContact)):
        return obj.instance
    if isinstance(obj, MemberConnection):
        return obj.member.instance
    if isinstance(obj, SwitchPort):
        return obj.switch.infrastructure.instance
    return obj.infrastructure.instance


def _qs(model, user):
    """Objects of a NetBox model that the user may see (all of them without a user, for jobs and tests)."""
    qs = model.objects.all()
    return qs.restrict(user, "view") if user is not None else qs


def _unique(suggestions: list[Suggestion]) -> list[Suggestion]:
    seen, out = set(), []
    for s in suggestions:
        if s.target.pk not in seen:
            seen.add(s.target.pk)
            out.append(s)
    return out


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def _model_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (value or "").lower())


def company_key(name: str) -> str:
    """A company name without legal form and punctuation, for comparing member and tenant names."""
    words = re.sub(r"[^a-z0-9 ]", " ", (name or "").lower().replace("ä", "a").replace("ö", "o").replace("ü", "u")).split()
    return " ".join(w for w in words if w not in LEGAL_FORMS)


def names_member(text: str, member: Member) -> bool:
    """Whether a text such as an interface description names the member: its name (as whole words, without legal
    form) or AS<number>."""
    words = f" {company_key(text)} "
    key = company_key(member.name)
    return bool(key and f" {key} " in words) or f" as{member.asn} " in words


def interface_speed(interface) -> int | None:
    """Speed of a NetBox interface in Kbps: the speed field, else the type (10gbase-x-sfpp, 1000base-t, ...)."""
    if interface.speed:
        return interface.speed
    match = re.match(r"(\d+)(g?)base", interface.type or "")
    if match:
        return int(match.group(1)) * (1000_000 if match.group(2) else 1000)
    return None


def port_speed(port: SwitchPort) -> int | None:
    """Speed of a switch port in Kbps: the port speed of its connection in the export, where all its ports agree."""
    return port.connection.port_speed if port.connection_id else None


#
# Suggestions
#

def suggest_switch_device(sw: Switch, user=None) -> list[Suggestion]:
    from dcim.models import Device

    if sw.mapping_ignored:
        return []
    devices = _qs(Device, user).exclude(
        pk__in=Switch.objects.filter(device__isnull=False).exclude(pk=sw.pk).values("device")
    )
    out = [Suggestion(d, _("same name")) for d in devices.filter(name__iexact=sw.name)]
    if sw.management_ip:  # superuser key
        ip = str(sw.management_ip)
        out += [Suggestion(d, _("same management IP")) for d in devices.filter(
            Q(primary_ip4__address__net_host=ip) | Q(primary_ip6__address__net_host=ip) | Q(oob_ip__address__net_host=ip)
            | Q(interfaces__ip_addresses__address__net_host=ip)
        ).distinct()]
    hostname = (sw.hostname or "").strip().rstrip(".")
    if hostname and hostname.lower() != sw.name.lower() and not _is_ip(hostname):
        out += [Suggestion(d, _("same hostname")) for d in devices.filter(
            Q(name__iexact=hostname) | Q(primary_ip4__dns_name__iexact=hostname)
            | Q(primary_ip6__dns_name__iexact=hostname) | Q(oob_ip__dns_name__iexact=hostname)
            | Q(interfaces__ip_addresses__dns_name__iexact=hostname)
        ).distinct()]
    site, model = sw.site, _model_key(sw.model)
    if site is not None and len(model) >= 6:
        for d in devices.filter(site=site).select_related("device_type"):
            dt = _model_key(d.device_type.model)
            if len(dt) >= 6 and (model.startswith(dt) or dt.startswith(model)):
                out.append(Suggestion(d, _("same model at the site of the PeeringDB facility")))
    return _unique(out)


def suggest_member_tenant(m: Member, user=None) -> list[Suggestion]:
    from ipam.models import ASN
    from tenancy.models import Tenant

    out = []
    asn = m.netbox_asn or ASN.objects.filter(asn=m.asn).select_related("tenant").first()
    if asn is not None and asn.tenant_id and _qs(Tenant, user).filter(pk=asn.tenant_id).exists():
        out.append(Suggestion(asn.tenant, _("tenant of the ASN object")))
    if m.name:
        tenants = _qs(Tenant, user)
        out += [Suggestion(t, _("same name")) for t in tenants.filter(name__iexact=m.name)]
        key = company_key(m.name)
        longest = max(key.split(), key=len, default="")
        if len(longest) >= 4:
            out += [
                Suggestion(t, _("similar name")) for t in tenants.filter(name__icontains=longest)
                if company_key(t.name) == key
            ]
    return _unique(out)


def suggest_member_asn(m: Member, user=None) -> list[Suggestion]:
    from ipam.models import ASN

    return [Suggestion(a, _("same number")) for a in _qs(ASN, user).filter(asn=m.asn)]


def _suggest_prefix(family: int):
    def suggest(lan: PeeringLAN, user=None) -> list[Suggestion]:
        from ipam.models import Prefix

        net = lan.ipv4_prefix if family == 4 else lan.ipv6_prefix
        if not net:
            return []
        return [Suggestion(p, _("same prefix")) for p in _qs(Prefix, user).filter(prefix=str(net))]
    return suggest


def suggest_lan_vlan(lan: PeeringLAN, user=None) -> list[Suggestion]:
    from ipam.models import VLAN

    out = []
    for prefix in (lan.ipv4_netbox_prefix, lan.ipv6_netbox_prefix):
        if prefix is not None and prefix.vlan_id and _qs(VLAN, user).filter(pk=prefix.vlan_id).exists():
            out.append(Suggestion(prefix.vlan, _("VLAN of the mapped prefix")))
    if lan.vid:
        out += [Suggestion(v, _("same VID")) for v in _qs(VLAN, user).filter(vid=lan.vid).order_by("pk")]
    return _unique(out)


def _suggest_address(family: int):
    def suggest(conn: MemberConnection, user=None) -> list[Suggestion]:
        from ipam.models import IPAddress

        ip = conn.ipv4_address if family == 4 else conn.ipv6_address
        if not ip:
            return []
        return [Suggestion(a, _("same address")) for a in _qs(IPAddress, user).filter(address__net_host=ip)]
    return suggest


def circuit_id(conn: MemberConnection) -> str:
    """Circuit ID of a circuit the plugin creates for a connection; stable while the connection exists."""
    return f"{conn.peering_lan.infrastructure.shortname}-AS{conn.member.asn}-{conn.pk}"[:100]


def suggest_connection_circuit(conn: MemberConnection, user=None) -> list[Suggestion]:
    from circuits.models import Circuit

    instance = conn.member.instance
    if instance.circuit_provider_id is None:
        return []
    circuits = _qs(Circuit, user).filter(provider=instance.circuit_provider).exclude(
        pk__in=MemberConnection.objects.filter(circuit__isnull=False).exclude(pk=conn.pk).values("circuit")
    )
    out = [Suggestion(c, _("same circuit ID")) for c in circuits.filter(cid=circuit_id(conn))]
    if conn.member.tenant_id:
        same = circuits.filter(tenant=conn.member.tenant_id)
        if instance.circuit_type_id:
            same = same.filter(type=instance.circuit_type_id)
        out += [Suggestion(c, _("provider and tenant of the member")) for c in same]
    return _unique(out)


def suggest_port_interface(port: SwitchPort, user=None) -> list[Suggestion]:
    """Interfaces of the switch's device: same name (IXP Manager names polled ports by ifName), then interfaces
    whose description names the port's member, those with the port's speed first."""
    from dcim.models import Interface

    sw = port.switch
    if sw.device_id is None:
        return []
    interfaces = _qs(Interface, user).filter(device=sw.device_id).exclude(
        pk__in=SwitchPort.objects.filter(interface__isnull=False).exclude(pk=port.pk).values("interface")
    )
    out = [Suggestion(i, _("same name")) for i in interfaces.filter(name__iexact=port.name)] if port.name else []
    if port.member is not None:
        speed = port_speed(port)
        named = [i for i in interfaces.exclude(description="") if names_member(i.description, port.member)]
        named.sort(key=lambda i: not (speed and interface_speed(i) == speed))  # stable: keeps the interface order
        for i in named:
            fits = speed and interface_speed(i) == speed
            out.append(Suggestion(i, _("description names the member, same speed") if fits
                                  else _("description names the member")))
    return _unique(out)


def suggest_contact(c: MemberContact, user=None) -> list[Suggestion]:
    from tenancy.models import Contact

    contacts = _qs(Contact, user)
    out = [Suggestion(x, _("same e-mail")) for x in contacts.filter(email__iexact=c.email)] if c.email else []
    if c.source == ContactSourceChoices.USER and c.name:
        out += [Suggestion(x, _("same name")) for x in contacts.filter(name__iexact=c.name)]
    return _unique(out)


#
# Objects the plugin may create (only with the instance option on, and only what a user confirms)
#

def _tags_for(member: Member):
    return [tm.tag for tm in TagMapping.objects.filter(instance=member.instance, ixpm_tag__in=list(member.ixpm_tags or {}))]


def plan_member_tenant(m: Member) -> Plan | None:
    from tenancy.models import Tenant

    name = (m.name or f"AS{m.asn}")[:100]
    if Tenant.objects.filter(name__iexact=name).exists():
        return None  # the existing tenant is a suggestion instead
    slug = slugify(name)[:100] or f"as{m.asn}"
    if Tenant.objects.filter(slug=slug).exists():
        slug = f"{slug[:90]}-as{m.asn}"
    group = MemberTypeMapping.objects.filter(instance=m.instance, member_type=m.member_type).first()
    tags = _tags_for(m)

    def create():
        tenant = Tenant(name=name, slug=slug, group=group.tenant_group if group else None, description=f"AS{m.asn}")
        tenant.full_clean()
        tenant.save()
        if tags:
            tenant.tags.add(*tags)
        return tenant

    details = [str(_("group {group}")).format(group=group.tenant_group)] if group else []
    if tags:
        details.append(str(_("tags {tags}")).format(tags=", ".join(str(t) for t in tags)))
    text = str(_("Tenant {name}")).format(name=name) + (f" ({'; '.join(details)})" if details else "")
    return Plan(text, create)


def plan_member_asn(m: Member) -> Plan | None:
    from ipam.models import ASN

    rir = m.instance.asn_rir
    if rir is None or ASN.objects.filter(asn=m.asn).exists():
        return None

    def create():
        asn = ASN(asn=m.asn, rir=rir, tenant=m.tenant, description=(m.name or "")[:200])
        asn.full_clean()
        asn.save()
        return asn

    return Plan(str(_("ASN {asn} (RIR {rir}, tenant {tenant})")).format(asn=m.asn, rir=rir, tenant=m.tenant or "-"), create)


def _plan_address(family: int):
    def plan(conn: MemberConnection) -> Plan | None:
        from ipam.models import IPAddress

        lan = conn.peering_lan
        ip, net = (conn.ipv4_address, lan.ipv4_prefix) if family == 4 else (conn.ipv6_address, lan.ipv6_prefix)
        if not ip or not net or IPAddress.objects.filter(address__net_host=ip).exists():
            return None
        prefix = lan.ipv4_netbox_prefix if family == 4 else lan.ipv6_netbox_prefix
        address = f"{ip}/{net.prefixlen}"
        tenant = conn.member.tenant

        def create():
            obj = IPAddress(
                address=address, vrf=prefix.vrf if prefix else None, tenant=tenant,
                description=str(conn.member)[:200],
            )
            obj.full_clean()
            obj.save()
            return obj

        vrf = prefix.vrf if prefix and prefix.vrf_id else _("global")
        return Plan(str(_("IP address {address} (VRF {vrf}, tenant {tenant})")).format(
            address=address, vrf=vrf, tenant=tenant or "-"), create)
    return plan


def connection_site(conn: MemberConnection):
    """Site of the connection's switch: the mapped device's site, else the site of its PeeringDB facility."""
    for sw in conn.switches.order_by("switch_id").select_related("device__site"):
        site = sw.device.site if sw.device_id else sw.site
        if site is not None:
            return site
    return None


def plan_connection_circuit(conn: MemberConnection) -> Plan | None:
    from circuits.models import Circuit, CircuitTermination

    instance = conn.member.instance
    if instance.circuit_provider is None or instance.circuit_type is None:
        return None
    cid = circuit_id(conn)
    if Circuit.objects.filter(provider=instance.circuit_provider, cid=cid).exists():
        return None
    # commit rate and port speed of NetBox are 32-bit integers (Kbps): a faster connection leaves them empty
    speed = conn.speed if conn.speed is not None and conn.speed <= MAX_INT32 else None
    site = connection_site(conn)

    def create():
        circuit = Circuit(
            cid=cid, provider=instance.circuit_provider, type=instance.circuit_type, tenant=conn.member.tenant,
            commit_rate=speed, description=f"{conn.member} {conn.peering_lan}"[:200],
        )
        circuit.full_clean()
        circuit.save()
        if site is not None:
            term = CircuitTermination(circuit=circuit, term_side="A", termination=site, port_speed=speed)
            term.full_clean()
            term.save()
        return circuit

    return Plan(str(_("Circuit {cid} ({provider}, {type}, tenant {tenant}, {speed}, A side {site})")).format(
        cid=cid, provider=instance.circuit_provider, type=instance.circuit_type, tenant=conn.member.tenant or "-",
        speed=humanize_speed(speed) or "-", site=site or "-"), create)


def contact_name(c: MemberContact) -> str:
    if c.source == ContactSourceChoices.EXPORT:
        return str(_("{member} peering and NOC")).format(member=c.name)[:100]
    return (c.name or c.email)[:100]


def plan_contact(c: MemberContact) -> Plan | None:
    from tenancy.models import Contact, ContactAssignment

    if not (c.name or c.email) or (c.email and Contact.objects.filter(email__iexact=c.email).exists()):
        return None  # an existing contact with this e-mail is a suggestion instead
    role = c.instance.contact_role
    tenant = c.member.tenant if c.member is not None else None
    name = contact_name(c)
    description = f"IXP Manager {c.instance}: {c.get_source_display()}" + (f", {c.hours}" if c.hours else "")

    def create():
        contact = Contact(name=name, email=c.email, phone=c.phone, description=description[:200])
        contact.full_clean()
        contact.save()
        if tenant is not None and role is not None:
            assignment = ContactAssignment(object=tenant, contact=contact, role=role)
            assignment.full_clean()
            assignment.save()
        return contact

    assigned = (str(_("assigned to {tenant} as {role}")).format(tenant=tenant, role=role)
                if tenant is not None and role is not None else str(_("no assignment, the member has no tenant")))
    return Plan(str(_("Contact {name} ({email}; {assigned})")).format(name=name, email=c.email or "-", assigned=assigned),
                create)


MAPPINGS: dict[type, tuple[MappingField, ...]] = {
    Switch: (MappingField(Switch, "device", suggest_switch_device),),
    SwitchPort: (MappingField(SwitchPort, "interface", suggest_port_interface),),
    PeeringLAN: (
        MappingField(PeeringLAN, "ipv4_netbox_prefix", _suggest_prefix(4)),
        MappingField(PeeringLAN, "ipv6_netbox_prefix", _suggest_prefix(6)),
        MappingField(PeeringLAN, "netbox_vlan", suggest_lan_vlan),
    ),
    Member: (
        MappingField(Member, "tenant", suggest_member_tenant, plan_member_tenant, "create_tenants"),
        MappingField(Member, "netbox_asn", suggest_member_asn, plan_member_asn, "create_asns"),
    ),
    MemberContact: (
        MappingField(
            MemberContact, "contact", suggest_contact, plan_contact, "create_contacts", ("tenancy.add_contactassignment",),
        ),
    ),
    MemberConnection: (
        MappingField(MemberConnection, "ipv4_netbox_address", _suggest_address(4), _plan_address(4), "create_ip_addresses"),
        MappingField(MemberConnection, "ipv6_netbox_address", _suggest_address(6), _plan_address(6), "create_ip_addresses"),
        MappingField(
            MemberConnection, "circuit", suggest_connection_circuit, plan_connection_circuit, "create_circuits",
            ("circuits.add_circuittermination",),
        ),
    ),
}


def mapping_fields(model) -> tuple[MappingField, ...]:
    return MAPPINGS.get(model, ())


def open_suggestions(obj, user=None) -> list[tuple[MappingField, list[Suggestion]]]:
    """Suggestions for every mapping of obj that is still empty (and not ignored)."""
    out = []
    for mf in mapping_fields(type(obj)):
        if getattr(obj, f"{mf.name}_id") is None:
            found = mf.suggest(obj, user)
            if found:
                out.append((mf, found))
    return out


def open_plans(obj, user=None) -> list[tuple[MappingField, Plan]]:
    """What the plugin could create for the empty mappings of obj, where the instance allows it and the user may."""
    out = []
    instance = instance_of(obj)
    for mf in mapping_fields(type(obj)):
        if mf.plan is None or not getattr(instance, mf.option) or getattr(obj, f"{mf.name}_id") is not None:
            continue
        target = mf.target_model._meta
        if user is not None and not user.has_perms([f"{target.app_label}.add_{target.model_name}", *mf.extra_add]):
            continue
        plan = mf.plan(obj)
        if plan is not None:
            out.append((mf, plan))
    return out
