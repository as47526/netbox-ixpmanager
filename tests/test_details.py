"""Fetching the superuser data (switch details, ports, port customers, users) from the anonymized fixtures."""

import json
from pathlib import Path
from urllib.parse import urlsplit

import requests
from test_client import FakeResponse

from netbox_ixpmanager.client import IXPManagerClient, parse_ixf
from netbox_ixpmanager.details import fetch_details

FIXTURES = Path(__file__).resolve().parent / "fixtures"
KEYED = FIXTURES / "example-ix-key"


class FixtureSession:
    """Answers like IXP Manager from tests/fixtures/example-ix-key (index.json); refuse: path prefixes answered with
    403, fail: paths answered with 500."""

    def __init__(self, refuse=(), fail=()):
        index = json.loads((KEYED / "index.json").read_text())["endpoints"]
        self.files = {urlsplit(e["path"]).path: (e["status"], e["name"]) for e in index}
        self.refuse, self.fail = refuse, fail
        self.calls = []

    def get(self, url, **kwargs):
        path = urlsplit(url).path.lstrip("/")
        self.calls.append(path)
        if any(path.startswith(r) for r in self.refuse):
            return FakeResponse(403, b"{}")
        if path in self.fail:
            return FakeResponse(500, b"Server Error")
        if path == "admin/api/v4/user/json":  # like IXP Manager: whole rows, password hashes included
            return FakeResponse(body=(FIXTURES / "users-synthetic.json").read_bytes())
        status, name = self.files.get(path, (404, None))
        if status != 200:
            return FakeResponse(status, b"Server Error")
        return FakeResponse(body=(KEYED / name).read_bytes())


def export():
    return parse_ixf(json.loads((KEYED / "ixf-1.0.json").read_text()))


def test_fetch_details_from_the_fixtures():
    session = FixtureSession()
    details = fetch_details(IXPManagerClient("https://ixpm.example.net", "k", session=session), export(), users=True)
    assert len(details.switches) == 11
    assert details.switches[4]["ipv4addr"] == "203.0.113.1" and "snmpcommunity" not in details.switches[4]
    # IXP Manager answers HTTP 500 for the ports of the two switches without ports: not read, named in warnings
    assert sorted(k for k, v in details.ports.items() if v is None) == [7, 13]
    assert sum(len(v) for v in details.ports.values() if v) == 104
    assert len(details.port_customers) == 29 and not details.unread_customers
    assert [u["id"] for u in details.users] == [1, 10, 11, 12]
    assert all("password" not in u for u in details.users)
    assert len(details.warnings) == 2 and all("ports not read" in w for w in details.warnings)
    assert not any(c.startswith("admin/api/v4/router") for c in session.calls)
    # the 802.1Q tag of the export's only VLAN (IXP Manager id 1), from the first switch's VLAN list
    assert details.vlan_tags == {(3, 1): 600}
    assert sum("/provisioner/vlans/" in c for c in session.calls) == 1
    # reverse DNS hostnames of the VLAN, both protocols
    names = details.hostnames[(3, 1)]
    assert len(names) == 52 and names["198.18.0.1"] == "member-021.ixp.example.net"
    assert [c for c in session.calls if "/dns/arpa/" in c] == ["admin/api/v4/dns/arpa/1/4", "admin/api/v4/dns/arpa/1/6"]


def test_hostnames_of_a_vlan_are_kept_only_when_both_protocols_were_read():
    session = FixtureSession(fail=("admin/api/v4/dns/arpa/1/6",))
    details = fetch_details(IXPManagerClient("https://ixpm.example.net", "k", session=session), export(), users=False)
    assert details.hostnames == {} and any("reverse DNS hostnames not read" in w for w in details.warnings)


def test_no_users_unless_asked():
    session = FixtureSession()
    details = fetch_details(IXPManagerClient("https://ixpm.example.net", "k", session=session), export(), users=False)
    assert details.users is None and "admin/api/v4/user/json" not in session.calls


def test_a_key_refused_midway_keeps_what_was_read():
    session = FixtureSession(refuse=("admin/api/v4/switch-port/",))
    details = fetch_details(IXPManagerClient("https://ixpm.example.net", "k", session=session), export(), users=True)
    assert details.users is None
    assert all(v is None for v in details.ports.values())  # no switch's ports were read completely
    assert any("key was refused" in w for w in details.warnings)


class DeadSession(FixtureSession):
    """IXP Manager stops answering after a number of requests."""

    def __init__(self, after):
        super().__init__()
        self.after = after

    def get(self, url, **kwargs):
        if len(self.calls) >= self.after:
            self.calls.append(urlsplit(url).path.lstrip("/"))
            raise requests.Timeout()
        return super().get(url, **kwargs)


def test_an_ixp_manager_that_stops_answering_ends_the_fetch():
    """One timeout, not one per port: the rest counts as not read, so the sync keeps it."""
    session = DeadSession(after=4)
    details = fetch_details(IXPManagerClient("https://ixpm.example.net", "k", session=session), export(), users=True)
    assert len(session.calls) == 5
    assert details.users is None and not details.vlan_tags and not details.hostnames
    assert any("stopped answering" in w for w in details.warnings)
