"""Contrôles statiques de la page des documents (gateway/static/index.html).

La page est servie avec une politique à nonce : ces tests vérifient ce qui
ne peut pas casser sans que la CSP ou le rendu ne cassent aussi. Aucun
navigateur, aucune base, aucun réseau.
"""
import re
import unittest
from pathlib import Path

PAGE = Path(__file__).resolve().parent.parent / "static" / "index.html"


def _tags(html: str) -> list[str]:
    """Balises ouvrantes, sans le contenu des blocs script et style."""
    cleaned = re.sub(r"<script\b.*?</script>", "", html, flags=re.S)
    cleaned = re.sub(r"<style\b.*?</style>", "", cleaned, flags=re.S)
    return re.findall(r"<[a-zA-Z][^>]*>", cleaned)


class HomePageStaticTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.html = PAGE.read_text(encoding="utf-8")

    def test_un_seul_style_et_un_seul_script_avec_nonce(self):
        self.assertEqual(self.html.count('<style nonce="__NONCE__">'), 1)
        self.assertEqual(self.html.count('<script nonce="__NONCE__">'), 1)
        self.assertEqual(len(re.findall(r"<style\b", self.html)), 1)
        self.assertEqual(len(re.findall(r"<script\b", self.html)), 1)

    def test_aucun_gestionnaire_en_attribut(self):
        for tag in _tags(self.html):
            self.assertIsNone(re.search(r"\son[a-z]+\s*=", tag), tag)

    def test_aucun_attribut_style(self):
        self.assertIsNone(re.search(r"\bstyle\s*=", self.html))

    def test_aucune_insertion_de_html_brut(self):
        for mot in ("innerHTML", "outerHTML", "insertAdjacentHTML",
                    "document.write", "eval(", "setAttribute('style'",
                    'setAttribute("style"'):
            self.assertNotIn(mot, self.html, mot)

    def test_aucune_ressource_externe(self):
        for motif in ('src="http', "src='http", 'href="http', "href='http",
                      'src="//', "url(http", "@import"):
            self.assertNotIn(motif, self.html, motif)

    def test_pas_de_tiret_cadratin_ni_demi_cadratin(self):
        self.assertNotIn("—", self.html)
        self.assertNotIn("–", self.html)

    def test_pas_d_emoji(self):
        for c in self.html:
            cp = ord(c)
            self.assertFalse(0x1F000 <= cp <= 0x1FAFF, hex(cp))
            self.assertFalse(0x2600 <= cp <= 0x27BF, hex(cp))

    def test_marqueurs_du_serveur_presents(self):
        self.assertGreaterEqual(self.html.count("__ACCEPT__"), 2)
        self.assertIn("__MAX_MB__", self.html)
        self.assertIn('accept="__ACCEPT__"', self.html)

    def test_routes_et_jeton(self):
        self.assertIn("X-Admin-Token", self.html)
        self.assertIn("/documents", self.html)
        self.assertIn("/inbox", self.html)
        self.assertIn("brain-token", self.html)

    def test_francais_et_lien_sur(self):
        self.assertIn('lang="fr"', self.html)
        self.assertIn("<title>Mémoire : documents</title>", self.html)
        self.assertIn("noopener", self.html)
        self.assertIn("noreferrer", self.html)

    def test_pas_de_dependance_hors_page(self):
        self.assertNotIn("<link", self.html)
        self.assertNotIn("<img", self.html)

    def test_identifiants_de_la_recherche_et_du_lecteur(self):
        for ident in ('id="q"', 'id="find"', 'id="results"', 'id="reader"', 'id="reader-body"'):
            self.assertIn(ident, self.html)

    def test_un_seul_dialogue(self):
        self.assertEqual(self.html.count("<dialog"), 1)

    def test_routes_de_lecture_presentes(self):
        self.assertIn("/search?q=", self.html)
        self.assertIn("/note?path=", self.html)

    def test_lignes_wiki(self):
        self.assertIn("knowledge/index.md", self.html)
        self.assertIn("Compilé", self.html)
        self.assertIn("doc.kind === 'wiki'", self.html)

    def test_pas_de_formulaire(self):
        self.assertNotIn("<form", self.html)

    def test_barre_d_actions_entre_message_et_corps(self):
        self.assertEqual(self.html.count('id="reader-acts"'), 1)
        self.assertIn('class="racts" hidden', self.html)
        msg = self.html.index('id="reader-msg"')
        acts = self.html.index('id="reader-acts"')
        body = self.html.index('id="reader-body"')
        self.assertLess(msg, acts)
        self.assertLess(acts, body)

    def test_libelles_de_la_barre_de_la_fiche(self):
        for libelle in ("'Modifier'", "'Retirer'", "'Enregistrer'", "'Annuler'",
                        "'Retirer cette fiche du wiki ?'"):
            self.assertIn(libelle, self.html, libelle)

    def test_fiche_reconnue_par_son_chemin(self):
        self.assertIn(r"/^knowledge\/concepts\/[^/]+\.md$/", self.html)

    def test_zone_de_modification(self):
        self.assertIn("'reader-edit'", self.html)
        self.assertIn("'Texte de la fiche'", self.html)

    def test_appels_put_et_delete_sur_note(self):
        self.assertIn("call('PUT', '/note', {path: note.path, text: area.value, version: note.version})",
                      self.html)
        self.assertIn("call('DELETE', '/note?path=' + encodeURIComponent(note.path))", self.html)

    def test_lien_vers_le_lecteur_de_cd_cache_par_defaut(self):
        self.assertIn('<a id="cd" class="key" href="/cd" hidden>', self.html)
        self.assertIn('<span class="lbl">Lecteur de CD</span></a>', self.html)
        self.assertIn("fetch('/cd', {redirect: 'manual'})", self.html)
        self.assertIn("el.cd.hidden = r.type !== 'opaqueredirect';", self.html)

    def test_lien_vers_les_actualites_cache_si_eteintes(self):
        self.assertIn('<a id="actu" class="key" href="/wiki#/actu" hidden>', self.html)
        self.assertIn('<span class="lbl">Actu</span></a>', self.html)
        self.assertIn("el.actu.hidden = !d.enabled;", self.html)

    def test_lien_permanent_vers_le_wiki(self):
        self.assertIn('<a id="wiki" class="key" href="/wiki">', self.html)
        self.assertIn('<span class="lbl">Wiki</span></a>', self.html)
        self.assertIn("const WIKI_INDEX = 'knowledge/index.md';", self.html)
        self.assertIn("Le wiki est encore vide", self.html)
        self.assertIn("res.status === 404 && path === WIKI_INDEX", self.html)

    def test_messages_de_la_fiche(self):
        for msg in ("Fiche enregistrée.", "Fiche retirée du wiki.",
                    "Enregistrer ou annuler la modification avant de fermer.",
                    "'msg dim'", "'msg ko'"):
            self.assertIn(msg, self.html, msg)


    def test_facade_etat_et_touches(self):
        # La fenêtre d'état lit /health (public) ; les quatre touches d'ajout sont visibles.
        self.assertIn("call('GET', '/health')", self.html)
        for ident in ('id="state-title"', 'id="k-file"', 'id="k-photo"', 'id="k-url"', 'id="k-text"',
                      'id="c-done"', 'id="c-run"', 'id="c-fail"'):
            self.assertIn(ident, self.html, ident)
        for libelle in ('Fichier', 'Photo', 'Page web', 'Texte', 'Tout va bien'):
            self.assertIn(libelle, self.html, libelle)

    def test_photo_en_formats_acceptes(self):
        # Un iPhone convertit en JPEG quand le HEIC n'est pas demandé.
        self.assertIn('accept="image/jpeg,image/png,image/webp"', self.html)

    def test_theme_clair_et_sombre(self):
        self.assertIn("prefers-color-scheme: light", self.html)
        self.assertIn("prefers-reduced-motion: reduce", self.html)


if __name__ == "__main__":
    unittest.main()
