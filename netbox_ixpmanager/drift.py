"""Drift checks: where NetBox differs from IXP Manager, as findings (DriftFinding).

The checks run after every sync, inside its transaction (a dry run rolls them back too). They look only at what a
user mapped (mappings.py) and at what NetBox holds inside a mapped peering LAN prefix. An open mapping is not a
finding, the instance's Mappings tab lists those; the exception is a switch without a device, one finding per
switch instead of one per port.

Reverse DNS (netbox-dns) and BGP sessions (netbox-routing) are compared by address, without a mapping: an address
of a peering LAN names its connection. Those checks run only where the plugin is installed.

A finding stays open while the checks see it and is resolved by the first run that does not. Creating and resolving
a finding (and a change of its severity or message) go through save(), so they are in the changelog and reach event
rules; last_seen is a plain update.
"""

from __future__ import annotations

import collections
import ipaddress
import re
from dataclasses import dataclass
from typing import Any

from django.apps import apps
from django.contrib.contenttypes.models import ContentType
from django.db.models import Count, Q
from django.utils import timezone
from utilities.templatetags.helpers import humanize_speed

from .choices import AccessLevelChoices, DriftStatusChoices, SyncStatusChoices
from .choices import DriftKindChoices as K
from .choices import DriftSeverityChoices as S
from .mappings import MAPPINGS, interface_speed, port_speed
from .models import (
    DriftFinding,
    IXPManagerInstance,
    Member,
    MemberConnection,
    MemberContact,
    PeeringLAN,
    Switch,
    SwitchPort,
)

ACTIVE, REMOVED = SyncStatusChoices.ACTIVE, SyncStatusChoices.REMOVED
OPEN, RESOLVED = DriftStatusChoices.OPEN, DriftStatusChoices.RESOLVED


@dataclass
class Found:
    kind: str
    severity: str
    obj: Any
    message: str


def check(instance: IXPManagerInstance, level: str | None = None) -> list[Found]:
    """All findings of an instance as the checks see them now. level: the access level of this run."""
    found: list[Found] = []
    level = level or instance.access_level
    if level and level != AccessLevelChoices.SUPERUSER:
        found.append(Found(K.ACCESS_LIMITED, S.INFO, instance, (
            f"access level {level}: no switch ports, switch details, VLAN IDs or users, so the checks of ports and "
            "VIDs see only what an earlier superuser run left"
        )))
    found += _switches(instance)
    found += _ports(instance)
    found += _lans(instance)
    found += _connections(instance)
    found += _macs(instance)
    if apps.is_installed("netbox_dns"):
        found += _reverse_dns(instance)
    if apps.is_installed("netbox_routing"):
        found += _bgp(instance)
    found += _removed(instance)
    return found


def _switches(instance):
    switches = Switch.objects.filter(infrastructure__instance=instance, status=ACTIVE).annotate(
        active_connections=Count("connections", filter=Q(connections__status=ACTIVE), distinct=True)
    )
    for sw in switches:
        n = sw.active_connections
        if sw.mapping_ignored:
            yield Found(K.SWITCH_NOT_MAPPED_ON_PURPOSE, S.INFO, sw, f"not mapped on purpose; {n} active connections")
        elif sw.device_id is None:
            yield Found(K.SWITCH_NOT_MAPPED, S.HIGH if n else S.LOW, sw,
                        f"no NetBox device mapped; {n} active connections")


def _ports(instance):
    ports = SwitchPort.objects.filter(
        switch__infrastructure__instance=instance, switch__status=ACTIVE, status=ACTIVE, in_use=True,
        interface__isnull=False,
    ).select_related("interface__device", "switch__device", "connection")
    for port in ports:
        iface = port.interface
        where = f"interface {iface.device} {iface}"
        if port.switch.device_id is not None and iface.device_id != port.switch.device_id:
            yield Found(K.INTERFACE_OTHER_DEVICE, S.HIGH, port,
                        f"{where} is not on {port.switch.device}, the device of switch {port.switch}")
        if not iface.enabled:
            yield Found(K.INTERFACE_DISABLED, S.HIGH, port, f"{where} is disabled in NetBox, the port is in use")
        if iface.cable_id is None and not iface.mark_connected:
            yield Found(K.INTERFACE_NOT_CABLED, S.MEDIUM, port, f"{where} has no cable in NetBox, the port is in use")
        ixpm, netbox = port_speed(port), interface_speed(iface)
        if ixpm and netbox and ixpm != netbox:
            yield Found(K.SPEED_MISMATCH, S.MEDIUM, port,
                        f"IXP Manager {humanize_speed(ixpm)}, NetBox {where} {humanize_speed(netbox)}")


