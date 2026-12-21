"""Tests de gateway/clip.py : adresse, lecture du corps, GET et POST /clip.

intake est remplace par un faux module : aucun reseau, aucune base.
"""
from __future__ import annotations

import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

GATEWAY_DIR = Path(__file__).resolve().parent.parent
if str(GATEWAY_DIR) not in sys.path:
    sys.path.insert(0, str(GATEWAY_DIR))

# Faux module intake installe AVANT l'import de clip (intake importe la base),
# puis retire : clip garde sa reference, les autres fichiers de tests du meme
# processus importent les vrais modules.
fake_intake = types.ModuleType("intake")
_vrais = {nom: sys.modules.get(nom) for nom in ("intake", "clip")}
sys.modules["intake"] = fake_intake
sys.modules.pop("clip", None)

import config  # noqa: E402
import clip  # noqa: E402

for _nom, _module in _vrais.items():
    if _module is None:
        sys.modules.pop(_nom, None)
    else:
        sys.modules[_nom] = _module
from fastapi import FastAPI, HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

TOKEN = "jeton-de-test"
PAGE_TEXT = "<!doctype html><p>bouton de test</p>"
DOC = {
    "id": "d-456",
    "status": "queued",
    "duplicate": False,
    "title": "Une page",
    "origin": "https://exemple.test/article",
    "space": "perso",
}
GOOD_HEADERS = {"Content-Type": "application/json", "X-Clip-Token": TOKEN}
VALID_BODY = {"url": "https://exemple.test/article", "title": "Un titre",
              "html": "<p>bonjour</p>"}


class FakeRequest:
    """Substitut minimal de Request : en-tetes et flux de blocs, avec compte des lectures."""

    def __init__(self, chunks, headers=None):
        self.headers = headers or {}
        self._chunks = list(chunks)
        self.reads = 0

    async def stream(self):
        for chunk in self._chunks:
            self.reads += 1
            yield chunk


class CleanUrlTests(unittest.TestCase):
    def test_http_et_https_acceptes(self):
        self.assertEqual(clip.clean_url("http://exemple.test/a"), "http://exemple.test/a")
        self.assertEqual(clip.clean_url("https://exemple.test/a"), "https://exemple.test/a")

    def test_schema_en_majuscules_accepte(self):
        self.assertEqual(clip.clean_url("HTTPS://Exemple.test/A"), "HTTPS://Exemple.test/A")

    def test_fragment_retire(self):
        self.assertEqual(clip.clean_url("https://exemple.test/p?q=1#section"),
                         "https://exemple.test/p?q=1")

    def test_espaces_autour_retires(self):
        self.assertEqual(clip.clean_url("  https://exemple.test/x  "),
                         "https://exemple.test/x")

    def test_ftp_refuse(self):
        self.assertIsNone(clip.clean_url("ftp://exemple.test/a"))

    def test_schema_absent_refuse(self):
        self.assertIsNone(clip.clean_url("exemple.test/a"))
        self.assertIsNone(clip.clean_url("javascript:alert(1)"))

    def test_sans_hote_refuse(self):
        self.assertIsNone(clip.clean_url("https://"))
        self.assertIsNone(clip.clean_url("https:///chemin"))

    def test_hote_mal_forme_refuse(self):
        self.assertIsNone(clip.clean_url("http://[::1"))

    def test_espace_refuse(self):
        self.assertIsNone(clip.clean_url("https://exemple.test/a b"))

    def test_caractere_de_controle_refuse(self):
        self.assertIsNone(clip.clean_url("https://exemple.test/a\x01b"))
        self.assertIsNone(clip.clean_url("https://exemple.test/a\tb"))
        self.assertIsNone(clip.clean_url("https://exemple.test/a\x7fb"))

    def test_trop_long_refuse(self):
        prefixe = "https://exemple.test/"
        self.assertEqual(len(clip.clean_url(prefixe + "a" * (2000 - len(prefixe)))), 2000)
        self.assertIsNone(clip.clean_url(prefixe + "a" * (2001 - len(prefixe))))

    def test_pas_une_chaine_refuse(self):
        for bad in (None, 5, b"https://exemple.test/", ["https://exemple.test/"]):
            with self.subTest(bad=bad):
                self.assertIsNone(clip.clean_url(bad))

    def test_vide_refuse(self):
        self.assertIsNone(clip.clean_url(""))
        self.assertIsNone(clip.clean_url("   "))


