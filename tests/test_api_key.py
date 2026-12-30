import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

os.environ.setdefault("SESSION_SECRET", "test")
os.environ.setdefault("ADMIN_PASSWORD_HASH", "00")
os.environ.setdefault("ADMIN_PASSWORD_SALT", "00")

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app import hub_db, main, settings

KEY = "a-key-for-tests"
OPEN = {"/api/login", "/api/logout"}


class ApiKeyTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for target, name, value in (
            (hub_db, "HUB_DB_PATH", Path(folder.name) / "hub.db"),
            (settings, "ADMIN_FILE", Path(folder.name) / "admin.json"),
            (main, "API_KEY_SHA256", hashlib.sha256(KEY.encode()).hexdigest()),
        ):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        hub_db._local = type(hub_db._local)()
        self.other = hub_db.create_server("personal", "", "x", "192.0.2.1")
        self.mine = hub_db.create_server("company", "", "y", "192.0.2.2")
        p = patch.object(main, "API_KEY_SERVER_ID", str(self.mine))
        p.start()
        self.addCleanup(p.stop)
        self.call = patch.object(main, "_call", AsyncMock(return_value={"ok": True, "ovpn": "x", "clients": []}))
        self.call.start()
        self.addCleanup(self.call.stop)
        self.web = TestClient(main.app, raise_server_exceptions=False)

    def every_route(self, server_id):
        for route in main.app.routes:
            if not isinstance(route, APIRoute) or not route.path.startswith("/api/") or route.path in OPEN:
                continue
            path = route.path.replace("{server_id}", str(server_id)).replace("{name}", "sara")
            for method in route.methods:
                yield method, route.path, path

    def ask(self, method, path, key=KEY):
        if path.endswith(("/restore", "/import")):
            return self.web.request(method, path, headers={"Authorization": f"Bearer {key}"}, files={"file": b"x"})
        # every field any route asks for, so each request gets as far as the key check
        body = {
            "name": "sara", "max_connections": 1, "validity_days": 365, "endpoint": "server", "vpn_endpoint": "192.0.2.9",
            "port": 1200, "protocol": "udp", "cipher": "AES-128-GCM", "points": 60,
            "current_password": "x", "new_password": "y" * 12,
            "session_timeout_minutes": 0, "lockout_max_attempts": 5, "lockout_seconds": 300,
            "notify_webhook_enabled": False, "notify_telegram_enabled": False,
        }
        return self.web.request(method, path, headers={"Authorization": f"Bearer {key}"}, json=body)

    def test_the_other_server_is_never_reachable(self):
        for method, _, path in self.every_route(self.other):
            with self.subTest(method=method, path=path):
                self.assertEqual(self.ask(method, path).status_code, 403)
        main._call.assert_not_called()

    def test_only_the_listed_routes_open(self):
        opened = set()
        for method, route, path in self.every_route(self.mine):
            status = self.ask(method, path).status_code
            short = (method, route.removeprefix("/api/servers/{server_id}/"))
            if short in main.API_KEY_ROUTES:
                opened.add(short)
                self.assertLess(status, 300, (method, path, status))
            else:
                self.assertEqual(status, 403, (method, path))
        self.assertEqual(opened, main.API_KEY_ROUTES)

    def test_a_wrong_key_and_no_key_are_refused(self):
        path = f"/api/servers/{self.mine}/clients"
        self.assertEqual(self.ask("GET", path, "wrong").status_code, 401)
        self.assertEqual(self.web.get(path).status_code, 401)
        with patch.object(main, "API_KEY_SHA256", ""):
            self.assertEqual(self.ask("GET", path).status_code, 401)
            self.assertEqual(self.ask("GET", path, "").status_code, 401)


if __name__ == "__main__":
    unittest.main()
