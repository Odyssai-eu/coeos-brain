"""Tests de wiki.py : compilation du journal vers le wiki.

Vault temporaire (config.VAULT_DIR), faux module db dans sys.modules, modele factice
(liste de reponses rendues dans l ordre). Aucun reseau, aucun appel a sessions.
"""
from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

GATEWAY_DIR = Path(__file__).resolve().parent.parent
if str(GATEWAY_DIR) not in sys.path:
    sys.path.insert(0, str(GATEWAY_DIR))

import config  # noqa: E402
import memory  # noqa: E402
import wiki  # noqa: E402

DAY = "2026-11-28"
NAME = f"{DAY}.md"
SOURCE = f"daily/{NAME}"
EXISTING = "concepts/existant.md"

LOG = (
    "# Daily Log: 2026-11-28\n\n## Sessions\n\n"
    "### 09:00 Sauvegarde\n\nDecision : la sauvegarde part chaque nuit a 3h vers le NAS.\n\n"
    "### 10:00 Autre\n\nPoint ouvert : reste a verifier la rotation.\n"
)


def article_text(title: str = "Sauvegarde nocturne", source: str = SOURCE) -> str:
    """Un article valide, tel que le modele le renvoie (sans les balises)."""
    return (
        "---\n"
        f'title: "{title}"\n'
        "aliases: [sauvegarde]\n"
        "tags: [maintenance]\n"
        "sources:\n"
        f'  - "{source}"\n'
        "created: 2026-11-28\n"
        "updated: 2026-11-28\n"
        "---\n\n"
        f"# {title}\n\n"
        "La sauvegarde part chaque nuit a 3h vers le NAS de la maison, par un script unique.\n\n"
        "## Key Points\n\n- Sauvegarde nocturne a 3h vers le NAS.\n- Rotation sur trente jours.\n\n"
        "## Sources\n\n- [[daily/2026-11-28.md]] - decision du jour\n"
    )


def block(path: str, text: str) -> str:
    return f'<article path="{path}">\n{text.rstrip()}\n</article>'


def addition(path: str, section: str, text: str) -> str:
    return f'<addition path="{path}" section="{section}">\n{text}\n</addition>'


class FakeAsk:
    """Modele factice : rend les reponses dans l ordre et enregistre les appels."""

    def __init__(self, *answers: str):
        self.answers = list(answers)
        self.calls: list[tuple[str, str, int]] = []

    def __call__(self, system: str, prompt: str, max_tokens: int) -> str:
        self.calls.append((system, prompt, max_tokens))
        if not self.answers:
            raise AssertionError("le modele a ete appele plus de fois que prevu")
        return self.answers.pop(0)


def _fake_db(compiled=()):
    module = types.ModuleType("db")
    module.wiki_entries = mock.Mock(return_value=set(compiled))
    module.enqueue = mock.Mock(return_value=({}, True))
    module.finish_wiki = mock.Mock()
    return module


class VaultCase(unittest.TestCase):
    """Vault temporaire, faux db installe le temps du test."""

    def setUp(self):
        base = tempfile.TemporaryDirectory()
        self.addCleanup(base.cleanup)
        self.vault = Path(base.name) / "vault"
        self.vault.mkdir()
        patcher = mock.patch.object(config, "VAULT_DIR", self.vault)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.db = _fake_db()
        dbpatch = mock.patch.dict(sys.modules, {"db": self.db})
        dbpatch.start()
        self.addCleanup(dbpatch.stop)

    def write(self, rel: str, text: str) -> Path:
        path = self.vault / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def daily(self, name: str, text: str) -> None:
        self.write(f"daily/{name}", text)

    def knowledge_files(self) -> list[str]:
        root = self.vault / "knowledge"
        if not root.is_dir():
            return []
        return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


# ---------------------------------------------------------------- entries

class EntriesTests(unittest.TestCase):
    def test_decoupe_et_preambule_ignore(self):
        found = wiki.entries(DAY, "preambule\n\n### A\n\nun\n\n### B\n\ndeux\n")
        self.assertEqual([text for _, text in found], ["### A\n\nun", "### B\n\ndeux"])

    def test_entree_reduite_a_son_titre_ignoree(self):
        found = wiki.entries(DAY, "### Vide\n\n### B\n\ncontenu\n")
        self.assertEqual([text for _, text in found], ["### B\n\ncontenu"])

    def test_empreinte_formule_et_dependante_du_jour(self):
        found = wiki.entries(DAY, "### A\n\nun\n")
        expected = hashlib.sha256(f"{DAY}\n### A\n\nun".encode("utf-8")).hexdigest()
        self.assertEqual(found[0][0], expected)
        other = wiki.entries("2026-11-27", "### A\n\nun\n")
        self.assertNotEqual(other[0][0], found[0][0])

    def test_doublon_non_repete(self):
        found = wiki.entries(DAY, "### A\n\nx\n\n### A\n\nx\n")
        self.assertEqual(len(found), 1)


# ------------------------------------------------------------------- due

class DueTests(VaultCase):
    def test_aujourdhui_et_futur_exclus(self):
        self.daily("2026-11-28.md", LOG)
        self.daily("2026-11-29.md", LOG)
        self.daily("2026-11-30.md", LOG)
        self.assertEqual([d["name"] for d in wiki.due("2026-11-29", set())], ["2026-11-28.md"])

    def test_noms_non_conformes_ignores(self):
        for name in ("notes.md", "2026-11-28.txt", "2026-11-28-bis.md", "2026-11-28.md.bak"):
            self.daily(name, LOG)
        self.assertEqual(wiki.due("2026-11-30", set()), [])

    def test_entrees_deja_compilees_retirees(self):
        self.daily(NAME, LOG)
        first = wiki.entries(DAY, LOG)[0][0]
        second = wiki.entries(DAY, LOG)[1][0]
        found = wiki.due("2026-11-30", {first})
        self.assertEqual(found, [{"day": DAY, "name": NAME, "entries": [second]}])

    def test_jour_entierement_compile_absent(self):
        self.daily(NAME, LOG)
        compiled = {fp for fp, _ in wiki.entries(DAY, LOG)}
        self.assertEqual(wiki.due("2026-11-30", compiled), [])

    def test_dossier_absent(self):
        self.assertEqual(wiki.due("2026-11-30", set()), [])


