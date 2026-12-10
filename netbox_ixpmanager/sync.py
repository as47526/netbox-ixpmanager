"""Sync of one IXP Manager instance into the plugin models.

The IX-F export comes with every access level; switch details, switch ports and users only with a superuser key
(details.py). The sync writes only what IXP Manager says and the NetBox tags of the instance's tag mappings; it
never sets or clears a mapping to a NetBox object (mappings.py). Contacts are kept only as far as the plugin
setting contacts allows; contacts of a source the setting excludes are deleted, not marked removed.

What a run could not read (ports of a switch, users, the role addresses of a public export) stays as it is; only
what was read and is gone is marked removed. The caller owns the transaction: the job
runs a dry run inside a transaction that it rolls back, and a real run inside NetBox's request processors so
that changelog and event rules see the changes.
"""

from __future__ import annotations

import collections
import datetime
import ipaddress
from typing import Any

from django.db.models import Q
from django.utils.dateparse import parse_datetime

from .choices import ContactSourceChoices, ContactsSettingChoices, SyncStatusChoices
from .client import ACCESS_PUBLIC, ACCESS_USER, IXFExport
from .details import Details
from .models import (
    Infrastructure,
    IXPManagerInstance,
    Member,
    MemberConnection,
    MemberContact,
    PeeringLAN,
    Switch,
    SwitchPort,
    TagMapping,
)

ACTIVE, REMOVED = SyncStatusChoices.ACTIVE, SyncStatusChoices.REMOVED
EXPORT, USER = ContactSourceChoices.EXPORT, ContactSourceChoices.USER
MAX_CHANGES = 500  # change lines kept in the job data
MODELS = (Infrastructure, PeeringLAN, Switch, SwitchPort, Member, MemberConnection, MemberContact)
# contact sources each value of the setting contacts keeps
CONTACT_SOURCES = {
    ContactsSettingChoices.NONE: (),
    ContactsSettingChoices.ROLES: (EXPORT,),
    ContactsSettingChoices.ALL: (EXPORT, USER),
}


class SyncResult:
    def __init__(self, dry_run: bool) -> None:
        self.dry_run = dry_run
        self.counts: dict[str, collections.Counter] = {m._meta.model_name: collections.Counter() for m in MODELS}
        self.changes: list[str] = []
        self.dropped = 0
        self.warnings: list[str] = []
        self.drift: dict[str, int] = {}  # findings opened, changed, resolved, ... (drift.record)

    def record(self, obj: Any, action: str, detail: str = "") -> None:
        self.counts[obj._meta.model_name][action] += 1
        if action == "unchanged":
            return
        if len(self.changes) < MAX_CHANGES:
            # contacts by key only: job data is visible to everyone who may view jobs
            label = obj.key if isinstance(obj, MemberContact) else obj
            self.changes.append(f"{action} {obj._meta.verbose_name} {label}" + (f" ({detail})" if detail else ""))
        else:
            self.dropped += 1

    def as_dict(self) -> dict[str, Any]:
        return {
            "dry_run": self.dry_run,
            "counts": {model: dict(sorted(c.items())) for model, c in self.counts.items()},
            "changes": self.changes,
            "changes_not_listed": self.dropped,
            "warnings": self.warnings,
            "drift": self.drift,
        }

    def summary(self) -> str:
        parts = []
        for model, c in self.counts.items():
            if c:
                parts.append(model + ": " + ", ".join(f"{n} {action}" for action, n in sorted(c.items())))
        text = ("dry run, " if self.dry_run else "") + ("; ".join(parts) or "nothing in the export")
        if self.drift:
            text += "; drift findings: " + ", ".join(
                f"{self.drift.get(k, 0)} {k}" for k in ("opened", "changed", "resolved", "open", "acknowledged")
            )
        return text


def _text(value: Any, length: int) -> str:
    return str(value).strip()[:length] if value not in (None, "") else ""


def _when(value: Any) -> datetime.datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = parse_datetime(value.strip().replace(" ", "T"))
    except ValueError:
        parsed = None
    if parsed is None:
        try:
            parsed = datetime.datetime.combine(datetime.date.fromisoformat(value.strip()[:10]), datetime.time())
        except ValueError:
            return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=datetime.UTC)


def _flag(value: Any) -> bool | None:
    """True/False from the export (also 0/1), None when the export has no value (public view)."""
    return bool(value) if isinstance(value, (bool, int)) else None


