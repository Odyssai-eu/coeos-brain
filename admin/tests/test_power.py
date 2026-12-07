"""Tests de POST /api/power/{action} : eteindre et redemarrer la box, sans logind reel."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

ADMIN_DIR = Path(__file__).resolve().parent.parent
if str(ADMIN_DIR) not in sys.path:
    sys.path.insert(0, str(ADMIN_DIR))
import app as admin_app  # noqa: E402


class PowerTest(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(admin_app.app)
        self.calls = []
        self.busy = None
        self.state = "done"
        for target, value in (
                ("read_env", mock.Mock(return_value={"ADMIN_OPEN": "true"})),
                ("logind", self._logind),
                ("_update_status", lambda: {"state": self.state})):
            patcher = mock.patch.object(admin_app, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(admin_app.update, "busy_reason", lambda root: self.busy)
        patcher.start()
        self.addCleanup(patcher.stop)
        timer = mock.patch.object(admin_app.threading, "Timer")
        self.timer = timer.start()
        self.addCleanup(timer.stop)

    def _logind(self, method, *args):
        self.calls.append((method, *args))
        return 's "yes"'

    def test_eteindre(self):
        r = self.client.post("/api/power/poweroff", json={})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.calls, [("CanPowerOff",)])
        self.timer.assert_called_once_with(admin_app.POWER_DELAY, self._logind_ref(),
                                           args=("PowerOff", "b", "false"))
        self.timer.return_value.start.assert_called_once()

    def _logind_ref(self):
        return admin_app.logind

    def test_redemarrer(self):
        self.assertEqual(self.client.post("/api/power/reboot").status_code, 200)
        self.assertEqual(self.timer.call_args.kwargs["args"][0], "Reboot")

    def test_action_inconnue(self):
        self.assertEqual(self.client.post("/api/power/halt").status_code, 404)
        self.timer.assert_not_called()

    def test_box_occupee_demande_confirmation(self):
        self.busy = "2 document(s) en cours de traitement"
        r = self.client.post("/api/power/poweroff", json={})
        self.assertEqual(r.status_code, 409)
        self.assertIn("travaille encore", r.json()["detail"])
        self.timer.assert_not_called()
        self.assertEqual(self.client.post("/api/power/poweroff", json={"force": True}).status_code, 200)

    def test_jamais_pendant_une_mise_a_jour(self):
        self.state = "running"
        r = self.client.post("/api/power/reboot", json={"force": True})
        self.assertEqual(r.status_code, 409)
        self.timer.assert_not_called()


class BootIdTest(unittest.TestCase):
    def test_ping_donne_l_identifiant_de_demarrage(self):
        client = TestClient(admin_app.app)
        with mock.patch.object(admin_app, "read_env", return_value={"ADMIN_OPEN": "true"}), \
             mock.patch.object(admin_app, "boot_id", return_value="abc"):
            self.assertEqual(client.get("/api/ping").json(), {"ok": True, "auth": "open", "boot": "abc"})


class PowerPageTest(unittest.TestCase):
    def test_touches_dans_la_page(self):
        html = (ADMIN_DIR / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("'/power/'", html)
        self.assertIn("Éteindre", html)
        self.assertIn("Redémarrer", html)


if __name__ == "__main__":
    unittest.main()
