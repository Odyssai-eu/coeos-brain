"""Tests du compte Vertex (admin/vertex.py) et de ses routes : aucun reseau, dossier temporaire.

Lancer : cd admin && uv run --python 3.11 --with fastapi --with httpx \
    python -m unittest tests.test_vertex -v
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

ADMIN_DIR = Path(__file__).resolve().parent.parent
if str(ADMIN_DIR) not in sys.path:
    sys.path.insert(0, str(ADMIN_DIR))
import app as admin_app  # noqa: E402
import providers  # noqa: E402
import vertex  # noqa: E402

PEM = "-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n"
COMPTE = {"type": "service_account", "project_id": "projet-essai", "private_key_id": "abc",
          "private_key": PEM, "client_email": "box@projet-essai.iam.gserviceaccount.com",
          "token_uri": "https://ailleurs.example/token", "client_id": "123"}
REGLAGES = {
    "providers": [{"id": "google", "name": "Google", "url": "https://g.example/v1", "key": "cle-google"}],
    "roles": {"llm": {"provider": "google", "model": "m"},
              "embedding": {"provider": "google", "model": "e", "dim": 3072},
              "ocr": {"provider": "google", "model": "m"}},
}
RELAIS_OK = {"configured": True, "project": "projet-essai", "account": COMPTE["client_email"],
             "ok": True, "error": None}


def relais(reponse):
    """Double de update.http_json : note les appels, rend 'reponse'."""
    appels = []

    def fetch(url, headers=None, timeout=10):
        appels.append((url, timeout))
        return reponse
    fetch.appels = appels
    return fetch


class Dossier(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        providers.save(self.root, REGLAGES)

    def reglages(self) -> dict:
        return json.loads((self.root / providers.SETTINGS_NAME).read_text())

    def fichier(self) -> Path:
        return self.root / vertex.KEY_NAME


class ValidateTests(unittest.TestCase):
    def test_garde_les_seuls_champs_utiles(self):
        data = vertex.validate(COMPTE)
        self.assertEqual(set(data), {"type", "project_id", "private_key_id", "private_key", "client_email"})
        self.assertEqual(data["private_key"], PEM)

    def test_refuse_ce_qui_n_est_pas_un_compte_de_service(self):
        for mauvais in (None, [], "texte", {}, {**COMPTE, "type": "authorized_user"},
                        {**COMPTE, "private_key": ""}, {**COMPTE, "private_key": "pas une cle"},
                        {**COMPTE, "project_id": 12}, {**COMPTE, "client_email": "  "},
                        {**COMPTE, "private_key": PEM + "x" * vertex.KEY_MAX}):
            with self.assertRaises(vertex.VertexError):
                vertex.validate(mauvais)

    def test_identifiant_de_cle_facultatif(self):
        sans = {k: v for k, v in COMPTE.items() if k != "private_key_id"}
        self.assertEqual(vertex.validate(sans)["private_key_id"], "")


class DepositTests(Dossier):
    def test_ecrit_le_compte_en_0600_et_ajoute_le_fournisseur(self):
        vertex.deposit(self.root, COMPTE)
        self.assertEqual(self.fichier().stat().st_mode & 0o777, 0o600)
        ecrit = json.loads(self.fichier().read_text())
        self.assertNotIn("token_uri", ecrit)
        self.assertEqual(ecrit["project_id"], "projet-essai")
        ajoute = [p for p in self.reglages()["providers"] if p["id"] == "vertex"]
        self.assertEqual(ajoute, [{"id": "vertex", "name": "Vertex",
                                   "url": "http://vertex:8092/v1", "key": ""}])

    def test_ne_touche_ni_aux_roles_ni_aux_autres_fournisseurs(self):
        vertex.deposit(self.root, COMPTE)
        apres = self.reglages()
        self.assertEqual(apres["roles"], REGLAGES["roles"])
        self.assertEqual(apres["providers"][0], REGLAGES["providers"][0])

    def test_un_second_depot_remplace_le_compte_sans_doubler_le_fournisseur(self):
        vertex.deposit(self.root, COMPTE)
        vertex.deposit(self.root, {**COMPTE, "project_id": "autre-projet"})
        self.assertEqual(json.loads(self.fichier().read_text())["project_id"], "autre-projet")
        self.assertEqual([p["id"] for p in self.reglages()["providers"]], ["google", "vertex"])

    def test_nom_deja_pris_par_un_autre_fournisseur(self):
        pris = json.loads(json.dumps(REGLAGES))
        pris["providers"].append({"id": "x", "name": "vertex", "url": "https://x.example", "key": ""})
        providers.save(self.root, pris)
        vertex.deposit(self.root, COMPTE)
        self.assertEqual(self.reglages()["providers"][-1]["name"], "Vertex (box)")

    def test_fichier_refuse_n_ecrit_rien(self):
        with self.assertRaises(vertex.VertexError):
            vertex.deposit(self.root, {"type": "autre"})
        self.assertFalse(self.fichier().exists())
        self.assertEqual(self.reglages(), REGLAGES)

    def test_le_fournisseur_passe_la_validation_de_la_page(self):
        vertex.deposit(self.root, COMPTE)
        actuel = providers.load(self.root)
        envoi = {"providers": [{"id": p["id"], "name": p["name"], "url": p["url"]} for p in actuel["providers"]],
                 "roles": {"llm": {"provider": "vertex", "model": "gemini-3.5-flash-lite"}}}
        nouveau = providers.merge(actuel, envoi)
        self.assertEqual(nouveau["roles"]["llm"]["provider"], "vertex")
        self.assertIn("LLM_BINDING_HOST='http://vertex:8092/v1'", providers.lightrag_env(nouveau))
        self.assertIn("LLM_BINDING_API_KEY='none'", providers.lightrag_env(nouveau))


class RemoveTests(Dossier):
    def test_retire_le_fichier_et_le_fournisseur(self):
        vertex.deposit(self.root, COMPTE)
        vertex.remove(self.root)
        self.assertFalse(self.fichier().exists())
        self.assertEqual(self.reglages(), REGLAGES)

    def test_refuse_tant_qu_un_role_passe_par_vertex(self):
        vertex.deposit(self.root, COMPTE)
        avec = self.reglages()
        avec["roles"]["ocr"]["provider"] = "vertex"
        providers.save(self.root, avec)
        with self.assertRaises(vertex.VertexError) as cm:
            vertex.remove(self.root)
        self.assertIn("l'OCR", str(cm.exception))
        self.assertTrue(self.fichier().exists())

    def test_sans_compte_ne_fait_rien(self):
        vertex.remove(self.root)
        self.assertEqual(self.reglages(), REGLAGES)


class StatusTests(Dossier):
    def test_module_eteint(self):
        st = vertex.status(self.root, relais(None))
        self.assertEqual(st, {"available": False, "configured": False, "project": None,
                              "account": None, "ok": False, "error": None,
                              "provider": False, "roles": []})

    def test_compte_depose_et_accepte(self):
        vertex.deposit(self.root, COMPTE)
        fetch = relais(RELAIS_OK)
        st = vertex.status(self.root, fetch)
        self.assertEqual((st["available"], st["configured"], st["ok"], st["provider"]),
                         (True, True, True, True))
        self.assertEqual(st["project"], "projet-essai")
        self.assertEqual(fetch.appels, [("http://vertex:8092/status", vertex.STATUS_TIMEOUT)])

    def test_compte_refuse_par_google(self):
        vertex.deposit(self.root, COMPTE)
        st = vertex.status(self.root, relais({**RELAIS_OK, "ok": False, "error": "Google a refusé"}))
        self.assertFalse(st["ok"])
        self.assertEqual(st["error"], "Google a refusé")

    def test_ne_rend_jamais_la_cle(self):
        vertex.deposit(self.root, COMPTE)
        texte = json.dumps(vertex.status(self.root, relais(RELAIS_OK)))
        self.assertNotIn("PRIVATE KEY", texte)
        self.assertNotIn("AAAA", texte)

    def test_roles_sur_vertex(self):
        vertex.deposit(self.root, COMPTE)
        avec = self.reglages()
        avec["roles"]["llm"]["provider"] = "vertex"
        providers.save(self.root, avec)
        self.assertEqual(vertex.status(self.root, relais(RELAIS_OK))["roles"], ["l'extraction LightRAG"])


class RoutesTests(Dossier):
    def setUp(self):
        super().setUp()
        self.client = TestClient(admin_app.app)   # sans "with" : aucun veilleur lance
        for cible, valeur in (("BRAIN_DIR", self.root),
                              ("read_env", mock.Mock(return_value={"ADMIN_OPEN": "true"}))):
            patcher = mock.patch.object(admin_app, cible, valeur)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(admin_app.update, "http_json", relais(RELAIS_OK))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_depot_puis_etat(self):
        r = self.client.post("/api/vertex", json=COMPTE)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["configured"])
        self.assertNotIn("PRIVATE KEY", r.text)
        self.assertTrue(self.client.get("/api/vertex").json()["provider"])

    def test_depot_refuse(self):
        r = self.client.post("/api/vertex", json={"type": "autre"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("compte de service", r.json()["detail"])
        r = self.client.post("/api/vertex", content=b"pas du json",
                             headers={"Content-Type": "application/json"})
        self.assertEqual(r.status_code, 400)

    def test_retrait_refuse_si_un_role_s_en_sert(self):
        self.client.post("/api/vertex", json=COMPTE)
        avec = self.reglages()
        avec["roles"]["llm"]["provider"] = "vertex"
        providers.save(self.root, avec)
        r = self.client.delete("/api/vertex")
        self.assertEqual(r.status_code, 409)
        self.assertTrue(self.fichier().exists())

    def test_retrait(self):
        self.client.post("/api/vertex", json=COMPTE)
        r = self.client.delete("/api/vertex")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.json()["configured"])
        self.assertFalse(self.fichier().exists())

    def test_la_config_publique_ne_montre_pas_le_compte(self):
        self.client.post("/api/vertex", json=COMPTE)
        with mock.patch.object(admin_app, "_index_documents", return_value=0):
            texte = self.client.get("/api/config").text
        self.assertNotIn("PRIVATE KEY", texte)


if __name__ == "__main__":
    unittest.main()
