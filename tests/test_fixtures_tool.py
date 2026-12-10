"""The phase 0 tool tools/ixpm_fixtures.py: anonymization is consistent and leaves no originals."""

import importlib.util
import json
from pathlib import Path

import pytest

from netbox_ixpmanager.client import parse_ixf

ROOT = Path(__file__).parent.parent
spec = importlib.util.spec_from_file_location("ixpm_fixtures", ROOT / "tools" / "ixpm_fixtures.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

ORIGINALS = [
    "Beispiel Netz GmbH", "Zweites Beispiel AG", "example-net.invalid", "second.invalid", "+49 30 1234567",
    "00:1B:21:AA:BB:CC", "001b.21aa.bbcd", "100.64.0.10", "100.64.0.11", "fd00:15b:1::10", "65001", "65002",
    "AS-EXAMPLE", "s3cretCommunity", "otherSecret1", "BEISPIEL-ZWEITES-TRANSFER", "beispiel-zweites",
    "BspNetz", "Unbekannt", "unknown.example.invalid", "1681915914", "10.0.64.100.in-addr",
]


@pytest.fixture
def raw(tmp_path):
    ixf = json.loads((ROOT / "tests" / "fixtures" / "ixf-synthetic.json").read_text())
    d = tmp_path / "raw"
    d.mkdir()
    (d / "ixf-1.0.json").write_text(json.dumps(ixf))
    (d / "test.txt").write_text("Authenticated as someone@example-net.invalid")
    l2 = {"layer2interfaces": [
        {"name": "xe-0/0/1", "description": "BspNetz", "virtualinterfaceid": 7, "type": "edge", "speed": 10000,
         "vlans": [{"number": 600, "macaddresses": ["00:1b:21:aa:bb:cc"],
                    "ipaddresses": {"ipv4": "100.64.0.10", "ipv6": "fd00:15b:1::10"}}]},
        {"name": None, "description": "Unbekannt", "virtualinterfaceid": 8, "type": "edge", "speed": 1000,
         "vlans": [{"number": 600, "macaddresses": [], "ipaddresses": {"ipv4": "100.64.0.99"}}]}]}
    (d / "provisioner-layer2interfaces-CORE100-01-TST01.json").write_text(json.dumps(l2))
    sw = {"name": "CORE100-01-TST01", "hostname": "core100-01.tst01.example", "snmppasswd": "s3cretCommunity",
          "snmp": {"community": "otherSecret1"}, "loopback_ip": "10.250.0.1", "password_enabled": False}
    (d / "provisioner-switch-CORE100-01-TST01.json").write_text(json.dumps(sw))
    vl = {"vlans": [{"name": "BEISPIEL-ZWEITES-TRANSFER", "tag": 601, "private": True, "config_name": "beispiel-zweites"},
                    {"name": "Peering LAN", "tag": 600, "private": False, "config_name": "peering"}]}
    (d / "provisioner-vlans-CORE100-01-TST01.json").write_text(json.dumps(vl))
    arpa = [{"enabled": True, "address": "100.64.0.10", "hostname": "bspnetz.peering.example-net.invalid",
             "aton": "1681915914", "arpa": "10.0.64.100.in-addr.arpa."},
            {"enabled": False, "address": "100.64.0.99", "hostname": "unknown.example.invalid",
             "aton": "1681916003", "arpa": "99.0.64.100.in-addr.arpa."}]
    (d / "dns-arpa-1-4.json").write_text(json.dumps(arpa))
    index = {"base_url": "https://ixpm.real.invalid/", "with_key": True, "switches": ["CORE100-01-TST01"],
             "endpoints": [
                 {"name": "test.txt", "path": "api/v4/test", "status": 200, "bytes": 1, "note": "", "file": "test.txt"},
                 {"name": "ixf-1.0.json", "path": "x", "status": 200, "bytes": 1, "note": "", "file": "ixf-1.0.json"},
                 {"name": "provisioner-layer2interfaces-CORE100-01-TST01.json", "path": "y", "status": 200, "bytes": 1,
                  "note": "", "file": "provisioner-layer2interfaces-CORE100-01-TST01.json"},
                 {"name": "provisioner-switch-CORE100-01-TST01.json", "path": "w", "status": 200, "bytes": 1, "note": "",
                  "file": "provisioner-switch-CORE100-01-TST01.json"},
                 {"name": "provisioner-vlans-CORE100-01-TST01.json", "path": "z", "status": 200, "bytes": 1, "note": "",
                  "file": "provisioner-vlans-CORE100-01-TST01.json"},
                 {"name": "dns-arpa-1-4.json", "path": "admin/api/v4/dns/arpa/1/4", "status": 200, "bytes": 1,
                  "note": "", "file": "dns-arpa-1-4.json"},
             ]}
    (d / "index.json").write_text(json.dumps(index))
    return d


def test_anonymize_replaces_everything_consistently(raw, tmp_path):
    out = tmp_path / "out"
    assert tool.main(["anonymize", "--raw", str(raw), "--out", str(out)]) == 0
    names = sorted(p.name for p in out.iterdir())
    assert names == ["dns-arpa-1-4.json", "index.json", "ixf-1.0.json", "provisioner-layer2interfaces-CORE100-01-TST01.json",
                     "provisioner-switch-CORE100-01-TST01.json", "provisioner-vlans-CORE100-01-TST01.json"]
    text = "\n".join(p.read_text() for p in out.iterdir())
    for original in ORIGINALS:
        assert original.lower() not in text.lower(), original
    assert "ixpm.real.invalid" not in text

    exp = parse_ixf(json.loads((out / "ixf-1.0.json").read_text()))  # still valid IX-F
    first = exp.members[0]
    assert first.asnum >= 4200000000 and first.name == "Member 001"
    assert exp.switch_names() == ["CORE100-01-TST01", "CORE100-01-TST02"]  # infrastructure names stay
    # the peering LAN keeps its size and the host part of every address
    lan = exp.ixps[0].vlans[0].ipv4_prefix
    assert lan.prefixlen == 26 and int(first.connections[0].vlans[0].ipv4.address) - int(lan.network_address) == 10

    l2 = json.loads((out / "provisioner-layer2interfaces-CORE100-01-TST01.json").read_text())["layer2interfaces"][0]
    att = first.connections[0].vlans[0]
    assert l2["vlans"][0]["ipaddresses"]["ipv4"] == str(att.ipv4.address)  # same mapping in every file
    assert l2["vlans"][0]["macaddresses"][0] == att.ipv4.mac_addresses[0]
    assert l2["description"] == "Member 001"
    assert att.ipv4.as_macro == att.ipv6.as_macro == "AS-MEMBER-001"
    assert l2["name"] == "xe-0/0/1"
    # reverse DNS: the fake address, its arpa name and number, a hostname of the fake member
    known, unknown = json.loads((out / "dns-arpa-1-4.json").read_text())
    assert known["address"] == str(att.ipv4.address) and known["hostname"] == "member-001.ixp.example.net"
    assert known["arpa"] == att.ipv4.address.reverse_pointer + "." and known["aton"] == str(int(att.ipv4.address))
    assert unknown["hostname"] == "host.ixp.example.net" and unknown["enabled"] is False


def test_a_hostname_left_elsewhere_stops(raw):
    anon = tool.Anonymizer(json.loads((raw / "ixf-1.0.json").read_text()))
    anon.value(json.loads((raw / "dns-arpa-1-4.json").read_text()))
    assert anon.leaks("see bspnetz.peering.example.net, bspnetz.peering.example-net.invalid")
    assert not anon.leaks("member-001.ixp.example.net")


def test_anonymize_refuses_when_something_leaks(raw, tmp_path, monkeypatch):
    monkeypatch.setattr(tool.Anonymizer, "text", lambda self, s, key="": s)  # a broken replacement
    out = tmp_path / "out"
    assert tool.main(["anonymize", "--raw", str(raw), "--out", str(out)]) == 1
    assert not out.exists()


def test_pull_needs_the_key_from_the_environment(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("IXPM_API_KEY", raising=False)
    assert tool.main(["pull", "--base-url", "https://ixpm.example.net", "--out", str(tmp_path / "r")]) == 2
    assert "IXPM_API_KEY" in capsys.readouterr().err


def test_secrets_are_redacted(raw, tmp_path):
    out = tmp_path / "out"
    assert tool.main(["anonymize", "--raw", str(raw), "--out", str(out)]) == 0
    sw = json.loads((out / "provisioner-switch-CORE100-01-TST01.json").read_text())
    assert sw["snmppasswd"] == "REDACTED" and sw["snmp"]["community"] == "REDACTED"
    assert sw["password_enabled"] is False  # booleans are no secrets
    assert sw["name"] == "CORE100-01-TST01"


def test_private_vlan_names_are_replaced(raw, tmp_path):
    out = tmp_path / "out"
    assert tool.main(["anonymize", "--raw", str(raw), "--out", str(out)]) == 0
    vl = json.loads((out / "provisioner-vlans-CORE100-01-TST01.json").read_text())["vlans"]
    assert [(v["name"], v["config_name"], v["tag"]) for v in vl] == [
        ("PRIVATE-VLAN-01", "PRIVATE-VLAN-02", 601), ("Peering LAN", "peering", 600)]


def test_secret_equal_to_a_public_name_is_weak_not_a_leak(raw, tmp_path, capsys):
    sw = json.loads((raw / "provisioner-switch-CORE100-01-TST01.json").read_text())
    sw["snmppasswd"] = "TEST-IX"  # same as the IXP short name
    (raw / "provisioner-switch-CORE100-01-TST01.json").write_text(json.dumps(sw))
    out = tmp_path / "out"
    assert tool.main(["anonymize", "--raw", str(raw), "--out", str(out)]) == 0
    assert "weak secret" in capsys.readouterr().err
    assert json.loads((out / "provisioner-switch-CORE100-01-TST01.json").read_text())["snmppasswd"] == "REDACTED"


def test_a_real_secret_leak_still_stops(raw, tmp_path):
    l2 = json.loads((raw / "provisioner-layer2interfaces-CORE100-01-TST01.json").read_text())
    l2["layer2interfaces"][0]["name"] = "community s3cretCommunity"  # the secret outside its field
    (raw / "provisioner-layer2interfaces-CORE100-01-TST01.json").write_text(json.dumps(l2))
    out = tmp_path / "out"
    assert tool.main(["anonymize", "--raw", str(raw), "--out", str(out)]) == 1
    assert not out.exists()


def test_port_description_becomes_the_owner_by_address(raw, tmp_path):
    out = tmp_path / "out"
    assert tool.main(["anonymize", "--raw", str(raw), "--out", str(out)]) == 0
    ixf = json.loads((out / "ixf-1.0.json").read_text())
    owner = next(m["name"] for m in ixf["member_list"] if any(
        (a.get("ipv4") or {}).get("address") for c in m["connection_list"] for a in c["vlan_list"]))
    l2 = json.loads((out / "provisioner-layer2interfaces-CORE100-01-TST01.json").read_text())["layer2interfaces"]
    assert [e["description"] for e in l2] == [owner, "Member unknown"]
    assert l2[0]["vlans"][0]["ipaddresses"]["ipv4"].startswith("198.18.")


def test_port_description_outside_its_field_stops(raw, tmp_path):
    vl = json.loads((raw / "provisioner-vlans-CORE100-01-TST01.json").read_text())
    vl["vlans"][1]["config_name"] = "peering-bspnetz-test"
    vl["vlans"][1]["name"] = "Peering LAN BspNetz"
    (raw / "provisioner-vlans-CORE100-01-TST01.json").write_text(json.dumps(vl))
    assert tool.main(["anonymize", "--raw", str(raw), "--out", str(tmp_path / "out")]) == 1


def test_user_list_keeps_only_the_plugin_fields():
    rows = [{"id": 3, "custid": 9, "name": "Erika Muster", "email": "erika@example-net.invalid",
             "authorisedMobile": "+49 170 7654321", "disabled": 0, "username": "erika",
             "password": "$2y$10$abcdefghijklmnopqrstuv", "prefs": {"2fa": "on"}}]
    kept = json.loads(tool.keep_user_fields(json.dumps(rows).encode()))
    assert kept == [{"id": 3, "custid": 9, "name": "Erika Muster", "email": "erika@example-net.invalid",
                     "authorisedMobile": "+49 170 7654321", "disabled": 0}]
    assert tool.USER_FIELDS == __import__("netbox_ixpmanager.client.api", fromlist=["x"]).USER_FIELDS
    with pytest.raises(ValueError) as err:
        tool.keep_user_fields(b'{"password": "$2y$10$abc"}')
    assert "abc" not in str(err.value)


def test_users_are_anonymized(raw, tmp_path):
    users = [{"id": 3, "custid": 9, "name": "Erika Muster", "email": "Erika@Beispiel-Netz.invalid",
              "authorisedMobile": "+49 170 7654321", "disabled": 0},
             {"id": 4, "custid": 9, "name": "Beispiel Netz GmbH", "email": "noc@example-net.invalid",
              "authorisedMobile": None, "disabled": 1},
             {"id": 5, "custid": 1, "name": "Admin", "email": "admin@ixp.invalid", "authorisedMobile": "", "disabled": 0}]
    (raw / "users.json").write_text(json.dumps(users))
    index = json.loads((raw / "index.json").read_text())
    index["endpoints"].append({"name": "users.json", "path": "admin/api/v4/user/json", "status": 200, "bytes": 1,
                               "note": "", "file": "users.json"})
    (raw / "index.json").write_text(json.dumps(index))
    out = tmp_path / "out"
    assert tool.main(["anonymize", "--raw", str(raw), "--out", str(out)]) == 0  # "Admin" in index paths: no leak
    got = json.loads((out / "users.json").read_text())
    assert [u["name"] for u in got] == ["Person 001", "Member 001", "Person 002"]
    assert got[0]["email"].endswith("@example.net") and got[0]["authorisedMobile"].startswith("+49 000 ")
    assert [(u["id"], u["custid"], u["disabled"]) for u in got] == [(3, 9, 0), (4, 9, 1), (5, 1, 0)]
    text = (out / "users.json").read_text().lower()
    for original in ("erika", "muster", "beispiel", "7654321", "ixp.invalid"):
        assert original not in text, original


def test_a_person_left_in_the_users_file_stops(raw, tmp_path, monkeypatch):
    (raw / "users.json").write_text(json.dumps([{"id": 3, "custid": 9, "name": "Erika Muster", "email": "",
                                                 "authorisedMobile": None, "disabled": 0}]))
    index = json.loads((raw / "index.json").read_text())
    index["endpoints"].append({"name": "users.json", "path": "p", "status": 200, "bytes": 1, "note": "",
                               "file": "users.json"})
    (raw / "index.json").write_text(json.dumps(index))
    monkeypatch.setattr(tool.Anonymizer, "_person", lambda self, v: self.persons.setdefault(v, v))  # broken
    out = tmp_path / "out"
    assert tool.main(["anonymize", "--raw", str(raw), "--out", str(out)]) == 1
    assert not out.exists()


def test_personal_only_keeps_members_and_replaces_personal_data(raw, tmp_path):
    (raw / "users.json").write_text(json.dumps([
        {"id": 3, "custid": 9, "name": "Erika Muster", "email": "erika@example-net.invalid",
         "authorisedMobile": "+49 170 7654321", "disabled": 0},
        {"id": 4, "custid": 9, "name": "Beispiel Netz GmbH", "email": "noc@example-net.invalid",
         "authorisedMobile": None, "disabled": 0}]))
    index = json.loads((raw / "index.json").read_text())
    index["endpoints"].append({"name": "users.json", "path": "p", "status": 200, "bytes": 1, "note": "",
                               "file": "users.json"})
    (raw / "index.json").write_text(json.dumps(index))
    out = tmp_path / "out"
    assert tool.main(["anonymize", "--raw", str(raw), "--out", str(out), "--personal-only"]) == 0
    text = "\n".join(p.read_text() for p in out.iterdir())
    for kept in ("Beispiel Netz GmbH", "65001", "AS-EXAMPLE", "100.64.0.10", "BspNetz", "BEISPIEL-ZWEITES-TRANSFER"):
        assert kept in text, kept
    for gone in ("Erika", "Muster", "@example-net.invalid", "@second.invalid", "+49 30 1234567", "7654321",
                 "s3cretCommunity", "otherSecret1"):
        assert gone not in text, gone
    users = json.loads((out / "users.json").read_text())
    assert [u["name"] for u in users] == ["Person 001", "Beispiel Netz GmbH"]  # the role account keeps its member
    exp = parse_ixf(json.loads((out / "ixf-1.0.json").read_text()))
    assert (exp.members[0].name, exp.members[0].asnum) == ("Beispiel Netz GmbH", 65001)


def test_personal_only_still_stops_on_personal_leaks(raw, tmp_path, monkeypatch):
    monkeypatch.setattr(tool.Anonymizer, "_email", lambda self, v: self.emails.setdefault(v.lower(), v))  # broken
    out = tmp_path / "out"
    assert tool.main(["anonymize", "--raw", str(raw), "--out", str(out), "--personal-only"]) == 1
    assert not out.exists()


def test_secrets_only_keeps_contacts_and_redacts_secrets(raw, tmp_path):
    out = tmp_path / "out"
    assert tool.main(["anonymize", "--raw", str(raw), "--out", str(out), "--secrets-only"]) == 0
    text = "\n".join(p.read_text() for p in out.iterdir())
    for kept in ("Beispiel Netz GmbH", "65001", "example-net.invalid", "+49 30 1234567"):
        assert kept in text, kept
    for gone in ("s3cretCommunity", "otherSecret1", "someone@"):  # test.txt names the key's user: never written
        assert gone not in text, gone


def test_secrets_only_still_stops_on_a_secret(raw, tmp_path, monkeypatch):
    original = tool.Anonymizer.value

    def leaky(self, v, key=""):
        result = original(self, v, key)
        return "s3cretCommunity" if result == "REDACTED" and key == "snmppasswd" else result

    monkeypatch.setattr(tool.Anonymizer, "value", leaky)
    out = tmp_path / "out"
    assert tool.main(["anonymize", "--raw", str(raw), "--out", str(out), "--secrets-only"]) == 1
    assert not out.exists()


def test_infrastructure_and_whole_values_are_replaced(raw, tmp_path):
    ixf = json.loads((raw / "ixf-1.0.json").read_text())
    ixf["ixp_list"][0]["switch"][0]["name"] = "sw1.colo-fra9"  # site after the dot
    ixf["ixp_list"][0]["switch"][0]["hostname"] = "sw1.colo-fra9.test-ix.invalid"
    ixf["member_list"][0]["url"] = "www.example-net.invalid"  # no scheme: replaced as a whole
    ixf["member_list"][1]["name"] = "XY"  # too short to replace in free text, replaced as a whole
    ixf["member_list"][1]["connection_list"][0]["vlan_list"][0].setdefault("mac_addresses", []).append("001B21AABBDD")
    (raw / "ixf-1.0.json").write_text(json.dumps(ixf))
    index = json.loads((raw / "index.json").read_text())
    index["endpoints"][1]["note"] = "redirect to 'https://ixpm.real.invalid/login'"
    (raw / "index.json").write_text(json.dumps(index))
    out = tmp_path / "out"
    assert tool.main(["anonymize", "--raw", str(raw), "--out", str(out)]) == 0
    got = json.loads((out / "ixf-1.0.json").read_text())
    ixp = got["ixp_list"][0]
    assert (ixp["shortname"], ixp["name"], ixp["ixf_id"], ixp["peeringdb_id"]) == (
        "ExampleIX", "ExampleIX", 1001, 4001)
    sw = ixp["switch"][0]
    assert (sw["name"], sw["colo"], sw["city"], sw["pdb_facility_id"], sw["software"], sw["model"]) == (
        "sw1.dc1", "Datacenter 1", "Example City", 101, "1.0", "QFX5200-32C-AFI")
    assert sw["hostname"] == "sw1.dc1.ixp.example.net"
    assert got["member_list"][0]["url"].startswith("https://example.net/link-")
    assert got["member_list"][1]["name"].startswith("Member ")
    text = "\n".join(p.read_text() for p in out.iterdir()).lower()
    for original in ("colo-fra9", "frankfurt", "example colo", "test internet exchange", "test-ix", "ixpm.real.invalid",
                     "www.example-net", "001b21aabbdd", '"ixf_id": 999', "23.4r2"):
        assert original not in text, original


def test_a_field_no_rule_knows_stops(raw, tmp_path):
    """The check does not depend on the rules: an unknown field with an identifying value is a leak."""
    (raw / "provisioner-switch-CORE100-01-TST01.json").write_text(json.dumps(
        {"name": "CORE100-01-TST01", "remarks": "contract 4711 of Kunde Eins"}))
    assert tool.main(["anonymize", "--raw", str(raw), "--out", str(tmp_path / "out")]) == 1
    assert not (tmp_path / "out").exists()
