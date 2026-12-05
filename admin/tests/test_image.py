"""Garde-fous sur l'image de l'administration : lecture du Dockerfile seulement.

Lancer : cd admin && uv run --python 3.11 python -m unittest tests.test_image -v
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

ADMIN_DIR = Path(__file__).resolve().parent.parent
DOCKERFILE = (ADMIN_DIR / "Dockerfile").read_text()


class ImageTest(unittest.TestCase):
    def test_la_base_reste_debian_12(self):
        # Un nmcli plus recent que le NetworkManager de l'hote se voit refuser
        # toute creation de profil wifi : la base ne suit pas la derniere Debian.
        bases = re.findall(r"^FROM\s+(python:\S+)", DOCKERFILE, flags=re.M)
        self.assertEqual(bases, ["python:3.11-slim-bookworm"])

    def test_chaque_module_est_copie_dans_l_image(self):
        modules = sorted(p.name for p in ADMIN_DIR.glob("*.py"))
        copied = re.search(r"^COPY\s+(.*\.py.*)\s+/app/$", DOCKERFILE, flags=re.M)
        self.assertIsNotNone(copied)
        self.assertEqual(sorted(copied.group(1).split()), modules)


if __name__ == "__main__":
    unittest.main()
