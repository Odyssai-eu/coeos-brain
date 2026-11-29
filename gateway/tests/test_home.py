"""Tests de gateway/home.py : rendu de la page, politique de contenu, GET /.

Aucune base ni reseau. PAGE est remplace par un fichier temporaire : le vrai
static/index.html n'est jamais lu.
"""
from __future__ import annotations

import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

GATEWAY_DIR = Path(__file__).resolve().parent.parent
if str(GATEWAY_DIR) not in sys.path:
    sys.path.insert(0, str(GATEWAY_DIR))

import config  # noqa: E402
import home  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

PAGE_MODELE = (
    "<style nonce=\"__NONCE__\">a{}</style>\n"
    "<script nonce=\"__NONCE__\">const A = \"__ACCEPT__\"; const M = __MAX_MB__;</script>\n"
    "<input accept=\"__ACCEPT__\"><p>__MAX_MB__ Mo</p>\n"
)


class RenderTests(unittest.TestCase):
    def test_trois_marqueurs_remplaces_partout(self):
        with mock.patch.object(config, "MAX_UPLOAD_BYTES", 200 * 1024 * 1024), \
                mock.patch.object(config, "ALLOWED_SUFFIXES", {".pdf", ".md"}):
            rendu = home.render(PAGE_MODELE, "NONCE-1")
        self.assertNotIn("__NONCE__", rendu)
        self.assertNotIn("__ACCEPT__", rendu)
        self.assertNotIn("__MAX_MB__", rendu)
        self.assertEqual(rendu.count('nonce="NONCE-1"'), 2)
        self.assertIn('accept=".md,.pdf"', rendu)
        self.assertIn("const M = 200;", rendu)
        self.assertIn("<p>200 Mo</p>", rendu)

    def test_suffixes_tries_et_joints_par_virgules(self):
        with mock.patch.object(config, "ALLOWED_SUFFIXES",
                               {".txt", ".docx", ".jpg", ".htm"}):
            rendu = home.render("__ACCEPT__", "n")
        self.assertEqual(rendu, ".docx,.htm,.jpg,.txt")

    def test_suffixes_reels_dans_l_ordre_trie(self):
        rendu = home.render("__ACCEPT__", "n")
        self.assertEqual(rendu.split(","), sorted(config.ALLOWED_SUFFIXES))

    def test_page_sans_marqueur_inchangee(self):
        self.assertEqual(home.render("<p>rien</p>", "n"), "<p>rien</p>")

    def test_nonce_ne_remplace_pas_dans_la_valeur_d_un_autre_marqueur(self):
        # Une seule passe : le nonce n'est jamais re-analysé pour y chercher un marqueur.
        rendu = home.render("__NONCE__ __ACCEPT__", "__MAX_MB__")
        self.assertTrue(rendu.startswith("__MAX_MB__ "))


class CspTests(unittest.TestCase):
    def test_nonce_present_deux_fois(self):
        politique = home.csp("abc123")
        self.assertEqual(politique.count("'nonce-abc123'"), 2)

    def test_directives(self):
        politique = home.csp("abc123")
        for directive in ("default-src 'none'",
                          "script-src 'nonce-abc123'",
                          "style-src 'nonce-abc123'",
                          "connect-src 'self'",
                          "img-src 'self' data:",
                          "base-uri 'none'",
                          "form-action 'none'",
                          "frame-ancestors 'none'"):
            with self.subTest(directive=directive):
                self.assertIn(directive, politique)


class GetHomeTests(unittest.TestCase):
    def setUp(self):
        self.dossier = tempfile.TemporaryDirectory()
        self.addCleanup(self.dossier.cleanup)
        self.page = Path(self.dossier.name) / "index.html"
        self.page.write_text(PAGE_MODELE, encoding="utf-8")
        patcher = mock.patch.object(home, "PAGE", self.page)
        patcher.start()
        self.addCleanup(patcher.stop)
        app = FastAPI()
        app.include_router(home.router)
        self.client = TestClient(app)

    def _nonce_de_la_page(self, corps: str) -> str:
        trouve = re.search(r'nonce="([^"]+)"', corps)
        self.assertIsNotNone(trouve)
        return trouve.group(1)

    def test_page_servie_avec_en_tetes(self):
        reponse = self.client.get("/")
        self.assertEqual(reponse.status_code, 200)
        self.assertEqual(reponse.headers["content-type"], "text/html; charset=utf-8")
        self.assertEqual(reponse.headers["cache-control"], "no-store")
        self.assertEqual(reponse.headers["referrer-policy"], "no-referrer")
        self.assertEqual(reponse.headers["x-content-type-options"], "nosniff")
        self.assertIn("content-security-policy", reponse.headers)

    def test_nonce_de_l_en_tete_est_celui_de_la_page(self):
        reponse = self.client.get("/")
        nonce = self._nonce_de_la_page(reponse.text)
        self.assertIn(f"'nonce-{nonce}'", reponse.headers["content-security-policy"])
        self.assertEqual(reponse.headers["content-security-policy"], home.csp(nonce))
        self.assertNotIn("__NONCE__", reponse.text)

    def test_deux_requetes_deux_nonces(self):
        premier = self._nonce_de_la_page(self.client.get("/").text)
        second = self._nonce_de_la_page(self.client.get("/").text)
        self.assertNotEqual(premier, second)

    def test_page_absente_500_json(self):
        absente = Path(self.dossier.name) / "absente.html"
        with mock.patch.object(home, "PAGE", absente):
            reponse = self.client.get("/")
        self.assertEqual(reponse.status_code, 500)
        self.assertEqual(reponse.json(), {"error": "page des documents absente"})


if __name__ == "__main__":
    unittest.main()