def _lans(instance):
    from ipam.models import IPAddress

    lans = PeeringLAN.objects.filter(infrastructure__instance=instance, status=ACTIVE).select_related(
        "netbox_vlan", "ipv4_netbox_prefix__vrf", "ipv6_netbox_prefix__vrf"
    )
    for lan in lans:
        vlan = lan.netbox_vlan
        if lan.vid and vlan is not None and vlan.vid != lan.vid:
            yield Found(K.VID_MISMATCH, S.HIGH, lan, f"VID {lan.vid} in IXP Manager, NetBox VLAN {vlan} has VID {vlan.vid}")
        differ = []
        for family, mine, mapped in ((4, lan.ipv4_prefix, lan.ipv4_netbox_prefix), (6, lan.ipv6_prefix, lan.ipv6_netbox_prefix)):
            if mine and mapped is not None and str(mapped.prefix.cidr) != str(mine.cidr):
                differ.append(f"IPv{family}: IXP Manager {mine}, NetBox {mapped.prefix}")
        if differ:
            yield Found(K.PREFIX_MISMATCH, S.HIGH, lan, "; ".join(differ))

        # addresses NetBox has in the mapped prefix that no connection of this LAN knows or is mapped to
        conns = MemberConnection.objects.filter(peering_lan=lan)
        known = {str(a) for c in conns.filter(status=ACTIVE) for a in (c.ipv4_address, c.ipv6_address) if a}
        mapped_ids = {pk for c in conns for pk in (c.ipv4_netbox_address_id, c.ipv6_netbox_address_id) if pk}
        for prefix in (lan.ipv4_netbox_prefix, lan.ipv6_netbox_prefix):
            if prefix is None:
                continue
            for ip in IPAddress.objects.filter(address__net_host_contained=str(prefix.prefix), vrf=prefix.vrf):
                if ip.pk in mapped_ids or str(ip.address.ip) in known:
                    continue
                yield Found(K.ADDRESS_NOT_IN_IXPM, S.MEDIUM, ip,
                            f"{ip.address} is in the peering LAN {lan} in NetBox, IXP Manager does not know it")


def _connections(instance):
    conns = MemberConnection.objects.filter(member__instance=instance, status=ACTIVE).select_related(
        "ipv4_netbox_address", "ipv6_netbox_address", "circuit"
    )
    for conn in conns:
        differ = []
        for family, mine, mapped in ((4, conn.ipv4_address, conn.ipv4_netbox_address),
                                     (6, conn.ipv6_address, conn.ipv6_netbox_address)):
            if mapped is None:
                continue
            if not mine:
                differ.append(f"IPv{family}: IXP Manager has none, mapped to {mapped.address}")
            elif str(mapped.address.ip) != str(mine):
                differ.append(f"IPv{family}: IXP Manager {mine}, NetBox {mapped.address}")
        if differ:
            yield Found(K.ADDRESS_MISMATCH, S.HIGH, conn, "; ".join(differ))
        circuit = conn.circuit
        if circuit is not None and conn.speed and circuit.commit_rate and circuit.commit_rate != conn.speed:
            yield Found(K.CIRCUIT_SPEED_MISMATCH, S.MEDIUM, conn, (
                f"IXP Manager {humanize_speed(conn.speed)}, circuit {circuit} commit rate "
                f"{humanize_speed(circuit.commit_rate)}"
            ))


def _mac(value: Any) -> str:
    bare = re.sub(r"[^0-9a-f]", "", str(value).lower())
    return ":".join(bare[i : i + 2] for i in range(0, len(bare), 2))


