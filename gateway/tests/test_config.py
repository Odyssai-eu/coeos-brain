"""Tests de config.ocr() : le role ocr des reglages de l admin fait foi."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

GATEWAY_DIR = Path(__file__).resolve().parent.parent
if str(GATEWAY_DIR) not in sys.path:
    sys.path.insert(0, str(GATEWAY_DIR))

import config  # noqa: E402

SETTINGS = {
    "providers": [
        {"id": "openrouter", "name": "OpenRouter",
         "url": "https://openrouter.ai/api/v1", "key": "cle-or"},
        {"id": "local", "name": "Local", "url": "http://ocr.local:8000/v1/", "key": ""},
    ],
    "roles": {"ocr": {"provider": "local", "model": "vision-1"}},
}


class OcrTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.settings_file = root / "settings.json"
        self.env_file = root / ".env"
        for name, value in (("SETTINGS_FILE", self.settings_file),
                            ("ENV_FILE", self.env_file)):
            patcher = mock.patch.object(config, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.dict("os.environ", {}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_role_ocr_des_reglages(self):
        self.settings_file.write_text(json.dumps(SETTINGS), encoding="utf-8")
        self.env_file.write_text("OCR_MODEL=ancien\nOPENROUTER_API_KEY=cle-env\n")
        self.assertEqual(config.ocr(), {
            "url": "http://ocr.local:8000/v1", "model": "vision-1", "key": ""})

    def test_modele_vide_dans_les_reglages(self):
        data = json.loads(json.dumps(SETTINGS))
        data["roles"]["ocr"] = {"provider": "openrouter", "model": ""}
        self.settings_file.write_text(json.dumps(data), encoding="utf-8")
        self.env_file.write_text("OCR_MODEL=ancien\n")
        self.assertEqual(config.ocr(), {
            "url": "https://openrouter.ai/api/v1", "model": "", "key": "cle-or"})

    def test_sans_reglages_repli_sur_env(self):
        self.env_file.write_text("OCR_MODEL=ancien\nOPENROUTER_API_KEY=cle-env\n")
        self.assertEqual(config.ocr(), {
            "url": "https://openrouter.ai/api/v1", "model": "ancien", "key": "cle-env"})

    def test_reglages_illisibles_ou_fournisseur_inconnu(self):
        self.env_file.write_text("OCR_MODEL=ancien\n")
        self.settings_file.write_text("{pas du json", encoding="utf-8")
        self.assertEqual(config.ocr()["model"], "ancien")
        data = json.loads(json.dumps(SETTINGS))
        data["roles"]["ocr"]["provider"] = "disparu"
        self.settings_file.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(config.ocr()["model"], "ancien")


if __name__ == "__main__":
    unittest.main()
