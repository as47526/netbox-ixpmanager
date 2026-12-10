<div align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/media/logo/logo-dark.svg">
  <img src="docs/media/logo/logo.svg" alt="netbox-ixpmanager" width="520">
</picture>
</div>

# NetBox IXP Manager Plugin

The IXP Manager plugin brings the member data of an Internet Exchange from [IXP Manager](https://www.ixpmanager.org/)
into NetBox and keeps watching both sides: members, peering LANs, connections, switches and switch ports are
imported, can be mapped to NetBox objects, and every sync reports where NetBox and IXP Manager disagree.

<div align="center">
<img src="https://img.shields.io/badge/NetBox-4.7-blue" alt="NetBox 4.7"/>
<img src="https://img.shields.io/badge/python-3.12%2B-blue" alt="Python 3.12+"/>
<img src="https://img.shields.io/badge/IXP%20Manager-7.5-orange" alt="IXP Manager 7.5"/>
<img src="https://img.shields.io/badge/license-Apache--2.0-2b9348" alt="License Apache-2.0"/>
<a href="https://github.com/as47526/netbox-ixpmanager/actions/workflows/ci.yml"><img src="https://github.com/as47526/netbox-ixpmanager/actions/workflows/ci.yml/badge.svg" alt="CI"/></a>
</div>

> **Beta.** The plugin runs in production against the IXP Manager 7.5 of one IX. Models and settings may still change
> before 1.0; every change comes with a migration and a note in the [changelog](CHANGELOG.md). Feedback and reports
> from other IXPs and their members are very welcome.

## Objectives

IXP Manager stays the source of truth for everything about members: who is connected, with which addresses, AS-SETs,
MAC addresses and route server sessions. NetBox stays the source of truth for the physical infrastructure: devices,
interfaces, cables, prefixes, VLANs and circuits. The plugin connects the two without letting either overwrite the
other.

* **Import** from the IX-F member export of IXP Manager: infrastructures, peering LANs, switches, members and their
  connections (IPv4 and IPv6 addresses, route server use, max prefixes, AS-SET, MAC addresses, ports and speeds)
* **More with a superuser key**: switch details from the provisioner, switch ports with the member on each port, the
  802.1Q VID of each peering LAN, reverse DNS hostnames and, if configured, contacts from the IXP Manager users
* **Mapping** of the imported objects to NetBox objects (devices, interfaces, tenants, ASNs, prefixes, VLANs,
  IP addresses, circuits, contacts) with suggestions; only what a user confirms is mapped, and missing NetBox objects
  are created only behind per-instance options
* **Drift findings** after every sync: switch without device, disabled or uncabled interface, speed, VID, prefix,
  address and MAC differences, NetBox addresses IXP Manager does not know, removed members still mapped; reverse DNS
  against [NetBox DNS](https://github.com/sys4/netbox-plugin-dns) and BGP sessions against
  [NetBox Routing](https://github.com/DanSheps/netbox-routing) when those plugins are installed
* **Event rules** on new findings, for example to send everything of severity high to a chat or ticket system
* Periodic sync per instance as a NetBox background job, dry runs, change logging of every change
* Full support for the NetBox REST and GraphQL APIs, global search, tags, custom fields and journaling

## Non-objectives

* The plugin never writes to IXP Manager. It only sends GET requests.
* It never maps on its own, not even unique matches. Every mapping is a user's decision.
* It never deletes. What disappears from IXP Manager gets the status `removed`, and a drift finding names the NetBox
  objects still mapped to it.
* It does not create prefixes or VLANs. Those belong to whoever maintains the master data in NetBox; the plugin only
  maps to them.
* It does not read the router configuration of IXP Manager (`router/gen-config`), because it contains the BGP
  passwords of the members.

## Requirements

* NetBox 4.7.0 or higher
* Python 3.12 or higher
* IXP Manager, tested against 7.5
* Optional: NetBox DNS (reverse DNS checks), NetBox Routing (BGP session checks)

## Compatibility with NetBox Versions

NetBox Version | Plugin Version | Comment
-------------- | -------------- | -------
4.7            | 0.2 (beta)     | Tested with NetBox DNS 1.7.4 and NetBox Routing 0.5.1

## Installation & Configuration

### Installation

The plugin is not on PyPI yet. Install a tagged release from GitHub into the virtual environment of NetBox:

```
$ source /opt/netbox/venv/bin/activate
(venv) $ pip install "netbox-ixpmanager @ git+https://github.com/as47526/netbox-ixpmanager.git@v0.2.0b1"
```

To keep the plugin installed when updating NetBox via `upgrade.sh`, add the same requirement to
`/opt/netbox/local_requirements.txt`.

### NetBox Configuration

Add the plugin to the NetBox configuration, `/opt/netbox/netbox/netbox/configuration.py`:

```python
PLUGINS = [
    "netbox_ixpmanager",
]

PLUGINS_CONFIG = {
    "netbox_ixpmanager": {
        "api_key_dir": "/etc/netbox/ixpmanager",
        "api_key_urls": {"exampleix": "https://ixpm.example.net"},
        "contacts": "roles",
        "site_peeringdb_field": "PeeringDB_Facility",
    },
}
```

Then create the plugin's tables and restart NetBox and its worker. The sync runs as a background job, so the RQ
worker must run:

```
(venv) $ cd /opt/netbox/netbox
(venv) $ ./manage.py migrate
$ sudo systemctl restart netbox netbox-rq
```

Full documentation on using plugins with NetBox: [Using Plugins](https://netboxlabs.com/docs/netbox/plugins/)

### Settings

Setting | Default | Description
------- | ------- | -----------
`api_key_dir` | `/etc/netbox/ixpmanager` | Directory with the API key files. An instance names only a file in it, never a path.
`api_key_urls` | `{}` | `{key file: base URL}`. A key file is sent only to the IXP Manager it is bound to here; an instance with another base URL cannot use it. Scheme, host and port must match, case and a trailing slash do not matter.
`contacts` | `none` | Contacts from IXP Manager: `none`, `roles` (role addresses such as NOC and peering from the export) or `all` (also the IXP Manager users, needs a superuser key)
`site_peeringdb_field` | empty | Custom field on sites with the PeeringDB facility (id or URL), used to suggest a site for switches. Empty: no site lookup
`sync_user` | `ixpm-sync` | Inactive user that the change log names for periodic syncs; created when missing
`http_timeout` | `30` | Timeout of one request to IXP Manager in seconds

Requests to IXP Manager use the proxies of the NetBox setting `HTTP_PROXIES`, like webhooks do.

### API Key

Create an API key in IXP Manager and put it, alone on one line, into a file in `api_key_dir` that the user NetBox
runs as can read:

```
$ sudo install -d -m 0750 -o root -g netbox /etc/netbox/ixpmanager
$ sudo install -m 0640 -o root -g netbox /dev/null /etc/netbox/ixpmanager/exampleix
$ sudoedit /etc/netbox/ixpmanager/exampleix
```

Then bind the file to its IXP Manager in `api_key_urls`. The binding lives in the configuration file on purpose:
whoever may edit an instance in NetBox can change its base URL, but cannot send its key to another server.

The key never shows up in the database, in logs or in job data. What the plugin can read depends on the key:

Access level | Detected by | Reads
------------ | ----------- | -----
no key | no key file set | public IX-F export: members, ASNs, addresses, MACs, route server clients, switch and speed per connection
user | `api/v4/test` says authenticated, superuser routes answer 403 | IX-F export with key (contacts and tags, depending on the rights)
superuser | superuser routes answer 200 | in addition switch details, switch ports and their members, VIDs, reverse DNS hostnames and, with `contacts: all`, the users

IXP Manager grants superuser rights only to users of an internal customer, that is the IX itself. Members of an IX
usually get the first two levels; the plugin works with each of them and reports a missing level as an info finding.

Things to know about IXP Manager:

* For a switch without any ports, IXP Manager 7.5 answers the port list with HTTP 500. The sync records this as a
  warning in the job data and keeps the ports it knew.
* If IXP Manager stops answering during the superuser part of a sync, the sync stops asking, keeps what it read and
  leaves everything else as it was.
* An export without members is refused when members exist in NetBox, so an IXP Manager in maintenance does not mark
  every member removed.

## Usage

1. **Add an instance** under *IXP Manager > Instances*: name, base URL, key file name, interval of the periodic sync.
   A new instance with periodic sync on syncs right away.
2. **Dry run** first: the button *Dry run* on the instance shows what a sync would change and rolls everything back.
   *Sync* runs it for real. Both need the permission action *Sync from IXP Manager* (`sync`) on the instance, a
   checkbox in the object permission form. Manual runs are separate jobs and leave the periodic schedule alone.
3. **Map** on the *Mappings* tab of the instance: per mapping the number of active, mapped, unmapped on purpose and
   open objects. Open objects come with suggestions to confirm; *Create and map* creates what is missing, where the
   instance allows it and the user's permissions, including their constraints, cover the new objects. Mapped NetBox objects show an *IXP Manager* panel with the plugin objects behind them.
4. **Drift findings** under *IXP Manager > Drift findings*, on the instance and as a panel on each affected object.
   Findings can be acknowledged; a finding that is no longer seen is resolved, and one that comes back is a new one.

Tag mappings turn IXP Manager member tags into NetBox tags; member type mappings put new tenants into a tenant group.

### Drift Findings

Kind | Object | Severity | When
---- | ------ | -------- | ----
`access_limited` | instance | info | the key is below superuser
`switch_not_mapped` | switch | high with active connections, else low | no NetBox device mapped
`switch_not_mapped_on_purpose` | switch | info | left unmapped on purpose, such as a virtual switch
`interface_other_device` | switch port | high | the mapped interface is not on the device of the switch
`interface_disabled` | switch port | high | port in use, interface disabled in NetBox
`interface_not_cabled` | switch port | medium | port in use, interface without cable and not marked connected
`speed_mismatch` | switch port | medium | speed in IXP Manager differs from the interface
`vid_mismatch` | peering LAN | high | VID in IXP Manager differs from the mapped VLAN
`prefix_mismatch` | peering LAN | high | mapped prefix differs from IXP Manager
`address_mismatch` | connection | high | mapped IP address differs from IXP Manager
`address_not_in_ixpm` | IP address | medium | NetBox address in a mapped peering LAN prefix that no connection has
`circuit_speed_mismatch` | connection | medium | commit rate of the mapped circuit differs from the connection speed
`mac_mismatch` | connection | medium | a MAC from IXP Manager is not on the interface of the mapped address
`ptr_mismatch` | connection | medium | PTR record in NetBox DNS missing or different from the IXP Manager hostname
`ptr_not_in_ixpm` | DNS record | low | PTR record in a peering LAN for an address without hostname in IXP Manager
`bgp_asn_mismatch` | BGP peer | high | BGP session in NetBox Routing to a peering LAN address with another AS than its member
`bgp_peer_not_in_ixpm` | BGP peer | medium | BGP session to a peering LAN address that no active connection has
`removed_but_mapped` | any mapped object | low | removed in IXP Manager, still mapped in NetBox

Reverse DNS is compared per DNS view and address family only where NetBox DNS already holds PTR records of the
peering LAN, so a LAN whose reverse DNS lives elsewhere causes no findings. Classless reverse zones (RFC 2317) are
also recognized by their name, such as `0-63.2.0.192.in-addr.arpa`.

### Event Rules

New findings are change-logged objects, so an event rule can react to them. Example: object type
*IXP Manager > drift finding*, event *Object created*, action *Webhook*, conditions

```json
{"attr": "severity.value", "op": "in", "value": ["medium", "high"]}
```

## API

REST: `/api/plugins/ixpmanager/` with all models. Everything a sync writes is read-only; a `PATCH` changes mappings,
tags and custom fields, and on drift findings the status (`open` or `acknowledged`).

```
$ curl -s -H "Authorization: Bearer $TOKEN" \
    "https://netbox.example.net/api/plugins/ixpmanager/drift-findings/?status=open&severity=high"
```

GraphQL: `ixpm_<model>` and `ixpm_<model>_list` for every model, with the filters and lookups of NetBox. Type names
start with `IXPM`, so they cannot collide with the types of other plugins.

```graphql
{
  ixpm_member_list(filters: {asn: {filter_lookup: {exact: 64500}}}) {
    name asn
    connections { ipv4_address ipv4_hostname mac_addresses speed switches { name } }
  }
  ixpm_drift_finding_list(filters: {severity: {exact: "high"}}) {
    kind message object_type { app_label model } object_id
  }
}
```

## Development

```
python3 -m venv .venv && .venv/bin/pip install -e '.[test]' ruff
.venv/bin/python -m pytest            # client, schema and fixture tool, without Django or NetBox
.venv/bin/ruff check .
```

The Django tests run inside NetBox. CI (`.github/workflows/ci.yml`) runs them against a fresh NetBox checkout, with
and without NetBox DNS and NetBox Routing, through `.github/ci/netbox-tests.sh`; the script works in any container
with Python 3.12, PostgreSQL and Redis (`DB_HOST`, `REDIS_HOST`).

### Development NetBox

`dev/up.sh` starts a podman pod `nbix` with Postgres, Redis, NetBox 4.7.7 (built once from `dev/Containerfile`,
with NetBox DNS 1.7.4 and NetBox Routing 0.5.1) and an RQ worker; only `127.0.0.1:8471` is published. The plugin is
mounted from this repository. Secrets of this throwaway instance are generated into `dev/.env`, the admin password
is `SUPERUSER_PASSWORD` there.

```
dev/up.sh                                     # start (the first start migrates NetBox, a few minutes)
dev/manage.sh restart                         # after code changes
dev/manage.sh seed                            # objects to try the mappers and checks with
dev/manage.sh makemigrations netbox_ixpmanager
dev/manage.sh test netbox_ixpmanager --keepdb --parallel 1
dev/manage.sh down | destroy
```

A fake IXP Manager (`dev/fake_ixpm.py`) answers inside the pod at `http://127.0.0.1:8090`. The key files `dev-user`
and `dev-superuser` in `dev/.keys` select the access level; no key file means the public view. `dev/manage.sh seed`
creates an instance with the superuser key, reverse zones, PTR records and BGP sessions with one deliberate error
each, and an event rule that sends new findings of severity medium and high to the fake
(`podman logs nbix-fakeixpm | grep WEBHOOK`).

The fake answers from `dev/real/key` and `dev/real/public` if they exist, else from the anonymized fixtures of the
tests. `dev/real` holds real data with personal data or only secrets replaced; it is in `.gitignore`, never commit
it. The tests always use the anonymized fixtures.

### Fixtures from a real IXP Manager

`tools/ixpm_fixtures.py` (standard library only) pulls the answers with GET and anonymizes them:

```
IXPM_API_KEY=... tools/ixpm_fixtures.py pull --base-url https://ixpm.example.net --out raw   # or --no-key; --users
tools/ixpm_fixtures.py anonymize --raw raw --out tests/fixtures/<name>
rm -rf raw
```

The raw answers contain personal data; `raw/` is in `.gitignore`. With `--users` the user list is reduced to the
fields the plugin reads before anything is written, because IXP Manager sends password hashes. The anonymizer
replaces member and person names, ASNs, AS-SETs, contacts, URLs, hostnames, MAC and IP addresses, and the IX's own
name, sites, colocations, cities, facility ids and software versions, consistently across all files. Before it writes
anything, it looks for every identifying string of the input in the output, independent of its replacement rules:
a field it does not know stops the run instead of leaking.

### Migrations

The migrations are released: change the models only with new migrations, never by regenerating existing ones.

## Changelog

See [CHANGELOG.md](CHANGELOG.md).

## License

Apache-2.0, see [LICENSE](LICENSE). Made by handily networks GmbH.
