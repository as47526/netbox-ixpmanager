"""HTTP client for the IXP Manager API v4, read only.

Only GET. The API key travels in the header X-IXP-Manager-API-Key, never in the URL (IXP Manager turned the
query parameter ?apikey= off by default in v7.4.0, and URLs end up in logs).

Redirects are not followed: requests strips only the Authorization header on a redirect to another host and
would pass X-IXP-Manager-API-Key on to the target. A redirect is an error that names the target, so the
base URL can be set to the final address (for example http:// -> https://).

Access levels: without a key the client reads the public IX-F export. A key of a normal user (members of an
IX usually have nothing more) reads the export with more detail. Only a superuser key reads the provisioner and
switch port endpoints; for every other key they answer 403. access_level() tells which of the three applies.

The client does not need Django or NetBox, so it can be tested and used on its own.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urljoin, urlsplit

import requests

from netbox_ixpmanager import __version__

API_KEY_HEADER = "X-IXP-Manager-API-Key"
DEFAULT_TIMEOUT = 30.0
MAX_BODY = 64 * 1024 * 1024
IXF_VERSION = "1.0"

# Provisioner endpoints (IXP Manager v7.5: routes/apiv4-auth-superuser.php). They need a superuser key
# (else HTTP 403) and live under admin/api/v4; under api/v4 they only exist with the deprecated setting
# ixp_api.unsecured_api_access, otherwise that path answers 404.
PROVISIONER_PREFIX = "admin/api/v4/provisioner"
PROVISIONER_KINDS = ("switch", "layer2interfaces", "vlans", "layer3interfaces", "routing")
ACCESS_PUBLIC, ACCESS_USER, ACCESS_SUPERUSER = "public", "user", "superuser"
# The switch details carry the SNMP community (snmpcommunity). The client drops it, so it never reaches NetBox.
_SECRET_KEY = re.compile(r"snmp_?community|pass(word|wd)", re.IGNORECASE)
# admin/api/v4/user/json returns the whole user row, password hash and 2FA state included (the model hides no
# field). The client keeps only these fields and drops the rest right after parsing.
USER_FIELDS = ("id", "custid", "name", "email", "authorisedMobile", "disabled")


def _drop_secrets(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _drop_secrets(v) for k, v in value.items() if not _SECRET_KEY.search(k)}
    if isinstance(value, list):
        return [_drop_secrets(v) for v in value]
    return value


class IXPManagerError(Exception):
    """Any failure talking to IXP Manager."""


class AuthError(IXPManagerError):
    """HTTP 401 or 403: the key is wrong, expired, or its user may not use this endpoint."""


class NotFoundError(IXPManagerError):
    """HTTP 404: the endpoint or object does not exist, for example a provisioner endpoint this version lacks."""


class RedirectError(IXPManagerError):
    """HTTP 3xx: not followed, see the module docstring."""


class TransportError(IXPManagerError):
    """No answer: timeout, connection refused or reset, TLS failure. Further requests are likely to fail too."""


class ResponseError(IXPManagerError):
    """Unexpected status, a body that is too large, or a body that is not the expected format."""


class IXPManagerClient:
    """Read-only client for one IXP Manager instance."""

    def __init__(
        self,
        base_url: str,
        api_key: str | None,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        verify: bool | str = True,
        proxies: dict[str, str] | None = None,
        session: requests.Session | None = None,
    ) -> None:
        parts = urlsplit(base_url)
        if parts.scheme not in ("http", "https") or not parts.netloc or parts.query or parts.fragment:
            raise ValueError(f"base URL {base_url!r} must be http(s)://host[/path] without query or fragment")
        if api_key is not None:  # None: public view without a key
            api_key = api_key.strip()
            if not api_key or any(c.isspace() or ord(c) < 32 for c in api_key):
                raise ValueError("API key is empty or contains whitespace or control characters")
        self.base_url = base_url.rstrip("/") + "/"
        self.timeout = timeout
        self.verify = verify
        self._api_key = api_key
        self._session = session or requests.Session()
        if proxies:  # NetBox's HTTP_PROXIES, as for webhooks
            self._session.proxies.update(proxies)

    def __repr__(self) -> str:  # never show the key
        return f"IXPManagerClient({self.base_url!r})"

    # -- transport -------------------------------------------------------------------------------------------

    def _get(self, path: str, params: dict[str, str] | None = None) -> bytes:
        url = urljoin(self.base_url, path.lstrip("/"))
        headers = {"Accept": "application/json", "User-Agent": f"netbox-ixpmanager/{__version__}"}
        if self._api_key is not None:
            headers[API_KEY_HEADER] = self._api_key
        try:
            resp = self._session.get(
                url,
                params=params,
                headers=headers,
                timeout=self.timeout,
                verify=self.verify,
                allow_redirects=False,
                stream=True,
            )
        except requests.Timeout:
            raise TransportError(f"GET {path}: no answer within {self.timeout:g} s") from None
        except requests.RequestException as exc:
            raise TransportError(f"GET {path}: {type(exc).__name__}: {exc}") from None

        with resp:
            status = resp.status_code
            if 300 <= status < 400:
                raise RedirectError(
                    f"GET {path}: HTTP {status} to {resp.headers.get('Location')!r}, not followed; "
                    "set the base URL to the final address"
                )
            if status in (401, 403):
                raise AuthError(f"GET {path}: HTTP {status}, the API key is not accepted for this endpoint")
            if status == 404:
                raise NotFoundError(f"GET {path}: HTTP 404")
            if status != 200:
                # no body in the message: it ends up in job data, and the URL is set by users
                raise ResponseError(f"GET {path}: HTTP {status}")
            body = bytearray()
            try:
                for chunk in resp.iter_content(chunk_size=65536):
                    body += chunk
                    if len(body) > MAX_BODY:
                        raise ResponseError(f"GET {path}: body larger than {MAX_BODY // (1024 * 1024)} MiB")
            except requests.RequestException as exc:
                raise TransportError(f"GET {path}: {type(exc).__name__} while reading the answer") from None
            return bytes(body)

    def get_json(self, path: str, params: dict[str, str] | None = None) -> Any:
        body = self._get(path, params)
        try:
            return json.loads(body)
        except ValueError:
            raise ResponseError(f"GET {path}: answer is not JSON ({len(body)} bytes)") from None

    # -- endpoints -------------------------------------------------------------------------------------------

    def test(self) -> str:
        """GET api/v4/test. Text like 'API Test Function! Authenticated: Yes, as: <username>'."""
        return self._get("api/v4/test").decode("utf-8", "replace")

    def access_level(self) -> str:
        """ACCESS_PUBLIC, ACCESS_USER or ACCESS_SUPERUSER: what this client may read.

        A key that IXP Manager does not accept is an AuthError, not a silent fallback to the public view."""
        if self._api_key is None:
            return ACCESS_PUBLIC
        if not re.search(r"Authenticated:\s*Yes", self.test(), re.IGNORECASE):
            raise AuthError("GET api/v4/test: the API key is not accepted (not authenticated)")
        try:
            self.switch_list()
        except AuthError:
            return ACCESS_USER
        return ACCESS_SUPERUSER

    def ixf_export(self, *, with_tags: bool = True) -> dict[str, Any]:
        """IX-F member export 1.0 (members, connections, addresses, switches, VLANs)."""
        data = self.get_json(f"api/v4/member-export/ixf/{IXF_VERSION}", {"withtags": "1"} if with_tags else None)
        if not isinstance(data, dict):
            raise ResponseError("IX-F export: top level is not an object")
        return data

    def switch_list(self) -> list[dict[str, Any]]:
        """All switches (name, id, infrastructure, active); needs a superuser key."""
        data = self.get_json(f"{PROVISIONER_PREFIX}/switch/list.json")
        if not isinstance(data, dict) or not isinstance(data.get("switches"), list):
            raise ResponseError("switch list: expected an object with a list 'switches'")
        return data["switches"]

    def switch_ports(self, switch_id: int) -> list[dict[str, Any]]:
        """Ports of one switch with the names entered in IXP Manager and pi_id (set when a member uses the port).

        Superuser only. IXP Manager v7.5 answers HTTP 500 for a switch without ports (ResponseError)."""
        data = self.get_json(f"admin/api/v4/switch/{int(switch_id)}/ports", {"notAssignToPI": "1", "piNull": "0"})
        ports = data.get("ports") if isinstance(data, dict) else None
        if isinstance(ports, dict):
            ports = list(ports.values())
        if not isinstance(ports, list):
            raise ResponseError(f"switch {switch_id} ports: expected an object with 'ports'")
        return ports

    def switch_port_customer(self, switch_port_id: int) -> dict[str, Any] | None:
        """The customer (id, name) using a switch port, None if none. Superuser only."""
        data = self.get_json(f"admin/api/v4/switch-port/{int(switch_port_id)}/customer")
        cust = data.get("customer") if isinstance(data, dict) else None
        if cust is not None and not isinstance(cust, dict):
            raise ResponseError(f"switch port {switch_port_id} customer: expected an object")
        return cust if cust and cust.get("id") else None

    def switch_detail(self, switch_name: str) -> dict[str, Any]:
        """Provisioner details of one switch (hostname, ipv4addr, model, lastpolled, ...) without the SNMP community."""
        data = self.provisioner("switch", switch_name)
        detail = data.get("switch") if isinstance(data, dict) else None
        if not isinstance(detail, dict):
            raise ResponseError(f"switch {switch_name}: expected an object with 'switch'")
        return detail

    def switch_vlans(self, switch_name: str) -> list[dict[str, Any]]:
        """VLANs configured on one switch (provisioner): name, tag (802.1Q) and private, nothing else."""
        data = self.provisioner("vlans", switch_name)
        vlans = data.get("vlans") if isinstance(data, dict) else None
        if not isinstance(vlans, list):
            raise ResponseError(f"switch {switch_name} VLANs: expected an object with 'vlans'")
        return [{k: v.get(k) for k in ("name", "tag", "private")} for v in vlans if isinstance(v, dict)]

    def dns_arpa(self, vlan_id: int, protocol: int) -> list[dict[str, Any]]:
        """Reverse DNS of one VLAN (IXP Manager's database id, the VLAN id of the export) and protocol 4 or 6: address,
        hostname and enabled of every VLAN interface that has a hostname; needs a superuser key."""
        if protocol not in (4, 6):
            raise ValueError("protocol must be 4 or 6")
        data = self.get_json(f"admin/api/v4/dns/arpa/{int(vlan_id)}/{protocol}")
        if not isinstance(data, list):
            raise ResponseError(f"VLAN {vlan_id} IPv{protocol} reverse DNS: expected a list")
        return [{"address": e.get("address"), "hostname": e.get("hostname"), "enabled": bool(e.get("enabled"))}
                for e in data if isinstance(e, dict)]

    def users(self) -> list[dict[str, Any]]:
        """All users with the fields in USER_FIELDS only; needs a superuser key.

        The answer holds password hashes; nothing but USER_FIELDS leaves this method, and an error message never
        quotes the body."""
        try:
            data = json.loads(self._get("admin/api/v4/user/json"))
        except ValueError:
            raise ResponseError("GET admin/api/v4/user/json: answer is not JSON") from None
        if not isinstance(data, list):
            raise ResponseError("GET admin/api/v4/user/json: expected a list")
        users = [{k: u.get(k) for k in USER_FIELDS} for u in data if isinstance(u, dict)]
        del data
        return users

    def provisioner(self, kind: str, switch_name: str) -> Any:
        """Provisioner endpoint for one switch, as JSON, without secrets; needs a superuser key."""
        if kind not in PROVISIONER_KINDS:
            raise ValueError(f"unknown provisioner endpoint {kind!r}, known: {', '.join(PROVISIONER_KINDS)}")
        # the route accepts [A-Za-z0-9.-]+ only
        if not re.fullmatch(r"[A-Za-z0-9.\-]+", switch_name or "") or switch_name in (".", ".."):
            raise ValueError(f"switch name {switch_name!r} is not accepted by IXP Manager in a URL")
        return _drop_secrets(self.get_json(f"{PROVISIONER_PREFIX}/{kind}/switch-name/{switch_name}.json"))
