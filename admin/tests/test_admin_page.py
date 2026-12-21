"""Contrôles statiques de la page d'administration (admin/static/index.html).

Aucun navigateur : ce qui ne peut pas casser sans que la page ne casse aussi.
"""
import re
import unittest
from pathlib import Path

PAGE = Path(__file__).resolve().parent.parent / "static" / "index.html"


class AdminPageStaticTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.html = PAGE.read_text(encoding="utf-8")

    def test_aucune_insertion_de_html_brut(self):
        for mot in ("innerHTML", "insertAdjacentHTML", "document.write", "eval("):
            self.assertNotIn(mot, self.html, mot)

    def test_aucun_gestionnaire_en_attribut(self):
        sans_script = re.sub(r"<script\b.*?</script>", "", self.html, flags=re.S)
        self.assertIsNone(re.search(r"<[^>]+\son[a-z]+\s*=", sans_script))

    def test_aucune_fenetre_du_navigateur(self):
        # Les confirmations se font dans la page ; seul le favori « Mémoriser » garde son alerte.
        script = re.search(r"<script>(.*)</script>", self.html, flags=re.S).group(1)
        script = re.sub(r"function pinCode\(.*?\n}\n", "", script, flags=re.S)
        for mot in ("prompt(", "confirm(", "alert("):
            self.assertNotIn(mot, script, mot)

    def test_routes_utilisees(self):
        for route in ("'/status'", "'/update'", "'/update/check'", "'/update/apply'",
                      "'/wifi/status'", "'/wifi/scan'", "'/wifi/connect'", "'/wifi/disconnect'",
                      "'/wifi/connections/'", "'/hotspot'", "'/config'", "'/providers/'",
                      "'/pin'", "'/pin/reset'", "'/services/'", "/api/ping", "'/actu'"):
            self.assertIn(route, self.html, route)

    def test_actualites_site_ou_flux_et_ancre(self):
        self.assertIn("Sites à suivre, une adresse par ligne", self.html)
        self.assertIn("la box cherche son flux RSS", self.html)
        self.assertIn("actualites: ['modeles', 'actuplate']", self.html)

    def test_six_rubriques(self):
        for tab in ("etat", "wifi", "maj", "modeles", "liens", "avance"):
            self.assertIn('data-tab="%s"' % tab, self.html)
            self.assertIn('id="%s" role="tabpanel"' % tab, self.html)

    def test_reindexation_confirmee(self):
        self.assertIn("body.confirm_reindex = true", self.html)

    def test_pas_de_tiret_cadratin(self):
        self.assertNotIn("—", self.html)
        self.assertNotIn("–", self.html)

    def test_theme_clair_et_sombre(self):
        self.assertIn("prefers-color-scheme: light", self.html)


if __name__ == "__main__":
    unittest.main()
