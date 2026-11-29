"""Tests de la suppression d'un document (worker.py), sans réseau ni base.

`db` est un faux module installé dans sys.modules pendant chaque test : psycopg n'est
pas requis. urllib.request.urlopen est moqué : aucun appel réseau.
"""
from __future__ import annotations

import io
import json
import sys
import tempfile
import threading
import types
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

GATEWAY_DIR = Path(__file__).resolve().parent.parent
if str(GATEWAY_DIR) not in sys.path:
    sys.path.insert(0, str(GATEWAY_DIR))

import config  # noqa: E402
import worker  # noqa: E402

DOC_ID = "7c9e6679-7425-40de-944b-e07fc1f90ae7"
LIGHTRAG = "http://lightrag.test"
SOURCE = "sources/perso/2026-11/rapport-abcdef01.md"
ORIGINAL = "originals/perso/2026-11/abcdef01-rapport.pdf"


def _patch(test, target, attr, **kwargs):
    patcher = mock.patch.object(target, attr, **kwargs)
    mocked = patcher.start()
    test.addCleanup(patcher.stop)
    return mocked


def _fake_db(test) -> types.ModuleType:
    """Faux module `db`, installé dans sys.modules le temps du test seulement."""
    faux = types.ModuleType("db")
    faux.remove = mock.Mock(return_value=True)
    patcher = mock.patch.dict(sys.modules, {"db": faux})
    patcher.start()
    test.addCleanup(patcher.stop)
    return faux


def _vault(test) -> Path:
    """Vault temporaire (sources/, originals/, daily/) ; config.VAULT_DIR pointe dessus."""
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    root = Path(tmp.name).resolve() / "vault"
    for folder in ("sources", "originals", "daily"):
        (root / folder).mkdir(parents=True)
    _patch(test, config, "VAULT_DIR", new=root)
    return root


def _json(payload) -> bytes:
    return json.dumps(payload).encode("utf-8")


def _resp(data: bytes) -> mock.MagicMock:
    """Réponse urlopen factice, utilisable comme gestionnaire de contexte."""
    resp = mock.MagicMock()
    resp.__enter__.return_value = resp
    resp.read.return_value = data
    return resp


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(LIGHTRAG, code, "erreur", {}, io.BytesIO(b""))


class LightragDocIdsTests(unittest.TestCase):
    def setUp(self):
        _patch(self, config, "LIGHTRAG_URL", new=LIGHTRAG)
        _patch(self, config, "lightrag_api_key", return_value="")

    def test_adresse_et_track_encode(self):
        urlopen = _patch(self, worker.urllib.request, "urlopen",
                         return_value=_resp(_json({"documents": []})))
        worker.lightrag_doc_ids("insert 1/x")
        req = urlopen.call_args.args[0]
        self.assertEqual(req.full_url, f"{LIGHTRAG}/documents/track_status/insert%201%2Fx")
        self.assertEqual(req.get_method(), "GET")
        self.assertEqual(urlopen.call_args.kwargs["timeout"], 30)

    def test_cle_api_presente(self):
        _patch(self, config, "lightrag_api_key", return_value="s3cret")
        urlopen = _patch(self, worker.urllib.request, "urlopen",
                         return_value=_resp(_json({"documents": []})))
        worker.lightrag_doc_ids("insert_1")
        req = urlopen.call_args.args[0]
        self.assertEqual(req.get_header("X-api-key"), "s3cret")

    def test_cle_api_absente(self):
        urlopen = _patch(self, worker.urllib.request, "urlopen",
                         return_value=_resp(_json({"documents": []})))
        worker.lightrag_doc_ids("insert_1")
        req = urlopen.call_args.args[0]
        self.assertFalse(req.has_header("X-api-key"))

    def test_liste_des_ids(self):
        payload = {"documents": [{"id": "doc-a", "status": "processed"}, {"id": "doc-b"}]}
        _patch(self, worker.urllib.request, "urlopen", return_value=_resp(_json(payload)))
        self.assertEqual(worker.lightrag_doc_ids("insert_1"), ["doc-a", "doc-b"])

    def test_404_rend_liste_vide(self):
        _patch(self, worker.urllib.request, "urlopen", side_effect=_http_error(404))
        self.assertEqual(worker.lightrag_doc_ids("insert_1"), [])

    def test_http_500_leve(self):
        _patch(self, worker.urllib.request, "urlopen", side_effect=_http_error(500))
        with self.assertRaisesRegex(RuntimeError, "index : HTTP 500"):
            worker.lightrag_doc_ids("insert_1")

    def test_erreur_reseau_leve(self):
        _patch(self, worker.urllib.request, "urlopen",
               side_effect=urllib.error.URLError("connexion refusee"))
        with self.assertRaisesRegex(RuntimeError, "index : connexion refusee"):
            worker.lightrag_doc_ids("insert_1")

    def test_reponse_illisible_leve(self):
        _patch(self, worker.urllib.request, "urlopen", return_value=_resp(b"pas du json"))
        with self.assertRaisesRegex(RuntimeError, "index : reponse illisible"):
            worker.lightrag_doc_ids("insert_1")

    def test_reponse_sans_cle_documents_leve(self):
        _patch(self, worker.urllib.request, "urlopen",
               return_value=_resp(_json({"autre": 1})))
        with self.assertRaisesRegex(RuntimeError, "index : reponse illisible"):
            worker.lightrag_doc_ids("insert_1")