# -------------------------------------------------------------- enqueue_due

class EnqueueDueTests(VaultCase):
    def setUp(self):
        super().setUp()
        self.daily(NAME, LOG)
        fake_dt = mock.Mock()
        fake_dt.now.return_value.astimezone.return_value.strftime.return_value = "2026-11-30"
        patcher = mock.patch.object(wiki, "datetime", fake_dt)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_arguments_passes_a_db_enqueue(self):
        self.db.enqueue.return_value = ({"id": 1}, True)
        wiki.enqueue_due()
        ids = [fp for fp, _ in wiki.entries(DAY, LOG)]
        sha = hashlib.sha256(("wiki:" + DAY + ":" + ",".join(ids)).encode("utf-8")).hexdigest()
        self.db.enqueue.assert_called_once_with(
            config.DEFAULT_SPACE, "wiki", f"daily/{NAME}", f"Wiki du {DAY}", sha, None,
            {"day": DAY, "entries": ids})

    def test_compte_des_creations_reelles(self):
        self.db.enqueue.side_effect = [({"id": 1}, True), ({"id": 2}, False)]
        self.assertEqual(wiki.enqueue_due(), 1)
        self.db.enqueue.side_effect = [({"id": 1}, False)]
        self.assertEqual(wiki.enqueue_due(), 0)

    def test_rien_a_faire_sans_appel(self):
        self.db.wiki_entries.return_value = {fp for fp, _ in wiki.entries(DAY, LOG)}
        self.assertEqual(wiki.enqueue_due(), 0)
        self.db.enqueue.assert_not_called()


# ----------------------------------------------------------------- batches

class BatchesTests(unittest.TestCase):
    def test_regroupement_sans_depasser_le_budget(self):
        self.assertEqual(wiki.batches(["a" * 5, "b" * 5, "c" * 5], budget=12),
                         ["a" * 5 + "\n\n" + "b" * 5, "c" * 5])

    def test_entree_geante_seule(self):
        giant = "y" * 50
        self.assertEqual(wiki.batches(["x" * 3, giant, "z" * 3], budget=10),
                         ["x" * 3, giant, "z" * 3])

    def test_ordre_garde(self):
        texts = [f"entree {i}" for i in range(5)]
        self.assertEqual(wiki.batches(texts, budget=1000), ["\n\n".join(texts)])

    def test_vide(self):
        self.assertEqual(wiki.batches([]), [])


# ------------------------------------------------------------------ new_path

class NewPathTests(unittest.TestCase):
    def test_normalisation(self):
        cases = {
            "concepts/Numérisation à 300 dpi.md": "concepts/numerisation-a-300-dpi.md",
            "knowledge/concepts/Nommage Fichiers.md": "concepts/nommage-fichiers.md",
            "concepts/Majuscules.md": "concepts/majuscules.md",
            "concepts/sans-extension": "concepts/sans-extension.md",
        }
        for given, expected in cases.items():
            with self.subTest(given=given):
                self.assertEqual(wiki.new_path(given), expected)

    def test_refus(self):
        for given in ("connections/x.md", "x.md", "concepts/a/b.md", "../x", "concepts/", "concepts/.md"):
            with self.subTest(given=given):
                self.assertIsNone(wiki.new_path(given))


# -------------------------------------------------------------- check_article

class CheckArticleTests(unittest.TestCase):
    def test_article_valide(self):
        self.assertIsNone(wiki.check_article(article_text(), SOURCE))

    def test_squelette_rempli_valide(self):
        text = wiki.skeleton(NAME)
        text = text.replace("Name of the topic", "Sauvegarde nocturne")
        text = text.replace("One to three sentences: what it is, as the log states it.",
                            "La sauvegarde part chaque nuit a 3h vers le NAS de la maison, par un "
                            "script unique qui garde trente jours de copies et que personne ne touche.")
        text = text.replace("- One fact, decision, lesson or open point of the log per bullet.",
                            "- Sauvegarde nocturne a 3h vers le NAS de la maison.\n"
                            "- Rotation sur trente jours, decidee au journal du jour.")
        text = text.replace("- [[daily/" + NAME + "]] - what this log brought",
                            "- [[daily/" + NAME + "]] - decision du jour")
        self.assertIsNone(wiki.check_article(text, SOURCE))

    def test_raisons(self):
        good = article_text()
        cases = {
            "frontmatter absent": good.replace("---\n", "", 1),
            "frontmatter incomplet : updated": good.replace("updated: 2026-11-28\n", ""),
            "source absente du frontmatter": good.replace(SOURCE, "daily/2026-01-01.md"),
            "titre absent": good.replace("# Sauvegarde nocturne\n", "", 1),
            "section absente : Sources": good.replace("## Sources", "## Autre"),
            "section inconnue : Details": good.replace("## Sources", "## Details\n\nx\n\n## Sources"),
            "article trop court": ("---\ntitle: \"T\"\nsources:\n  - \"" + SOURCE + "\"\n"
                                   "created: 2026-11-28\nupdated: 2026-11-28\n---\n\n"
                                   "# T\n\n## Key Points\n\n- a\n\n## Sources\n\n- b\n"),
        }
        for expected, text in cases.items():
            with self.subTest(expected=expected):
                self.assertEqual(wiki.check_article(text, SOURCE), expected)


# ---------------------------------------------------- with_source, append

BLOCK = (
    "---\n"
    'title: "Backup rotation"\n'
    "domain: operations\n"
    "sources:\n"
    '  - "daily/2026-01-01.md"\n'
    "created: 2026-01-01\n"
    "updated: 2026-01-01\n"
    "---\n"
    "# Body\n\nSome text that is not frontmatter.\n"
)
DAY_UPDATE = "2026-10-20"


def _front(text: str) -> str:
    return wiki.frontmatter_of(text)


def _body(text: str) -> str:
    return text[wiki.FRONTMATTER.match(text).end():]