class ReadJsonTests(unittest.IsolatedAsyncioTestCase):
    async def test_corps_decode(self):
        request = FakeRequest([b'{"a": ', b'"b"}'])
        self.assertEqual(await clip.read_json(request, 1000), {"a": "b"})

    async def test_exactement_la_limite_acceptee(self):
        corps = b'{"a": "bb"}'
        request = FakeRequest([corps])
        self.assertEqual(await clip.read_json(request, len(corps)), {"a": "bb"})

    async def test_content_length_trop_grand_413_sans_lire(self):
        request = FakeRequest([b"{}"], headers={"content-length": "500"})
        with self.assertRaises(HTTPException) as cm:
            await clip.read_json(request, 100)
        self.assertEqual(cm.exception.status_code, 413)
        self.assertEqual(cm.exception.detail, "page trop volumineuse")
        self.assertEqual(request.reads, 0)

    async def test_content_length_non_numerique_ignore_comptage_applique(self):
        request = FakeRequest([b"x" * 10, b"x" * 10, b"x" * 10],
                              headers={"content-length": "abc"})
        with self.assertRaises(HTTPException) as cm:
            await clip.read_json(request, 15)
        self.assertEqual(cm.exception.status_code, 413)

    async def test_au_dela_de_la_limite_arret_immediat(self):
        request = FakeRequest([b"x" * 10, b"x" * 10, b"x" * 10])
        with self.assertRaises(HTTPException) as cm:
            await clip.read_json(request, 15)
        self.assertEqual(cm.exception.status_code, 413)
        self.assertEqual(request.reads, 2)

    async def test_corps_vide_400(self):
        with self.assertRaises(HTTPException) as cm:
            await clip.read_json(FakeRequest([]), 100)
        self.assertEqual(cm.exception.status_code, 400)
        self.assertEqual(cm.exception.detail, "corps JSON illisible")

    async def test_json_illisible_400(self):
        with self.assertRaises(HTTPException) as cm:
            await clip.read_json(FakeRequest([b"{pas du json"]), 100)
        self.assertEqual(cm.exception.status_code, 400)

    async def test_utf8_invalide_400(self):
        with self.assertRaises(HTTPException) as cm:
            await clip.read_json(FakeRequest([b'{"a": "\xff"}']), 100)
        self.assertEqual(cm.exception.status_code, 400)
        self.assertEqual(cm.exception.detail, "corps JSON illisible")

    async def test_json_non_objet_rendu_tel_quel(self):
        self.assertEqual(await clip.read_json(FakeRequest([b"[1, 2]"]), 100), [1, 2])


class RouteBase(unittest.TestCase):
    """App nue avec le routeur clip ; intake, jeton et page sont remplaces."""

    def setUp(self):
        super().setUp()
        dossier = tempfile.TemporaryDirectory()
        self.addCleanup(dossier.cleanup)
        self.page = Path(dossier.name) / "clip.html"
        self.page.write_text(PAGE_TEXT, encoding="utf-8")
        self._patch(mock.patch.object(clip, "PAGE", self.page))
        self._patch(mock.patch.object(config, "get",
                                      side_effect=lambda key, default="": default))
        self._patch(mock.patch.object(config, "clip_token", return_value=TOKEN))
        self._patch(mock.patch.object(config, "MAX_CLIP_BYTES", 20 * 1024 * 1024))
        self.from_page = mock.AsyncMock(return_value=dict(DOC))
        self.from_url = mock.AsyncMock(return_value=dict(DOC))
        fake_intake.from_page = self.from_page
        fake_intake.from_url = self.from_url
        app = FastAPI()
        app.include_router(clip.router)
        self.client = TestClient(app)

    def _patch(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def post(self, payload=None, raw=None, headers=None):
        if raw is None:
            raw = json.dumps(VALID_BODY if payload is None else payload).encode("utf-8")
        return self.client.post("/clip", content=raw,
                                headers=GOOD_HEADERS if headers is None else headers)


class GetClipTests(RouteBase):
    def test_contenu_type_et_en_tetes(self):
        response = self.client.get("/clip")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.text, PAGE_TEXT)
        self.assertEqual(response.headers["content-type"], "text/html; charset=utf-8")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")

    def test_fichier_relu_a_chaque_requete(self):
        self.client.get("/clip")
        self.page.write_text("<p>version 2</p>", encoding="utf-8")
        self.assertEqual(self.client.get("/clip").text, "<p>version 2</p>")

    def test_fichier_absent_500(self):
        with mock.patch.object(clip, "PAGE", Path(self.page.parent) / "absent.html"):
            response = self.client.get("/clip")
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json(), {"error": "page du bouton absente"})

    def test_get_sans_controle_d_hote_ni_de_jeton(self):
        client = TestClient(self.client.app, base_url="http://evil.example.com")
        response = client.get("/clip")
        self.assertEqual(response.status_code, 200)


