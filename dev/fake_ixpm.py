"""Fake IXP Manager for the development pod: answers like IXP Manager 7.5 from the fixtures in tests/fixtures.

Access level by the header X-IXP-Manager-API-Key: none is the public view, "dev-user" a normal user, "dev-superuser"
a superuser; any other key is not authenticated. Superuser routes (admin/api/v4/...) answer 403 below superuser.
The user list is the anonymized one from ExampleIX (example-ix-key/users.json, only the fields the plugin reads);
without it the synthetic list, which like IXP Manager carries password hashes.

Data: dev/real/key and dev/real/public if they exist (real members, personal data replaced, see
tools/ixpm_fixtures.py anonymize --personal-only; in .gitignore), else the anonymized fixtures of the tests.

    python dev/fake_ixpm.py [port]      (default 8090, bound to 127.0.0.1)
"""

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures"
REAL = Path(__file__).resolve().parent / "real"
if (REAL / "key" / "index.json").is_file() and (REAL / "public" / "ixf-1.0.json").is_file():
    KEYED, PUBLIC = REAL / "key", REAL / "public"
else:
    KEYED, PUBLIC = FIXTURES / "example-ix-key", FIXTURES / "example-ix-public"
LEVELS = {"dev-user": "user", "dev-superuser": "superuser"}
EXPORT = "api/v4/member-export/ixf/1.0"
USERS = "admin/api/v4/user/json"
SUPERUSER_FILES = {
    urlsplit(e["path"]).path: e["name"]
    for e in json.loads((KEYED / "index.json").read_text())["endpoints"]
    if e["path"].startswith("admin/") and e["status"] == 200
}


class Handler(BaseHTTPRequestHandler):
    server_version = "fake-ixpm"

    def do_GET(self):
        path = urlsplit(self.path).path.strip("/")
        key = self.headers.get("X-IXP-Manager-API-Key")
        level = "public" if key is None else LEVELS.get(key)
        if path == "api/v4/test":
            auth = f"Yes, as: {key}" if level in ("user", "superuser") else "No"
            return self._send(200, f"API Test Function!\n\nAuthenticated: {auth}\n".encode(), "text/plain")
        if level is None:
            return self._send(401, b'{"error": "invalid API key"}')
        if path in (EXPORT, "api/v4/member-export/ixf"):
            return self._send(200, ((PUBLIC if level == "public" else KEYED) / "ixf-1.0.json").read_bytes())
        if path.startswith("admin/"):
            if level != "superuser":
                return self._send(403, b'{"error": "superuser only"}')
            if path == USERS and USERS not in SUPERUSER_FILES:
                return self._send(200, (FIXTURES / "users-synthetic.json").read_bytes())
            name = SUPERUSER_FILES.get(path)
            if name:
                return self._send(200, (KEYED / name).read_bytes())
            if path.startswith("admin/api/v4/switch/") and path.endswith("/ports"):
                return self._send(500, b"Server Error")  # IXP Manager 7.5 for a switch without ports
        return self._send(404, b'{"error": "not found"}')

    def do_POST(self):
        """POST /webhook: the target of the dev event rule; logs event, kind, severity and object of a finding."""
        if urlsplit(self.path).path.strip("/") != "webhook":
            return self._send(405, b'{"error": "GET only"}')
        body = self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 1 << 20))
        try:
            data = json.loads(body)
            finding = data.get("data") or {}
            sys.stderr.write("WEBHOOK {} {} {} {} {}\n".format(
                data.get("event"), data.get("object_type") or data.get("model"), (finding.get("kind") or {}).get("value"),
                (finding.get("severity") or {}).get("value"), finding.get("object_repr")))
        except (ValueError, AttributeError):
            sys.stderr.write(f"WEBHOOK unreadable body, {len(body)} bytes\n")
        return self._send(204, b"")

    def _send(self, status, body, ctype="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):  # one line per request, without headers
        sys.stderr.write(f"{self.command} {self.path} -> {args[1] if len(args) > 1 else ''}\n")


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8090
    sys.stderr.write(f"fake IXP Manager on 127.0.0.1:{port}, data from {KEYED.parent}\n")
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