class WithSourceTests(unittest.TestCase):
    def test_liste_en_bloc_nouvelle_entree_apres_les_anciennes(self):
        result = wiki.with_source(BLOCK, "daily/2026-10-20.md", DAY_UPDATE)
        self.assertEqual(
            _front(result),
            'title: "Backup rotation"\n'
            "domain: operations\n"
            "sources:\n"
            '  - "daily/2026-01-01.md"\n'
            '  - "daily/2026-10-20.md"\n'
            "created: 2026-01-01\n"
            "updated: 2026-10-20",
        )

    def test_corps_identique(self):
        self.assertEqual(_body(wiki.with_source(BLOCK, "daily/2026-10-20.md", DAY_UPDATE)), _body(BLOCK))

    def test_source_deja_listee_sans_effet(self):
        once = wiki.with_source(BLOCK, "daily/2026-10-20.md", DAY_UPDATE)
        self.assertEqual(wiki.with_source(once, "daily/2026-10-20.md", DAY_UPDATE), once)

    def test_updated_plus_ancien_remis_a_jour(self):
        front = _front(wiki.with_source(BLOCK, "daily/2026-10-20.md", DAY_UPDATE))
        self.assertIn("updated: 2026-10-20", front.split("\n"))

    def test_updated_plus_recent_inchange(self):
        text = BLOCK.replace("updated: 2026-01-01", "updated: 2026-12-01")
        front = _front(wiki.with_source(text, "daily/2026-10-20.md", DAY_UPDATE))
        self.assertIn("updated: 2026-12-01", front.split("\n"))

    def test_updated_absent_ajoute(self):
        text = BLOCK.replace("updated: 2026-01-01\n", "")
        front = _front(wiki.with_source(text, "daily/2026-10-20.md", DAY_UPDATE))
        self.assertIn(f"updated: {DAY_UPDATE}", front.split("\n"))

    def test_sources_en_ligne_devient_bloc(self):
        text = ('---\ntitle: "Backup rotation"\nsources: [daily/2026-01-01.md]\n'
                "created: 2026-01-01\nupdated: 2026-01-01\n---\n# Body\n")
        result = wiki.with_source(text, "daily/2026-10-20.md", DAY_UPDATE)
        front = _front(result)
        self.assertIn('sources:\n  - "daily/2026-01-01.md"\n  - "daily/2026-10-20.md"\n', front)
        self.assertIn("created: 2026-01-01", front)
        self.assertEqual(_body(result), _body(text))

    def test_sources_en_ligne_garde_l_entree_existante(self):
        text = "---\nsources: [daily/2026-01-01.md]\nupdated: 2026-01-01\n---\n# Body\n"
        self.assertIn("daily/2026-01-01.md", _front(wiki.with_source(text, "daily/2026-10-20.md", DAY_UPDATE)))

    def test_sans_cle_sources_ajoute_un_bloc(self):
        text = '---\ntitle: "Backup rotation"\ncreated: 2026-01-01\nupdated: 2026-01-01\n---\n# Body\n'
        result = wiki.with_source(text, "daily/2026-10-20.md", DAY_UPDATE)
        front = _front(result)
        self.assertIn('sources:\n  - "daily/2026-10-20.md"', front)
        self.assertIn('title: "Backup rotation"', front)
        self.assertIn(f"updated: {DAY_UPDATE}", front.split("\n"))

    def test_sans_frontmatter_texte_rendu_tel_quel(self):
        self.assertEqual(wiki.with_source("# Pas de frontmatter\n", "daily/x.md", DAY_UPDATE),
                         "# Pas de frontmatter\n")


DOC = (
    "# Title\n\n"
    "## Key Points\n\n- first point\n- second point\n\n"
    "## Details\n\nFirst paragraph.\n\nSecond paragraph.\n\n"
    "## Sources\n\n- one source\n"
)


def _non_blank(text: str) -> list[str]:
    return [line for line in text.split("\n") if line.strip()]


class AppendToSectionTests(unittest.TestCase):
    def test_puce_apres_puce_sans_ligne_vide(self):
        result = wiki.append_to_section(DOC, "Key Points", "- third point")
        self.assertIn("- second point\n- third point\n\n## Details", result)

    def test_paragraphe_apres_paragraphe_une_seule_ligne_vide(self):
        result = wiki.append_to_section(DOC, "Details", "Third paragraph.")
        self.assertIn("Second paragraph.\n\nThird paragraph.\n\n## Sources", result)
        self.assertNotIn("\n\n\n", result)

    def test_derniere_section(self):
        result = wiki.append_to_section(DOC, "Sources", "- two source")
        self.assertTrue(result.endswith("- one source\n- two source\n"), repr(result[-60:]))

    def test_paragraphe_sur_la_derniere_section_separe(self):
        result = wiki.append_to_section(DOC, "Sources", "Closing note.")
        self.assertTrue(result.endswith("- one source\n\nClosing note.\n"), repr(result[-60:]))

    def test_section_vide(self):
        doc = "# T\n\n## Key Points\n\n## Details\n\nText.\n"
        self.assertEqual(wiki.append_to_section(doc, "Key Points", "- first"),
                         "# T\n\n## Key Points\n\n- first\n\n## Details\n\nText.\n")

    def test_derniere_section_vide(self):
        doc = "# T\n\n## Key Points\n\n- a\n\n## Sources\n"
        result = wiki.append_to_section(doc, "Sources", "- b")
        self.assertTrue(result.endswith("## Sources\n\n- b\n"), repr(result[-40:]))

    def test_section_absente_rend_none(self):
        self.assertIsNone(wiki.append_to_section(DOC, "Summary", "anything"))

    def test_reste_du_texte_inchange_et_dans_l_ordre(self):
        for section, addition_text in [("Key Points", "- third point"),
                                       ("Details", "Third paragraph."),
                                       ("Sources", "- two source")]:
            with self.subTest(section=section):
                result = wiki.append_to_section(DOC, section, addition_text)
                self.assertEqual([l for l in _non_blank(result) if l != addition_text], _non_blank(DOC))


# ------------------------------------------------------- catalogue et index