class PostClipTests(RouteBase):
    # Controles d'en-tetes

    def test_hote_etranger_403(self):
        client = TestClient(self.client.app, base_url="http://evil.example.com")
        response = client.post("/clip", content=json.dumps(VALID_BODY).encode(),
                               headers=GOOD_HEADERS)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"error": "hote refuse : evil.example.com"})
        self.from_page.assert_not_awaited()

    def test_origine_differente_403(self):
        response = self.post(headers=dict(GOOD_HEADERS, Origin="http://evil.example.com"))
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(),
                         {"error": "origine refusee : http://evil.example.com"})
        self.from_page.assert_not_awaited()

    def test_origine_egale_acceptee(self):
        response = self.post(headers=dict(GOOD_HEADERS, Origin="http://testserver"))
        self.assertEqual(response.status_code, 200)

    def test_origine_extension_chrome_acceptee(self):
        response = self.post(headers=dict(
            GOOD_HEADERS, Origin="chrome-extension://lngadighglbnfeimgmllacnbppoodlnc"))
        self.assertEqual(response.status_code, 200)

    def test_mauvais_content_type_415(self):
        response = self.post(headers=dict(GOOD_HEADERS, **{"Content-Type": "text/plain"}))
        self.assertEqual(response.status_code, 415)
        self.assertEqual(response.json(),
                         {"error": "Content-Type application/json attendu"})

    def test_jeton_absent_cote_box_503(self):
        with mock.patch.object(config, "clip_token", return_value=None):
            response = self.post()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"error": "Bouton non initialisé : ouvrir la page "
                                                    "d'administration de la box."})
        self.from_page.assert_not_awaited()

    def test_jeton_faux_401(self):
        response = self.post(headers=dict(GOOD_HEADERS, **{"X-Clip-Token": "faux"}))
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json(), {"error": "Bouton non reconnu : le réinstaller "
                                                    "depuis la page d'administration de la box."})
        self.from_page.assert_not_awaited()

    def test_en_tete_de_jeton_absent_401(self):
        response = self.post(headers={"Content-Type": "application/json"})
        self.assertEqual(response.status_code, 401)
        self.assertIn("Bouton non reconnu", response.json()["error"])

    def test_ordre_hote_avant_jeton(self):
        client = TestClient(self.client.app, base_url="http://evil.example.com")
        response = client.post("/clip", content=json.dumps(VALID_BODY).encode(),
                               headers={"Content-Type": "application/json",
                                        "X-Clip-Token": "faux"})
        self.assertEqual(response.status_code, 403)

    def test_ordre_content_type_avant_jeton(self):
        with mock.patch.object(config, "clip_token", return_value=None):
            response = self.post(headers={"Content-Type": "text/plain"})
        self.assertEqual(response.status_code, 415)

    # Corps

    def test_corps_trop_gros_par_content_length_413(self):
        with mock.patch.object(config, "MAX_CLIP_BYTES", 50):
            response = self.post(payload={"url": "https://exemple.test/a",
                                          "html": "x" * 500})
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.json(), {"error": "page trop volumineuse"})
        self.from_page.assert_not_awaited()
        self.from_url.assert_not_awaited()

    def test_corps_trop_gros_sans_content_length_fiable_413(self):
        morceaux = (b"x" * 60 for _ in range(5))
        with mock.patch.object(config, "MAX_CLIP_BYTES", 100):
            response = self.client.post("/clip", content=morceaux, headers=GOOD_HEADERS)
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.json(), {"error": "page trop volumineuse"})
        self.from_page.assert_not_awaited()

    def test_json_illisible_400(self):
        response = self.post(raw=b"{pas du json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"error": "corps JSON illisible"})

    def test_json_non_objet_400(self):
        for raw in (b"[]", b'"texte"', b"5", b"null"):
            with self.subTest(raw=raw):
                response = self.post(raw=raw)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), {"error": "objet JSON attendu"})
        self.from_page.assert_not_awaited()

    def test_adresse_invalide_400(self):
        for payload in ({"url": "ftp://exemple.test/a"}, {"url": "https://a b.test/"},
                        {"html": "<p>x</p>"}, {"url": 12}):
            with self.subTest(payload=payload):
                response = self.post(payload=payload)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), {"error": "Adresse de page invalide."})
        self.from_page.assert_not_awaited()
        self.from_url.assert_not_awaited()

    # Mode page

    def test_mode_page_arguments_exacts_et_reponse(self):
        response = self.post()
        self.assertEqual(response.status_code, 200)
        self.from_page.assert_awaited_once_with("https://exemple.test/article",
                                                "<p>bonjour</p>", "Un titre",
                                                config.DEFAULT_SPACE)
        self.from_url.assert_not_awaited()
        self.assertEqual(response.json(), {"id": "d-456", "status": "queued",
                                           "duplicate": False, "title": "Une page",
                                           "mode": "page"})

    def test_html_passe_sans_modification(self):
        html = "  <p>espaces</p>\n"
        self.post(payload={"url": "https://exemple.test/a", "html": html})
        self.from_page.assert_awaited_once_with("https://exemple.test/a", html, None,
                                                config.DEFAULT_SPACE)

    # Mode video

    def test_video_youtube_adresse_seule_sans_html_ni_titre_d_onglet(self):
        adresse = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
        for extra in ({"html": "<p>page</p>"}, {}):
            with self.subTest(extra=extra):
                self.from_url.reset_mock()
                self.from_page.reset_mock()
                payload = dict({"url": adresse, "title": "(3) Clip - YouTube"}, **extra)
                response = self.post(payload=payload)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["mode"], "video")
                self.from_url.assert_awaited_once_with(adresse, None,
                                                       config.DEFAULT_SPACE)
                self.from_page.assert_not_awaited()

    # Mode url

    def test_mode_url_si_html_absent_vide_ou_non_chaine(self):
        for extra in ({}, {"html": ""}, {"html": "   "}, {"html": 5}, {"html": None}):
            with self.subTest(extra=extra):
                self.from_url.reset_mock()
                self.from_page.reset_mock()
                payload = dict({"url": "https://exemple.test/a", "title": "T"}, **extra)
                response = self.post(payload=payload)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["mode"], "url")
                self.from_url.assert_awaited_once_with("https://exemple.test/a", "T",
                                                       config.DEFAULT_SPACE)
                self.from_page.assert_not_awaited()

    # Titre

    def test_titre_nettoye(self):
        self.post(payload={"url": "https://exemple.test/a",
                           "title": "  Un   titre\n\tlong  "})
        self.from_page.assert_not_awaited()
        self.assertEqual(self.from_url.await_args.args[1], "Un titre long")

    def test_titre_coupe_a_300(self):
        self.post(payload={"url": "https://exemple.test/a", "title": "a" * 400})
        titre = self.from_url.await_args.args[1]
        self.assertEqual(len(titre), 300)
        self.assertEqual(titre, "a" * 300)

    def test_titre_vide_ou_non_chaine_devient_none(self):
        for titre in ("   ", "", 42, None, ["titre"]):
            with self.subTest(titre=titre):
                self.from_url.reset_mock()
                self.post(payload={"url": "https://exemple.test/a", "title": titre})
                self.assertIsNone(self.from_url.await_args.args[1])

    # Doublon et erreurs

    def test_doublon_renvoye(self):
        self.from_page.return_value = dict(DOC, duplicate=True, status="done")
        response = self.post()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["duplicate"])
        self.assertEqual(response.json()["status"], "done")

    def test_http_exception_d_intake(self):
        self.from_url.side_effect = HTTPException(status_code=422, detail="URL refusee")
        response = self.post(payload={"url": "https://exemple.test/a"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json(), {"error": "URL refusee"})

    def test_exception_inattendue_500(self):
        self.from_page.side_effect = RuntimeError("base absente")
        with self.assertLogs("gateway.clip", level="ERROR"):
            response = self.post()
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json(), {"error": "Erreur interne de la box."})


if __name__ == "__main__":
    unittest.main()
