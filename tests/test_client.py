import json

import pytest
import requests

from netbox_ixpmanager.client import (
    ACCESS_PUBLIC,
    ACCESS_SUPERUSER,
    ACCESS_USER,
    API_KEY_HEADER,
    AuthError,
    IXPManagerClient,
    IXPManagerError,
    NotFoundError,
    RedirectError,
    ResponseError,
)

KEY = "k3y-for-tests"


class FakeResponse:
    def __init__(self, status=200, body=b"{}", headers=None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}

    def iter_content(self, chunk_size):
        for i in range(0, len(self._body), chunk_size):
            yield self._body[i : i + chunk_size]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeSession:
    def __init__(self, response=None, exc=None, routes=None):
        self.response = response or FakeResponse()
        self.exc = exc
        self.routes = routes or {}  # URL suffix -> FakeResponse
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.exc:
            raise self.exc
        for suffix, resp in self.routes.items():
            if url.endswith(suffix):
                return resp
        return self.response


def client(session, base="https://ixpm.example.net"):
    return IXPManagerClient(base, KEY, timeout=7, session=session)


def test_key_only_in_header_and_no_redirects():
    s = FakeSession(FakeResponse(body=json.dumps({"version": "1.0"}).encode()))
    assert client(s).ixf_export() == {"version": "1.0"}
    url, kw = s.calls[0]
    assert url == "https://ixpm.example.net/api/v4/member-export/ixf/1.0"
    assert kw["params"] == {"withtags": "1"}
    assert kw["headers"][API_KEY_HEADER] == KEY
    assert KEY not in url and "apikey" not in json.dumps(kw["params"])
    assert kw["allow_redirects"] is False
    assert kw["timeout"] == 7


def test_base_url_with_path_and_no_tags():
    s = FakeSession(FakeResponse(body=b"{}"))
    client(s, "https://example.net/ixp/").ixf_export(with_tags=False)
    url, kw = s.calls[0]
    assert url == "https://example.net/ixp/api/v4/member-export/ixf/1.0"
    assert kw["params"] is None


def test_redirect_is_an_error_naming_the_target():
    s = FakeSession(FakeResponse(301, b"", {"Location": "https://other.example.net/"}))
    with pytest.raises(RedirectError, match="other.example.net"):
        client(s).ixf_export()


@pytest.mark.parametrize(("status", "error"), [(401, AuthError), (403, AuthError), (404, NotFoundError), (500, ResponseError)])
def test_status_errors(status, error):
    with pytest.raises(error, match=str(status)):
        client(FakeSession(FakeResponse(status, b"oops"))).ixf_export()


def test_not_json():
    with pytest.raises(ResponseError, match="not JSON"):
        client(FakeSession(FakeResponse(body=b"<html>login</html>"))).ixf_export()


def test_export_must_be_an_object():
    with pytest.raises(ResponseError, match="not an object"):
        client(FakeSession(FakeResponse(body=b"[]"))).ixf_export()


def test_timeout_and_connection_errors():
    with pytest.raises(IXPManagerError, match="within 7 s"):
        client(FakeSession(exc=requests.ConnectTimeout())).test()
    with pytest.raises(IXPManagerError, match="ConnectionError"):
        client(FakeSession(exc=requests.ConnectionError("refused"))).test()


def test_body_limit(monkeypatch):
    monkeypatch.setattr("netbox_ixpmanager.client.api.MAX_BODY", 10)
    with pytest.raises(ResponseError, match="larger than"):
        client(FakeSession(FakeResponse(body=b"x" * 11))).test()


def test_provisioner_path_and_name_check():
    s = FakeSession(FakeResponse(body=b"[]"))
    client(s).provisioner("layer2interfaces", "sw100-01.dc1")
    assert s.calls[0][0] == (
        "https://ixpm.example.net/admin/api/v4/provisioner/layer2interfaces/switch-name/sw100-01.dc1.json"
    )
    with pytest.raises(ValueError):
        client(s).provisioner("bgp", "sw1")
    for bad in ("", "..", "a/b", "sw 1", "sw%2f1"):
        with pytest.raises(ValueError):
            client(s).provisioner("switch", bad)


def test_switch_details_lose_the_snmp_community():
    body = {"switch": {"name": "sw1", "hostname": "sw1.example", "ipv4addr": "192.0.2.1", "snmpcommunity": "secret"}}
    s = FakeSession(FakeResponse(body=json.dumps(body).encode()))
    assert client(s).provisioner("switch", "sw1") == {"switch": {"name": "sw1", "hostname": "sw1.example",
                                                                 "ipv4addr": "192.0.2.1"}}


def test_switch_list():
    body = {"switches": [{"name": "sw1", "id": 1, "infrastructure": 1, "active": True}]}
    s = FakeSession(FakeResponse(body=json.dumps(body).encode()))
    assert client(s).switch_list()[0]["name"] == "sw1"
    assert s.calls[0][0].endswith("/admin/api/v4/provisioner/switch/list.json")
    with pytest.raises(ResponseError):
        client(FakeSession(FakeResponse(body=b"{}"))).switch_list()


