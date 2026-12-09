"""Tests de gateway/wikisite.py et de static/wiki.html : le wiki en site web.

Aucune base ni reseau : la page est rendue en memoire, le .env est remplace.
"""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path
from unittest import mock

GATEWAY_DIR = Path(__file__).resolve().parent.parent
if str(GATEWAY_DIR) not in sys.path:
    sys.path.insert(0, str(GATEWAY_DIR))

import config  # noqa: E402
import wikisite  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

PAGE = GATEWAY_DIR / "static" / "wiki.html"


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(wikisite.router)
    return TestClient(app)


class ThemeTests(unittest.TestCase):
    def test_theme_par_defaut_box(self):
        with mock.patch.object(config, "get", lambda k, d="": d):
            self.assertEqual(wikisite.theme(), "box")

    def test_theme_tetraox(self):
        with mock.patch.object(config, "get", lambda k, d="": " Tetraox " if k == "WIKI_THEME" else d):
            self.assertEqual(wikisite.theme(), "tetraox")

    def test_theme_coeos(self):
        with mock.patch.object(config, "get", lambda k, d="": "coeos" if k == "WIKI_THEME" else d):
            self.assertEqual(wikisite.theme(), "coeos")

    def test_theme_inconnu_revient_a_la_box(self):
        with mock.patch.object(config, "get", lambda k, d="": "<script>" if k == "WIKI_THEME" else d):
            self.assertEqual(wikisite.theme(), "box")


class RouteTests(unittest.TestCase):
    def test_page_rendue_avec_nonce_theme_et_politique(self):
        with mock.patch.object(config, "get", lambda k, d="": "tetraox" if k == "WIKI_THEME" else d):
            reponse = _client().get("/wiki")
        self.assertEqual(reponse.status_code, 200)
        corps = reponse.text
        self.assertNotIn("__NONCE__", corps)
        self.assertNotIn("__THEME__", corps)
        self.assertIn('data-theme="tetraox"', corps)
        politique = reponse.headers["content-security-policy"]
        nonce = re.search(r"'nonce-([^']+)'", politique).group(1)
        self.assertEqual(corps.count('nonce="%s"' % nonce), 2)
        self.assertIn("font-src 'self'", politique)
        self.assertEqual(reponse.headers["cache-control"], "no-store")

    def test_polices_et_logo_servis(self):
        client = _client()
        for nom, media in wikisite.ASSET_TYPES.items():
            reponse = client.get("/wiki/assets/" + nom)
            self.assertEqual(reponse.status_code, 200, nom)
            self.assertEqual(reponse.headers["content-type"], media, nom)

    def test_fichier_hors_liste_refuse(self):
        client = _client()
        for nom in ("wiki.html", "..%2Fwiki.html", "index.html", "inconnu.woff2"):
            self.assertEqual(client.get("/wiki/assets/" + nom).status_code, 404, nom)


class PageStaticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = PAGE.read_text(encoding="utf-8")

    def test_un_seul_style_et_un_seul_script_avec_nonce(self):
        self.assertEqual(len(re.findall(r"<style\b", self.html)), 1)
        self.assertEqual(len(re.findall(r"<script\b", self.html)), 1)
        self.assertIn('<style nonce="__NONCE__">', self.html)
        self.assertIn('<script nonce="__NONCE__">', self.html)
        self.assertIn('data-theme="__THEME__"', self.html)

    def test_aucune_insertion_de_html_brut_ni_attribut_style(self):
        for mot in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(",
                    "setAttribute('style'"):
            self.assertNotIn(mot, self.html, mot)
        self.assertIsNone(re.search(r"\sstyle\s*=", self.html))

    def test_aucune_ressource_externe(self):
        for motif in ('src="http', 'href="http', "url(http", "@import", "<link"):
            self.assertNotIn(motif, self.html, motif)

    def test_ressources_de_la_box_seulement(self):
        for nom in re.findall(r"/wiki/assets/([\w.-]+)", self.html):
            self.assertIn(nom, wikisite.ASSET_TYPES, nom)

    def test_rubrique_actu_mene_au_reglage_des_sources(self):
        self.assertIn("':8080/#actualites'", self.html)
        self.assertIn("text: 'Régler les sources'", self.html)

    def test_routes_de_lecture(self):
        self.assertIn("'/note?path='", self.html)
        self.assertIn("'/search?q='", self.html)
        self.assertIn("knowledge/index.md", self.html)
        self.assertIn("brain-token", self.html)
        self.assertIn("X-Admin-Token", self.html)

    def test_pas_de_tiret_cadratin_ni_d_emoji(self):
        self.assertNotIn("—", self.html)
        self.assertNotIn("–", self.html)
        for c in self.html:
            self.assertFalse(0x1F000 <= ord(c) <= 0x1FAFF or 0x2600 <= ord(c) <= 0x27BF, hex(ord(c)))


if __name__ == "__main__":
    unittest.main()
