# NetBox objects to try the mappers with in the development NetBox, shaped like the IX in the anonymized
# fixtures (dev/manage.sh seed). Idempotent; nothing is mapped, that is left to the user.
import ipaddress
import json
from pathlib import Path

from circuits.models import CircuitType, Provider
from core.models import ObjectType
from dcim.models import Device, DeviceRole, DeviceType, Interface, Manufacturer, Site
from django.apps import apps
from extras.models import CustomField, EventRule, Tag, Webhook
from ipam.models import ASN, RIR, VLAN, IPAddress, Prefix
from tenancy.models import Contact, ContactRole, Tenant, TenantGroup

from netbox_ixpmanager.models import DriftFinding, IXPManagerInstance, TagMapping

field, _ = CustomField.objects.get_or_create(name="PeeringDB_Facility", defaults={"type": "url", "label": "PeeringDB Facility"})
field.object_types.add(ObjectType.objects.get_for_model(Site))
sites = {}
for name, slug, fac in (
    ("Datacenter 1", "dc1", 101),
    ("Datacenter 4", "dc4", 104),
    ("Datacenter 2", "dc2", 102),
    ("Datacenter 3", "dc3", None),  # PeeringDB facility left empty on purpose: no site lookup there
):
    site, _ = Site.objects.get_or_create(slug=slug, defaults={"name": name})
    if fac:
        site.custom_field_data["PeeringDB_Facility"] = f"https://www.peeringdb.com/fac/{fac}"
        site.save()
    sites[slug] = site
juniper, _ = Manufacturer.objects.get_or_create(slug="juniper", defaults={"name": "Juniper"})
types = {model: DeviceType.objects.get_or_create(manufacturer=juniper, slug=model.lower(), defaults={"model": model})[0]
         for model in ("QFX5200-32C", "QFX5100-48S", "MX240")}
role, _ = DeviceRole.objects.get_or_create(slug="core-switch", defaults={"name": "Core switch", "color": "2196f3"})
for name, site, model in (
    ("CORE100-03-DC1", "dc1", "QFX5200-32C"),
    ("CORE100-01-DC1", "dc1", "QFX5100-48S"),
    ("CORE100-01-DC4", "dc4", "QFX5200-32C"),
    ("r1.dc1.example.net", "dc1", "MX240"),
):
    Device.objects.get_or_create(name=name, defaults={"site": sites[site], "device_type": types[model], "role": role})
# interfaces of CORE100-03-DC1 whose descriptions name members on sw100-01.dc1 (switch port mapper)
core = Device.objects.get(name="CORE100-03-DC1")
for name, kind, description in (
    ("et-0/0/1", "100gbase-x-qsfp28", "ExampleIX: Member 003"),
    ("et-0/0/2", "10gbase-x-sfpp", "ExampleIX: Member 009"),
    ("et-0/0/3", "100gbase-x-qsfp28", "ExampleIX: Member 023"),
    ("et-0/0/4", "100gbase-x-qsfp28", "ExampleIX: Member 008"),
    ("et-0/0/5", "40gbase-x-qsfpp", "ExampleIX: Member 012"),
    ("et-0/0/6", "100gbase-x-qsfp28", "Member 012 spare"),
    ("et-0/0/7", "100gbase-x-qsfp28", ""),
):
    Interface.objects.get_or_create(device=core, name=name, defaults={"type": kind, "description": description})
# a contact with the e-mail of Member 001's role address (contact mapper), and the role for new contacts
Contact.objects.get_or_create(name="Member 001 Peering", defaults={"email": "contact-001@example.net"})
ContactRole.objects.get_or_create(slug="noc", defaults={"name": "NOC"})
group, _ = TenantGroup.objects.get_or_create(slug="ix-members", defaults={"name": "IX members"})
for name, slug in (("Member 003", "member-003"), ("Member 004 Ltd", "member-004-ltd"), ("Customer Five", "customer-five")):
    Tenant.objects.get_or_create(slug=slug, defaults={"name": name})
rir, _ = RIR.objects.get_or_create(slug="ripe-ncc", defaults={"name": "RIPE NCC"})
ASN.objects.get_or_create(asn=4200000005, defaults={"rir": rir, "tenant": Tenant.objects.get(slug="customer-five")})
ASN.objects.get_or_create(asn=4200000006, defaults={"rir": rir})
vlan, _ = VLAN.objects.get_or_create(vid=600, name="ExampleIX Public Peering VLAN 600")
Prefix.objects.get_or_create(prefix="198.18.0.0/26", defaults={"vlan": vlan, "description": "ExampleIX peering LAN"})
Prefix.objects.get_or_create(prefix="2001:db8::/64", defaults={"description": "ExampleIX peering LAN"})
for host in (1, 2, 3):
    IPAddress.objects.get_or_create(address=f"198.18.0.{host}/26", defaults={"description": f"route server {host}"})
Provider.objects.get_or_create(slug="exampleix", defaults={"name": "ExampleIX"})
CircuitType.objects.get_or_create(slug="ixp-peering-network", defaults={"name": "IXP Peering Network"})
routeserver, _ = Tag.objects.get_or_create(slug="routeserver", defaults={"name": "routeserver"})

