"""What only a superuser key reads: switch details, switch ports with their customers, VLAN tags, reverse DNS
hostnames and users.

The job fetches this before it opens the database transaction of the sync, so no request to IXP Manager runs
while rows are locked. Every part that cannot be read is None and named in warnings; the sync then leaves the
objects of that part as they are instead of marking them removed.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field
from typing import Any

from .client import AuthError, IXFExport, IXPManagerClient, IXPManagerError, TransportError

# a refused key or an IXP Manager that stopped answering ends the fetch; what was read so far is kept
STOP = (AuthError, TransportError)


@dataclass
class Details:
    switches: dict[int, dict[str, Any]] = field(default_factory=dict)  # switch id -> provisioner switch details
    # switch id -> ports; None or missing: not read (completely), the sync keeps that switch's ports as they are
    ports: dict[int, list[dict[str, Any]] | None] = field(default_factory=dict)
    port_customers: dict[int, dict[str, Any]] = field(default_factory=dict)  # port id -> customer {id, name}
    unread_customers: set[int] = field(default_factory=set)  # port ids whose customer could not be read
    users: list[dict[str, Any]] | None = None  # None: not read
    vlan_tags: dict[tuple[int, int], int] = field(default_factory=dict)  # (ixp id, export VLAN id) -> 802.1Q tag
    # (ixp id, export VLAN id) -> {address: hostname}, both protocols; a VLAN that is missing was not read (completely)
    hostnames: dict[tuple[int, int], dict[str, str]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def fetch_details(client: IXPManagerClient, export: IXFExport, *, users: bool) -> Details:
    """Read the superuser endpoints for every switch of the export (and the users if asked).

    A key that loses its superuser rights midway, or an IXP Manager that stops answering, ends the fetch: what was
    read so far is kept, the rest counts as not read. Without this, a slow IXP Manager would cost one timeout per
    port and the job would run into its own timeout."""
    details = Details()
    try:
        for ixp in export.ixps:
            for sw in ixp.switches:
                _switch(client, details, sw.id, sw.name)
        for ixp in export.ixps:
            _vlan_tags(client, details, ixp)
            _hostnames(client, details, ixp)
        if users:
            try:
                details.users = client.users()
            except STOP:
                raise
            except IXPManagerError as exc:
                details.warnings.append(f"users not read: {exc}")
    except AuthError as exc:
        details.warnings.append(f"superuser data incomplete, the key was refused: {exc}")
    except TransportError as exc:
        details.warnings.append(f"superuser data incomplete, IXP Manager stopped answering: {exc}")
    return details


def _vlan_tags(client: IXPManagerClient, details: Details, ixp) -> None:
    """The export names a VLAN only by IXP Manager's database id; the 802.1Q tag is in the provisioner VLAN list
    of the switches. A VLAN matches by name (public VLANs only), or as the only public VLAN when the
    infrastructure has a single VLAN. The first switch that answers usually resolves all."""
    wanted = {v.id: (v.name or "").strip().lower() for v in ixp.vlans}
    for sw in ixp.switches:
        if not wanted:
            return
        try:
            vlans = client.switch_vlans(sw.name)
        except STOP:
            raise
        except (ValueError, IXPManagerError) as exc:
            details.warnings.append(f"switch {sw.name}: VLANs not read: {exc}")
            continue
        public = [v for v in vlans if not v.get("private") and isinstance(v.get("tag"), int) and 1 <= v["tag"] <= 4094]
        for vlan_id, name in list(wanted.items()):
            same = {v["tag"] for v in public if name and str(v.get("name") or "").strip().lower() == name}
            if len(same) != 1 and len(ixp.vlans) == 1 and len(public) == 1:
                same = {public[0]["tag"]}
            if len(same) == 1:
                details.vlan_tags[(ixp.ixp_id, vlan_id)] = same.pop()
                del wanted[vlan_id]
    for vlan_id in wanted:
        details.warnings.append(f"IXP {ixp.shortname or ixp.ixp_id} VLAN {vlan_id}: 802.1Q tag not found on the switches")


def _hostnames(client: IXPManagerClient, details: Details, ixp) -> None:
    """Hostnames of the VLAN interfaces (IXP Manager's reverse DNS), both protocols; kept only when both were read."""
    for vlan in ixp.vlans:
        names: dict[str, str] = {}
        try:
            for protocol in (4, 6):
                for entry in client.dns_arpa(vlan.id, protocol):
                    address, hostname = _address(entry.get("address")), str(entry.get("hostname") or "").strip()
                    if address and hostname:
                        names[address] = hostname[:255]
        except STOP:
            raise
        except (ValueError, IXPManagerError) as exc:
            details.warnings.append(f"VLAN {vlan.name or vlan.id}: reverse DNS hostnames not read, existing kept: {exc}")
            continue
        details.hostnames[(ixp.ixp_id, vlan.id)] = names


def _address(value) -> str | None:
    try:
        return str(ipaddress.ip_address(str(value).strip()))
    except ValueError:
        return None


def _switch(client: IXPManagerClient, details: Details, switch_id: int, name: str) -> None:
    try:
        details.switches[switch_id] = client.switch_detail(name)
    except ValueError as exc:  # a name IXP Manager does not accept in a URL
        details.warnings.append(f"switch {name}: details not read: {exc}")
    except STOP:
        raise
    except IXPManagerError as exc:
        details.warnings.append(f"switch {name}: details not read: {exc}")
    try:
        ports = client.switch_ports(switch_id)
    except STOP:
        raise
    except IXPManagerError as exc:
        # IXP Manager 7.5 answers HTTP 500 for a switch without ports
        details.ports[switch_id] = None
        details.warnings.append(f"switch {name}: ports not read, existing ports kept: {exc}")
        return
    details.ports[switch_id] = [p for p in ports if isinstance(p, dict) and isinstance(p.get("id"), int)]
    for port in details.ports[switch_id]:
        if not port.get("pi_id"):
            continue
        try:
            customer = client.switch_port_customer(port["id"])
        except STOP:
            details.ports[switch_id] = None  # incomplete: the sync keeps this switch's ports as they are
            raise
        except IXPManagerError as exc:
            details.unread_customers.add(port["id"])
            details.warnings.append(f"switch {name} port {port.get('name') or port['id']}: customer not read: {exc}")
            continue
        if customer is not None:
            details.port_customers[port["id"]] = customer
