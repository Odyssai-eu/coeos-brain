"""Tests du traitement d'une ligne wiki par le worker (worker.process) et de la mise
en file periodique du wiki quand la file est vide (worker.run_forever).

`db`, `wiki` et `convert` sont de faux modules installes dans sys.modules le temps
de chaque test : ni base, ni modele, ni conversion. time.monotonic est remplace par
une horloge factice ; l'evenement d'arret ne dort jamais.
"""
from __future__ import annotations

import sys
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

GATEWAY_DIR = Path(__file__).resolve().parent.parent
if str(GATEWAY_DIR) not in sys.path:
    sys.path.insert(0, str(GATEWAY_DIR))

import worker  # noqa: E402

DOC_ID = "7c9e6679-7425-40de-944b-e07fc1f90ae7"


def _doc() -> dict:
    return {"id": DOC_ID, "kind": "wiki", "space": "perso", "sha256": "1" * 64,
            "title": "Wiki du 2026-11-29", "origin": "daily/2026-11-29.md",
            "meta": {"day": "2026-11-29", "entries": ["abc"]},
            "created_at": datetime(2026, 11, 30, 8, 0, tzinfo=timezone.utc)}


def _faux_module(nom: str, **attributs) -> types.ModuleType:
    module = types.ModuleType(nom)
    for cle, valeur in attributs.items():
        setattr(module, cle, valeur)
    return module


class ProcessWikiTests(unittest.TestCase):
    def setUp(self):
        self.db = _faux_module("db", finish=mock.Mock(), finish_session=mock.Mock(),
                               set_paths=mock.Mock())
        self.convert = _faux_module("convert", convert_file=mock.Mock(),
                                    convert_url=mock.Mock(), html_to_markdown=mock.Mock())
        self.wiki = _faux_module("wiki", process=mock.Mock(), enqueue_due=mock.Mock(return_value=0))
        patcher = mock.patch.dict(sys.modules, {"db": self.db, "convert": self.convert,
                                                "wiki": self.wiki})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_ligne_wiki_passee_a_wiki_process(self):
        doc = _doc()
        worker.process(doc)
        self.wiki.process.assert_called_once_with(doc)

    def test_ni_conversion_ni_finish(self):
        worker.process(_doc())
        self.db.finish.assert_not_called()
        self.db.finish_session.assert_not_called()
        self.db.set_paths.assert_not_called()
        self.convert.convert_file.assert_not_called()
        self.convert.convert_url.assert_not_called()

    def test_echec_du_wiki_remonte_au_worker(self):
        self.wiki.process.side_effect = RuntimeError("wiki : journal du 2026-11-29 introuvable")
        with self.assertRaises(RuntimeError):
            worker.process(_doc())
        self.db.finish.assert_not_called()


class _ArretFactice:
    """Evenement d'arret : is_set rend False `tours` fois, puis True. wait ne dort pas
    et fait avancer l'horloge factice de `pas` secondes."""

    def __init__(self, tours: int, horloge: list[float], pas: float = 0.0):
        self.tours = tours
        self.horloge = horloge
        self.pas = pas
        self.attentes: list[float] = []

    def is_set(self) -> bool:
        if self.tours <= 0:
            return True
        self.tours -= 1
        return False

    def wait(self, delai: float | None = None) -> None:
        self.attentes.append(delai)
        self.horloge[0] += self.pas


