"""Tests de intake.from_url : cle de doublon, adresse unique d une video YouTube.

db est un faux module : ni base, ni reseau.
"""
from __future__ import annotations

import hashlib
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

GATEWAY_DIR = Path(__file__).resolve().parent.parent
if str(GATEWAY_DIR) not in sys.path:
    sys.path.insert(0, str(GATEWAY_DIR))

# Faux db installe AVANT l import de intake, puis retire : intake garde sa reference,
# les autres fichiers de tests du meme processus importent leurs propres modules.
fake_db = types.ModuleType("db")
fake_db.enqueue = mock.Mock()
_vrais = {nom: sys.modules.get(nom) for nom in ("db", "intake")}
sys.modules["db"] = fake_db
sys.modules.pop("intake", None)

import intake  # noqa: E402

for _nom, _module in _vrais.items():
    if _module is None:
        sys.modules.pop(_nom, None)
    else:
        sys.modules[_nom] = _module

from fastapi import HTTPException  # noqa: E402

LIGNE = {"id": "d-1", "status": "queued", "title": "t", "origin": "o", "space": "perso"}
VIDEO = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


def _cle(adresse: str) -> str:
    return hashlib.sha256(("url:" + adresse).encode("utf-8")).hexdigest()


class FromUrlTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        fake_db.enqueue.reset_mock(side_effect=True)
        fake_db.enqueue.return_value = (dict(LIGNE), True)

    async def test_page_ordinaire_adresse_gardee_telle_quelle(self):
        adresse = "https://exemple.test/article?id=3"
        reponse = await intake.from_url(adresse, None, "perso")
        fake_db.enqueue.assert_called_once_with("perso", "url", adresse, adresse,
                                                _cle(adresse))
        self.assertEqual(reponse, {"id": "d-1", "status": "queued", "duplicate": False,
                                   "title": "t", "origin": "o", "space": "perso"})

    async def test_toutes_les_formes_d_une_video_donnent_une_seule_adresse(self):
        formes = (
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            "https://youtu.be/dQw4w9WgXcQ?si=abcdef",
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=42s&list=PLx",
            "https://m.youtube.com/watch?feature=share&v=dQw4w9WgXcQ",
            "https://www.youtube.com/shorts/dQw4w9WgXcQ",
            "https://www.youtube.com/embed/dQw4w9WgXcQ",
        )
        for forme in formes:
            with self.subTest(forme=forme):
                fake_db.enqueue.reset_mock()
                await intake.from_url(forme, None, "perso")
                fake_db.enqueue.assert_called_once_with("perso", "url", VIDEO, VIDEO,
                                                        _cle(VIDEO))

    async def test_titre_donne_conserve_pour_une_video(self):
        await intake.from_url("https://youtu.be/dQw4w9WgXcQ", "Mon titre", "perso")
        fake_db.enqueue.assert_called_once_with("perso", "url", VIDEO, "Mon titre",
                                                _cle(VIDEO))

    async def test_doublon_signale(self):
        fake_db.enqueue.return_value = (dict(LIGNE), False)
        reponse = await intake.from_url(VIDEO, None, "perso")
        self.assertTrue(reponse["duplicate"])

    async def test_adresse_refusee_400_sans_inscription(self):
        with self.assertRaises(HTTPException) as ctx:
            await intake.from_url("http://localhost/x", None, "perso")
        self.assertEqual(ctx.exception.status_code, 400)
        fake_db.enqueue.assert_not_called()

    async def test_espace_inconnu_404(self):
        fake_db.enqueue.side_effect = KeyError("ailleurs")
        with self.assertRaises(HTTPException) as ctx:
            await intake.from_url(VIDEO, None, "ailleurs")
        self.assertEqual(ctx.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
