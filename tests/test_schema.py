import copy
import ipaddress
import json
from pathlib import Path

import pytest

from netbox_ixpmanager.client import SchemaError, normalize_mac, parse_ixf

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def ixf():
    return json.loads((FIXTURES / "ixf-synthetic.json").read_text())


def test_parses_the_sample(ixf):
    exp = parse_ixf(ixf)
    assert exp.version == "1.0"
    assert exp.switch_names() == ["CORE100-01-TST01", "CORE100-01-TST02"]
    (ixp,) = exp.ixps
    assert ixp.vlans[0].ipv4_prefix == ipaddress.ip_network("100.64.0.0/26")
    assert ixp.vlans[0].ipv6_prefix == ipaddress.ip_network("fd00:15b:1::/64")
    assert ixp.extra == {"support_email": "noc@test-ix.invalid"}

    first, second = exp.members
    assert first.asnum == 65001
    assert second.asnum == 65002  # given as a string
    att = first.connections[0].vlans[0]
    assert att.ipv4.address == ipaddress.ip_address("100.64.0.10")
    assert att.ipv4.routeserver is True and att.ipv4.max_prefix == 100
    assert att.ipv4.mac_addresses == ("00:1b:21:aa:bb:cc", "00:1b:21:aa:bb:cd")
    assert att.ipv6.address == ipaddress.ip_address("fd00:15b:1::10")
    assert second.connections[0].vlans[0].ipv4.routeserver is False  # 0
    assert second.connections[0].vlans[0].ipv6 is None
    assert [p.if_speed for p in first.connections[0].ports] == [10000, 10000]
    # what IXP Manager adds with withtags=1 is kept
    assert first.extra["ixp_manager"]["in_manrs"] is True


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda d: d["member_list"][0].update(asnum=0), r"member_list\[0\]\.asnum: 0 out of range"),
        (lambda d: d["member_list"][0].update(asnum=True), r"member_list\[0\]\.asnum: expected an integer"),
        (lambda d: d["member_list"][0].update(asnum=4294967296), "out of range"),
        (lambda d: d["member_list"][1].pop("asnum"), r"member_list\[1\]\.asnum: missing"),
        (
            lambda d: d["member_list"][0]["connection_list"][0]["vlan_list"][0]["ipv4"].update(address="fd00::1"),
            r"vlan_list\[0\]\.ipv4\.address: fd00::1 is not IPv4",
        ),
        (
            lambda d: d["member_list"][0]["connection_list"][0]["vlan_list"][0]["ipv4"].update(mac_addresses=["xx"]),
            r"mac_addresses\[0\]: not a MAC",
        ),
        (lambda d: d["ixp_list"][0]["vlan"][0]["ipv4"].update(prefix="100.64.0.1"), "has host bits set"),
        (
            lambda d: d["member_list"][0]["connection_list"][0]["if_list"][0].update(switch_id=99),
            r"if_list\[0\]\.switch_id: 99 is not in any switch list",
        ),
        (
            lambda d: d["member_list"][0]["connection_list"][0]["vlan_list"][0].update(vlan_id=7),
            r"vlan_id: 7 is not in any vlan list",
        ),
        (lambda d: d.update(version="0.7"), r"\$\.version"),
        (lambda d: d.update(member_list={}), r"\$\.member_list: expected a list"),
    ],
)
def test_rejects_bad_values_with_their_path(ixf, change, message):
    bad = copy.deepcopy(ixf)
    change(bad)
    with pytest.raises(SchemaError, match=message):
        parse_ixf(bad)


@pytest.mark.parametrize(
    "spelling", ["00:1B:21:AA:BB:CC", "00-1b-21-aa-bb-cc", "001b.21aa.bbcc", "001B21AABBCC", " 00:1b:21:aa:bb:cc "]
)
def test_normalize_mac(spelling):
    assert normalize_mac(spelling) == "00:1b:21:aa:bb:cc"


@pytest.mark.parametrize("bad", ["", "00:1b:21:aa:bb", "00:1b:21:aa:bb:cc:dd", "zz:1b:21:aa:bb:cc", None])
def test_normalize_mac_rejects(bad):
    with pytest.raises(ValueError):
        normalize_mac(bad)


def test_anonymized_ix_public_export():
    """Anonymized public view of a real IX, IXP Manager 7.5 (tools/ixpm_fixtures.py pull --no-key)."""
    data = json.loads((FIXTURES / "example-ix-public" / "ixf-1.0.json").read_text())
    exp = parse_ixf(data)
    assert exp.extra["generator"] == "IXP Manager v7.5.0"
    (ixp,) = exp.ixps
    assert ixp.shortname == "ExampleIX" and ixp.ixf_id == 1000 and ixp.peeringdb_id == 4000
    assert [v.name for v in ixp.vlans] == ["ExampleIX Peering LAN"]
    assert len(ixp.switches) == 11
    assert len(exp.members) == 23
    conns = [c for m in exp.members for c in m.connections]
    assert len(conns) == 29 and all(len(c.ports) == 1 for c in conns)
    # route server and collector details come as "services" next to the address
    att = [v for c in conns for v in c.vlans]
    assert any(a.ipv4 and "services" in a.ipv4.extra for a in att)


KEYED = Path(__file__).parent / "fixtures" / "example-ix-key"


def test_exampleix_keyed_export_and_provisioner_agree():
    exp = parse_ixf(json.loads((KEYED / "ixf-1.0.json").read_text()))
    assert len(exp.members) == 23 and len(exp.switch_names()) == 11
    members = {m.name for m in exp.members}
    index = json.loads((KEYED / "index.json").read_text())
    assert index["with_key"] and {e["status"] for e in index["endpoints"]} == {200, 500}
    l2 = [e for f in sorted(KEYED.glob("provisioner-layer2interfaces-*.json"))
          for e in json.loads(f.read_text())["layer2interfaces"]]
    conns = sum(len(m.connections) for m in exp.members)
    assert len(l2) == conns == 29
    assert {e["description"] for e in l2} <= members  # every interface belongs to a member of the export
    # IXP Manager does not poll these switches by SNMP: the provisioner has no ifName for hardware ports
    assert sum(1 for e in l2 if e["name"]) == 2
    for f in set(KEYED.glob("provisioner-switch-*.json")) - {KEYED / "provisioner-switch-list.json"}:
        assert json.loads(f.read_text())["switch"].get("snmpcommunity") in (None, "REDACTED")
