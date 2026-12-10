# Changelog

## Unreleased

* Logo and icon (SVG, PNG, ICO) in `docs/media/logo`, shown at the top of the README.
* CI: `actions/checkout` v7, which checks out repositories with SHA-256 object names.

## 0.2.0b1 (2026-12-10)

First public beta.

### Upgrade notes

* Run `manage.py migrate`: migration `0002` changes the identity of connections, widens two speed fields and adds
  the `sync` permission action.
* Add every key file to the new setting `api_key_urls` (`{key file: base URL}`). Until then, syncs of instances with
  a key fail with "The key file ... is not bound to a base URL", and saving such an instance is refused.
* Users who may sync need an object permission with the action *Sync from IXP Manager* (`sync`) on the instance.

### Security

* A key file is sent only to the IXP Manager it is bound to in `api_key_urls`. Before, a user who could edit an
  instance could point its base URL at another server and receive the key.
* Error messages of the client no longer quote the answer body, which ended up in job data.
* *Create and map* and *Map* check the constraints of the user's object permissions for the objects they create and
  change.
* The *IXP Manager* panel on NetBox objects and the suggestions column list only objects the user may view.

### Fixed

* A peering LAN address that IXP Manager gives to another member is a new connection of that member; the old
  connection keeps its mappings and gets the status `removed`. Before, the connection changed hands with its mappings.
* A connection that gets a new address keeps its row and its mappings.
* Ports of a switch removed in IXP Manager get the status `removed` too.
* A sync with the public view or a key without tag rights no longer clears member tags and flags.
* An export without members is refused when members exist, instead of marking all of them removed.
* Saving an instance no longer deletes queued manual syncs or starts a second periodic chain; a periodic job ends
  its chain when the instance was disabled, deleted or given another interval.
* Sync jobs have a timeout of 30 minutes; when IXP Manager stops answering, the superuser part of a sync stops
  after the first timeout instead of waiting once per port.
* Connections faster than 2 Tbit/s fit; a circuit is not created with a commit rate NetBox cannot store.
* Drift findings about objects of an uninstalled plugin no longer break lists and the API.
* *Select all* on the drift finding list acknowledges every matching finding, not only the visible page.
* Contacts appear in the job data by their key, not by name and e-mail address.
* Fewer queries for the MAC address check; concurrent syncs do not overwrite each other's fields.

### Added

* Permission action `sync`, as a checkbox in the object permission form.
* Requests to IXP Manager use the NetBox setting `HTTP_PROXIES`.
* GitHub Actions CI: ruff, the client tests, and the Django tests inside NetBox with and without NetBox DNS and
  NetBox Routing.
* The fixture tool anonymizes the IX's own name, sites, colocations, cities, facility and IX-F ids and software
  versions, and checks every identifying input string against its output, independent of its rules.

## 0.1.0 (2026-12-10)

First release, used internally.