def _macs(instance):
    """MACs of a connection that are not on the NetBox interface of its mapped addresses (or that interface's parent).
    An interface without any MAC in NetBox is not compared: NetBox does not track it there."""
    conns = MemberConnection.objects.filter(member__instance=instance, status=ACTIVE).exclude(mac_addresses=[])
    conns = conns.select_related("ipv4_netbox_address", "ipv6_netbox_address").prefetch_related(
        "ipv4_netbox_address__assigned_object__mac_addresses", "ipv6_netbox_address__assigned_object__mac_addresses",
    )
    for conn in conns:
        ixpm = {_mac(m) for m in conn.mac_addresses} - {""}
        interfaces = {}
        for ip in (conn.ipv4_netbox_address, conn.ipv6_netbox_address):
            iface = ip.assigned_object if ip is not None else None
            if iface is not None and hasattr(iface, "mac_addresses"):
                interfaces[(iface._meta.label_lower, iface.pk)] = iface
        differ = []
        for iface in interfaces.values():
            netbox = {_mac(m.mac_address) for m in iface.mac_addresses.all()}
            parent = getattr(iface, "parent", None)
            if parent is not None:
                netbox |= {_mac(m.mac_address) for m in parent.mac_addresses.all()}
            missing = ixpm - netbox
            if netbox and missing:
                differ.append(f"IXP Manager {', '.join(sorted(missing))} not on {iface.parent_object} {iface} "
                              f"(NetBox: {', '.join(sorted(netbox))})")
        if differ:
            yield Found(K.MAC_MISMATCH, S.MEDIUM, conn, "; ".join(differ))


def _hostname(value: str) -> str:
    """A DNS name to compare: lower case, without the final dot (netbox-dns takes PTR values with and without)."""
    return (value or "").strip().lower().rstrip(".")


def _reverse_dns(instance):
    """IXP Manager's hostnames (dns/arpa) against the PTR records of netbox-dns. Only peering LANs whose hostnames
    were read (superuser key), and per view and protocol only where NetBox holds PTR records of the LAN at all:
    a LAN whose reverse DNS lives elsewhere is not a finding."""
    from netbox.plugins import get_plugin_config
    from netbox_dns.models import Record, Zone

    zone_active = get_plugin_config("netbox_dns", "zone_active_status") or ["active"]
    zones = {}
    for zone in Zone.objects.filter(status__in=zone_active, name__iendswith="arpa").select_related("view"):
        span = _zone_span(zone)
        if span is not None:
            zones[zone.pk] = (zone, span)
    lans = PeeringLAN.objects.filter(infrastructure__instance=instance, status=ACTIVE, hostnames_read=True)
    for lan in lans:
        nets = [ipaddress.ip_network(str(p)) for p in (lan.ipv4_prefix, lan.ipv6_prefix) if p]
        mine = [pk for pk, (_, span) in zones.items() if any(_overlaps(span, n) for n in nets)]
        if not mine:
            continue
        ptrs = collections.defaultdict(list)  # address -> records
        managed = set()  # (view id, IP version) where NetBox has PTR records of this LAN
        for rec in Record.objects.filter(type="PTR", active=True, zone_id__in=mine).select_related("zone__view"):
            addr = _ptr_address(rec, zones[rec.zone_id][1])
            if addr is not None and any(addr in n for n in nets):
                ptrs[str(addr)].append(rec)
                managed.add((rec.zone.view_id, addr.version))
        views = {zones[pk][0].view_id: zones[pk][0].view for pk in mine}
        named = set()
        for conn in MemberConnection.objects.filter(peering_lan=lan, status=ACTIVE):
            differ = []
            for addr, host in ((conn.ipv4_address, conn.ipv4_hostname), (conn.ipv6_address, conn.ipv6_hostname)):
                if not addr or not host:
                    continue
                addr = ipaddress.ip_address(addr)
                named.add(str(addr))
                for view_id, view in sorted(views.items(), key=lambda v: str(v[1])):
                    if (view_id, addr.version) not in managed:
                        continue
                    where = "" if str(view) == "_default_" else f" (view {view})"
                    found = [r for r in ptrs.get(str(addr), []) if r.zone.view_id == view_id]
                    if not found:
                        differ.append(f"{addr}: no PTR record{where}, IXP Manager {host}")
                    for rec in found:
                        if _hostname(rec.value) != _hostname(host):
                            differ.append(f"{addr}: PTR {rec.value}{where}, IXP Manager {host}")
            if differ:
                yield Found(K.PTR_MISMATCH, S.MEDIUM, conn, "; ".join(differ))
        known = {
            str(ipaddress.ip_address(a)): c for c in MemberConnection.objects.filter(peering_lan=lan, status=ACTIVE)
            for a in (c.ipv4_address, c.ipv6_address) if a
        }
        for addr, recs in ptrs.items():
            if addr in named:
                continue
            why = f"the connection {known[addr]} has no hostname" if addr in known else "no connection has this address"
            for rec in recs:
                yield Found(K.PTR_NOT_IN_IXPM, S.LOW, rec,
                            f"PTR {addr} {rec.value} in zone {rec.zone}, IXP Manager: {why}")