class CatalogTests(VaultCase):
    def test_vide(self):
        self.assertEqual(wiki.catalog(), [])
        self.assertEqual(wiki.index_for_model([]), "(no article yet)")
        self.assertEqual(wiki.index_markdown([]), wiki.INDEX_HEAD + "Aucun article pour le moment.\n")

    def test_tri_extra_et_ignores(self):
        self.write("knowledge/concepts/b.md", article_text("Beta"))
        self.write("knowledge/concepts/a.md", article_text("alpha"))
        self.write("knowledge/index.md", "# Index\n")
        self.write("knowledge/log.md", "# Log\n")
        self.write("knowledge/concepts/.cache.md", article_text("Cache"))
        cat = wiki.catalog({"concepts/c.md": article_text("Gamma")})
        self.assertEqual([item["path"] for item in cat],
                         ["concepts/a.md", "concepts/b.md", "concepts/c.md"])
        self.assertEqual([item["title"] for item in cat], ["alpha", "Beta", "Gamma"])

    def test_extra_remplace_le_disque(self):
        self.write("knowledge/concepts/a.md", article_text("Ancien"))
        cat = wiki.catalog({"concepts/a.md": article_text("Nouveau")})
        self.assertEqual([item["title"] for item in cat], ["Nouveau"])

    def test_champs_du_catalogue(self):
        self.write("knowledge/concepts/a.md", article_text("Alpha"))
        item = wiki.catalog()[0]
        self.assertEqual(item["path"], "concepts/a.md")
        self.assertEqual(item["updated"], "2026-11-28")
        self.assertTrue(item["summary"].startswith("La sauvegarde part chaque nuit"))

    def test_index_for_model_tronque_le_resume(self):
        cat = [{"path": "concepts/a.md", "title": "A", "summary": "x" * 300, "updated": ""}]
        line = wiki.index_for_model(cat)
        self.assertEqual(line, "- concepts/a.md : A. " + "x" * 200)

    def test_index_markdown_caracteres_speciaux_et_format(self):
        cat = [{"path": "concepts/x.md", "title": "A | B [c]", "summary": "Resume.",
                "updated": "2026-11-28"}]
        self.assertEqual(
            wiki.index_markdown(cat),
            wiki.INDEX_HEAD + ""
            "- [[knowledge/concepts/x|A   B  c ]] : Resume. (mis à jour le 2026-11-28)\n",
        )

    def test_index_markdown_sans_resume_ni_date(self):
        cat = [{"path": "concepts/x.md", "title": "X", "summary": "", "updated": ""}]
        self.assertEqual(wiki.index_markdown(cat), wiki.INDEX_HEAD + "- [[knowledge/concepts/x|X]]\n")

    def test_write_index_ecrit_le_fichier(self):
        self.write("knowledge/concepts/a.md", article_text("Alpha"))
        wiki.write_index()
        text = (self.vault / "knowledge" / "index.md").read_text(encoding="utf-8")
        self.assertIn("- [[knowledge/concepts/a|Alpha]] : La sauvegarde", text)


# ------------------------------------------------------------ sujets du wiki

def _rows(*pairs):
    """Catalogue factice : pairs = (titre, mise a jour)."""
    return [{"path": f"concepts/a{i}.md", "title": title, "summary": "", "updated": updated}
            for i, (title, updated) in enumerate(pairs)]


class SubjectsTests(unittest.TestCase):
    def subjects(self, pairs, max_chars=wiki.SUBJECTS_CHARS):
        with mock.patch.object(wiki, "catalog", return_value=_rows(*pairs)):
            return wiki.subjects(max_chars)

    def test_wiki_vide(self):
        self.assertEqual(self.subjects([]), "")

    def test_titres_vides_ignores(self):
        self.assertEqual(self.subjects([("  \n\t ", "2026-11-01"), ("Alpha", "2026-11-01")]),
                         "Alpha")

    def test_ordre_date_desc_puis_titre(self):
        self.assertEqual(self.subjects([("Beta", "2026-11-01"), ("Alpha", "2026-11-02"),
                                        ("gamma", "2026-11-01")]),
                         "Alpha ; Beta ; gamma")

    def test_sans_date_en_dernier(self):
        self.assertEqual(self.subjects([("Zeta", None), ("Mid", ""), ("Alpha", "2026-11-01")]),
                         "Alpha ; Mid ; Zeta")

    def test_nettoyage_espaces_et_point_virgule(self):
        self.assertEqual(self.subjects([("Sauvegarde\nnocturne\tNAS;\x01 test", "2026-11-01")]),
                         "Sauvegarde nocturne NAS, test")

    def test_titre_tronque_a_80(self):
        self.assertEqual(self.subjects([("a" * 100, "")]), "a" * 80)

    def test_troncature_puis_nouvel_strip(self):
        self.assertEqual(self.subjects([("a" * 79 + " bc", "")]), "a" * 79)

    def test_doublons_replies_selon_fold(self):
        self.assertEqual(self.subjects([("Mémoire", "2026-11-02"), ("memoire", "2026-11-01"),
                                        ("MEMOIRE ", "2026-10-01")]),
                         "Mémoire")

    def test_exactement_la_place(self):
        self.assertEqual(self.subjects([("Alpha", "2026-11-02"), ("Beta", "2026-11-01")],
                                       max_chars=12),
                         "Alpha ; Beta")

    def test_suite_plusieurs_autres(self):
        pairs = [("Alpha", "2026-11-04"), ("Beta", "2026-11-03"),
                 ("Gamma", "2026-11-02"), ("Delta", "2026-11-01")]
        self.assertEqual(self.subjects(pairs, max_chars=12), "Alpha ; Beta ; et 2 autres")

    def test_suite_une_seule_autre(self):
        pairs = [("Alpha", "2026-11-03"), ("Beta", "2026-11-02"), ("Gamma", "2026-11-01")]
        self.assertEqual(self.subjects(pairs, max_chars=12), "Alpha ; Beta ; et 1 autre")

    def test_arret_au_premier_qui_ne_rentre_pas(self):
        pairs = [("Alpha", "2026-11-03"), ("Un titre tres long pour le test", "2026-11-02"),
                 ("Ok", "2026-11-01")]
        self.assertEqual(self.subjects(pairs, max_chars=12), "Alpha ; et 2 autres")

    def test_premier_titre_trop_long_compte_les_fiches(self):
        self.assertEqual(self.subjects([("Alpha", "2026-11-02"), ("Beta", "2026-11-01")],
                                       max_chars=3),
                         "2 fiches")

    def test_premier_titre_trop_long_une_fiche(self):
        self.assertEqual(self.subjects([("Alpha", "")], max_chars=3), "1 fiche")


