"""Tests des telechargements de l extension du navigateur (/extension/*.zip)."""
from __future__ import annotations

import io
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

ADMIN_DIR = Path(__file__).resolve().parent.parent
if str(ADMIN_DIR) not in sys.path:
    sys.path.insert(0, str(ADMIN_DIR))
import app as admin_app  # noqa: E402

REPO_EXTENSION = ADMIN_DIR.parent / "extension"


class ExtensionDownloadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp))
        for target, value in (
                ("EXTENSION_DIR", REPO_EXTENSION),
                ("SAFARI_ZIP", self.tmp / "absent.zip"),
                ("read_env", mock.Mock(return_value={}))):   # mode jeton : les liens restent publics
            patcher = mock.patch.object(admin_app, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def get(self, path, host):
        return TestClient(admin_app.app, base_url="http://" + host).get(path)

    def test_chrome_zip_vise_la_box_qui_le_sert(self):
        response = self.get("/extension/chrome.zip", "memory.local:8080")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "application/zip")
        archive = zipfile.ZipFile(io.BytesIO(response.content))
        names = archive.namelist()
        self.assertIn("Memoriser-Chrome/manifest.json", names)
        self.assertIn("Memoriser-Chrome/popup.js", names)
        self.assertIn("Memoriser-Chrome/images/toolbar-16.png", names)
        config = archive.read("Memoriser-Chrome/config.js").decode()
        self.assertIn('const DEFAULT_HOST = "http://memory.local";', config)

    def test_hote_hostile_reste_une_chaine(self):
        data = admin_app.chrome_zip("x\";alert(1)//")
        config = zipfile.ZipFile(io.BytesIO(data)).read("Memoriser-Chrome/config.js").decode()
        self.assertIn('const DEFAULT_HOST = "http://x\\";alert(1)//";', config)

    def test_safari_absent_404(self):
        self.assertEqual(self.get("/extension/safari.zip", "nautilus.local:8080").status_code, 404)

    def test_safari_present(self):
        path = self.tmp / "Coeos-Memoriser.zip"
        path.write_bytes(b"PK\x05\x06" + b"\0" * 18)
        with mock.patch.object(admin_app, "SAFARI_ZIP", path):
            response = self.get("/extension/safari.zip", "nautilus.local:8080")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Coeos-Memoriser.zip", response.headers["content-disposition"])

    def test_nom_sans_port(self):
        self.assertEqual(admin_app._host_name("nautilus.local:8080"), "nautilus.local")
        self.assertEqual(admin_app._host_name("[::1]:8080"), "[::1]")
        self.assertEqual(admin_app._host_name("memory.local"), "memory.local")


if __name__ == "__main__":
    unittest.main()