def _tags(value: Any) -> dict[str, str]:
    """IXP Manager tags: an object {tag: display name}, or an empty list when a member has none."""
    if isinstance(value, dict):
        return {_text(k, 100): _text(v, 255) or _text(k, 100) for k, v in sorted(value.items()) if _text(k, 100)}
    if isinstance(value, list):  # PHP turns an empty map into []
        return {_text(k, 100): _text(k, 100) for k in value if isinstance(k, str) and _text(k, 100)}
    return {}


def _ip(value: Any) -> str | None:
    try:
        return str(ipaddress.ip_address(str(value).strip())) if value not in (None, "") else None
    except ValueError:
        return None


def _first(values: Any, length: int) -> str:
    return next((_text(v, length) for v in values or () if _text(v, length)), "")


def _same(current: Any, wanted: Any) -> bool:
    if current is None or wanted is None:
        return current is None and wanted is None
    if isinstance(wanted, str) and not isinstance(current, str):  # netaddr values of IPNetworkField
        return str(current) == wanted
    return current == wanted


def _ports(ports: list[Any], switches: dict[int, Switch]) -> dict[str, Any]:
    """Switches, number, speed per port and total speed (Kbps) of the export ports of a connection."""
    speeds = [p.if_speed * 1000 if isinstance(p.if_speed, int) and p.if_speed > 0 else None for p in ports]
    known = bool(speeds) and None not in speeds
    return {
        "switches": {switches[p.switch_id] for p in ports if p.switch_id in switches},
        "port_count": len(ports),
        "port_speed": speeds[0] if known and len(set(speeds)) == 1 else None,
        "speed": sum(speeds) if known else None,
    }


