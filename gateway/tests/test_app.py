"""Tests de gateway/app.py : jeton, refus d'origine, filtre de statuts de GET /documents.

db, intake, worker, vaultsync, mcp_http et sessions sont de faux modules : ni base,
ni reseau. TestClient n'est pas utilise en gestionnaire de contexte, pour que le
lifespan n'ouvre jamais la base.
"""
from __future__ import annotations

import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

GATEWAY_DIR = Path(__file__).resolve().parent.parent
if str(GATEWAY_DIR) not in sys.path:
    sys.path.insert(0, str(GATEWAY_DIR))

from fastapi import APIRouter  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

# Faux modules installes AVANT l'import de app (qui importe la base et ses voisins),
# puis retires : app garde ses references, les autres fichiers de tests du meme
# processus importent les vrais modules.
NOMS = ("db", "intake", "worker", "vaultsync", "mcp_http", "sessions",
        "clip", "home", "app")
_vrais = {nom: sys.modules.get(nom) for nom in NOMS}


def _faux(nom: str, **attributs) -> types.ModuleType:
    module = types.ModuleType(nom)
    for cle, valeur in attributs.items():
        setattr(module, cle, valeur)
    return module


fake_db = _faux("db", **{nom: mock.Mock() for nom in (
    "list_documents", "counts", "get", "retry", "mark_deleting",
    "ping", "init_schema", "requeue_stale")})
fake_intake = _faux("intake", from_url=mock.AsyncMock(), from_file=mock.AsyncMock(),
                    from_text=mock.AsyncMock())
fake_worker = _faux("worker", start=mock.Mock(return_value=(threading.Event(), [])))
fake_vaultsync = _faux("vaultsync", start=mock.Mock(return_value=(threading.Event(), [])),
                       status=mock.Mock(return_value={}))
fake_mcp_http = _faux("mcp_http", router=APIRouter())
fake_sessions = _faux("sessions", router=APIRouter())

sys.modules.update({"db": fake_db, "intake": fake_intake, "worker": fake_worker,
                    "vaultsync": fake_vaultsync, "mcp_http": fake_mcp_http,
                    "sessions": fake_sessions})
for _nom in ("clip", "home", "app"):
    sys.modules.pop(_nom, None)

import config  # noqa: E402
import app as app_mod  # noqa: E402
home_mod = sys.modules["home"]

for _nom in NOMS:
    if _vrais[_nom] is None:
        sys.modules.pop(_nom, None)
    else:
        sys.modules[_nom] = _vrais[_nom]

TOKEN = "jeton"
DOC = {"id": "d-1", "status": "queued", "duplicate": False, "title": "Une note",
       "origin": "note", "space": "perso"}
URL = "https://exemple.test/article"
LOCAL = {"Host": "memory.local", "Origin": "http://memory.local"}
TIERS = {"Origin": "http://evil.example"}
PAGE = "<!doctype html><p>page de test</p>"
COMPTEURS = {"queued": 0, "processing": 0, "done": 0, "failed": 0, "deleting": 0}


