"""Tests des fonctions pures de worker.py (stdlib seulement, sans réseau)."""
from __future__ import annotations

import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

GATEWAY_DIR = Path(__file__).resolve().parent.parent
if str(GATEWAY_DIR) not in sys.path:
    sys.path.insert(0, str(GATEWAY_DIR))

import config  # noqa: E402
import worker  # noqa: E402

SHA = "abcdef0123456789" * 4
WHEN = datetime(2026, 11, 28, 10, 30, tzinfo=timezone.utc)


def _doc(**overrides) -> dict:
    doc = {
        "id": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
        "space": "perso",
        "origin": "rapport.pdf",
        "sha256": SHA,
        "created_at": WHEN,
    }
    doc.update(overrides)
    return doc


class SlugifyTests(unittest.TestCase):
    def test_accents_retires(self):
        self.assertEqual(worker.slugify("Café à la crème"), "cafe-a-la-creme")

    def test_majuscules_et_separateurs(self):
        self.assertEqual(worker.slugify("Rapport  Final_v2.PDF"), "rapport-final-v2-pdf")

    def test_vide(self):
        self.assertEqual(worker.slugify(""), "document")
        self.assertEqual(worker.slugify("!!! ???"), "document")

    def test_longueur_max_80(self):
        result = worker.slugify("abc def " * 40)
        self.assertLessEqual(len(result), 80)
        self.assertFalse(result.endswith("-"))
        self.assertTrue(result.startswith("abc-def"))


class PathTests(unittest.TestCase):
    def test_month_of(self):
        self.assertEqual(worker.month_of(datetime(2026, 3, 5)), "2026-03")

    def test_original_relpath(self):
        rel = worker.original_relpath("perso", "Rapport Final.PDF", SHA, WHEN)
        self.assertEqual(rel, "originals/perso/2026-11/abcdef01-rapport-final.pdf")

    def test_original_relpath_sans_suffixe(self):
        rel = worker.original_relpath("perso", "note", SHA, WHEN)
        self.assertEqual(rel, "originals/perso/2026-11/abcdef01-note")

    def test_note_relpath(self):
        rel = worker.note_relpath("perso", "Mon titre é", SHA, WHEN)
        self.assertEqual(rel, "sources/perso/2026-11/mon-titre-e-abcdef01.md")

    def test_chemins_en_slash(self):
        self.assertNotIn("\\", worker.note_relpath("perso", "x", SHA, WHEN))


class FrontmatterTests(unittest.TestCase):
    def test_avec_original(self):
        text = worker.frontmatter(_doc(), "Mon rapport",
                                  "originals/perso/2026-11/abcdef01-rapport.pdf")
        self.assertEqual(text, (
            "---\n"
            'title: "Mon rapport"\n'
            'source: "rapport.pdf"\n'
            "imported: 2026-11-28\n"
            "space: perso\n"
            "id: 7c9e6679-7425-40de-944b-e07fc1f90ae7\n"
            f"sha256: {SHA}\n"
            'original: "[[originals/perso/2026-11/abcdef01-rapport.pdf]]"\n'
            "---\n\n"
        ))

    def test_sans_original(self):
        text = worker.frontmatter(_doc(), "Mon rapport", None)
        self.assertNotIn("original:", text)
        self.assertTrue(text.startswith("---\n"))
        self.assertTrue(text.endswith("---\n\n"))

    def test_echappement_des_guillemets(self):
        text = worker.frontmatter(_doc(origin='site "X"'), 'Dit "bonjour"', None)
        self.assertIn('title: "Dit \\"bonjour\\""', text)
        self.assertIn('source: "site \\"X\\""', text)

    def test_echappement_antislash_et_saut_de_ligne(self):
        text = worker.frontmatter(_doc(), "a\\b\nc", None)
        self.assertIn('title: "a\\\\b c"', text)


class SendToLightragTests(unittest.TestCase):
    def test_sans_url_rend_none_sans_appel(self):
        with mock.patch.object(config, "LIGHTRAG_URL", ""), \
                mock.patch.object(worker.urllib.request, "urlopen") as urlopen:
            self.assertIsNone(worker.send_to_lightrag("texte", "sources/x.md"))
            urlopen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