def test_public_client_sends_no_key_header():
    s = FakeSession(FakeResponse(body=b"{}"))
    c = IXPManagerClient("https://ixpm.example.net", None, session=s)
    c.ixf_export()
    assert API_KEY_HEADER not in s.calls[0][1]["headers"]
    assert c.access_level() == ACCESS_PUBLIC and len(s.calls) == 1  # no request for the level


@pytest.mark.parametrize(("test_text", "switch_status", "level"), [
    (b"API Test Function!\n\nAuthenticated: Yes, as: netbox-sync", 200, ACCESS_SUPERUSER),
    (b"API Test Function!\n\nAuthenticated: Yes, as: member", 403, ACCESS_USER),
])
def test_access_level(test_text, switch_status, level):
    s = FakeSession(routes={
        "api/v4/test": FakeResponse(body=test_text),
        "provisioner/switch/list.json": FakeResponse(switch_status, b'{"switches": []}'),
    })
    assert client(s).access_level() == level


def test_access_level_with_a_key_that_is_not_accepted():
    s = FakeSession(routes={"api/v4/test": FakeResponse(body=b"API Test Function!\n\nAuthenticated: No")})
    with pytest.raises(AuthError):
        client(s).access_level()


def test_switch_ports_and_customer():
    ports = {"ports": {"5": {"name": "sw1.port1", "id": 5, "pi_id": 9, "type": "Peering"},
                       "6": {"name": "sw1.port2", "id": 6, "pi_id": None, "type": "Peering"}}}
    s = FakeSession(FakeResponse(body=json.dumps(ports).encode()))
    assert [p["name"] for p in client(s).switch_ports(3)] == ["sw1.port1", "sw1.port2"]
    url, kw = s.calls[0]
    assert url.endswith("/admin/api/v4/switch/3/ports") and kw["params"] == {"notAssignToPI": "1", "piNull": "0"}
    cust = {"customer": {"nb": 1, "id": 12, "name": "Example AG"}}
    assert client(FakeSession(FakeResponse(body=json.dumps(cust).encode()))).switch_port_customer(5)["id"] == 12
    none = {"customer": {"nb": 0, "id": None, "name": None}}
    assert client(FakeSession(FakeResponse(body=json.dumps(none).encode()))).switch_port_customer(6) is None


@pytest.mark.parametrize("key", ["", "   ", "two words", "line\nbreak"])
def test_bad_key(key):
    with pytest.raises(ValueError):
        IXPManagerClient("https://ixpm.example.net", key)


@pytest.mark.parametrize("url", ["ftp://x", "https://", "https://x/?a=1", "ixpm.example.net"])
def test_bad_base_url(url):
    with pytest.raises(ValueError):
        IXPManagerClient(url, KEY)


def test_repr_hides_key():
    assert KEY not in repr(client(FakeSession()))


def test_users_keep_only_whitelisted_fields():
    rows = [{"id": 1, "custid": 7, "name": "A", "email": "a@example.net", "authorisedMobile": "+49 1", "disabled": 0,
             "username": "a", "password": "$2y$10$hash", "prefs": {"2fa": "x"}}]
    s = FakeSession(FakeResponse(body=json.dumps(rows).encode()))
    users = client(s).users()
    assert s.calls[0][0].endswith("/admin/api/v4/user/json")
    assert users == [{"id": 1, "custid": 7, "name": "A", "email": "a@example.net", "authorisedMobile": "+49 1",
                      "disabled": 0}]
    assert "hash" not in repr(users) and "username" not in repr(users)


def test_users_errors_never_quote_the_body():
    with pytest.raises(ResponseError) as err:
        client(FakeSession(FakeResponse(body=b'{"password": "$2y$10$hash"}'))).users()
    assert "hash" not in str(err.value)
    with pytest.raises(ResponseError) as err:
        client(FakeSession(FakeResponse(body=b'not json $2y$10$hash'))).users()
    assert "hash" not in str(err.value)


def test_switch_detail():
    body = {"switch": {"name": "sw1", "hostname": "sw1.example", "snmpcommunity": "secret"}}
    assert client(FakeSession(FakeResponse(body=json.dumps(body).encode()))).switch_detail("sw1") == {
        "name": "sw1", "hostname": "sw1.example"}
    with pytest.raises(ResponseError):
        client(FakeSession(FakeResponse(body=b"{}"))).switch_detail("sw1")


def test_error_messages_carry_no_body():
    """The base URL is set by users, and errors end up in job data: no part of a foreign answer is shown."""
    session = FakeSession(FakeResponse(500, b"internal admin page with secrets"))
    client = IXPManagerClient("https://ixpm.example.net", None, session=session)
    with pytest.raises(ResponseError) as exc:
        client.ixf_export()
    assert "secrets" not in str(exc.value) and "HTTP 500" in str(exc.value)
    session = FakeSession(FakeResponse(200, b"<html>login page with secrets</html>"))
    with pytest.raises(ResponseError) as exc:
        IXPManagerClient("https://ixpm.example.net", None, session=session).ixf_export()
    assert "secrets" not in str(exc.value)


def test_proxies_are_used():
    client = IXPManagerClient("https://ixpm.example.net", None, proxies={"https": "http://proxy.example.net:3128"})
    assert client._session.proxies["https"] == "http://proxy.example.net:3128"