# ----------------------------------------------------------- lecture reponse

class ParseTests(unittest.TestCase):
    def test_blocs_et_reste(self):
        answer = (block("concepts/a.md", article_text("A")) + "\n"
                  + addition("concepts/b.md", "Key Points", "- nouveau point") + "\nmerci")
        articles, additions, rest = wiki.parse_blocks(answer)
        self.assertEqual(articles[0][0], "concepts/a.md")
        self.assertEqual(additions, [("concepts/b.md", "Key Points", "- nouveau point")])
        self.assertEqual(rest, "merci")

    def test_is_nothing(self):
        self.assertTrue(wiki.is_nothing(" NOTHING\n"))
        self.assertTrue(wiki.is_nothing("`NOTHING`."))
        self.assertFalse(wiki.is_nothing("NOTHING to add here"))


# --------------------------------------------------------------- Draft

class DraftTests(VaultCase):
    def setUp(self):
        super().setUp()
        self.write(f"knowledge/{EXISTING}", article_text("Existant"))
        self.draft = wiki.Draft(NAME)

    def test_create_ok_et_rien_sur_disque_avant_commit(self):
        result = self.draft.create("concepts/nouveau.md", article_text("Nouveau"))
        self.assertEqual(result, "ok")
        self.assertEqual(self.draft.created, ["concepts/nouveau.md"])
        self.assertIn(SOURCE, wiki.frontmatter_of(self.draft.pending["concepts/nouveau.md"]))
        self.assertFalse((self.vault / "knowledge" / "concepts" / "nouveau.md").exists())

    def test_create_existe_sur_disque_benign(self):
        self.assertEqual(self.draft.create(EXISTING, article_text("Existant")), "benign")
        self.assertEqual(self.draft.refused, 0)
        self.assertEqual(self.draft.pending, {})

    def test_create_existe_en_brouillon_benign(self):
        self.draft.create("concepts/nouveau.md", article_text("Nouveau"))
        self.assertEqual(self.draft.create("concepts/nouveau.md", article_text("Nouveau")), "benign")
        self.assertEqual(self.draft.created, ["concepts/nouveau.md"])

    def test_create_refus_de_format(self):
        self.assertEqual(self.draft.create("concepts/mauvais.md", "pas un article"), "refused")
        self.assertEqual(self.draft.refused, 1)
        self.assertEqual(self.draft.create("connections/x.md", article_text("X")), "refused")
        self.assertEqual(self.draft.refused, 2)
        self.assertEqual(self.draft.pending, {})

    def test_add_ok_en_fin_de_section(self):
        result = self.draft.add(EXISTING, "Key Points", "- Une decision nouvelle du jour.")
        self.assertEqual(result, "ok")
        self.assertEqual(self.draft.updated, [EXISTING])
        text = self.draft.pending[EXISTING]
        self.assertIn("- Rotation sur trente jours.\n- Une decision nouvelle du jour.\n", text)
        self.assertIn(f'  - "{SOURCE}"', text)

    def test_add_accepte_prefixe_et_sans_md(self):
        self.assertEqual(self.draft.add("knowledge/concepts/existant", "Key Points",
                                        "- Une decision nouvelle du jour."), "ok")
        self.assertEqual(self.draft.updated, [EXISTING])

    def test_add_article_absent(self):
        self.assertEqual(self.draft.add("concepts/absent.md", "Key Points", "- Un point assez long."), "refused")
        self.assertEqual(self.draft.refused, 1)

    def test_add_chemin_qui_sort_ou_detourne_refuse(self):
        self.write("daily/2026-11-28.md", "# Daily Log\n\n## Key Points\n")
        for path in ("../daily/2026-11-28.md", "concepts/../concepts/existant.md",
                     "/etc/passwd.md", "concepts//existant.md", "index.md"):
            self.assertEqual(self.draft.add(path, "Key Points", "- Un point assez long pour passer."),
                             "refused", path)
        self.assertEqual(self.draft.pending, {})

    def test_add_section_absente(self):
        self.assertEqual(self.draft.add(EXISTING, "Details", "- Un point assez long."), "refused")
        self.assertEqual(self.draft.refused, 1)

    def test_add_deja_present_benign(self):
        result = self.draft.add(EXISTING, "Key Points", "- Sauvegarde nocturne a 3h vers le NAS.")
        self.assertEqual(result, "benign")
        self.assertEqual(self.draft.pending, {})
        self.assertEqual(self.draft.refused, 0)

    def test_add_titre_ou_separateur_refuse(self):
        for text in ("# Titre\n\nUn texte assez long pour passer.",
                     "## Titre\n\nUn texte assez long pour passer.",
                     "Un texte assez long.\n---\nLa suite."):
            with self.subTest(text=text[:10]):
                self.assertEqual(self.draft.add(EXISTING, "Key Points", text), "refused")
        self.assertEqual(self.draft.pending, {})

    def test_add_trop_court_refuse(self):
        self.assertEqual(self.draft.add(EXISTING, "Key Points", "- court"), "refused")

    def test_add_sur_article_cree_ne_le_marque_pas_comme_complete(self):
        self.draft.create("concepts/nouveau.md", article_text("Nouveau"))
        self.assertEqual(self.draft.add("concepts/nouveau.md", "Key Points",
                                        "- Un point ajoute au brouillon."), "ok")
        self.assertEqual(self.draft.updated, [])
        self.assertEqual(self.draft.created, ["concepts/nouveau.md"])

    def test_commit_ecrit_les_fichiers(self):
        self.draft.create("concepts/nouveau.md", article_text("Nouveau"))
        self.draft.add(EXISTING, "Key Points", "- Une decision nouvelle du jour.")
        self.assertFalse((self.vault / "knowledge" / "concepts" / "nouveau.md").exists())
        self.assertNotIn("decision nouvelle", (self.vault / "knowledge" / EXISTING).read_text(encoding="utf-8"))
        self.draft.commit()
        self.assertIn("title: \"Nouveau\"", (self.vault / "knowledge" / "concepts" / "nouveau.md").read_text(encoding="utf-8"))
        self.assertIn("decision nouvelle", (self.vault / "knowledge" / EXISTING).read_text(encoding="utf-8"))


