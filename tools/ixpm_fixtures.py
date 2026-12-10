#!/usr/bin/env python3
"""Phase 0 tool: pull answers from IXP Manager and turn them into anonymized test fixtures.

Standard library only, single file, so it can run on any host that reaches IXP Manager.

  IXPM_API_KEY=... ixpm_fixtures.py pull --base-url https://ixpm.example.net --out RAW
  ixpm_fixtures.py pull --base-url https://ixpm.example.net --out RAW --no-key     # public view only
  ixpm_fixtures.py anonymize --raw RAW --out FIXTURES
  ixpm_fixtures.py anonymize --raw RAW --out dev/real/key --personal-only    # real members, for local development
  ixpm_fixtures.py anonymize --raw RAW --out dev/real/key --secrets-only     # real contacts too (test instance)

pull: GET only, no redirects followed (the key header would go along), key only from the environment
(never argv). Writes one file per endpoint and index.json with status and size; a 404 is recorded, not fatal.
RAW holds personal data (contacts): directory 0700, files 0600, never commit it. The user list
(admin/api/v4/user/json) carries password hashes and 2FA settings: only the fields in USER_FIELDS reach the disk.

anonymize: replaces member and person names, ASNs, AS-SETs, contacts, URLs, MAC and IP addresses, the IX's name,
sites, colocations, cities, facility and IX-F ids and software versions consistently across all files (the same
input always maps to the same output), and replaces values under secret-looking keys (SNMP community, password,
key) by REDACTED. It refuses to write anything if an original value is still in the output: the check collects
every string of the input (except generic ones such as vendor, model, status words) and looks for each in the
output, independent of the replacement rules, so a field the rules do not know stops the run instead of leaking.

anonymize --personal-only: replaces only personal data (e-mail addresses, phone numbers, names of IXP Manager
users) and secrets; member names, ASNs, AS-SETs, addresses and MACs stay as they are (the public export shows most
of them). For the development NetBox only (dev/real/, in .gitignore): never commit the result.

anonymize --secrets-only: replaces only secrets (SNMP communities, passwords, keys); contacts and user names stay
real too. Same rules as --personal-only, and more so: personal data, never commit it.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

KEY_HEADER = "X-IXP-Manager-API-Key"
MAX_BODY = 64 * 1024 * 1024
PROVISIONER_KINDS = ("switch", "layer2interfaces", "vlans", "layer3interfaces")
# the fields of a user row the plugin reads (same as netbox_ixpmanager.client.api.USER_FIELDS); nothing else is written
USER_FIELDS = ("id", "custid", "name", "email", "authorisedMobile", "disabled")
USERS_PATH = "admin/api/v4/user/json"


def keep_user_fields(body: bytes) -> bytes:
    """The user list with USER_FIELDS only. Raises ValueError for anything but a JSON list, without quoting it."""
    try:
        data = json.loads(body)
    except ValueError:
        raise ValueError("user list is not JSON") from None
    if not isinstance(data, list):
        raise ValueError("user list is not a list")
    return json.dumps([{k: u.get(k) for k in USER_FIELDS} for u in data if isinstance(u, dict)]).encode()


# -- pull ------------------------------------------------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # urllib then raises HTTPError with the 3xx status


def _fetch(opener, base: str, path: str, key: str | None, timeout: float) -> tuple[int, bytes, str]:
    url = urllib.parse.urljoin(base, path)
    req = urllib.request.Request(url, method="GET", headers={"Accept": "application/json",
                                                              "User-Agent": "netbox-ixpmanager-fixtures"})
    if key:
        req.add_header(KEY_HEADER, key)
    try:
        with opener.open(req, timeout=timeout) as resp:
            body = resp.read(MAX_BODY + 1)
            if len(body) > MAX_BODY:
                return resp.status, b"", "body too large"
            return resp.status, body, ""
    except urllib.error.HTTPError as exc:
        note = f"redirect to {exc.headers.get('Location')!r}" if 300 <= exc.code < 400 else exc.reason
        return exc.code, b"", str(note)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return 0, b"", f"{type(exc).__name__}: {getattr(exc, 'reason', exc)}"


def cmd_pull(args: argparse.Namespace) -> int:
    key = None
    if not args.no_key:
        key = os.environ.get("IXPM_API_KEY", "").strip()
        if not key:
            print("IXPM_API_KEY is not set (or use --no-key for the public view)", file=sys.stderr)
            return 2
    base = args.base_url.rstrip("/") + "/"
    out = Path(args.out)
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(out, 0o700)
    opener = urllib.request.build_opener(_NoRedirect())
    index = []

    def get(name: str, path: str, keep=None) -> bytes:
        status, body, note = _fetch(opener, base, path, key, args.timeout)
        if status == 200 and keep is not None:
            try:
                body = keep(body)
            except ValueError as exc:
                status, body, note = 0, b"", str(exc)
        entry = {"name": name, "path": path.split("?")[0], "status": status, "bytes": len(body), "note": note}
        if status == 200:
            target = out / name
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(body)
            entry["file"] = name
        index.append(entry)
        print(f"{status:3d} {len(body):9d} {path.split('?')[0]} {note}".rstrip())
        return body if status == 200 else b""

    if key:
        get("test.txt", "api/v4/test")
    ixf = get("ixf-1.0.json", "api/v4/member-export/ixf/1.0" + ("?withtags=1" if key else ""))
    switches: list[str] = []
    vlan_ids: list[int] = []
    if ixf:
        try:
            data = json.loads(ixf)
            switches = sorted({s["name"] for x in data.get("ixp_list", []) for s in x.get("switch", []) if s.get("name")})
            vlan_ids = sorted({v["id"] for x in data.get("ixp_list", []) for v in x.get("vlan", [])
                               if isinstance(v.get("id"), int)})
        except (ValueError, KeyError, TypeError) as exc:
            print(f"IX-F export not readable: {exc}", file=sys.stderr)
    if key:  # superuser routes (IXP Manager v7.5: admin/api/v4, else 403)
        ids: dict[str, int] = {}
        body = get("provisioner-switch-list.json", "admin/api/v4/provisioner/switch/list.json")
        try:
            ids = {s["name"]: int(s["id"]) for s in json.loads(body)["switches"]} if body else {}
        except (ValueError, KeyError, TypeError) as exc:
            print(f"switch list not readable: {exc}", file=sys.stderr)
        for sw in switches:
            for kind in PROVISIONER_KINDS:
                get(f"provisioner-{kind}-{_safe(sw)}.json",
                    f"admin/api/v4/provisioner/{kind}/switch-name/{urllib.parse.quote(sw, safe='.-')}.json")
        # The provisioner names ports by ifName, which stays empty while IXP Manager does not poll the switch by
        # SNMP. The switch port list has the entered names; the customer per used port links them to members.
        for sw in switches:
            if sw not in ids:
                continue
            body = get(f"switch-ports-{_safe(sw)}.json", f"admin/api/v4/switch/{ids[sw]}/ports?notAssignToPI=1&piNull=0")
            try:
                ports = json.loads(body).get("ports", {}) if body else {}
                used = [int(p["id"]) for p in (ports.values() if isinstance(ports, dict) else ports) if p.get("pi_id")]
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                print(f"port list of {sw} not readable: {exc}", file=sys.stderr)
                used = []
            for sp in used:
                get(f"switch-port-customer-{sp}.json", f"admin/api/v4/switch-port/{sp}/customer")
        for vlan_id in vlan_ids:  # reverse DNS hostnames per VLAN and protocol
            for protocol in (4, 6):
                get(f"dns-arpa-{vlan_id}-{protocol}.json", f"admin/api/v4/dns/arpa/{vlan_id}/{protocol}")
        if args.users:  # contacts of the setting contacts=all; the hashes are dropped before anything is written
            get("users.json", USERS_PATH, keep=keep_user_fields)
    (out / "index.json").write_text(json.dumps({"base_url": base, "with_key": bool(key), "switches": switches,
                                                "endpoints": index}, indent=2) + "\n")
    os.chmod(out / "index.json", 0o600)
    return 0 if ixf else 1


def _norm_ip(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return str(ipaddress.ip_address(value.strip().split("/")[0]))
    except ValueError:
        return None


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", name)


# -- anonymize -------------------------------------------------------------------------------------------------

_EMAIL = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_IPV4 = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(/\d{1,2})?(?![\d.])")
_IPV6 = re.compile(r"(?<![0-9A-Fa-f:])([0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7})(/\d{1,3})?(?![0-9A-Fa-f:])")
_MAC = re.compile(r"(?<![0-9A-Fa-f:])([0-9A-Fa-f]{2}(?:[:-][0-9A-Fa-f]{2}){5}|[0-9A-Fa-f]{4}\.[0-9A-Fa-f]{4}\.[0-9A-Fa-f]{4})(?![0-9A-Fa-f:])")
_URL = re.compile(r"https?://[^\s\"'<>]+")
_ASN_KEYS = {"asnum", "asn", "autsys", "as_number"}
_PHONE_KEY = re.compile(r"phone|fax|mobile", re.IGNORECASE)
# values under these keys are generic (vendors, models, status words, export metadata): kept, not checked as originals
_GENERIC_KEYS = {
    "country", "daemon", "daemon_version", "generator", "lastpolled", "manufacturer", "member_type",
    "model", "os", "os_version", "peering_policy", "peering_policy_list", "state", "status", "timestamp", "type",
    "version", "arpa", "aton", "port_type", "speed",
}
# generic values that may stay anywhere: interface names, numbers, dates, contact hours
_GENERIC_VALUE = re.compile(
    r"(?:(?:et|xe|ge|ae|em|fxp|irb|lo|me|vme|eth|ens|eno|enp|bond|br|vmbr|swp|ethernet|port-channel|vlan)"
    r"[\d/:.\-]*\d[\d/:.\-]*|[\d\s.:/+\-TZ]+|\d{1,2}x\d|true|false|none|null|redacted)", re.IGNORECASE)
# ids that name the IX, its facilities or its PeeringDB records
_ID_KEYS = {"ixf_id": 1000, "peeringdb_id": 4000, "pdb_facility_id": 100}
_URL_KEYS = {"url", "website", "peering_policy_url"}
_HOURS = re.compile(r"\s*\d{1,2}\s*x\s*\d\s*")
# values under these keys are secrets (SNMP communities, passwords, keys): replaced by REDACTED, checked for leaks
_SECRET_KEY = re.compile(r"pass(word|wd)?|secret|community|token|api_?key|psk|md5|snmp_?(v3_)?(auth|priv)", re.IGNORECASE)


class Anonymizer:
    """Consistent replacement of identifying values; built from the IX-F export, applied to every file."""

    def __init__(self, ixf: dict[str, Any] | None, personal_only: bool = False, secrets_only: bool = False) -> None:
        self.secrets_only = secrets_only
        self.personal_only = personal_only or secrets_only
        self.asn: dict[int, int] = {}
        self.names: dict[str, str] = {}
        self.emails: dict[str, str] = {}
        self.phones: dict[str, str] = {}
        self.urls: dict[str, str] = {}
        self.macs: dict[str, str] = {}
        self.ips: dict[str, str] = {}
        self.macros: dict[str, str] = {}  # AS-SET names (as_macro) identify members too
        self.secrets: set[str] = set()
        self.private_vlans: dict[str, str] = {}  # names of private VLANs often name the members using them
        self.public_names: set[str] = set()  # IXP, VLAN and switch names; a secret inside one of them is weak, not leaked
        self.lans: list[tuple[ipaddress._BaseNetwork, ipaddress._BaseNetwork]] = []
        self.member_by_ip: dict[str, str] = {}  # peering LAN address -> fake member name
        self.port_descriptions: set[str] = set()  # provisioner descriptions (abbreviated customer names)
        self.persons: dict[str, str] = {}  # names of IXP Manager users
        self.hostnames: dict[str, str] = {}  # reverse DNS names of the VLAN interfaces (dns/arpa)
        self.ix_names: list[str] = []  # short name and name of the IX (also inside VLAN names, domains, tags)
        self.sites: dict[str, str] = {}  # site part of switch names (after the first dot) -> dc1, dc2, ...
        self.site_tokens: dict[str, str] = {}  # words of the site parts (a colo name, a city code) -> the same generic site
        self.colos: dict[str, str] = {}
        self.dates: dict[str, str] = {}  # member_since: with the member count, real dates would name the IX
        self.ids: dict[tuple[str, int], int] = {}
        self.base_host = ""  # host of the IXP Manager the raw data came from
        self.originals: dict[str, str] = {}  # every identifying input string (lower case) -> its key, for the check
        self.kept: set[str] = set()  # public values (switch, VLAN, port and tag names) the rules left unchanged
        self.original_ids: set[tuple[str, int]] = set()
        self._other4 = 0
        self._other6 = 0
        if ixf:
            self._learn(ixf)

    def _learn(self, ixf: dict[str, Any]) -> None:
        for ixp in ixf.get("ixp_list", []) or []:
            for k in ("shortname", "name"):
                if isinstance(ixp.get(k), str):
                    self.public_names.add(ixp[k].lower())
                    if len(ixp[k].strip()) >= 3 and ixp[k].strip() not in self.ix_names:
                        self.ix_names.append(ixp[k].strip())
            for sw in ixp.get("switch", []) or []:
                name = sw.get("name") if isinstance(sw.get("name"), str) else ""
                if "." in name:
                    site = name.split(".", 1)[1].lower()
                    generic = self.sites.setdefault(site, f"dc{len(self.sites) + 1}")
                    for token in re.split(r"[-_.]", site):
                        if len(token) >= 3:
                            self.site_tokens.setdefault(token, generic)
            for item in (ixp.get("vlan", []) or []) + (ixp.get("switch", []) or []):
                if isinstance(item.get("name"), str):
                    self.public_names.add(item["name"].lower())
        v4_next, v6_next = int(ipaddress.ip_address("198.18.0.0")), int(ipaddress.ip_address("2001:db8::"))
        for ixp in ixf.get("ixp_list", []) or []:
            for vlan in ixp.get("vlan", []) or []:
                for fam in ("ipv4", "ipv6"):
                    p = vlan.get(fam) or {}
                    if not p.get("prefix"):
                        continue
                    net = ipaddress.ip_network(f"{p['prefix']}/{p['mask_length']}", strict=False)
                    size = net.num_addresses
                    if net.version == 4:
                        base, v4_next = v4_next + (-v4_next % size), v4_next + (-v4_next % size) + size
                    else:
                        base, v6_next = v6_next + (-v6_next % size), v6_next + (-v6_next % size) + size
                    self.lans.append((net, ipaddress.ip_network(f"{ipaddress.ip_address(base)}/{net.prefixlen}")))
        for m in ixf.get("member_list", []) or []:
            asn = m.get("asnum")
            if isinstance(asn, int) and asn not in self.asn:
                self.asn[asn] = 4200000000 + len(self.asn) + 1
            for conn in m.get("connection_list", []) or []:
                for att in conn.get("vlan_list", []) or []:
                    for fam in ("ipv4", "ipv6"):
                        self._macro((att.get(fam) or {}).get("as_macro"))
            name = m.get("name")
            if isinstance(name, str) and name.strip() and name not in self.names:  # short ones are replaced whole
                self.names[name] = f"Member {len(self.names) + 1:03d}"
            fake = self.names.get(name) if isinstance(name, str) else None
            for conn in m.get("connection_list", []) or []:
                for att in conn.get("vlan_list", []) or []:
                    for fam in ("ipv4", "ipv6"):
                        addr = _norm_ip((att.get(fam) or {}).get("address"))
                        if addr and fake:
                            self.member_by_ip[addr] = fake
        if not ixf.get("member_list"):
            return
        for v in (ixf.get("member_list") or []):
            self._learn_strings(v)

    def _learn_strings(self, value: Any, key: str = "") -> None:
        # collect contact values first, so the leak check knows every original
        if isinstance(value, dict):
            for k, v in value.items():
                self._learn_strings(v, k)
        elif isinstance(value, list):
            for v in value:
                self._learn_strings(v, key)
        elif isinstance(value, str) and _PHONE_KEY.search(key) and value.strip():
            self._phone(value)

    def _macro(self, value: Any) -> Any:
        if not isinstance(value, str) or not value.strip():
            return value
        m = re.fullmatch(r"AS(\d+)", value.strip(), re.IGNORECASE)
        if m:  # an ASN as macro
            return f"AS{self.asn.setdefault(int(m.group(1)), 4200000000 + len(self.asn) + 1)}"
        key = value.strip().upper()
        return self.macros.setdefault(key, f"AS-MEMBER-{len(self.macros) + 1:03d}")

    def _person(self, value: str) -> str:
        if value in self.names:  # a role account named like its member
            return value if self.personal_only else self.names[value]
        return self.persons.setdefault(value, f"Person {len(self.persons) + 1:03d}")

    def _hostname(self, value: Any, address: str | None) -> Any:
        """A hostname of the owner of the address: member-001.ixp.example.net, -2, -3 for more of the same member."""
        if not isinstance(value, str) or not value.strip():
            return value
        low = value.strip().lower().rstrip(".")
        if low not in self.hostnames:
            owner = self.member_by_ip.get(address or "", "host")
            slug = re.sub(r"[^a-z0-9]+", "-", owner.lower()).strip("-")
            taken = set(self.hostnames.values())
            name, n = f"{slug}.ixp.example.net", 1
            while name in taken:
                n += 1
                name = f"{slug}-{n}.ixp.example.net"
            self.hostnames[low] = name
        return self.hostnames[low]

    def _phone(self, value: str) -> str:
        return self.phones.setdefault(value, f"+49 000 {len(self.phones) + 1:06d}")

    def _email(self, value: str) -> str:
        low = value.lower()
        if low not in self.emails:
            self.emails[low] = f"contact-{len(self.emails) + 1:03d}@example.net"
        return self.emails[low]

    def _url(self, value: str) -> str:
        return self.urls.setdefault(value, f"https://example.net/link-{len(self.urls) + 1:03d}")

    def _mac(self, value: str) -> str:
        bare = re.sub(r"[:.\-]", "", value.lower())
        if bare not in self.macs:
            n = len(self.macs) + 1
            self.macs[bare] = "02:00:00:" + ":".join(f"{(n >> s) & 0xFF:02x}" for s in (16, 8, 0))
        return self.macs[bare]

    def _ip(self, text: str) -> str:
        addr_s, _, plen = text.partition("/")
        try:
            addr = ipaddress.ip_address(addr_s)
        except ValueError:
            return text
        key = str(addr)
        if key not in self.ips:
            for real, fake in self.lans:
                if addr in real:
                    self.ips[key] = str(ipaddress.ip_address(int(fake.network_address) + int(addr) - int(real.network_address)))
                    break
            else:
                if addr.version == 4:
                    self._other4 += 1
                    self.ips[key] = str(ipaddress.ip_address(int(ipaddress.ip_address("203.0.113.0")) + self._other4 % 256))
                else:
                    self._other6 += 1
                    self.ips[key] = str(ipaddress.ip_address(int(ipaddress.ip_address("2001:db8:ffff::")) + self._other6))
        return self.ips[key] + (f"/{plen}" if plen else "")

    def collect(self, value: Any, key: str = "") -> None:
        """Remember the identifying strings and ids of an input file for the leak check (before anonymizing)."""
        if isinstance(value, dict):
            user_row = "custid" in value and "email" in value  # person names: checked in users.json only
            for k, v in value.items():
                if key == "tags":  # the names of member tags are the keys
                    self.collect(k, "tags")
                if not (user_row and k == "name"):
                    self.collect(v, k)
        elif isinstance(value, list):
            for v in value:
                self.collect(v, key)
        elif isinstance(value, bool) or value is None:
            return
        elif isinstance(value, int):
            if key in _ID_KEYS:
                self.original_ids.add((key, value))
        elif isinstance(value, str):
            v = value.strip()
            if (len(v) >= 3 and key.lower() not in _GENERIC_KEYS and not _SECRET_KEY.search(key)
                    and not _GENERIC_VALUE.fullmatch(v) and v.lower() not in self.originals):
                self.originals[v.lower()] = key or "text"

    def _public(self, original: Any, result: Any) -> Any:
        """A value in a public position (switch, public VLAN, interface or tag name): may stay if no rule changed it."""
        if isinstance(original, str) and isinstance(result, str) and original.strip().lower() == result.strip().lower():
            self.kept.add(original.strip().lower())
        return result

    def _infra(self, s: str) -> str:
        """IX name, sites and the IXP Manager host in free text."""
        if self.base_host:
            s = re.sub(re.escape(self.base_host), "ixpm.example.net", s, flags=re.IGNORECASE)
        for site in sorted(self.sites, key=len, reverse=True):
            s = re.sub(rf"(?<![a-z0-9]){re.escape(site)}(?![a-z0-9])", self.sites[site], s, flags=re.IGNORECASE)
        for token in sorted(self.site_tokens, key=len, reverse=True):
            s = re.sub(rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", self.site_tokens[token], s, flags=re.IGNORECASE)
        for real in sorted(self.ix_names, key=len, reverse=True):
            s = re.sub(re.escape(real), "ExampleIX", s, flags=re.IGNORECASE)
        return re.sub(r"exampleix\.[a-z]{2,24}(?![\w.])", "ixp.example.net", s, flags=re.IGNORECASE)

    def text(self, s: str, key: str = "") -> str:
        if _PHONE_KEY.search(key) and s.strip():
            return self._phone(s)
        if key.lower() in _URL_KEYS and s.strip():
            return self._url(s.strip())
        s = _URL.sub(lambda m: self._url(m.group(0)), s)
        s = _EMAIL.sub(lambda m: self._email(m.group(0)), s)
        s = _MAC.sub(lambda m: self._mac(m.group(0)), s)
        s = _IPV4.sub(lambda m: self._ip(m.group(0)), s)
        s = _IPV6.sub(lambda m: self._ip(m.group(0)) if m.group(1).count(":") >= 2 else m.group(0), s)
        for real in sorted(self.macros, key=len, reverse=True):
            s = re.sub(rf"(?<![\w-]){re.escape(real)}(?![\w-])", self.macros[real], s, flags=re.IGNORECASE)
        for real in sorted(self.names, key=len, reverse=True):
            if len(real.strip()) >= 3:  # shorter names only as whole values (value())
                s = re.sub(re.escape(real), self.names[real], s, flags=re.IGNORECASE)
        for real, fake in self.asn.items():
            s = re.sub(rf"\bAS{real}\b", f"AS{fake}", s, flags=re.IGNORECASE)
        return self._infra(s)

    def value(self, v: Any, key: str = "") -> Any:
        if key and _SECRET_KEY.search(key) and not isinstance(v, (dict, list, bool)) and v not in (None, ""):
            if len(str(v)) >= 3 and str(v) != "REDACTED":  # already redacted input
                self.secrets.add(str(v))
            return "REDACTED"
        if self.personal_only:
            return self._personal(v, key)
        if isinstance(v, dict):
            if v.get("private") is False or ("tag" in v and "name" in v and "private" not in v):  # a public VLAN
                return {k: (self._public(x, self.value(x, k)) if k in ("name", "config_name") else self.value(x, k))
                        for k, x in v.items()}
            if v.get("private") is True:
                for k in ("name", "config_name"):
                    if isinstance(v.get(k), str) and v[k].strip():
                        self.private_vlans.setdefault(v[k], f"PRIVATE-VLAN-{len(self.private_vlans) + 1:02d}")
                return {k: (self.private_vlans[x] if k in ("name", "config_name") and x in self.private_vlans
                            else self.value(x, k)) for k, x in v.items()}
            if "custid" in v and "email" in v and isinstance(v.get("name"), str):
                # a user row: the name is a person's name, which no other file knows
                return {k: (self._person(x) if k == "name" and x.strip() else self.value(x, k)) for k, x in v.items()}
            if {"address", "hostname", "arpa"} <= v.keys() and _norm_ip(v.get("address")):
                # reverse DNS entry: the hostname often names the member; arpa and aton follow the fake address
                fake = ipaddress.ip_address(self._ip(_norm_ip(v["address"])))
                rest = {k: self.value(x, k) for k, x in v.items() if k not in ("address", "hostname", "arpa", "aton")}
                return {**rest, "address": str(fake), "hostname": self._hostname(v["hostname"], _norm_ip(v["address"])),
                        "arpa": fake.reverse_pointer + ".",
                        "aton": str(int(fake)) if fake.version == 4 else f"{int(fake):032X}"}
            if "virtualinterfaceid" in v and "description" in v and isinstance(v.get("vlans"), list):
                # provisioner layer2 interface: the description is the abbreviated customer name, which the export
                # does not contain; it becomes the fake name of the member that owns the interface's addresses
                if isinstance(v["description"], str) and len(v["description"].strip()) >= 3:
                    self.port_descriptions.add(v["description"].strip())
                owners = [self.member_by_ip.get(_norm_ip(a)) for vl in v["vlans"] if isinstance(vl, dict)
                          for a in (vl.get("ipaddresses") or {}).values()]
                owner = next((o for o in owners if o), "Member unknown")
                return {k: (owner if k == "description" else self.value(x, k)) for k, x in v.items()}
            if "asnum" in v and isinstance(v.get("name"), str) and v["name"] in self.names:  # a member, any name length
                return {k: (self.names[x] if k == "name" else self.value(x, k)) for k, x in v.items()}
            if key == "tags":  # member tags: the tag names are keys, their display names the values
                return {self._public(k, self.text(k)): self._public(x, self.value(x, k)) for k, x in v.items()}
            if "virtualinterfaceid" in v or "switchport" in v or "sp_name" in v or key == "switch" or "snmpcommunity" in v \
                    or "snmppasswd" in v:  # interfaces, ports and switches: their names are public
                return {k: (self._public(x, self.value(x, k)) if k in ("name", "hostname") and key != "member_list"
                            else self.value(x, k)) for k, x in v.items()}
            return {k: self.value(x, k) for k, x in v.items()}
        if isinstance(v, list):
            return [self.value(x, key) for x in v]
        if key in _ID_KEYS and isinstance(v, int) and not isinstance(v, bool):
            return self.ids.setdefault((key, v), _ID_KEYS[key] + sum(k == key for k, _ in self.ids) + 1)
        if isinstance(v, str) and v.strip():
            low = key.lower()
            if low == "city":
                return "Example City"
            if low == "member_since":
                n = len(self.dates) if v not in self.dates else 0
                return self.dates.setdefault(v, f"{2020 + n // 12}-{n % 12 + 1:02d}-01T00:00:00Z")
            if low == "colo":
                return self.colos.setdefault(v.strip(), f"Datacenter {len(self.colos) + 1}")
            if low in ("software", "osversion"):
                return re.sub(r"\d[\w.\-]*", "1.0", v)
            if low.endswith("contact_hours"):
                return v if _HOURS.fullmatch(v) else "24x7"
            if "mac" in low and re.fullmatch(r"[0-9A-Fa-f]{12}", v.strip()):
                return self._mac(v.strip())
        if key.lower() in _ASN_KEYS and isinstance(v, int) and not isinstance(v, bool):
            return self.asn.setdefault(v, 4200000000 + len(self.asn) + 1)
        if key.lower() in _ASN_KEYS and isinstance(v, str) and v.isdigit():
            return str(self.asn.setdefault(int(v), 4200000000 + len(self.asn) + 1))
        if key.lower() == "as_macro" and isinstance(v, str):
            return self._macro(v)
        if isinstance(v, str):
            return self.text(v, key)
        return v

    def _personal(self, v: Any, key: str) -> Any:
        """value() for --personal-only: e-mail addresses, phone numbers and user names only (secrets are done)."""
        if isinstance(v, dict):
            if "custid" in v and "email" in v and isinstance(v.get("name"), str) and not self.secrets_only:
                return {k: (self._person(x) if k == "name" and x.strip() else self.value(x, k)) for k, x in v.items()}
            return {k: self.value(x, k) for k, x in v.items()}
        if isinstance(v, list):
            return [self.value(x, key) for x in v]
        if isinstance(v, str) and not self.secrets_only:
            if _PHONE_KEY.search(key) and v.strip():
                return self._phone(v)
            return _EMAIL.sub(lambda m: self._email(m.group(0)), v)
        return v

    def weak_secrets(self) -> set[str]:
        """Secrets that are part of a public name (e.g. an SNMP community equal to the IX name): not a leak when
        the public name shows up, but worth a warning."""
        return {v for v in self.secrets if any(v.lower() in n for n in self.public_names)}

    def _personal_leaks(self, text: str, file: str) -> list[str]:
        """Personal data and secrets still in the output: checked in every mode (personal data not with --secrets-only)."""
        low = text.lower()
        found = []
        if self.secrets_only:
            return [f"secret #{i}" for i, v in enumerate(sorted(self.secrets), 1)
                    if v not in self.weak_secrets() and re.search(rf"(?<![\w-]){re.escape(v)}(?![\w-])", text)]
        if file == "users.json":  # person names come only from there; elsewhere the same word is a coincidence
            found += [f"person #{i}" for i, v in enumerate(self.persons, 1)
                      if len(v.strip()) >= 3 and re.search(rf"(?<!\w){re.escape(v)}(?!\w)", text, re.IGNORECASE)]
        for kind, values in (("email", self.emails), ("phone", self.phones)):
            found += [f"{kind} #{i}" for i, v in enumerate(values, 1) if v.lower() in low]
        found += [f"secret #{i}" for i, v in enumerate(sorted(self.secrets), 1)
                  if v not in self.weak_secrets() and re.search(rf"(?<![\w-]){re.escape(v)}(?![\w-])", text)]
        return found

    def leaks(self, text: str, file: str = "") -> list[str]:
        """Originals that are still in the output text of a file."""
        if self.personal_only:
            return self._personal_leaks(text, file)
        found = []
        low = text.lower()
        # independent of the rules above: any identifying input string, any id of the IX or its facilities
        for i, (v, key) in enumerate(sorted(self.originals.items()), 1):
            if v not in self.kept and v in low and re.search(rf"(?<![\w]){re.escape(v)}(?![\w])", low):
                found.append(f"original #{i} under {key!r} ({len(v)} characters)")
        for key, v in sorted(self.original_ids):
            if re.search(rf'"{key}"\s*:\s*{v}\b', text):
                found.append(f"{key} {v}")
        for name in self.names:
            if name.lower() in low:
                found.append(f"member name {name[:3]}...")
        found += self._personal_leaks(text, file)
        found += [f"url #{i}" for i, v in enumerate(self.urls, 1) if v.lower() in low]
        for i, bare in enumerate(self.macs, 1):
            colon = ":".join(bare[j : j + 2] for j in range(0, 12, 2))
            if colon in low or bare in low:
                found.append(f"mac #{i}")
        for real in self.ips:
            if re.search(rf"(?<![\w.:]){re.escape(real)}(?![\w:]|\.\d)", text):
                found.append(f"ip {real}")
        found += [f"port description #{i}" for i, v in enumerate(sorted(self.port_descriptions), 1)
                  if not any(v.lower() in n for n in self.public_names)
                  and re.search(rf"(?<![\w-]){re.escape(v)}(?![\w-])", text, re.IGNORECASE)]
        found += [f"private vlan #{i}" for i, v in enumerate(self.private_vlans, 1) if v.lower() in low]
        found += [f"hostname #{i}" for i, v in enumerate(self.hostnames, 1)
                  if re.search(rf"(?<![\w.-]){re.escape(v)}(?![\w-])", low)]
        for real in self.macros:
            if re.search(rf"(?<![\w-]){re.escape(real)}(?![\w-])", text, re.IGNORECASE):
                found.append(f"as-set {real[:4]}...")
        for real in self.asn:
            if re.search(rf"\bAS{real}\b", text, re.IGNORECASE) or re.search(rf'"(?:asnum|asn|autsys|as_number)"\s*:\s*"?{real}\b', text):
                found.append(f"asn {real}")
        return found


def cmd_anonymize(args: argparse.Namespace) -> int:
    raw, out = Path(args.raw), Path(args.out)
    index = json.loads((raw / "index.json").read_text())
    files = [e["file"] for e in index["endpoints"] if e.get("file")]
    ixf = json.loads((raw / "ixf-1.0.json").read_text()) if "ixf-1.0.json" in files else None
    anon = Anonymizer(ixf, personal_only=args.personal_only, secrets_only=args.secrets_only)
    anon.base_host = urllib.parse.urlsplit(index.get("base_url") or "").hostname or ""
    if anon.base_host:
        anon.originals[anon.base_host.lower()] = "base_url"
    for name in files:  # every identifying string of the input, for the leak check
        if name.endswith(".json") and name != "test.txt":
            try:
                anon.collect(json.loads((raw / name).read_text(encoding="utf-8", errors="replace")))
            except ValueError:
                pass
    results: dict[str, str] = {}
    order = sorted(files, key=lambda f: (f != "ixf-1.0.json", f))  # the export first: it defines the mapping
    for name in order:
        if name == "test.txt":  # names the key's user; only its status goes into index.json
            continue
        body = (raw / name).read_text(encoding="utf-8", errors="replace")
        target = name if anon.personal_only else anon.text(name)  # file names carry switch names
        if name.endswith(".json"):
            try:
                results[target] = json.dumps(anon.value(json.loads(body)), indent=2, ensure_ascii=False, sort_keys=True) + "\n"
            except ValueError:
                results[target + ".txt"] = anon.text(body)
        else:
            results[target] = anon.text(body)
    endpoints = [{k: e[k] for k in ("name", "path", "status", "bytes", "note") if k in e} for e in index["endpoints"]]
    switches = index["switches"]
    if not anon.personal_only:  # paths and file names carry switch names, notes may name the host
        endpoints = [{k: (anon.text(x) if isinstance(x, str) else x) for k, x in e.items()} for e in endpoints]
        switches = anon.value(switches)
    meta = {"base_url": "https://ixpm.example.net/", "with_key": index["with_key"], "switches": switches,
            "endpoints": endpoints}
    results["index.json"] = json.dumps(meta, indent=2) + "\n"
    leaks = [f"{name}: {leak}" for name, text in results.items() for leak in anon.leaks(text, name)]
    if leaks:
        print("NOT written, originals left in the output:", *leaks[:20], sep="\n  ", file=sys.stderr)
        return 1
    out.mkdir(parents=True, exist_ok=True)
    for name, text in results.items():
        (out / name).write_text(text, encoding="utf-8")
    if anon.weak_secrets():
        print(f"WARNING: {len(anon.weak_secrets())} redacted secret value(s) (e.g. SNMP community) are part of a public "
              "IXP, VLAN or switch name: weak secret", file=sys.stderr)
    if anon.secrets_only:
        print(f"{len(results)} files, secrets only: {len(anon.secrets)} redacted")
        return 0
    if anon.personal_only:
        print(f"{len(results)} files, personal data only: {len(anon.persons)} persons, {len(anon.emails)} emails, "
              f"{len(anon.phones)} phones replaced, {len(anon.secrets)} secrets redacted")
        return 0
    print(f"{len(results)} files, {len(anon.names)} names, {len(anon.persons)} persons, {len(anon.asn)} ASNs, "
          f"{len(anon.emails)} emails, "
          f"{len(anon.phones)} phones, {len(anon.macs)} MACs, {len(anon.ips)} IPs replaced")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pull", help="GET the endpoints into a raw directory")
    p.add_argument("--base-url", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--no-key", action="store_true", help="public view: IX-F export without the key")
    p.add_argument("--timeout", type=float, default=30)
    p.add_argument("--users", action="store_true",
                   help="also the user list (superuser key), reduced to the fields the plugin reads")
    a = sub.add_parser("anonymize", help="raw directory -> anonymized fixtures")
    a.add_argument("--raw", required=True)
    a.add_argument("--out", required=True)
    a.add_argument("--personal-only", action="store_true",
                   help="replace only personal data and secrets (real members, for local development; never commit)")
    a.add_argument("--secrets-only", action="store_true",
                   help="replace only secrets (real members and contacts, for a test instance; never commit)")
    args = ap.parse_args(argv)
    return cmd_pull(args) if args.cmd == "pull" else cmd_anonymize(args)


if __name__ == "__main__":
    sys.exit(main())
