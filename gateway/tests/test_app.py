"""Tests de gateway/app.py : jeton, refus d'origine, filtre de statuts de GET /documents.

db, intake, vaultsync, mcp_http et sessions sont de faux modules : ni base,
ni reseau. worker reste le vrai module (wiki le lit a l import : un faux worker
resterait lie a wiki pour toute la suite). TestClient n'est pas utilise en gestionnaire de contexte, pour que le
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
NOMS = ("db", "intake", "vaultsync", "mcp_http", "sessions",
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
fake_vaultsync = _faux("vaultsync", start=mock.Mock(return_value=(threading.Event(), [])),
                       status=mock.Mock(return_value={}))
fake_mcp_http = _faux("mcp_http", router=APIRouter())
fake_sessions = _faux("sessions", router=APIRouter())

sys.modules.update({"db": fake_db, "intake": fake_intake,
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


RESULTAT = {"notes": [{"path": "knowledge/a.md", "title": "A", "updated": "",
                       "summary": "Premier paragraphe.", "extract": ""}],
            "passages": [{"path": "sources/perso/2026-11/b-1a2b3c4d.md",
                          "title": "B", "text": "Extrait du document."}]}
NOTE = {"path": "knowledge/a.md", "title": "A",
        "text": "---\ntitle: A\n---\n\nCorps.", "truncated": False}


class RechercheTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.find = self._patch(app_mod.memory, "find", return_value=RESULTAT)

    def test_succes(self):
        reponse = self.client.get("/search?q=bail")
        self.assertEqual(reponse.status_code, 200)
        self.assertEqual(reponse.json(), {"query": "bail", **RESULTAT})
        self.find.assert_called_once_with("bail", 8)

    def test_q_nettoyee(self):
        reponse = self.client.get("/search?q=%20%20bail%20%20")
        self.assertEqual(reponse.json()["query"], "bail")
        self.find.assert_called_once_with("bail", 8)

    def test_q_vide_400(self):
        reponse = self.client.get("/search?q=%20%20")
        self.assertEqual(reponse.status_code, 400)
        self.assertEqual(reponse.json(), {"detail": "Question vide."})
        self.find.assert_not_called()

    def test_q_absente_400(self):
        reponse = self.client.get("/search")
        self.assertEqual(reponse.status_code, 400)
        self.find.assert_not_called()

    def test_q_501_caracteres_400(self):
        reponse = self.client.get("/search?q=" + "a" * 501)
        self.assertEqual(reponse.status_code, 400)
        self.assertEqual(reponse.json(), {"detail": "Question trop longue."})
        self.find.assert_not_called()

    def test_q_500_caracteres_accepte(self):
        reponse = self.client.get("/search?q=" + "a" * 500)
        self.assertEqual(reponse.status_code, 200)

    def test_limit_99_ramene_a_10(self):
        self.client.get("/search?q=bail&limit=99")
        self.find.assert_called_once_with("bail", 10)

    def test_limit_0_ramene_a_1(self):
        self.client.get("/search?q=bail&limit=0")
        self.find.assert_called_once_with("bail", 1)

    def test_hote_etranger_403(self):
        reponse = self.client.get("/search?q=bail", headers={"Host": "evil.example"})
        self.assertEqual(reponse.status_code, 403)
        self.find.assert_not_called()

    def test_origine_tierce_403(self):
        reponse = self.client.get("/search?q=bail", headers=TIERS)
        self.assertEqual(reponse.status_code, 403)
        self.find.assert_not_called()


class RechercheModeAJetonTests(AppTestCase):
    open_mode = False

    def setUp(self):
        super().setUp()
        self.find = self._patch(app_mod.memory, "find", return_value=RESULTAT)

    def test_sans_jeton_401(self):
        reponse = self.client.get("/search?q=bail")
        self.assertEqual(reponse.status_code, 401)
        self.assertEqual(reponse.json(), {"error": "unauthorized"})
        self.find.assert_not_called()

    def test_avec_le_bon_jeton_200(self):
        reponse = self.client.get("/search?q=bail", headers={"X-Admin-Token": TOKEN})
        self.assertEqual(reponse.status_code, 200)
        self.find.assert_called_once_with("bail", 8)


class LectureNoteTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.open_note = self._patch(app_mod.memory, "open_note", return_value=NOTE)

    def test_succes(self):
        reponse = self.client.get("/note?path=knowledge/a.md")
        self.assertEqual(reponse.status_code, 200)
        self.assertEqual(reponse.json(), NOTE)
        self.open_note.assert_called_once_with("knowledge/a.md",
                                               app_mod.memory.MAX_PAGE_CHARS)

    def test_chemin_nettoye(self):
        self.client.get("/note?path=%20knowledge/a.md%20")
        self.open_note.assert_called_once_with("knowledge/a.md",
                                               app_mod.memory.MAX_PAGE_CHARS)

    def test_path_vide_400(self):
        for url in ("/note?path=%20%20", "/note"):
            with self.subTest(url=url):
                reponse = self.client.get(url)
                self.assertEqual(reponse.status_code, 400)
                self.assertEqual(reponse.json(), {"detail": "Chemin vide."})
        self.open_note.assert_not_called()

    def test_tool_error_404(self):
        self.open_note.side_effect = app_mod.memory.ToolError("Note introuvable : x.")
        reponse = self.client.get("/note?path=x")
        self.assertEqual(reponse.status_code, 404)
        self.assertEqual(reponse.json(), {"detail": "Note introuvable."})

    def test_hote_etranger_403(self):
        reponse = self.client.get("/note?path=knowledge/a.md",
                                  headers={"Host": "evil.example"})
        self.assertEqual(reponse.status_code, 403)
        self.open_note.assert_not_called()

    def test_origine_tierce_403(self):
        reponse = self.client.get("/note?path=knowledge/a.md", headers=TIERS)
        self.assertEqual(reponse.status_code, 403)
        self.open_note.assert_not_called()


class LectureNoteModeAJetonTests(AppTestCase):
    open_mode = False

    def setUp(self):
        super().setUp()
        self.open_note = self._patch(app_mod.memory, "open_note", return_value=NOTE)

    def test_sans_jeton_401(self):
        reponse = self.client.get("/note?path=knowledge/a.md")
        self.assertEqual(reponse.status_code, 401)
        self.open_note.assert_not_called()

    def test_avec_le_bon_jeton_200(self):
        reponse = self.client.get("/note?path=knowledge/a.md",
                                  headers={"X-Admin-Token": TOKEN})
        self.assertEqual(reponse.status_code, 200)


FICHE = "knowledge/concepts/a.md"
CORRIGEE = {"path": FICHE, "title": "A", "version": "2222222222222222"}
RETIREE = {"path": FICHE, "title": "A"}


class EditionNoteTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.correct = self._patch(app_mod.wiki, "correct", return_value=CORRIGEE)
        self.remove = self._patch(app_mod.wiki, "remove", return_value=RETIREE)

    def test_put_succes(self):
        reponse = self.client.put("/note", headers=LOCAL, json={
            "path": FICHE, "text": "Texte.", "version": "1111111111111111"})
        self.assertEqual(reponse.status_code, 200)
        self.assertEqual(reponse.json(), CORRIGEE)
        self.correct.assert_called_once_with(FICHE, "Texte.", "1111111111111111")

    def test_put_corps_invalide_400(self):
        corps = (
            "pas du json",
            ["liste"],
            {"path": FICHE, "text": "Texte."},
            {"path": FICHE, "text": 3, "version": "v"},
            {"path": None, "text": "Texte.", "version": "v"},
        )
        for corps_envoye in corps:
            with self.subTest(corps=corps_envoye):
                if isinstance(corps_envoye, str):
                    reponse = self.client.put("/note", headers=LOCAL, content=corps_envoye)
                else:
                    reponse = self.client.put("/note", headers=LOCAL, json=corps_envoye)
                self.assertEqual(reponse.status_code, 400)
                self.assertEqual(reponse.json(), {"detail": "Requête invalide."})
        self.correct.assert_not_called()

    def test_put_erreurs_du_wiki(self):
        cas = (
            (app_mod.wiki.WikiMissing("Fiche introuvable."), 404),
            (app_mod.wiki.WikiRefused("Le texte est vide."), 400),
            (app_mod.wiki.WikiBusy("Le wiki est en cours de compilation."), 409),
            (app_mod.wiki.WikiChanged("La fiche a changé depuis son ouverture."), 409),
        )
        for erreur, statut in cas:
            with self.subTest(erreur=type(erreur).__name__):
                self.correct.side_effect = erreur
                reponse = self.client.put("/note", headers=LOCAL, json={
                    "path": FICHE, "text": "Texte.", "version": "v"})
                self.assertEqual(reponse.status_code, statut)
                self.assertEqual(reponse.json(), {"detail": str(erreur)})

    def test_put_hote_etranger_403(self):
        reponse = self.client.put("/note", headers={"Host": "evil.example"}, json={
            "path": FICHE, "text": "Texte.", "version": "v"})
        self.assertEqual(reponse.status_code, 403)
        self.correct.assert_not_called()

    def test_delete_succes(self):
        reponse = self.client.delete(f"/note?path={FICHE}", headers=LOCAL)
        self.assertEqual(reponse.status_code, 200)
        self.assertEqual(reponse.json(), RETIREE)
        self.remove.assert_called_once_with(FICHE)

    def test_delete_chemin_vide_400(self):
        for url in ("/note?path=%20%20", "/note"):
            with self.subTest(url=url):
                reponse = self.client.delete(url, headers=LOCAL)
                self.assertEqual(reponse.status_code, 400)
                self.assertEqual(reponse.json(), {"detail": "Chemin vide."})
        self.remove.assert_not_called()

    def test_delete_erreurs_du_wiki(self):
        cas = (
            (app_mod.wiki.WikiMissing("Fiche introuvable."), 404),
            (app_mod.wiki.WikiBusy("Le wiki est en cours de compilation."), 409),
        )
        for erreur, statut in cas:
            with self.subTest(erreur=type(erreur).__name__):
                self.remove.side_effect = erreur
                reponse = self.client.delete(f"/note?path={FICHE}", headers=LOCAL)
                self.assertEqual(reponse.status_code, statut)
                self.assertEqual(reponse.json(), {"detail": str(erreur)})

    def test_delete_hote_etranger_403(self):
        reponse = self.client.delete(f"/note?path={FICHE}", headers={"Host": "evil.example"})
        self.assertEqual(reponse.status_code, 403)
        self.remove.assert_not_called()


class EditionNoteModeAJetonTests(AppTestCase):
    open_mode = False

    def setUp(self):
        super().setUp()
        self.correct = self._patch(app_mod.wiki, "correct", return_value=CORRIGEE)
        self.remove = self._patch(app_mod.wiki, "remove", return_value=RETIREE)

    def test_sans_jeton_401(self):
        put = self.client.put("/note", headers=LOCAL, json={
            "path": FICHE, "text": "Texte.", "version": "v"})
        delete = self.client.delete(f"/note?path={FICHE}", headers=LOCAL)
        self.assertEqual(put.status_code, 401)
        self.assertEqual(delete.status_code, 401)
        self.correct.assert_not_called()
        self.remove.assert_not_called()

    def test_avec_le_bon_jeton_200(self):
        jeton = {"X-Admin-Token": TOKEN, **LOCAL}
        put = self.client.put("/note", headers=jeton, json={
            "path": FICHE, "text": "Texte.", "version": "v"})
        delete = self.client.delete(f"/note?path={FICHE}", headers=jeton)
        self.assertEqual(put.status_code, 200)
        self.assertEqual(delete.status_code, 200)


class SuppressionTests(AppTestCase):
    def test_ligne_wiki_ne_se_retire_pas(self):
        self.get.return_value = {"id": "d-1", "kind": "wiki", "status": "done"}
        reponse = self.client.delete("/inbox/d-1", headers=LOCAL)
        self.assertEqual(reponse.status_code, 409)
        self.assertEqual(reponse.json(),
                         {"detail": "Une compilation du wiki ne se retire pas."})
        self.mark_deleting.assert_not_called()

    def test_autre_ligne_se_retire(self):
        self.get.return_value = {"id": "d-1", "kind": "file", "status": "done"}
        reponse = self.client.delete("/inbox/d-1", headers=LOCAL)
        self.assertEqual(reponse.status_code, 202)
        self.mark_deleting.assert_called_once_with("d-1")


class CatalogueHoteLocalTests(AppTestCase):
    def test_documents_hote_etranger_403(self):
        reponse = self.client.get("/documents", headers={"Host": "evil.example"})
        self.assertEqual(reponse.status_code, 403)
        self.list_documents.assert_not_called()

    def test_documents_origine_tierce_403(self):
        reponse = self.client.get("/documents", headers=TIERS)
        self.assertEqual(reponse.status_code, 403)
        self.list_documents.assert_not_called()

    def test_inbox_get_hote_etranger_403(self):
        reponse = self.client.get("/inbox/d-1", headers={"Host": "evil.example"})
        self.assertEqual(reponse.status_code, 403)
        self.get.assert_not_called()

    def test_inbox_get_origine_tierce_403(self):
        reponse = self.client.get("/inbox/d-1", headers=TIERS)
        self.assertEqual(reponse.status_code, 403)
        self.get.assert_not_called()

    def test_inbox_get_hote_local_200(self):
        reponse = self.client.get("/inbox/d-1", headers=LOCAL)
        self.assertEqual(reponse.status_code, 200)
        self.assertEqual(reponse.json()["id"], "d-1")


if __name__ == "__main__":
    unittest.main()