# ------------------------------------------------------------- compile_entries

class CompileTests(VaultCase):
    TEXTS = [wiki.entries(DAY, LOG)[0][1]]

    def test_wiki_vide_un_seul_appel(self):
        ask = FakeAsk(block("concepts/sauvegarde-nocturne.md", article_text()))
        draft = wiki.compile_entries(NAME, self.TEXTS, ask)
        self.assertEqual(draft.created, ["concepts/sauvegarde-nocturne.md"])
        self.assertEqual(len(ask.calls), 1)
        self.assertEqual(ask.calls[0][2], wiki.MAX_ANSWER_TOKENS)

    def test_wiki_non_vide_selection_puis_ecriture(self):
        self.write(f"knowledge/{EXISTING}", article_text("Existant"))
        ask = FakeAsk(EXISTING, addition("concepts/existant.md", "Key Points", "- Une decision nouvelle."))
        draft = wiki.compile_entries(NAME, self.TEXTS, ask)
        self.assertEqual(len(ask.calls), 2)
        self.assertEqual(ask.calls[0][2], wiki.SELECT_TOKENS)
        self.assertIn(f'<existing path="{EXISTING}">', ask.calls[1][1])
        self.assertEqual(draft.updated, [EXISTING])

    def test_nothing_rien_ecrit(self):
        ask = FakeAsk("NOTHING")
        draft = wiki.compile_entries(NAME, self.TEXTS, ask)
        self.assertEqual((draft.created, draft.updated, draft.refused), ([], [], 0))
        self.assertEqual(len(ask.calls), 1)

    def test_sans_bloc_deux_fois_erreur(self):
        ask = FakeAsk("Je ne sais pas.", "Encore du texte.")
        with self.assertRaises(wiki.WikiError) as cm:
            wiki.compile_entries(NAME, self.TEXTS, ask)
        self.assertEqual(str(cm.exception), "wiki : réponse inattendue du modèle")

    def test_sans_bloc_puis_bonne_reponse(self):
        ask = FakeAsk("bavardage", block("concepts/sauvegarde-nocturne.md", article_text()))
        draft = wiki.compile_entries(NAME, self.TEXTS, ask)
        self.assertEqual(draft.created, ["concepts/sauvegarde-nocturne.md"])
        self.assertEqual(len(ask.calls), 2)

    def test_seulement_existe_deja_utilisable_rien_ecrit(self):
        self.write(f"knowledge/{EXISTING}", article_text("Existant"))
        ask = FakeAsk("NONE", block(EXISTING, article_text("Existant")))
        draft = wiki.compile_entries(NAME, self.TEXTS, ask)
        self.assertEqual((draft.created, draft.updated, draft.pending), ([], [], {}))
        self.assertEqual(len(ask.calls), 2)

    def test_bloc_non_ferme_passe_avec_refus_compte(self):
        answer = (block("concepts/sauvegarde-nocturne.md", article_text())
                  + '\n<article path="concepts/ouvert.md">\ntexte sans fin')
        draft = wiki.compile_entries(NAME, self.TEXTS, FakeAsk(answer))
        self.assertEqual(draft.created, ["concepts/sauvegarde-nocturne.md"])
        self.assertEqual(draft.refused, 1)

    def test_deux_tranches_index_de_la_seconde(self):
        long_a = "### 09:00 Grand\n\n" + "a" * 7000
        long_b = "### 10:00 Grand\n\n" + "b" * 7000
        texts = [long_a, long_b]
        self.assertEqual(len(wiki.batches(texts)), 2)
        ask = FakeAsk(
            block("concepts/premier.md", article_text("Premier")),
            "concepts/premier.md",
            addition("concepts/premier.md", "Key Points", "- Un point de la seconde tranche."),
        )
        draft = wiki.compile_entries(NAME, texts, ask)
        self.assertIn("- concepts/premier.md : Premier.", ask.calls[2][1])
        self.assertEqual(draft.created, ["concepts/premier.md"])
        self.assertIn("Un point de la seconde tranche.", draft.pending["concepts/premier.md"])

    def test_depassement_de_la_limite(self):
        clock = iter([0.0])
        with mock.patch.object(wiki.time, "monotonic", side_effect=lambda: next(clock, 10_000.0)):
            ask = FakeAsk()
            with self.assertRaises(wiki.WikiError) as cm:
                wiki.compile_entries(NAME, self.TEXTS, ask)
        self.assertEqual(str(cm.exception), "wiki : compilation trop longue, à relancer")
        self.assertEqual(ask.calls, [])


# ----------------------------------------------------------------- process

