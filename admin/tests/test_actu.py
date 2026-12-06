"""Tests de admin/actu.py : reglages des actualites (runtime/actu.json)."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ADMIN_DIR = Path(__file__).resolve().parent.parent
if str(ADMIN_DIR) not in sys.path:
    sys.path.insert(0, str(ADMIN_DIR))
import actu  # noqa: E402

SETTINGS = {"providers": [{"id": "coeos-local", "name": "CoeOS", "url": "http://x/v1", "key": "none"}]}


class MergeTests(unittest.TestCase):
    def test_texte_ligne_a_ligne_nettoye_et_dedouble(self):
        data = actu.merge({"enabled": True, "feeds": " https://a.fr/rss \n\nhttps://a.fr/rss\nhttp://b.io/feed"}, SETTINGS)
        self.assertEqual(data["feeds"], ["https://a.fr/rss", "http://b.io/feed"])
        self.assertTrue(data["enabled"])
        self.assertEqual((data["provider"], data["model"]), ("", ""))

    def test_adresse_invalide(self):
        for bad in ("ftp://a.fr/rss", "a.fr/rss", "https://a.fr/r ss"):
            with self.assertRaises(actu.ActuError):
                actu.merge({"feeds": [bad]}, SETTINGS)

    def test_allumer_sans_flux_refuse(self):
        with self.assertRaises(actu.ActuError):
            actu.merge({"enabled": True, "feeds": []}, SETTINGS)
        self.assertFalse(actu.merge({"enabled": False, "feeds": []}, SETTINGS)["enabled"])

    def test_modele(self):
        data = actu.merge({"feeds": [], "provider": "coeos-local", "model": "assistant-writer"}, SETTINGS)
        self.assertEqual(data["model"], "assistant-writer")
        with self.assertRaises(actu.ActuError):
            actu.merge({"feeds": [], "provider": "inconnu", "model": "m"}, SETTINGS)
        with self.assertRaises(actu.ActuError):
            actu.merge({"feeds": [], "provider": "coeos-local", "model": ""}, SETTINGS)
        with self.assertRaises(actu.ActuError):
            actu.merge({"feeds": [], "provider": "coeos-local", "model": "a b"}, SETTINGS)

    def test_centres_d_interet(self):
        self.assertEqual(actu.merge({"feeds": [], "interests": "  Modèles, MLX  "}, SETTINGS)["interests"], "Modèles, MLX")
        with self.assertRaises(actu.ActuError):
            actu.merge({"feeds": [], "interests": "x" * (actu.INTERESTS_MAX + 1)}, SETTINGS)

    def test_trop_de_flux(self):
        with self.assertRaises(actu.ActuError):
            actu.merge({"feeds": [f"https://a.fr/{i}" for i in range(actu.MAX_FEEDS + 1)]}, SETTINGS)


class FileTests(unittest.TestCase):
    def test_ecrit_puis_relu(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            self.assertEqual(actu.load(root), actu.DEFAULT)
            data = actu.merge({"enabled": True, "feeds": ["https://a.fr/rss"]}, SETTINGS)
            actu.save(root, data)
            self.assertEqual(actu.load(root), data)
            self.assertEqual(json.loads((root / actu.SETTINGS_NAME).read_text())["feeds"], ["https://a.fr/rss"])


if __name__ == "__main__":
    unittest.main()