class RunForeverWikiTests(unittest.TestCase):
    def setUp(self):
        self.horloge = [0.0]
        self.db = _faux_module(
            "db",
            requeue_stale=mock.Mock(return_value=0),
            claim=mock.Mock(return_value=None),
            claim_deleting=mock.Mock(return_value=None),
        )
        self.wiki = _faux_module("wiki", enqueue_due=mock.Mock(return_value=0),
                                 process=mock.Mock())
        patcher = mock.patch.dict(sys.modules, {"db": self.db, "wiki": self.wiki})
        patcher.start()
        self.addCleanup(patcher.stop)
        monotonic = mock.patch.object(worker.time, "monotonic",
                                      side_effect=lambda: self.horloge[0])
        monotonic.start()
        self.addCleanup(monotonic.stop)
        occupe = mock.patch.object(worker, "index_busy", return_value=False)
        self.index_busy = occupe.start()
        self.addCleanup(occupe.stop)

    def test_index_occupe_aucun_travail_pris(self):
        self.index_busy.side_effect = [True, True, False]
        self.db.claim.return_value = _doc()
        arret = _ArretFactice(tours=3, horloge=self.horloge)
        with mock.patch.object(worker, "process") as process:
            worker.run_forever(arret)
        self.db.claim.assert_called_once_with()
        process.assert_called_once()
        self.assertEqual(arret.attentes, [worker.INDEX_POLL_SECONDS] * 2)

    def test_pause_apres_un_document_envoye_a_l_index(self):
        self.db.claim.return_value = {**_doc(), "kind": "text"}
        arret = _ArretFactice(tours=1, horloge=self.horloge)
        with mock.patch.object(worker, "process"):
            worker.run_forever(arret)
        self.assertEqual(arret.attentes, [worker.INDEX_POLL_SECONDS])

    def test_file_vide_met_en_file_puis_attend_cinq_minutes(self):
        instants: list[float] = []

        def enqueue():
            instants.append(self.horloge[0])
            return 0

        self.wiki.enqueue_due.side_effect = enqueue
        # Une seconde de worker = 60 s d'horloge : le premier passage est a t=0,
        # le suivant doit attendre WIKI_EVERY_SECONDS (300 s), soit au tour 6.
        worker.run_forever(_ArretFactice(tours=7, horloge=self.horloge, pas=60.0))
        self.assertEqual(instants, [0.0, float(worker.WIKI_EVERY_SECONDS)])

    def test_ligne_ajoutee_sans_attente(self):
        self.wiki.enqueue_due.return_value = 1
        arret = _ArretFactice(tours=1, horloge=self.horloge)
        with self.assertLogs("gateway.worker", level="INFO"):
            worker.run_forever(arret)
        self.wiki.enqueue_due.assert_called_once_with()
        self.assertEqual(arret.attentes, [])

    def test_exception_de_enqueue_due_journalisee_la_boucle_continue(self):
        self.wiki.enqueue_due.side_effect = RuntimeError("base absente")
        arret = _ArretFactice(tours=3, horloge=self.horloge)
        with self.assertLogs("gateway.worker", level="ERROR"):
            worker.run_forever(arret)
        self.wiki.enqueue_due.assert_called_once_with()
        self.assertEqual(self.db.claim.call_count, 3)
        self.assertEqual(arret.attentes, [2, 2, 2])

    def test_file_non_vide_pas_de_mise_en_file(self):
        self.db.claim.return_value = _doc()
        with mock.patch.object(worker, "process") as process:
            worker.run_forever(_ArretFactice(tours=3, horloge=self.horloge))
        self.assertEqual(process.call_count, 3)
        self.wiki.enqueue_due.assert_not_called()


class IndexBusyTests(unittest.TestCase):
    def _busy(self, **reponse) -> bool:
        with mock.patch.object(worker.config, "LIGHTRAG_URL", "http://index.test"), \
                mock.patch.object(worker.config, "lightrag_api_key", return_value=""), \
                mock.patch.object(worker.urllib.request, "urlopen", **reponse):
            return worker.index_busy()

    def _corps(self, corps: bytes) -> bool:
        reponse = mock.MagicMock()
        reponse.__enter__.return_value.read.return_value = corps
        return self._busy(return_value=reponse)

    def test_etat_lu_dans_la_reponse(self):
        self.assertTrue(self._corps(b'{"busy": true}'))
        self.assertFalse(self._corps(b'{"busy": false}'))

    def test_index_absent_ou_illisible_ne_bloque_pas(self):
        self.assertFalse(self._busy(side_effect=OSError("absent")))
        self.assertFalse(self._corps(b"<html>"))


if __name__ == "__main__":
    unittest.main()