_CLASSLESS = re.compile(r"^(\d{1,3})([-/])(\d{1,3})$")


def _zone_span(zone):
    """The addresses a reverse zone holds, as (first, last) address: netbox-dns's arpa network or RFC 2317 prefix,
    else a classless IPv4 zone by its name (0/26.2.0.192 or 0-63.2.0.192), which netbox-dns does not recognize
    without rfc2317_prefix."""
    for value in (getattr(zone, "rfc2317_prefix", None), zone.arpa_network):
        if value:
            net = ipaddress.ip_network(str(value), strict=False)
            return net[0], net[-1]
    labels = zone.name.rstrip(".").lower().split(".")
    m = _CLASSLESS.match(labels[0]) if len(labels) == 6 and labels[-2:] == ["in-addr", "arpa"] else None
    if m is None:
        return None
    try:
        base = ".".join(reversed(labels[1:4]))
        if m.group(2) == "/":
            net = ipaddress.ip_network(f"{base}.{m.group(1)}/{m.group(3)}", strict=False)
            return net[0], net[-1]
        first, last = ipaddress.ip_address(f"{base}.{m.group(1)}"), ipaddress.ip_address(f"{base}.{m.group(3)}")
        return (first, last) if first <= last else None
    except ValueError:
        return None


def _overlaps(span, net) -> bool:
    first, last = span
    return first.version == net.version and first <= net[-1] and net[0] <= last


def _ptr_address(rec, span):
    """The address of a PTR record: the one netbox-dns derived, else from the name (a classless zone holds the last
    octet only)."""
    if rec.ip_address:
        return ipaddress.ip_address(str(rec.ip_address).split("/")[0])
    first = span[0]
    name = (rec.name or "").rstrip(".")
    try:
        if first.version == 4 and name.isdigit() and int(name) < 256:
            return ipaddress.ip_address(".".join(str(first).split(".")[:3] + [name]))
        labels = (rec.fqdn or "").rstrip(".").lower().split(".")
        if labels[-2:] == ["in-addr", "arpa"] and len(labels) == 6:
            return ipaddress.ip_address(".".join(reversed(labels[:4])))
        if labels[-2:] == ["ip6", "arpa"] and len(labels) == 34:
            digits = "".join(reversed(labels[:32]))
            return ipaddress.ip_address(":".join(digits[i : i + 4] for i in range(0, 32, 4)))
    except ValueError:
        pass
    return None


