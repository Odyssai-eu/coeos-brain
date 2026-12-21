"""Tests de admin/codegraph.py, des routes /api/codegraph de admin/app.py et de la carte de la page.

Aucun reseau : l'appel a la gateway est remplace.
"""
from __future__ import annotations

import json
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

ADMIN_DIR = Path(__file__).resolve().parent.parent
if str(ADMIN_DIR) not in sys.path:
    sys.path.insert(0, str(ADMIN_DIR))
import app as admin_app  # noqa: E402
import codegraph  # noqa: E402
import update  # noqa: E402

FORGE = "http://forge.local:3000"
EMPTY = {"enabled": False, "forge": "", "token": "", "repos": []}
STORED = {"enabled": True, "forge": FORGE, "token": "jeton-ancien-123", "repos": ["a/b"]}


class MergeTests(unittest.TestCase):
    def test_jeton_absent_ou_vide_garde_le_stocke(self):
        for incoming in ({"forge": FORGE, "repos": ["a/b"]},
                         {"forge": FORGE, "repos": ["a/b"], "token": ""},
                         {"forge": FORGE, "repos": ["a/b"], "token": "   "}):
            self.assertEqual(codegraph.merge(incoming, STORED)["token"], "jeton-ancien-123")

    def test_clear_token_efface_et_gagne_sur_un_jeton_fourni(self):
        self.assertEqual(codegraph.merge({"clear_token": True}, STORED)["token"], "")
        self.assertEqual(codegraph.merge({"clear_token": True, "token": "nouveau"}, STORED)["token"], "")

    def test_jeton_fourni_remplace(self):
        data = codegraph.merge({"forge": FORGE, "repos": ["a/b"], "token": "nouveau-456"}, STORED)
        self.assertEqual(data["token"], "nouveau-456")

    def test_jeton_avec_espace_refuse(self):
        with self.assertRaises(codegraph.CodegraphError):
            codegraph.merge({"token": "abc def"}, STORED)

    def test_jeton_trop_long_refuse(self):
        with self.assertRaises(codegraph.CodegraphError):
            codegraph.merge({"token": "x" * (codegraph.TOKEN_MAX + 1)}, STORED)

    def test_adresse_de_forge_refusee(self):
        bad = ("forge.local:3000", "ftp://forge.local", "http://", "http://forge local",
               "http://" + "a" * codegraph.URL_MAX)
        for forge in bad:
            with self.assertRaises(codegraph.CodegraphError, msg=forge):
                codegraph.merge({"forge": forge, "repos": []}, EMPTY)

    def test_barre_finale_retiree(self):
        self.assertEqual(codegraph.merge({"forge": FORGE + "/", "repos": []}, EMPTY)["forge"], FORGE)

    def test_depot_mal_forme_refuse_avec_la_ligne(self):
        with self.assertRaises(codegraph.CodegraphError) as ctx:
            codegraph.merge({"repos": ["a/b", "pas un depot"]}, EMPTY)
        self.assertIn("pas un depot", str(ctx.exception))
        self.assertIn("Propriétaire/Dépôt", str(ctx.exception))

    def test_double_point_refuse(self):
        with self.assertRaises(codegraph.CodegraphError):
            codegraph.merge({"repos": ["a/..b"]}, EMPTY)

    def test_depots_nettoyes_et_dedoubles_sans_casse(self):
        data = codegraph.merge({"repos": [" Equipe/Projet ", "", "equipe/projet", "Autre/Depot-2"]}, EMPTY)
        self.assertEqual(data["repos"], ["Equipe/Projet", "Autre/Depot-2"])

    def test_trop_de_depots_refuse(self):
        repos = [f"equipe/depot-{i}" for i in range(codegraph.MAX_REPOS + 1)]
        with self.assertRaises(codegraph.CodegraphError):
            codegraph.merge({"repos": repos}, EMPTY)

    def test_allumer_sans_forge_ou_sans_depot_refuse(self):
        with self.assertRaises(codegraph.CodegraphError):
            codegraph.merge({"enabled": True, "forge": "", "repos": ["a/b"]}, EMPTY)
        with self.assertRaises(codegraph.CodegraphError):
            codegraph.merge({"enabled": True, "forge": FORGE, "repos": []}, EMPTY)
        self.assertFalse(codegraph.merge({"enabled": False, "forge": "", "repos": []}, EMPTY)["enabled"])

    def test_quatre_cles_seulement(self):
        self.assertEqual(set(codegraph.merge({"repos": []}, EMPTY)), set(codegraph.DEFAULT))


class FileTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)

    def test_fichier_absent_donne_le_defaut(self):
        self.assertEqual(codegraph.load(self.root), codegraph.DEFAULT)

    def test_ecrit_relu_et_mode_0600(self):
        data = codegraph.merge({"enabled": True, "forge": FORGE, "repos": ["a/b"], "token": "tok-1"}, EMPTY)
        self.assertEqual(data["repos"], ["a/b"])
        codegraph.save(self.root, data)
        self.assertEqual(codegraph.load(self.root), data)
        path = self.root / codegraph.SETTINGS_NAME
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_fichier_invalide_donne_le_defaut(self):
        path = self.root / codegraph.SETTINGS_NAME
        path.parent.mkdir(parents=True)
        path.write_text("[1, 2]")
        self.assertEqual(codegraph.load(self.root), codegraph.DEFAULT)


class PublicTests(unittest.TestCase):
    def test_jamais_le_jeton(self):
        data = {"enabled": True, "forge": FORGE, "token": "secret-xyz-789", "repos": ["a/b"]}
        out = codegraph.public(data)
        self.assertTrue(out["has_token"])
        self.assertNotIn("token", out)
        self.assertNotIn("secret-xyz-789", json.dumps(out))

    def test_sans_jeton(self):
        self.assertFalse(codegraph.public(codegraph.DEFAULT)["has_token"])


class RoutesTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.client = TestClient(admin_app.app)
        self.http = mock.Mock(return_value=None)
        patches = (
            (admin_app, "BRAIN_DIR", self.root),
            (admin_app, "TOKEN_FILE", self.root / "absent-admin-token"),
            (admin_app, "read_env", mock.Mock(return_value={"ADMIN_OPEN": "true"})),
            (update, "http_json", self.http),
        )
        for owner, name, value in patches:
            patcher = mock.patch.object(owner, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_get_sans_passerelle_donne_status_none_et_pas_de_jeton(self):
        self.client.post("/api/codegraph", json={"enabled": False, "forge": FORGE,
                                                 "repos": ["a/b"], "token": "secret-get-000"})
        self.http.side_effect = OSError("gateway down")
        r = self.client.get("/api/codegraph")
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(r.json()["status"])
        self.assertTrue(r.json()["has_token"])
        self.assertNotIn("secret-get-000", r.text)

    def test_get_transmet_le_jeton_admin_et_rend_l_etat(self):
        status = {"enabled": True, "repos": []}
        self.http.return_value = status
        with mock.patch.object(admin_app, "TOKEN_FILE", self._token_file("admin-abc")):
            r = self.client.get("/api/codegraph")
        self.assertEqual(r.json()["status"], status)
        self.assertEqual(self.http.call_args.kwargs["headers"], {"X-Admin-Token": "admin-abc"})

    def test_post_corps_invalide_400(self):
        self.assertEqual(self.client.post("/api/codegraph", json=["liste"]).status_code, 400)
        r = self.client.post("/api/codegraph", json={"forge": "pas-une-url", "repos": []})
        self.assertEqual(r.status_code, 400)
        self.assertIn("forge", r.json()["detail"])

    def test_post_puis_get_aller_retour(self):
        r = self.client.post("/api/codegraph", json={"enabled": False, "forge": FORGE + "/",
                                                     "repos": ["x/y", "z/w"], "token": "tok-round-1"})
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("tok-round-1", r.text)
        self.assertEqual(r.json()["codegraph"]["forge"], FORGE)
        got = self.client.get("/api/codegraph").json()
        self.assertEqual(got["repos"], ["x/y", "z/w"])
        self.assertTrue(got["has_token"])
        self.assertNotIn("tok-round-1", json.dumps(got))
        self.assertEqual(codegraph.load(self.root)["token"], "tok-round-1")

    def _token_file(self, text: str) -> Path:
        path = self.root / "admin-token"
        path.write_text(text)
        return path


class PageTest(unittest.TestCase):
    def test_carte_du_graphe_dans_la_page(self):
        html = (ADMIN_DIR / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("id: 'graphplate'", html)
        self.assertIn("'/codegraph'", html)
        self.assertIn("Graphe de code", html)
        self.assertIn("Effacer le jeton", html)
        self.assertIn("Un jeton est enregistré.", html)


if __name__ == "__main__":
    unittest.main()