class LightragDeleteTests(unittest.TestCase):
    def setUp(self):
        _patch(self, config, "LIGHTRAG_URL", new=LIGHTRAG)
        _patch(self, config, "lightrag_api_key", return_value="")

    def test_methode_corps_et_statut(self):
        urlopen = _patch(self, worker.urllib.request, "urlopen",
                         return_value=_resp(_json({"status": "deletion_started"})))
        status = worker.lightrag_delete(["doc-a"])
        self.assertEqual(status, "deletion_started")
        req = urlopen.call_args.args[0]
        self.assertEqual(req.get_method(), "DELETE")
        self.assertEqual(req.full_url, f"{LIGHTRAG}/documents/delete_document")
        self.assertEqual(req.data, json.dumps({
            "doc_ids": ["doc-a"], "delete_file": False, "delete_llm_cache": True,
        }).encode("utf-8"))
        self.assertEqual(urlopen.call_args.kwargs["timeout"], 60)

    def test_statuts_rendus(self):
        for status in ("busy", "not_allowed"):
            with self.subTest(status=status):
                _patch(self, worker.urllib.request, "urlopen",
                       return_value=_resp(_json({"status": status})))
                self.assertEqual(worker.lightrag_delete(["doc-a"]), status)

    def test_cle_api_presente(self):
        _patch(self, config, "lightrag_api_key", return_value="s3cret")
        urlopen = _patch(self, worker.urllib.request, "urlopen",
                         return_value=_resp(_json({"status": "busy"})))
        worker.lightrag_delete(["doc-a"])
        req = urlopen.call_args.args[0]
        self.assertEqual(req.get_header("X-api-key"), "s3cret")

    def test_erreur_http_leve(self):
        _patch(self, worker.urllib.request, "urlopen", side_effect=_http_error(503))
        with self.assertRaisesRegex(RuntimeError, "index : HTTP 503"):
            worker.lightrag_delete(["doc-a"])

    def test_erreur_reseau_leve(self):
        _patch(self, worker.urllib.request, "urlopen",
               side_effect=urllib.error.URLError("hote injoignable"))
        with self.assertRaisesRegex(RuntimeError, "index : hote injoignable"):
            worker.lightrag_delete(["doc-a"])

    def test_reponse_illisible_leve(self):
        _patch(self, worker.urllib.request, "urlopen", return_value=_resp(b"<html>"))
        with self.assertRaisesRegex(RuntimeError, "index : reponse illisible"):
            worker.lightrag_delete(["doc-a"])


class VaultFileTests(unittest.TestCase):
    def setUp(self):
        self.root = _vault(self)

    def test_note_sous_sources(self):
        self.assertEqual(worker.vault_file(SOURCE), self.root / SOURCE)

    def test_original_sous_originals(self):
        self.assertEqual(worker.vault_file(ORIGINAL), self.root / ORIGINAL)

    def test_none_et_chaine_vide(self):
        self.assertIsNone(worker.vault_file(None))
        self.assertIsNone(worker.vault_file(""))

    def test_remontee_relative_refusee(self):
        self.assertIsNone(worker.vault_file("../x.md"))
        self.assertIsNone(worker.vault_file("sources/../../x.md"))

    def test_absolu_hors_vault_refuse(self):
        self.assertIsNone(worker.vault_file(str(self.root.parent / "hors.md")))

    def test_autre_racine_refusee(self):
        self.assertIsNone(worker.vault_file("daily/x.md"))

    def test_dossier_lui_meme_refuse(self):
        self.assertIsNone(worker.vault_file("sources"))
        self.assertIsNone(worker.vault_file("originals/"))

    def test_lien_symbolique_qui_sort_refuse(self):
        outside = self.root.parent / "hors"
        outside.mkdir()
        (self.root / "sources" / "lien").symlink_to(outside, target_is_directory=True)
        self.assertIsNone(worker.vault_file("sources/lien/x.md"))


