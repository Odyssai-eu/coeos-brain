"""Tests des routes wifi et hotspot de admin/app.py : aucun nmcli reel.

Lancer : cd admin && uv run --python 3.11 --with fastapi --with httpx \
    python -m unittest tests.test_app_wifi -v
"""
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
import hotspot  # noqa: E402

WIFI_IN = {"device": "wlp3s0b1", "type": "wifi", "state": 30, "connection": "",
           "carrier": None, "ipv4": []}
WIFI_USB = {"device": "wlx38a28cc23407", "type": "wifi", "state": 30,
            "connection": "", "carrier": None, "ipv4": []}
CABLE = {"device": "enp4s0f0", "type": "ethernet", "state": 10, "connection": "",
         "carrier": "on", "ipv4": ["192.168.86.107/24"]}
STATUS = {"available": True, "enabled": True, "active": False,
          "ssid": "coeos-hotspot", "interface": "wlx38a28cc23407", "online": True}


class WifiRoutesTest(unittest.TestCase):
    def setUp(self):
        # Sans "with" : le lifespan ne tourne pas, aucun veilleur n'est lance.
        self.client = TestClient(admin_app.app)
        self.calls = []
        self.answers = {}
        for target, value in (
                ("read_env", mock.Mock(return_value={"ADMIN_OPEN": "true"})),
                ("nmcli", self._nmcli)):
            patcher = mock.patch.object(admin_app, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.profile = {"interface": "wlx38a28cc23407"}
        self.devs = [WIFI_IN, WIFI_USB, CABLE]
        for target, value in (
                ("profile", lambda *a, **k: self.profile),
                ("devices", lambda *a, **k: self.devs)):
            patcher = mock.patch.object(hotspot, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _nmcli(self, *args, timeout=60):
        self.calls.append(args)
        for key, out in self.answers.items():
            if key in args:
                return out
        return ""

    # -- la carte cliente n'est jamais celle du hotspot
    def test_connecter_passe_par_la_carte_que_le_hotspot_ne_prend_pas(self):
        r = self.client.post("/api/wifi/connect", json={"ssid": "maison", "password": "x"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.calls[-1][:6],
                         ("dev", "wifi", "connect", "maison", "ifname", "wlp3s0b1"))

    def test_connecter_sans_profil_hotspot_prend_la_premiere_carte(self):
        self.profile = None
        self.client.post("/api/wifi/connect", json={"ssid": "maison"})
        self.assertEqual(self.calls[-1],
                         ("dev", "wifi", "connect", "maison", "ifname", "wlp3s0b1"))

    def test_connecter_sans_carte_libre_est_refuse(self):
        self.devs = [WIFI_USB, CABLE]
        r = self.client.post("/api/wifi/connect", json={"ssid": "maison"})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.calls, [])

    def test_deconnecter_vise_la_carte_cliente(self):
        self.client.post("/api/wifi/disconnect")
        self.assertEqual(self.calls, [("dev", "disconnect", "wlp3s0b1")])

    def test_l_etat_decrit_la_carte_cliente_et_cache_le_profil_du_hotspot(self):
        self.answers = {
            "dev": "wlx38a28cc23407:wifi:connected:coeos-hotspot\n"
                   "wlp3s0b1:wifi:connected:maison\n",
            "con": "maison:802-11-wireless\ncoeos-hotspot:802-11-wireless\n"
                   "docker0:bridge\n"}
        body = self.client.get("/api/wifi/status").json()
        self.assertEqual(body, {"device": "wlp3s0b1", "state": "connected",
                                "connected": "maison",
                                "saved_connections": ["maison"]})

    def test_le_scan_passe_par_la_carte_cliente_et_tait_le_hotspot(self):
        self.answers = {"list": "maison:80:WPA2\ncoeos-hotspot:99:WPA2\nvoisin:40:\n"}
        nets = self.client.get("/api/wifi/scan").json()
        self.assertEqual([n["ssid"] for n in nets], ["maison", "voisin"])
        self.assertIn("ifname", self.calls[-1])
        self.assertIn("wlp3s0b1", self.calls[-1])

    def test_oublier_le_profil_du_hotspot_est_refuse(self):
        r = self.client.delete("/api/wifi/connections/coeos-hotspot")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.calls, [])

    # -- hotspot
    def test_lire_le_hotspot(self):
        with mock.patch.object(hotspot, "status", return_value=dict(STATUS)):
            r = self.client.get("/api/hotspot")
        self.assertEqual(r.json(), STATUS)

    def test_mot_de_passe_trop_court_refuse_sans_rien_creer(self):
        with mock.patch.object(hotspot, "enable") as enable:
            r = self.client.post("/api/hotspot", json={"password": "court6"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("8 et 63", r.json()["detail"])
        enable.assert_not_called()

    def test_activer_le_hotspot_ne_renvoie_jamais_le_mot_de_passe(self):
        with mock.patch.object(hotspot, "enable", return_value=dict(STATUS)) as enable:
            r = self.client.post("/api/hotspot", json={"password": "un-bon-mot-de-passe"})
        self.assertEqual(r.status_code, 200)
        enable.assert_called_once_with("un-bon-mot-de-passe")
        self.assertNotIn("un-bon-mot-de-passe", r.text)

    def test_une_erreur_du_hotspot_devient_une_reponse_lisible(self):
        boom = hotspot.HotspotError("Le hotspot demande deux cartes wifi.")
        with mock.patch.object(hotspot, "enable", side_effect=boom):
            r = self.client.post("/api/hotspot", json={"password": "un-bon-mot-de-passe"})
        self.assertEqual(r.status_code, 502)
        self.assertEqual(r.json()["detail"], "Le hotspot demande deux cartes wifi.")

    def test_desactiver_le_hotspot(self):
        off = dict(STATUS, enabled=False, interface=None)
        with mock.patch.object(hotspot, "disable", return_value=off) as disable:
            r = self.client.delete("/api/hotspot")
        disable.assert_called_once_with()
        self.assertFalse(r.json()["enabled"])


if __name__ == "__main__":
    unittest.main()