class AppTestCase(unittest.TestCase):
    """Mode de la box fixe par test ; page d'accueil et base remplacees."""

    open_mode = True

    def setUp(self):
        dossier = tempfile.TemporaryDirectory()
        self.addCleanup(dossier.cleanup)
        page = Path(dossier.name) / "index.html"
        page.write_text(PAGE, encoding="utf-8")
        self._patch(home_mod, "PAGE", new=page)
        self._patch(config, "open_mode", return_value=self.open_mode)
        self._patch(config, "admin_token", return_value=TOKEN)
        self.list_documents = self._patch(fake_db, "list_documents", return_value=[])
        self._patch(fake_db, "counts", return_value=dict(COMPTEURS))
        self.get = self._patch(fake_db, "get", return_value={"id": "d-1", "status": "failed"})
        self.retry = self._patch(fake_db, "retry", return_value=True)
        self.mark_deleting = self._patch(fake_db, "mark_deleting",
                                         return_value={"id": "d-1", "status": "deleting",
                                                       "title": "Une note"})
        self.from_url = self._patch(fake_intake, "from_url", new_callable=mock.AsyncMock,
                                    return_value=DOC)
        self.client = TestClient(app_mod.app)

    def _patch(self, cible, nom, **kwargs):
        patcher = mock.patch.object(cible, nom, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()


class ModeAJetonTests(AppTestCase):
    open_mode = False

    def test_page_d_accueil_sans_jeton(self):
        reponse = self.client.get("/")
        self.assertEqual(reponse.status_code, 200)
        self.assertIn("page de test", reponse.text)

    def test_documents_sans_jeton_401(self):
        reponse = self.client.get("/documents")
        self.assertEqual(reponse.status_code, 401)
        self.assertEqual(reponse.json(), {"error": "unauthorized"})
        self.list_documents.assert_not_called()

    def test_documents_avec_le_bon_jeton(self):
        reponse = self.client.get("/documents", headers={"X-Admin-Token": TOKEN})
        self.assertEqual(reponse.status_code, 200)
        self.assertEqual(reponse.json()["items"], [])
        self.list_documents.assert_called_once()

    def test_documents_avec_mauvais_jeton_401(self):
        reponse = self.client.get("/documents", headers={"X-Admin-Token": "faux"})
        self.assertEqual(reponse.status_code, 401)


class RefusDOrigineTests(AppTestCase):
    def test_post_inbox_origine_tierce_403(self):
        reponse = self.client.post("/inbox", json={"url": URL}, headers=TIERS)
        self.assertEqual(reponse.status_code, 403)
        self.from_url.assert_not_called()

    def test_post_inbox_hote_tiers_403(self):
        reponse = self.client.post("/inbox", json={"url": URL},
                                   headers={"Host": "evil.example"})
        self.assertEqual(reponse.status_code, 403)
        self.from_url.assert_not_called()

    def test_refus_avant_lecture_du_corps(self):
        # Corps illisible + origine tierce : le refus d'origine passe en premier (403, pas 400).
        reponse = self.client.post("/inbox", content=b"{pas du json",
                                   headers={"Content-Type": "application/json",
                                            **TIERS})
        self.assertEqual(reponse.status_code, 403)

    def test_post_inbox_url_depuis_le_reseau_local_202(self):
        reponse = self.client.post("/inbox", json={"url": URL}, headers=LOCAL)
        self.assertEqual(reponse.status_code, 202)
        self.from_url.assert_awaited_once_with(URL, None, "perso")

    def test_post_inbox_sans_origin_curl_202(self):
        reponse = self.client.post("/inbox", json={"url": URL})
        self.assertEqual(reponse.status_code, 202)
        self.from_url.assert_awaited_once()

    def test_retry_origine_tierce_403(self):
        reponse = self.client.post("/inbox/d-1/retry", headers=TIERS)
        self.assertEqual(reponse.status_code, 403)
        self.retry.assert_not_called()
        self.get.assert_not_called()

    def test_retry_depuis_le_reseau_local(self):
        reponse = self.client.post("/inbox/d-1/retry", headers=LOCAL)
        self.assertEqual(reponse.status_code, 200)
        self.assertEqual(reponse.json(), {"id": "d-1", "status": "queued"})
        self.retry.assert_called_once_with("d-1")

    def test_delete_origine_tierce_403(self):
        reponse = self.client.delete("/inbox/d-1", headers=TIERS)
        self.assertEqual(reponse.status_code, 403)
        self.mark_deleting.assert_not_called()


class FiltreDeStatutsTests(AppTestCase):
    def test_plusieurs_statuts_en_liste(self):
        reponse = self.client.get("/documents?status=queued,processing")
        self.assertEqual(reponse.status_code, 200)
        self.assertEqual(self.list_documents.call_args.kwargs["status"],
                         ["queued", "processing"])

    def test_espaces_vides_et_doublons_retires(self):
        self.client.get("/documents?status=queued, ,queued")
        self.assertEqual(self.list_documents.call_args.kwargs["status"], ["queued"])

    def test_ordre_conserve(self):
        self.client.get("/documents?status=failed,done,failed")
        self.assertEqual(self.list_documents.call_args.kwargs["status"],
                         ["failed", "done"])

    def test_statut_inconnu_400(self):
        reponse = self.client.get("/documents?status=queued,nope")
        self.assertEqual(reponse.status_code, 400)
        self.assertEqual(reponse.json(), {"detail": "statut inconnu : nope"})
        self.list_documents.assert_not_called()

    def test_sans_status_pas_de_filtre(self):
        self.client.get("/documents")
        self.assertIsNone(self.list_documents.call_args.kwargs["status"])

    def test_status_vide_pas_de_filtre(self):
        self.client.get("/documents?status=")
        self.assertIsNone(self.list_documents.call_args.kwargs["status"])


if __name__ == "__main__":
    unittest.main()