def _bgp(instance):
    """BGP peers of netbox-routing with an address in a peering LAN: the AS of the member of that address, and
    whether IXP Manager knows the address at all."""
    from netbox_routing.models import BGPPeer

    conns = MemberConnection.objects.filter(member__instance=instance).select_related("member")
    active, removed = {}, {}
    for c in conns:
        for a in (c.ipv4_address, c.ipv6_address):
            if a:
                (active if c.status == ACTIVE else removed)[str(ipaddress.ip_address(a))] = c
    lans = PeeringLAN.objects.filter(infrastructure__instance=instance, status=ACTIVE)
    seen = set()
    for lan in lans:
        for prefix in (lan.ipv4_prefix, lan.ipv6_prefix):
            if not prefix:
                continue
            peers = BGPPeer.objects.filter(peer__address__net_host_contained=str(prefix)).select_related(
                "peer", "remote_as", "scope__router"
            )
            for peer in peers:
                if peer.pk in seen:
                    continue
                seen.add(peer.pk)
                addr = str(peer.peer.address.ip)
                router = f" on {peer.scope.router}" if peer.scope_id else ""
                conn = active.get(addr)
                if conn is None:
                    old = removed.get(addr)
                    why = f"the connection of {old.member} was removed" if old else "no connection has this address"
                    yield Found(K.BGP_PEER_NOT_IN_IXPM, S.MEDIUM, peer,
                                f"BGP session to {addr}{router}, IXP Manager: {why}")
                elif peer.remote_as is not None and peer.remote_as.asn != conn.member.asn:
                    yield Found(K.BGP_ASN_MISMATCH, S.HIGH, peer, (
                        f"BGP session to {addr}{router} with remote AS{peer.remote_as.asn}, IXP Manager: "
                        f"{conn.member} AS{conn.member.asn}"
                    ))


INSTANCE_PATH = {
    Switch: "infrastructure__instance", SwitchPort: "switch__infrastructure__instance",
    PeeringLAN: "infrastructure__instance", Member: "instance", MemberConnection: "member__instance",
    MemberContact: "instance",
}


def _removed(instance):
    for model, fields in MAPPINGS.items():
        path = INSTANCE_PATH[model]
        mapped = Q()
        for mf in fields:
            mapped |= Q(**{f"{mf.name}__isnull": False})
        for obj in model.objects.filter(mapped, status=REMOVED, **{path: instance}):
            targets = [f"{mf.target_model._meta.verbose_name} {getattr(obj, mf.name)}"
                       for mf in fields if getattr(obj, f"{mf.name}_id") is not None]
            yield Found(K.REMOVED_BUT_MAPPED, S.LOW, obj,
                        "removed in IXP Manager, still mapped to " + ", ".join(targets))


def record(instance: IXPManagerInstance, found: list[Found]) -> dict[str, int]:
    """Bring the findings of the instance in line with what the checks found. Returns counts per action."""
    now = timezone.now()
    counts = collections.Counter()
    unresolved = {  # locked: an acknowledgement waits for the run instead of being overwritten by it
        (f.kind, f.object_type_id, f.object_id): f
        for f in DriftFinding.objects.select_for_update().filter(instance=instance).exclude(status=RESOLVED)
    }
    seen = set()
    still = []
    for x in found:
        ct = ContentType.objects.get_for_model(x.obj)
        key = (x.kind, ct.pk, x.obj.pk)
        if key in seen:
            continue
        seen.add(key)
        values = {"severity": x.severity, "message": x.message[:500], "object_repr": str(x.obj)[:200]}
        finding = unresolved.get(key)
        if finding is None:
            finding = DriftFinding(instance=instance, kind=x.kind, object_type=ct, object_id=x.obj.pk,
                                   first_seen=now, last_seen=now, **values)
            finding.full_clean()
            finding.save()
            counts["opened"] += 1
        elif any(getattr(finding, k) != v for k, v in values.items()):
            finding.snapshot()
            for k, v in values.items():
                setattr(finding, k, v)
            finding.last_seen = now
            finding.save(update_fields=[*values, "last_seen", "last_updated"])
            counts["changed"] += 1
        else:
            still.append(finding.pk)
            counts["unchanged"] += 1
    DriftFinding.objects.filter(pk__in=still).update(last_seen=now)
    for key, finding in unresolved.items():
        if key not in seen:
            finding.snapshot()
            finding.status, finding.resolved_at = RESOLVED, now
            finding.save(update_fields=["status", "resolved_at", "last_updated"])
            counts["resolved"] += 1
    counts["open"] = DriftFinding.objects.filter(instance=instance, status=OPEN).count()
    counts["acknowledged"] = DriftFinding.objects.filter(
        instance=instance, status=DriftStatusChoices.ACKNOWLEDGED
    ).count()
    return dict(counts)


def run(instance: IXPManagerInstance, level: str | None = None) -> dict[str, int]:
    return record(instance, check(instance, level))