class ProcessTests(VaultCase):
    def setUp(self):
        super().setUp()
        self.daily(NAME, LOG)
        self.first = wiki.entries(DAY, LOG)[0][0]
        self.doc = {"id": "doc-1", "kind": "wiki", "meta": {"day": DAY, "entries": [self.first]}}

    def test_ecrit_articles_index_et_finish_wiki(self):
        ask = FakeAsk(block("concepts/sauvegarde-nocturne.md", article_text()))
        with mock.patch.object(wiki, "_ask", ask):
            wiki.process(self.doc)
        self.assertIn("concepts/sauvegarde-nocturne.md", self.knowledge_files())
        self.assertIn("index.md", self.knowledge_files())
        index = (self.vault / "knowledge" / "index.md").read_text(encoding="utf-8")
        self.assertIn("[[knowledge/concepts/sauvegarde-nocturne|Sauvegarde nocturne]]", index)
        self.db.finish_wiki.assert_called_once_with("doc-1", {
            "created": ["knowledge/concepts/sauvegarde-nocturne.md"],
            "updated": [],
            "refused": 0,
        })

    def test_entrees_absentes_fini_sans_modele(self):
        self.doc["meta"]["entries"] = ["0" * 64]
        ask = mock.Mock()
        with mock.patch.object(wiki, "_ask", ask):
            wiki.process(self.doc)
        ask.assert_not_called()
        self.db.finish_wiki.assert_called_once_with("doc-1", {"created": [], "updated": [], "refused": 0})

    def test_journal_absent_erreur(self):
        self.doc["meta"]["day"] = "2026-11-27"
        with self.assertRaises(wiki.WikiError) as cm:
            wiki.process(self.doc)
        self.assertEqual(str(cm.exception), "wiki : journal du 2026-11-27 introuvable")
        self.db.finish_wiki.assert_not_called()

    def test_jour_invalide_erreur(self):
        self.doc["meta"]["day"] = "demain"
        with self.assertRaises(wiki.WikiError) as cm:
            wiki.process(self.doc)
        self.assertEqual(str(cm.exception), "wiki : jour absent de la ligne")

    def test_echec_du_modele_rien_ecrit(self):
        ask = mock.Mock(side_effect=RuntimeError("wiki : HTTP 503"))
        with mock.patch.object(wiki, "_ask", ask):
            with self.assertRaises(RuntimeError):
                wiki.process(self.doc)
        self.assertEqual(self.knowledge_files(), [])
        self.db.finish_wiki.assert_not_called()

    def test_ask_llm_recoit_system_max_tokens_et_label(self):
        sessions = types.ModuleType("sessions")
        sessions.ask_llm = mock.Mock(return_value="NOTHING")
        with mock.patch.dict(sys.modules, {"sessions": sessions}):
            self.assertEqual(wiki._ask("sys", "prompt", 123), "NOTHING")
        sessions.ask_llm.assert_called_once_with("prompt", system="sys", max_tokens=123, label="wiki")


# ----------------------------------------------------- fiches : correction, retrait

FICHE_REL = "knowledge/concepts/sauvegarde.md"
FICHE_TODAY = "2026-11-30"
FRONT = (
    "---\n"
    'title: "Sauvegarde nocturne"\n'
    "aliases: [sauvegarde]\n"
    "tags: [maintenance]\n"
    "sources:\n"
    '  - "daily/2026-11-28.md"\n'
    "created: 2026-11-28\n"
    "updated: 2026-11-28\n"
    "---\n\n"
)
FICHE_TEXT = FRONT + "# Sauvegarde nocturne\n\nAncien texte.\n"


class FichePathTests(VaultCase):
    def setUp(self):
        super().setUp()
        self.write(FICHE_REL, FICHE_TEXT)

    def test_accepte_une_fiche(self):
        self.assertEqual(wiki.fiche_path(FICHE_REL), FICHE_REL)
        self.assertEqual(wiki.fiche_path("  " + FICHE_REL + " "), FICHE_REL)

    def test_refuse_ce_qui_n_est_pas_une_fiche(self):
        self.write("knowledge/index.md", "x")
        self.write("knowledge/log.md", "x")
        self.write("knowledge/concepts/index.md", "x")
        self.write("knowledge/concepts/log.md", "x")
        self.write("knowledge/concepts/.cache.md", "x")
        self.write("knowledge/concepts/brouillon.txt", "x")
        self.write("knowledge/concepts/sub/x.md", "x")
        self.write("daily/2026-11-28.md", "x")
        self.write("sources/doc.md", "x")
        self.write("notes/x.md", "x")
        secret = self.vault.parent / "secret.md"
        secret.write_text("x", encoding="utf-8")
        os.symlink(secret, self.vault / "knowledge" / "concepts" / "leak.md")
        for name in ("knowledge/index.md", "knowledge/log.md",
                     "knowledge/concepts/index.md", "knowledge/concepts/log.md",
                     "knowledge/concepts/.cache.md", "knowledge/concepts/brouillon.txt",
                     "knowledge/concepts/sub/x.md", "daily/2026-11-28.md",
                     "sources/doc.md", "notes/x.md",
                     "knowledge/concepts/../index.md", "knowledge/concepts/../../secret.md",
                     "../secret.md", str(secret), "knowledge/concepts/leak.md",
                     "knowledge/concepts/absente.md", "", "   "):
            with self.subTest(name=name):
                self.assertIsNone(wiki.fiche_path(name))

    def test_refuse_ce_qui_n_est_pas_une_chaine(self):
        for value in (None, 42, ["knowledge/concepts/sauvegarde.md"],
                      b"knowledge/concepts/sauvegarde.md"):
            with self.subTest(value=value):
                self.assertIsNone(wiki.fiche_path(value))