class ForgetTests(unittest.TestCase):
    def setUp(self):
        self.root = _vault(self)
        self.faux = _fake_db(self)
        _patch(self, config, "LIGHTRAG_URL", new=LIGHTRAG)
        _patch(self, config, "lightrag_api_key", return_value="")
        self.urlopen = _patch(self, worker.urllib.request, "urlopen")
        for rel in (SOURCE, ORIGINAL):
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.root / SOURCE).write_text("note", encoding="utf-8")
        (self.root / ORIGINAL).write_bytes(b"%PDF")

    def _doc(self, **overrides) -> dict:
        doc = {"id": DOC_ID, "rag_track": "insert_1",
               "source_path": SOURCE, "original_path": ORIGINAL}
        doc.update(overrides)
        return doc

    def _index_answers(self, *responses):
        self.urlopen.side_effect = [_resp(data) for data in responses]

    def _indexed_then(self, status: str) -> bool:
        self._index_answers(
            _json({"documents": [{"id": "doc-1"}]}),
            _json({"status": status}),
        )
        return worker.forget(self._doc())

    def test_indexe_deletion_started_rend_false(self):
        self.assertFalse(self._indexed_then("deletion_started"))
        self.assertEqual(self.urlopen.call_count, 2)
        delete_req = self.urlopen.call_args_list[1].args[0]
        self.assertEqual(delete_req.get_method(), "DELETE")
        self.assertEqual(json.loads(delete_req.data)["doc_ids"], ["doc-1"])
        self.assertTrue((self.root / SOURCE).exists())
        self.assertTrue((self.root / ORIGINAL).exists())
        self.faux.remove.assert_not_called()

    def test_busy_rend_false(self):
        self.assertFalse(self._indexed_then("busy"))
        self.assertTrue((self.root / SOURCE).exists())
        self.assertTrue((self.root / ORIGINAL).exists())
        self.faux.remove.assert_not_called()

    def test_not_allowed_leve(self):
        with self.assertRaisesRegex(RuntimeError, "not_allowed"):
            self._indexed_then("not_allowed")
        self.assertTrue((self.root / SOURCE).exists())
        self.faux.remove.assert_not_called()

    def test_index_deja_vide_supprime_fichiers_et_ligne(self):
        self._index_answers(_json({"documents": []}))
        self.assertTrue(worker.forget(self._doc()))
        self.assertFalse((self.root / SOURCE).exists())
        self.assertFalse((self.root / ORIGINAL).exists())
        self.assertEqual(self.urlopen.call_count, 1)
        self.faux.remove.assert_called_once_with(DOC_ID)

    def test_fichiers_deja_absents(self):
        (self.root / SOURCE).unlink()
        (self.root / ORIGINAL).unlink()
        self._index_answers(_json({"documents": []}))
        self.assertTrue(worker.forget(self._doc()))
        self.faux.remove.assert_called_once_with(DOC_ID)

    def test_sans_rag_track_aucun_appel_reseau(self):
        self.assertTrue(worker.forget(self._doc(rag_track=None)))
        self.urlopen.assert_not_called()
        self.assertFalse((self.root / SOURCE).exists())
        self.assertFalse((self.root / ORIGINAL).exists())
        self.faux.remove.assert_called_once_with(DOC_ID)

    def test_lightrag_non_configure_aucun_appel_reseau(self):
        _patch(self, config, "LIGHTRAG_URL", new="")
        self.assertTrue(worker.forget(self._doc()))
        self.urlopen.assert_not_called()
        self.assertFalse((self.root / SOURCE).exists())
        self.faux.remove.assert_called_once_with(DOC_ID)

    def test_original_hors_vault_non_supprime_mais_ligne_supprimee(self):
        outside = self.root.parent / "secret.pdf"
        outside.write_bytes(b"secret")
        self.assertTrue(worker.forget(self._doc(rag_track=None,
                                                original_path="../secret.pdf")))
        self.assertTrue(outside.exists())
        self.assertFalse((self.root / SOURCE).exists())
        self.faux.remove.assert_called_once_with(DOC_ID)


class RunForeverTests(unittest.TestCase):
    def setUp(self):
        self.stop = threading.Event()
        self.faux = _fake_db(self)
        self.faux.requeue_stale = mock.Mock(return_value=0)
        self.faux.claim = mock.Mock(return_value=None)
        _patch(self, config, "LIGHTRAG_URL", new="")

    def test_erreur_de_suppression_notee(self):
        doc = {"id": DOC_ID, "rag_track": None, "source_path": None, "original_path": None}

        def claim_deleting(*args, **kwargs):
            self.stop.set()
            return doc

        self.faux.claim_deleting = mock.Mock(side_effect=claim_deleting)
        self.faux.remove = mock.Mock(side_effect=RuntimeError("base KO"))
        self.faux.delete_error = mock.Mock()
        worker.run_forever(self.stop)
        self.faux.delete_error.assert_called_once_with(DOC_ID, "base KO")

    def test_queued_reste_prioritaire(self):
        self.faux.claim = mock.Mock(return_value={"id": DOC_ID})
        self.faux.claim_deleting = mock.Mock(return_value=None)
        _patch(self, worker, "process", side_effect=lambda doc: self.stop.set())
        worker.run_forever(self.stop)
        self.faux.claim_deleting.assert_not_called()


if __name__ == "__main__":
    unittest.main()
