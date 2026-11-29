"""Tests du traitement d'une session par le worker (worker.process_session).

`db` et `sessions` sont de faux modules installes dans sys.modules le temps de chaque
test : ni base, ni reseau, ni modele.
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
ENTRY = "**Context:** essai\n\n**Decisions Made:**\n- garder la file unique"


def _doc(**meta) -> dict:
    base = {"context": "**User:** bonjour\n", "project": "coeos-brain",
            "session_id": "abc", "event": "SessionEnd"}
    base.update(meta)
    return {"id": DOC_ID, "kind": "session", "space": "perso", "sha256": "0" * 64,
            "title": "Session coeos-brain", "origin": "abc", "meta": base,
            "created_at": datetime(2026, 11, 29, 17, 5, tzinfo=timezone.utc)}


class ProcessSessionTests(unittest.TestCase):
    def setUp(self):
        self.db = types.ModuleType("db")
        self.db.finish_session = mock.Mock()
        self.db.finish = mock.Mock()
        self.db.set_paths = mock.Mock()
        self.sessions = types.ModuleType("sessions")
        self.sessions.summarize = mock.Mock(return_value=ENTRY)
        self.sessions.write_entry = mock.Mock(return_value="daily/2026-11-29.md")
        patcher = mock.patch.dict(sys.modules, {"db": self.db, "sessions": self.sessions})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_entree_ecrite_au_journal_puis_session_close(self):
        worker.process(_doc())
        self.sessions.summarize.assert_called_once_with("**User:** bonjour\n")
        entry, when, project = self.sessions.write_entry.call_args.args
        self.assertEqual(entry, ENTRY)
        self.assertEqual(project, "coeos-brain")
        # L heure est celle de l arrivee de la session, en heure locale.
        self.assertEqual(when.astimezone(timezone.utc),
                         datetime(2026, 11, 29, 17, 5, tzinfo=timezone.utc))
        self.db.finish_session.assert_called_once_with(DOC_ID, "entry", "daily/2026-11-29.md")
        # Une session ne passe ni par la conversion ni par l index.
        self.db.finish.assert_not_called()
        self.db.set_paths.assert_not_called()

    def test_rien_a_retenir_aucune_ecriture(self):
        self.sessions.summarize.return_value = None
        worker.process(_doc())
        self.sessions.write_entry.assert_not_called()
        self.db.finish_session.assert_called_once_with(DOC_ID, "nothing", None)

    def test_conversation_absente_echec_sans_appel_au_modele(self):
        with self.assertRaises(RuntimeError):
            worker.process(_doc(context="  "))
        self.sessions.summarize.assert_not_called()
        self.db.finish_session.assert_not_called()

    def test_meta_absent_echec(self):
        doc = _doc()
        doc["meta"] = None
        with self.assertRaises(RuntimeError):
            worker.process(doc)

    def test_echec_du_modele_remonte_et_rien_n_est_clos(self):
        self.sessions.summarize.side_effect = RuntimeError("résumé : HTTP 402")
        with self.assertRaises(RuntimeError):
            worker.process(_doc())
        self.sessions.write_entry.assert_not_called()
        self.db.finish_session.assert_not_called()

    def test_projet_absent_nom_par_defaut(self):
        doc = _doc()
        del doc["meta"]["project"]
        worker.process(doc)
        self.assertEqual(self.sessions.write_entry.call_args.args[2], "session")


if __name__ == "__main__":
    unittest.main()