class FicheCorrectTests(VaultCase):
    def setUp(self):
        super().setUp()
        self.write(FICHE_REL, FICHE_TEXT)
        self.write("knowledge/index.md", "ancien index\n")
        patcher = mock.patch.object(wiki, "_today", return_value=FICHE_TODAY)
        patcher.start()
        self.addCleanup(patcher.stop)

    def read(self, rel=FICHE_REL):
        return (self.vault / rel).read_text(encoding="utf-8")

    def version(self, rel=FICHE_REL):
        return memory.version_of(self.read(rel))

    def test_remplace_le_texte_sous_le_frontmatter(self):
        wiki.correct(FICHE_REL, "# Sauvegarde nocturne\n\nNouveau texte.", self.version())
        self.assertEqual(self.read(), (
            "---\n"
            'title: "Sauvegarde nocturne"\n'
            "aliases: [sauvegarde]\n"
            "tags: [maintenance]\n"
            "sources:\n"
            '  - "daily/2026-11-28.md"\n'
            "created: 2026-11-28\n"
            "updated: 2026-11-30\n"
            "---\n\n"
            "# Sauvegarde nocturne\n\n"
            "Nouveau texte.\n"))

    def test_titre_suit_le_nouveau_titre(self):
        result = wiki.correct(FICHE_REL, "# Nouveau titre\n\nTexte.", self.version())
        self.assertIn('title: "Nouveau titre"\n', self.read())
        self.assertNotIn("Sauvegarde nocturne", self.read().split("---", 2)[1])
        self.assertEqual(result["title"], "Nouveau titre")

    def test_guillemets_et_antislash_echappes(self):
        wiki.correct(FICHE_REL, '# Le "bon" \\ chemin\n\nTexte.', self.version())
        self.assertIn(r'title: "Le \"bon\" \\ chemin"' + "\n", self.read())

    def test_titre_inchange_sans_titre_dans_le_corps(self):
        result = wiki.correct(FICHE_REL, "Texte sans titre, assez long pour passer.",
                              self.version())
        self.assertIn('title: "Sauvegarde nocturne"\n', self.read())
        self.assertEqual(result["title"], "Sauvegarde nocturne")

    def test_updated_ajoute_quand_absent(self):
        self.write("knowledge/concepts/sans-date.md",
                   '---\ntitle: "Sans date"\n---\n\n# Sans date\n\nTexte.\n')
        wiki.correct("knowledge/concepts/sans-date.md", "# Sans date\n\nNouveau.",
                     self.version("knowledge/concepts/sans-date.md"))
        self.assertEqual(self.read("knowledge/concepts/sans-date.md"),
                         '---\ntitle: "Sans date"\nupdated: 2026-11-30\n---\n\n'
                         "# Sans date\n\nNouveau.\n")

    def test_sans_frontmatter(self):
        self.write("knowledge/concepts/brut.md", "Texte brut.\n")
        result = wiki.correct("knowledge/concepts/brut.md", "Texte corrige.",
                              self.version("knowledge/concepts/brut.md"))
        self.assertEqual(self.read("knowledge/concepts/brut.md"), "Texte corrige.\n")
        self.assertEqual(result["title"], "brut")

    def test_crlf_normalise(self):
        wiki.correct(FICHE_REL, "# Titre\r\n\r\nLigne 1\r\nLigne 2\r", self.version())
        raw = (self.vault / FICHE_REL).read_bytes()
        self.assertNotIn(b"\r", raw)
        self.assertTrue(raw.endswith(b"# Titre\n\nLigne 1\nLigne 2\n"))

    def test_refus(self):
        cases = (
            (None, "Texte invalide."),
            (42, "Texte invalide."),
            ("   \n ", "Le texte est vide."),
            ("x" * (wiki.MAX_FICHE_CHARS + 1), "Texte trop long."),
            ("--- \nTexte", "Le texte ne doit pas commencer par une ligne « --- »."),
        )
        for body, message in cases:
            with self.subTest(message=message):
                with self.assertRaises(wiki.WikiRefused) as caught:
                    wiki.correct(FICHE_REL, body, self.version())
                self.assertEqual(str(caught.exception), message)
        self.assertEqual(self.read(), FICHE_TEXT)

    def test_fiche_absente(self):
        with self.assertRaises(wiki.WikiMissing) as caught:
            wiki.correct("knowledge/concepts/absente.md", "Texte.", "0" * 16)
        self.assertEqual(str(caught.exception), "Fiche introuvable.")

    def test_occupe(self):
        self.assertTrue(wiki._LOCK.acquire(blocking=False))
        self.addCleanup(wiki._LOCK.release)
        with self.assertRaises(wiki.WikiBusy) as caught:
            wiki.correct(FICHE_REL, "# Titre\n\nTexte.", self.version())
        self.assertEqual(str(caught.exception),
                         "Le wiki est en cours de compilation : réessayer dans un instant.")
        self.assertEqual(self.read(), FICHE_TEXT)

    def test_version_perimee(self):
        with self.assertRaises(wiki.WikiChanged) as caught:
            wiki.correct(FICHE_REL, "# Sauvegarde nocturne\n\nTexte.", "0" * 16)
        self.assertEqual(str(caught.exception),
                         "La fiche a changé depuis son ouverture : la rouvrir.")
        self.assertEqual(self.read(), FICHE_TEXT)

    def test_texte_inchange_ne_reecrit_pas(self):
        body = "# Sauvegarde nocturne\n\nNouveau texte."
        first = wiki.correct(FICHE_REL, body, self.version())
        with mock.patch.object(wiki.worker, "_write_atomic") as write, \
                mock.patch.object(wiki, "write_index") as index:
            second = wiki.correct(FICHE_REL, body, first["version"])
        write.assert_not_called()
        index.assert_not_called()
        self.assertEqual(second["version"], first["version"])

    def test_index_reecrit_avec_le_nouveau_titre(self):
        wiki.correct(FICHE_REL, "# Nouveau titre\n\nTexte.", self.version())
        index = self.read("knowledge/index.md")
        self.assertIn("[[knowledge/concepts/sauvegarde|Nouveau titre]]", index)
        self.assertNotIn("Sauvegarde nocturne", index)

    def test_version_renvoyee_est_celle_du_fichier(self):
        result = wiki.correct(FICHE_REL, "# Titre\n\nTexte.", self.version())
        self.assertEqual(result, {"path": FICHE_REL, "title": "Titre",
                                  "version": memory.version_of(self.read())})


class FicheRemoveTests(VaultCase):
    def setUp(self):
        super().setUp()
        self.write(FICHE_REL, FICHE_TEXT)
        wiki.write_index()

    def test_retire_le_fichier_et_son_index(self):
        index = (self.vault / "knowledge" / "index.md").read_text(encoding="utf-8")
        self.assertIn("[[knowledge/concepts/sauvegarde|", index)
        result = wiki.remove(FICHE_REL)
        self.assertEqual(result, {"path": FICHE_REL, "title": "Sauvegarde nocturne"})
        self.assertFalse((self.vault / FICHE_REL).exists())
        index = (self.vault / "knowledge" / "index.md").read_text(encoding="utf-8")
        self.assertNotIn("sauvegarde", index)

    def test_occupe(self):
        self.assertTrue(wiki._LOCK.acquire(blocking=False))
        self.addCleanup(wiki._LOCK.release)
        with self.assertRaises(wiki.WikiBusy):
            wiki.remove(FICHE_REL)
        self.assertTrue((self.vault / FICHE_REL).exists())

    def test_absente(self):
        with self.assertRaises(wiki.WikiMissing) as caught:
            wiki.remove("knowledge/concepts/absente.md")
        self.assertEqual(str(caught.exception), "Fiche introuvable.")
        wiki.remove(FICHE_REL)
        with self.assertRaises(wiki.WikiMissing):
            wiki.remove(FICHE_REL)


if __name__ == "__main__":
    unittest.main()
