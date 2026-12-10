"""The IX-F member export 1.0 as dataclasses.

Follows the Euro-IX JSON schema 1.0 (https://github.com/euro-ix/json-schemas). Keys the schema does not name,
for example what IXP Manager adds with withtags=1, are kept per object in `extra`, so nothing is lost before
phase 0 has shown what IXP Manager v6 really sends. Every error names the JSON path of the bad value.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field
from typing import Any

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


class SchemaError(ValueError):
    """The export does not match the schema; the message starts with the JSON path."""


# -- helpers ---------------------------------------------------------------------------------------------------


def _obj(value: Any, path: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise SchemaError(f"{path}: expected an object, got {type(value).__name__}")
    return value


def _list(value: Any, path: str) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise SchemaError(f"{path}: expected a list, got {type(value).__name__}")
    return value


def _req(obj: dict[str, Any], key: str, path: str) -> Any:
    if key not in obj or obj[key] is None:
        raise SchemaError(f"{path}.{key}: missing")
    return obj[key]


def _int(value: Any, path: str, *, minimum: int = 0, maximum: int | None = None) -> int:
    # bool is an int in Python; "1" from a sloppy exporter is accepted, 1.5 is not
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise SchemaError(f"{path}: expected an integer, got {value!r}")
    try:
        number = int(value)
    except ValueError:
        raise SchemaError(f"{path}: expected an integer, got {value!r}") from None
    if number < minimum or (maximum is not None and number > maximum):
        raise SchemaError(f"{path}: {number} out of range")
    return number


def _opt_int(obj: dict[str, Any], key: str, path: str, **kw: Any) -> int | None:
    value = obj.get(key)
    return None if value in (None, "") else _int(value, f"{path}.{key}", **kw)


def _str(value: Any, path: str) -> str:
    if not isinstance(value, str):
        raise SchemaError(f"{path}: expected a string, got {type(value).__name__}")
    return value


def _opt_str(obj: dict[str, Any], key: str, path: str) -> str | None:
    value = obj.get(key)
    return None if value is None else _str(value, f"{path}.{key}")


def _bool(obj: dict[str, Any], key: str, path: str) -> bool:
    value = obj.get(key, False)
    if value in (0, 1, "0", "1") and not isinstance(value, float):
        return bool(int(value))
    if not isinstance(value, bool):
        raise SchemaError(f"{path}.{key}: expected true or false, got {value!r}")
    return value


def _extra(obj: dict[str, Any], known: set[str]) -> dict[str, Any]:
    return {k: v for k, v in obj.items() if k not in known}


ASN_MAX = 4294967295
_MAC_HEX = re.compile(r"^[0-9a-f]{12}$")


def normalize_mac(value: str) -> str:
    """aa:bb:cc:dd:ee:ff from the usual spellings (colons, dashes, Cisco dots, bare hex), lower case."""
    if not isinstance(value, str):
        raise ValueError(f"MAC address must be a string, got {value!r}")
    bare = re.sub(r"[:\-.]", "", value.strip().lower())
    if not _MAC_HEX.match(bare):
        raise ValueError(f"not a MAC address: {value!r}")
    return ":".join(bare[i : i + 2] for i in range(0, 12, 2))


# -- model -----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Switch:
    id: int
    name: str
    colo: str | None = None
    city: str | None = None
    country: str | None = None
    pdb_facility_id: int | None = None
    manufacturer: str | None = None
    model: str | None = None
    software: str | None = None
    extra: dict[str, Any] = field(default_factory=dict, compare=False)


@dataclass(frozen=True)
class VLAN:
    id: int
    name: str | None
    ipv4_prefix: ipaddress.IPv4Network | None
    ipv6_prefix: ipaddress.IPv6Network | None
    extra: dict[str, Any] = field(default_factory=dict, compare=False)


@dataclass(frozen=True)
class IXP:
    ixp_id: int
    shortname: str
    name: str | None
    ixf_id: int | None
    peeringdb_id: int | None
    country: str | None
    vlans: tuple[VLAN, ...]
    switches: tuple[Switch, ...]
    extra: dict[str, Any] = field(default_factory=dict, compare=False)


@dataclass(frozen=True)
class AddressInfo:
    """One address family of a member on one VLAN."""

    address: IPAddress
    routeserver: bool
    max_prefix: int | None
    as_macro: str | None
    mac_addresses: tuple[str, ...]
    extra: dict[str, Any] = field(default_factory=dict, compare=False)


@dataclass(frozen=True)
class VLANAttachment:
    vlan_id: int
    ipv4: AddressInfo | None
    ipv6: AddressInfo | None
    extra: dict[str, Any] = field(default_factory=dict, compare=False)


@dataclass(frozen=True)
class PortInfo:
    switch_id: int
    if_speed: int | None  # Mbit/s
    if_type: str | None
    extra: dict[str, Any] = field(default_factory=dict, compare=False)


@dataclass(frozen=True)
class Connection:
    ixp_id: int
    state: str | None
    connected_since: str | None
    ports: tuple[PortInfo, ...]
    vlans: tuple[VLANAttachment, ...]
    extra: dict[str, Any] = field(default_factory=dict, compare=False)


@dataclass(frozen=True)
class Member:
    asnum: int
    name: str | None
    member_type: str | None
    peering_policy: str | None
    member_since: str | None
    url: str | None
    contact_email: tuple[str, ...]
    contact_phone: tuple[str, ...]
    connections: tuple[Connection, ...]
    extra: dict[str, Any] = field(default_factory=dict, compare=False)


@dataclass(frozen=True)
class IXFExport:
    version: str
    timestamp: str | None
    ixps: tuple[IXP, ...]
    members: tuple[Member, ...]
    extra: dict[str, Any] = field(default_factory=dict, compare=False)

    def switch_names(self) -> list[str]:
        return sorted({s.name for ixp in self.ixps for s in ixp.switches})


# -- parser ----------------------------------------------------------------------------------------------------


def _prefix(obj: dict[str, Any] | None, family: int, path: str) -> IPNetwork | None:
    if obj is None:
        return None
    obj = _obj(obj, path)
    prefix = _str(_req(obj, "prefix", path), f"{path}.prefix")
    length = _int(_req(obj, "mask_length", path), f"{path}.mask_length", maximum=32 if family == 4 else 128)
    try:
        net = ipaddress.ip_network(f"{prefix}/{length}", strict=True)
    except ValueError as exc:
        raise SchemaError(f"{path}: {exc}") from None
    if net.version != family:
        raise SchemaError(f"{path}: {net} is not IPv{family}")
    return net


def _vlan(obj: Any, path: str) -> VLAN:
    obj = _obj(obj, path)
    return VLAN(
        id=_int(_req(obj, "id", path), f"{path}.id"),
        name=_opt_str(obj, "name", path),
        ipv4_prefix=_prefix(obj.get("ipv4"), 4, f"{path}.ipv4"),
        ipv6_prefix=_prefix(obj.get("ipv6"), 6, f"{path}.ipv6"),
        extra=_extra(obj, {"id", "name", "ipv4", "ipv6"}),
    )


def _switch(obj: Any, path: str) -> Switch:
    obj = _obj(obj, path)
    known = {"id", "name", "colo", "city", "country", "pdb_facility_id", "manufacturer", "model", "software"}
    return Switch(
        id=_int(_req(obj, "id", path), f"{path}.id"),
        name=_str(_req(obj, "name", path), f"{path}.name"),
        colo=_opt_str(obj, "colo", path),
        city=_opt_str(obj, "city", path),
        country=_opt_str(obj, "country", path),
        pdb_facility_id=_opt_int(obj, "pdb_facility_id", path),
        manufacturer=_opt_str(obj, "manufacturer", path),
        model=_opt_str(obj, "model", path),
        software=_opt_str(obj, "software", path),
        extra=_extra(obj, known),
    )


def _ixp(obj: Any, path: str) -> IXP:
    obj = _obj(obj, path)
    known = {"ixp_id", "shortname", "name", "ixf_id", "peeringdb_id", "country", "vlan", "switch"}
    return IXP(
        ixp_id=_int(_req(obj, "ixp_id", path), f"{path}.ixp_id"),
        shortname=_str(_req(obj, "shortname", path), f"{path}.shortname"),
        name=_opt_str(obj, "name", path),
        ixf_id=_opt_int(obj, "ixf_id", path),
        peeringdb_id=_opt_int(obj, "peeringdb_id", path),
        country=_opt_str(obj, "country", path),
        vlans=tuple(_vlan(v, f"{path}.vlan[{i}]") for i, v in enumerate(_list(obj.get("vlan"), f"{path}.vlan"))),
        switches=tuple(
            _switch(s, f"{path}.switch[{i}]") for i, s in enumerate(_list(obj.get("switch"), f"{path}.switch"))
        ),
        extra=_extra(obj, known),
    )


def _address(obj: Any, family: int, path: str) -> AddressInfo | None:
    if obj is None:
        return None
    obj = _obj(obj, path)
    raw = _str(_req(obj, "address", path), f"{path}.address")
    try:
        addr = ipaddress.ip_address(raw)
    except ValueError:
        raise SchemaError(f"{path}.address: not an IP address: {raw!r}") from None
    if addr.version != family:
        raise SchemaError(f"{path}.address: {addr} is not IPv{family}")
    macs = []
    for i, m in enumerate(_list(obj.get("mac_addresses"), f"{path}.mac_addresses")):
        try:
            macs.append(normalize_mac(m))
        except ValueError as exc:
            raise SchemaError(f"{path}.mac_addresses[{i}]: {exc}") from None
    return AddressInfo(
        address=addr,
        routeserver=_bool(obj, "routeserver", path),
        max_prefix=_opt_int(obj, "max_prefix", path),
        as_macro=_opt_str(obj, "as_macro", path),
        mac_addresses=tuple(sorted(set(macs))),
        extra=_extra(obj, {"address", "routeserver", "max_prefix", "as_macro", "mac_addresses"}),
    )


def _vlan_attachment(obj: Any, path: str) -> VLANAttachment:
    obj = _obj(obj, path)
    return VLANAttachment(
        vlan_id=_int(_req(obj, "vlan_id", path), f"{path}.vlan_id"),
        ipv4=_address(obj.get("ipv4"), 4, f"{path}.ipv4"),
        ipv6=_address(obj.get("ipv6"), 6, f"{path}.ipv6"),
        extra=_extra(obj, {"vlan_id", "ipv4", "ipv6"}),
    )


def _port(obj: Any, path: str) -> PortInfo:
    obj = _obj(obj, path)
    return PortInfo(
        switch_id=_int(_req(obj, "switch_id", path), f"{path}.switch_id"),
        if_speed=_opt_int(obj, "if_speed", path),
        if_type=_opt_str(obj, "if_type", path),
        extra=_extra(obj, {"switch_id", "if_speed", "if_type"}),
    )


def _connection(obj: Any, path: str) -> Connection:
    obj = _obj(obj, path)
    return Connection(
        ixp_id=_int(_req(obj, "ixp_id", path), f"{path}.ixp_id"),
        state=_opt_str(obj, "state", path),
        connected_since=_opt_str(obj, "connected_since", path),
        ports=tuple(_port(p, f"{path}.if_list[{i}]") for i, p in enumerate(_list(obj.get("if_list"), f"{path}.if_list"))),
        vlans=tuple(
            _vlan_attachment(v, f"{path}.vlan_list[{i}]")
            for i, v in enumerate(_list(obj.get("vlan_list"), f"{path}.vlan_list"))
        ),
        extra=_extra(obj, {"ixp_id", "state", "connected_since", "if_list", "vlan_list"}),
    )


def _strings(obj: dict[str, Any], key: str, path: str) -> tuple[str, ...]:
    return tuple(_str(v, f"{path}.{key}[{i}]") for i, v in enumerate(_list(obj.get(key), f"{path}.{key}")))


def _member(obj: Any, path: str) -> Member:
    obj = _obj(obj, path)
    known = {"asnum", "name", "member_type", "peering_policy", "member_since", "url", "contact_email",
             "contact_phone", "connection_list"}
    return Member(
        asnum=_int(_req(obj, "asnum", path), f"{path}.asnum", minimum=1, maximum=ASN_MAX),
        name=_opt_str(obj, "name", path),
        member_type=_opt_str(obj, "member_type", path),
        peering_policy=_opt_str(obj, "peering_policy", path),
        member_since=_opt_str(obj, "member_since", path),
        url=_opt_str(obj, "url", path),
        contact_email=_strings(obj, "contact_email", path),
        contact_phone=_strings(obj, "contact_phone", path),
        connections=tuple(
            _connection(c, f"{path}.connection_list[{i}]")
            for i, c in enumerate(_list(obj.get("connection_list"), f"{path}.connection_list"))
        ),
        extra=_extra(obj, known),
    )


def parse_ixf(data: Any) -> IXFExport:
    """Parse an IX-F export (the decoded JSON). Raises SchemaError naming the JSON path of the first bad value."""
    data = _obj(data, "$")
    version = _str(_req(data, "version", "$"), "$.version")
    if not version.startswith("1."):
        raise SchemaError(f"$.version: {version!r}, this parser reads 1.x")
    ixps = tuple(_ixp(x, f"$.ixp_list[{i}]") for i, x in enumerate(_list(data.get("ixp_list"), "$.ixp_list")))
    members = tuple(
        _member(m, f"$.member_list[{i}]") for i, m in enumerate(_list(data.get("member_list"), "$.member_list"))
    )
    # references inside the export must resolve
    switch_ids = {s.id for x in ixps for s in x.switches}
    ixp_ids = {x.ixp_id for x in ixps}
    vlan_ids = {v.id for x in ixps for v in x.vlans}
    for i, m in enumerate(members):
        for j, c in enumerate(m.connections):
            p = f"$.member_list[{i}].connection_list[{j}]"
            if c.ixp_id not in ixp_ids:
                raise SchemaError(f"{p}.ixp_id: {c.ixp_id} is not in ixp_list")
            for k, port in enumerate(c.ports):
                if port.switch_id not in switch_ids:
                    raise SchemaError(f"{p}.if_list[{k}].switch_id: {port.switch_id} is not in any switch list")
            for k, v in enumerate(c.vlans):
                if v.vlan_id not in vlan_ids:
                    raise SchemaError(f"{p}.vlan_list[{k}].vlan_id: {v.vlan_id} is not in any vlan list")
    return IXFExport(
        version=version,
        timestamp=_opt_str(data, "timestamp", "$"),
        ixps=ixps,
        members=members,
        extra=_extra(data, {"version", "timestamp", "ixp_list", "member_list"}),
    )