class Synchronizer:
    """Brings the plugin objects of one instance in line with an IX-F export."""

    def __init__(
        self,
        instance: IXPManagerInstance,
        export: IXFExport,
        *,
        level: str = ACCESS_USER,
        details: Details | None = None,
        contacts: str | None = None,
        dry_run: bool = False,
    ) -> None:
        self.instance = instance
        self.export = export
        self.level = level
        self.details = details  # None: no superuser data in this run
        self.contacts = contacts if contacts is not None else instance.contacts_setting
        self.result = SyncResult(dry_run)
        self.seen: dict[type, set[int]] = {m: set() for m in MODELS}
        self.ports_read: set[int] = set()  # switches (pk) whose ports were read completely
        self.contact_sources_read: set[str] = set()

    def run(self) -> SyncResult:
        lans: dict[tuple[int, int], PeeringLAN] = {}
        switches: dict[int, Switch] = {}  # IXP Manager switch id -> Switch
        members: list[tuple[Member, Any]] = []
        for ixp in self.export.ixps:
            infra = self._upsert(Infrastructure, {"instance": self.instance, "ixp_id": ixp.ixp_id}, {
                "ixf_id": ixp.ixf_id,
                "shortname": _text(ixp.shortname, 100),
                "name": _text(ixp.name, 255),
                "country": _text(ixp.country, 2).upper(),
                "peeringdb_id": ixp.peeringdb_id,
            })
            for vlan in ixp.vlans:
                values = {
                    "name": _text(vlan.name, 255),
                    "ipv4_prefix": str(vlan.ipv4_prefix) if vlan.ipv4_prefix else None,
                    "ipv6_prefix": str(vlan.ipv6_prefix) if vlan.ipv6_prefix else None,
                }
                vid = self.details.vlan_tags.get((ixp.ixp_id, vlan.id)) if self.details else None
                if vid is not None:  # else the last known VID stays
                    values["vid"] = vid
                if self.details is not None and (ixp.ixp_id, vlan.id) in self.details.hostnames:
                    values["hostnames_read"] = True  # else it stays as it was, like the hostnames
                lans[(ixp.ixp_id, vlan.id)] = self._upsert(
                    PeeringLAN, {"infrastructure": infra, "vlan_id": vlan.id}, values
                )
            for sw in ixp.switches:
                values = {
                    "name": _text(sw.name, 255),
                    "colo": _text(sw.colo, 255),
                    "city": _text(sw.city, 100),
                    "manufacturer": _text(sw.manufacturer, 100),
                    "model": _text(sw.model, 100),
                    "software": _text(sw.software, 100),
                    "pdb_facility_id": sw.pdb_facility_id,
                }
                detail = self.details.switches.get(sw.id) if self.details else None
                if detail is not None:  # without superuser data the last known details stay
                    values.update({
                        "hostname": _text(detail.get("hostname"), 255),
                        "management_ip": _ip(detail.get("ipv4addr")),
                        "last_polled": _when(detail.get("lastpolled")),
                    })
                switches[sw.id] = self._upsert(Switch, {"infrastructure": infra, "switch_id": sw.id}, values)

        tag_map = collections.defaultdict(set)  # IXP Manager tag -> NetBox tags
        for tm in TagMapping.objects.filter(instance=self.instance).select_related("tag"):
            tag_map[tm.ixpm_tag].add(tm.tag)
        mapped_tags = {t for tags in tag_map.values() for t in tags}
        asn_count = collections.Counter(m.asnum for m in self.export.members)
        customer_ids = self._customer_ids()
        for m in self.export.members:
            ixpm = m.extra.get("ixp_manager") if isinstance(m.extra.get("ixp_manager"), dict) else None
            name = _text(m.name, 255)
            lookup = {"instance": self.instance, "asn": m.asnum, "name": name}
            existing = Member.objects.filter(**lookup).first()
            if existing is None and asn_count[m.asnum] == 1:
                # a rename: the only member with this ASN in the export and in NetBox, not matched yet
                same_asn = list(Member.objects.filter(instance=self.instance, asn=m.asnum).exclude(pk__in=self.seen[Member]))
                if len(same_asn) == 1:
                    existing = same_asn[0]
            values = {"customer_id": customer_ids[name]} if name in customer_ids else {}  # else the known id stays
            if ixpm is not None:  # the public view has no ixp_manager block: the known flags stay
                values.update({k: _flag(ixpm.get(k)) for k in ("in_manrs", "is_reseller", "is_resold")})
            tags_read = ixpm is not None and "tags" in ixpm  # a key without the right to tags: the known tags stay
            if tags_read:
                values["ixpm_tags"] = _tags(ixpm["tags"])
            member = self._upsert(Member, lookup, {
                **values,
                "name": name,
                "member_type": _text(m.member_type, 50),
                "peering_policy": _text(m.peering_policy, 50),
                "website": _text(m.url, 500),
                "member_since": _when(m.member_since),
            }, existing)
            members.append((member, m))
            if mapped_tags and tags_read:
                self._apply_tags(member, {t for name in member.ixpm_tags for t in tag_map.get(name, ())}, mapped_tags)
            unnamed = 0
            for conn in m.connections:
                ports = _ports(conn.ports, switches)
                for att in conn.vlans:
                    lan = lans.get((conn.ixp_id, att.vlan_id))
                    if lan is None:  # parse_ixf checks references; kept as a guard
                        self.result.warnings.append(f"AS{m.asnum}: VLAN {att.vlan_id} of IXP {conn.ixp_id} unknown")
                        continue
                    v4 = str(att.ipv4.address) if att.ipv4 else None
                    v6 = str(att.ipv6.address) if att.ipv6 else None
                    if v4 or v6:
                        key = f"{v4 or '-'}|{v6 or '-'}"
                    else:
                        unnamed += 1
                        key = f"AS{m.asnum}#{unnamed}"
                    macs = sorted({mac for a in (att.ipv4, att.ipv6) if a for mac in a.mac_addresses})
                    macro = next((a.as_macro for a in (att.ipv4, att.ipv6) if a and a.as_macro), None)
                    names = self.details.hostnames.get((conn.ixp_id, att.vlan_id)) if self.details else None
                    hostnames = {} if names is None else {  # not read: the known hostnames stay
                        "ipv4_hostname": names.get(v4, "") if v4 else "",
                        "ipv6_hostname": names.get(v6, "") if v6 else "",
                    }
                    lookup = {"peering_lan": lan, "member": member, "key": key}
                    existing = MemberConnection.objects.filter(**lookup).first() or self._renumbered(lan, member, v4, v6)
                    self._upsert(MemberConnection, lookup, {
                        **hostnames,
                        "key": key,
                        "state": _text(conn.state, 50),
                        "ipv4_address": v4,
                        "ipv6_address": v6,
                        "ipv4_routeserver": bool(att.ipv4 and att.ipv4.routeserver),
                        "ipv6_routeserver": bool(att.ipv6 and att.ipv6.routeserver),
                        "ipv4_max_prefix": att.ipv4.max_prefix if att.ipv4 else None,
                        "ipv6_max_prefix": att.ipv6.max_prefix if att.ipv6 else None,
                        "as_macro": _text(macro, 255),
                        "mac_addresses": macs,
                        "port_count": ports["port_count"],
                        "port_speed": ports["port_speed"],
                        "speed": ports["speed"],
                    }, existing, m2m={"switches": ports["switches"]})
        if self.details is not None:
            self._sync_ports(switches)
        self._sync_contacts(members)
        self._mark_removed()
        return self.result

    def _renumbered(self, lan: PeeringLAN, member: Member, v4: str | None, v6: str | None) -> MemberConnection | None:
        """The connection of this member in this LAN that still has one of the two addresses, when the other one
        changed or was added (IPv6 added, IPv4 renumbered): the same connection, with its mappings. A connection is
        never handed to another member: an address that moves to another member is a new connection."""
        if not (v4 or v6):
            return None
        same = Q()
        if v4:
            same |= Q(ipv4_address=v4)
        if v6:
            same |= Q(ipv6_address=v6)
        found = list(
            MemberConnection.objects.filter(same, peering_lan=lan, member=member)
            .exclude(pk__in=self.seen[MemberConnection])[:2]
        )
        return found[0] if len(found) == 1 else None

    def _members_by_customer(self) -> dict[int, Member]:
        found = collections.defaultdict(list)
        for member in Member.objects.filter(pk__in=self.seen[Member], customer_id__isnull=False):
            found[member.customer_id].append(member)
        return {cid: ms[0] for cid, ms in found.items() if len(ms) == 1}

    def _customer_ids(self) -> dict[str, int]:
        """{member name: IXP Manager customer id}: the export has no customer ids, but the superuser data names the
        customer (id and name) of every port in use. Only names that occur once on both sides count."""
        if self.details is None:
            return {}
        names = collections.Counter(_text(m.name, 255) for m in self.export.members)
        ids = collections.defaultdict(set)
        for customer in self.details.port_customers.values():
            if isinstance(customer.get("id"), int):
                ids[_text(customer.get("name"), 255)].add(customer["id"])
        return {name: next(iter(found)) for name, found in ids.items() if len(found) == 1 and names[name] == 1}

    def _sync_ports(self, switches: dict[int, Switch]) -> None:
        details = self.details
        by_customer = self._members_by_customer()

        # connections per (member, switch): unambiguous only with exactly one
        conns = collections.defaultdict(set)
        for conn in MemberConnection.objects.filter(pk__in=self.seen[MemberConnection]).prefetch_related("switches"):
            for switch in conn.switches.all():
                conns[(conn.member_id, switch.pk)].add(conn)

        for switch_id, sw in switches.items():
            ports = details.ports.get(switch_id)
            if ports is None:
                continue  # not read: the ports of this switch stay as they are
            self.ports_read.add(sw.pk)
            for p in ports:
                port_id = p["id"]
                values = {
                    "name": _text(p.get("name"), 255),
                    "port_type": _text(p.get("type"), 50),
                    "in_use": bool(p.get("pi_id")),
                }
                if port_id in details.unread_customers:
                    existing = SwitchPort.objects.filter(switch=sw, port_id=port_id).first()
                    if existing is not None:  # keep what is known about the customer
                        self._upsert(SwitchPort, {"switch": sw, "port_id": port_id}, values, existing)
                        continue
                customer = details.port_customers.get(port_id)
                member = by_customer.get(customer.get("id")) if customer else None
                candidates = conns.get((member.pk, sw.pk), set()) if member else set()
                values.update({
                    "customer_name": _text(customer.get("name"), 255) if customer else "",
                    "member": member,
                    "connection": next(iter(candidates)) if len(candidates) == 1 else None,
                })
                self._upsert(SwitchPort, {"switch": sw, "port_id": port_id}, values)

    def _sync_contacts(self, members: list[tuple[Member, Any]]) -> None:
        keep = CONTACT_SOURCES.get(self.contacts, ())
        for contact in MemberContact.objects.filter(instance=self.instance).exclude(source__in=keep):
            self.result.record(contact, "deleted", f"setting contacts is {self.contacts}")
            contact.delete()

        if EXPORT in keep and self.level != ACCESS_PUBLIC:  # the public export has no contacts
            self.contact_sources_read.add(EXPORT)
            for member, m in members:
                email, phone = _first(m.contact_email, 254), _first(m.contact_phone, 50)
                if not email and not phone:
                    continue
                self._upsert(MemberContact, {"instance": self.instance, "key": f"export-{member.pk}"}, {
                    "source": EXPORT,
                    "member": member,
                    "name": member.name,
                    "email": email,
                    "phone": phone,
                    "hours": _text(m.extra.get("contact_hours"), 50),
                })

        users = self.details.users if self.details is not None else None
        if USER in keep and users is not None:
            self.contact_sources_read.add(USER)
            by_customer = self._members_by_customer()
            for u in users:
                if not isinstance(u.get("id"), int) or u.get("disabled"):
                    continue  # a disabled user counts as gone
                email = _text(u.get("email"), 254)
                self._upsert(MemberContact, {"instance": self.instance, "key": f"user-{u['id']}"}, {
                    "source": USER,
                    "member": by_customer.get(u.get("custid")),
                    "name": _text(u.get("name"), 255) or email,
                    "email": email,
                    "phone": _text(u.get("authorisedMobile"), 50),
                    "hours": "",
                })
        elif USER in keep:
            self.result.warnings.append("contacts: users need a superuser key; the user contacts stay as they are")

    def _upsert(
        self, model: type, lookup: dict[str, Any], values: dict[str, Any], existing: Any = None,
        m2m: dict[str, set] | None = None,
    ) -> Any:
        """Create or update; m2m: many-to-many fields and the objects they should hold."""
        m2m = m2m or {}
        obj = existing if existing is not None else model.objects.filter(**lookup).first()
        if obj is None:
            obj = model(**{**lookup, **values}, status=ACTIVE)
            obj.full_clean()
            obj.save()
            for field, wanted in m2m.items():
                if wanted:
                    getattr(obj, field).set(wanted)
            self.result.record(obj, "created")
        else:
            changed = [k for k, v in values.items() if not _same(getattr(obj, k), v)]
            if obj.status != ACTIVE:
                changed.append("status")
            changed_m2m = [f for f, wanted in m2m.items() if set(getattr(obj, f).all()) != set(wanted)]
            if changed or changed_m2m:
                obj.snapshot()
                for k in changed:
                    setattr(obj, k, values.get(k, ACTIVE))
                obj.full_clean()
                # only the changed fields: a mapping a user sets while the sync runs is not overwritten
                obj.save(update_fields=[*changed, "last_updated"])
                for f in changed_m2m:
                    getattr(obj, f).set(m2m[f])
                self.result.record(obj, "updated", ", ".join(changed + changed_m2m))
            else:
                self.result.record(obj, "unchanged")
        self.seen[model].add(obj.pk)
        return obj

    def _apply_tags(self, obj: Any, wanted: set, managed: set) -> None:
        """Give obj the wanted NetBox tags out of the managed ones; tags outside the mappings stay as they are."""
        current = set(obj.tags.all())
        add, remove = wanted - current, (current & managed) - wanted
        if not add and not remove:
            return
        obj.snapshot()
        if add:
            obj.tags.add(*add)
        if remove:
            obj.tags.remove(*remove)
        obj.save(update_fields=["last_updated"])
        self.result.record(obj, "tagged", ", ".join(
            [f"+{t}" for t in sorted(add, key=str)] + [f"-{t}" for t in sorted(remove, key=str)]))

    def _mark_removed(self) -> None:
        scopes = {
            Infrastructure: {"instance": self.instance},
            PeeringLAN: {"infrastructure__instance": self.instance},
            Switch: {"infrastructure__instance": self.instance},
            # ports of switches whose ports were read, and every port of a switch that is gone
            SwitchPort: Q(switch__in=self.ports_read) | Q(
                switch__infrastructure__instance=self.instance, switch__status=REMOVED),
            Member: {"instance": self.instance},
            MemberConnection: {"member__instance": self.instance},
            MemberContact: {"instance": self.instance, "source__in": self.contact_sources_read},
        }
        for model, scope in scopes.items():  # in this order: switches before their ports
            objects = model.objects.filter(scope) if isinstance(scope, Q) else model.objects.filter(**scope)
            for obj in objects.filter(status=ACTIVE).exclude(pk__in=self.seen[model]):
                obj.snapshot()
                obj.status = REMOVED
                obj.save(update_fields=["status", "last_updated"])
                self.result.record(obj, "removed")