# Reverse DNS (netbox-dns) and BGP sessions (netbox-routing) as an IX member might have them, from the data the fake IXP
# Manager serves: the IPv4 LAN in a classless zone named first-last (netbox-dns derives no address there) with a PTR
# per hostname, the IPv6 LAN inside a large zone without any of its PTRs, BGP sessions of r1 to ten members. Two
# deliberate errors for the drift checks, named in their descriptions: one PTR outdated, one session to another AS.
data = Path("/opt/netbox-ixpmanager/dev/real/key")
if not (data / "index.json").is_file():
    data = Path("/opt/netbox-ixpmanager/tests/fixtures/example-ix-key")
ixf = json.loads((data / "ixf-1.0.json").read_text())
lan = ixf["ixp_list"][0]["vlan"][0]
v4 = ipaddress.ip_network(f"{lan['ipv4']['prefix']}/{lan['ipv4']['mask_length']}")
v6 = ipaddress.ip_network(f"{lan['ipv6']['prefix']}/{lan['ipv6']['mask_length']}")
if apps.is_installed("netbox_dns"):
    from netbox_dns.models import NameServer, Record, View, Zone

    ns, _ = NameServer.objects.get_or_create(name="ns1.example.net")
    extern, _ = View.objects.get_or_create(name="extern")
    soa = {"soa_mname": ns, "soa_rname": "hostmaster.example.net"}
    octets = str(v4.network_address).split(".")
    zone, _ = Zone.objects.get_or_create(
        name=f"{octets[3]}-{str(v4[-1]).split('.')[3]}.{octets[2]}.{octets[1]}.{octets[0]}.in-addr.arpa",
        view=extern, defaults=soa)
    v6_zone = ".".join(ipaddress.ip_network(f"{v6.network_address}/32", strict=False).network_address.reverse_pointer
                       .split(".")[24:])
    Zone.objects.get_or_create(name=v6_zone, view=extern, defaults=soa)
    arpa = data / f"dns-arpa-{lan['id']}-4.json"
    hosts = sorted(json.loads(arpa.read_text()), key=lambda e: int(e["aton"])) if arpa.is_file() else []
    for i, entry in enumerate(hosts):
        if i == 1:
            continue  # no PTR record: a finding
        outdated = i == 2
        Record.objects.get_or_create(zone=zone, name=entry["address"].split(".")[-1], type="PTR", defaults={
            "value": "old-name.example.net" if outdated else entry["hostname"],
            "description": "dev seed: outdated on purpose" if outdated else "",
        })
if apps.is_installed("netbox_routing"):
    from netbox_routing.models import BGPPeer, BGPRouter, BGPScope

    r1 = Device.objects.get(name="r1.dc1.example.net")
    router, _ = BGPRouter.objects.get_or_create(
        name="r1", assigned_object_type=ObjectType.objects.get_for_model(Device), assigned_object_id=r1.pk,
        defaults={"asn": ASN.objects.get_or_create(asn=64500, defaults={"rir": rir})[0]})
    scope, _ = BGPScope.objects.get_or_create(router=router, vrf=None)
    peers = [(m["asnum"], att["ipv4"]["address"]) for m in ixf["member_list"] for c in m.get("connection_list", [])
             for att in c.get("vlan_list", []) if (att.get("ipv4") or {}).get("address")][:10]
    for i, (number, address) in enumerate(peers):
        wrong = i == 3
        ip, _ = IPAddress.objects.get_or_create(address=f"{address}/{v4.prefixlen}")
        BGPPeer.objects.get_or_create(scope=scope, peer=ip, defaults={
            "remote_as": ASN.objects.get_or_create(asn=64999 if wrong else number, defaults={"rir": rir})[0],
            "status": "active", "description": "dev seed: other AS on purpose" if wrong else "",
        })
# event rule example: new drift findings of severity medium or high go to a webhook; here the fake IXP Manager
# (POST /webhook), which logs one line per call (podman logs nbix-fakeixpm)
webhook, _ = Webhook.objects.get_or_create(name="IXP Manager drift (dev)", defaults={
    "payload_url": "http://127.0.0.1:8090/webhook", "http_method": "POST", "http_content_type": "application/json",
})
rule, created = EventRule.objects.get_or_create(name="IXP Manager drift: new findings", defaults={
    "event_types": ["object_created"], "action_type": "webhook", "action_object": webhook,
    "conditions": {"attr": "severity.value", "op": "in", "value": ["medium", "high"]},
})
if created:
    rule.object_types.set([ObjectType.objects.get_for_model(DriftFinding)])
if not IXPManagerInstance.objects.exists():
    # the fake IXP Manager of the pod (dev/up.sh) with the superuser key file dev/.keys/dev-superuser
    IXPManagerInstance(name="ExampleIX (fixture)", base_url="http://127.0.0.1:8090", api_key_file="dev-superuser",
                       sync_enabled=True, sync_interval=60).save()
    print("SEED created the instance ExampleIX (fixture); its first sync is queued")
for instance in IXPManagerInstance.objects.all():
    TagMapping.objects.get_or_create(instance=instance, ixpm_tag="exampleixrouteserver", defaults={"tag": routeserver})
print("SEED done:", Site.objects.count(), "sites,", Device.objects.count(), "devices,", Tenant.objects.count(), "tenants,",
      IXPManagerInstance.objects.count(), "instances")
