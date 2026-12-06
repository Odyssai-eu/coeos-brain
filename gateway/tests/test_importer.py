"""Tests de importer.py : reprise d une memoire existante dans le vault.

Vault et source temporaires, faux module db qui tient les lignes wiki closes comme
la vraie base (meme empreinte), pour verifier que le wiki de nuit ne recompile
rien de ce qui a ete repris.
"""
from __future__ import annotations

import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

GATEWAY_DIR = Path(__file__).resolve().parent.parent
if str(GATEWAY_DIR) not in sys.path:
    sys.path.insert(0, str(GATEWAY_DIR))

import config  # noqa: E402
import importer  # noqa: E402
import wiki  # noqa: E402

OLD_LOG = (
    "# Daily Log: 2026-11-20\n\n## Sessions\n\n"
    "### Session (09:00) - Sauvegarde\n\n**Decisions Made:** la sauvegarde part a 3h.\n\n"
    "### Session (10:00) - Reseau\n\n**Context:** le NAS change d adresse.\n"
)
ARTICLE = '---\ntitle: "Sauvegarde nocturne"\n---\n\n# Sauvegarde nocturne\n\nElle part a 3h.\n'


def _fake_db():
    module = types.ModuleType("db")
    rows: dict[str, dict] = {}

    def record_compiled(space, sha, origin, title, meta):
        if sha in rows:
            return False
        rows[sha] = {"space": space, "origin": origin, "title": title, "meta": meta}
        return True

    def wiki_entries():
        return {e for row in rows.values() for e in row["meta"]["entries"]}

    module.rows = rows
    module.record_compiled = mock.Mock(side_effect=record_compiled)
    module.wiki_entries = mock.Mock(side_effect=wiki_entries)
    module.enqueue = mock.Mock(return_value=({}, True))
    return module


class ImporterTests(unittest.TestCase):

    def setUp(self):
        base = tempfile.TemporaryDirectory()
        self.addCleanup(base.cleanup)
        self.vault = Path(base.name) / "vault"
        self.src = Path(base.name) / "source"
        self.vault.mkdir()
        patcher = mock.patch.object(config, "VAULT_DIR", self.vault)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.db = _fake_db()
        dbpatch = mock.patch.dict(sys.modules, {"db": self.db})
        dbpatch.start()
        self.addCleanup(dbpatch.stop)

    def put(self, root: Path, rel: str, text: str) -> Path:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_journal_repris_jamais_recompile(self):
        self.put(self.src, "daily/2026-11-20.md", OLD_LOG)
        report = importer.run(self.src)
        self.assertEqual((report["journaux"], report["entrees"]), (1, 2))
        self.assertEqual((self.vault / "daily/2026-11-20.md").read_text(encoding="utf-8"), OLD_LOG)
        # Le wiki de nuit ne trouve rien a compiler dans un jour repris.
        self.assertEqual(wiki.due("2026-12-06", self.db.wiki_entries()), [])
        # La ligne close a l empreinte que wiki.enqueue_due aurait calculee.
        ids = [fp for fp, _ in wiki.entries("2026-11-20", OLD_LOG)]
        self.assertIn(wiki.wiki_sha("2026-11-20", ids), self.db.rows)

    def test_un_jour_de_la_box_reste_a_compiler(self):
        self.put(self.src, "daily/2026-11-20.md", OLD_LOG)
        importer.run(self.src)
        self.put(self.vault, "daily/2026-12-05.md",
                 "# 2026-12-05\n\n### Session (11:00) - Box\n\nLa box tourne.\n")
        due = wiki.due("2026-12-06", self.db.wiki_entries())
        self.assertEqual([d["day"] for d in due], ["2026-12-05"])

    def test_rien_n_est_ecrase(self):
        self.put(self.vault, "daily/2026-11-20.md", "journal de la box\n")
        self.put(self.vault, "knowledge/concepts/sauvegarde.md", "fiche de la box\n")
        self.put(self.src, "daily/2026-11-20.md", OLD_LOG)
        self.put(self.src, "knowledge/concepts/sauvegarde.md", ARTICLE)
        report = importer.run(self.src)
        self.assertEqual((report["journaux"], report["articles"]), (0, 0))
        self.assertEqual(sorted(report["ignores"]),
                         ["daily/2026-11-20.md", "knowledge/concepts/sauvegarde.md"])
        self.assertEqual((self.vault / "daily/2026-11-20.md").read_text(), "journal de la box\n")
        self.assertEqual((self.vault / "knowledge/concepts/sauvegarde.md").read_text(),
                         "fiche de la box\n")
        self.db.record_compiled.assert_not_called()

    def test_articles_repris_et_index_recalcule(self):
        self.put(self.src, "knowledge/concepts/sauvegarde.md", ARTICLE)
        self.put(self.src, "knowledge/connections/nas-et-sauvegarde.md", ARTICLE)
        self.put(self.src, "knowledge/index.md", "ancien index\n")
        self.put(self.src, "knowledge/log.md", "ancien log\n")
        self.put(self.src, "knowledge/.obsidian/app.json", "{}")
        report = importer.run(self.src)
        self.assertEqual(report["articles"], 2)
        self.assertTrue((self.vault / "knowledge/connections/nas-et-sauvegarde.md").is_file())
        self.assertFalse((self.vault / "knowledge/log.md").exists())
        self.assertFalse((self.vault / "knowledge/.obsidian").exists())
        index = (self.vault / "knowledge/index.md").read_text(encoding="utf-8")
        self.assertNotIn("ancien index", index)
        self.assertIn("Sauvegarde nocturne", index)

    def test_rejouable(self):
        self.put(self.src, "daily/2026-11-20.md", OLD_LOG)
        self.put(self.src, "knowledge/concepts/sauvegarde.md", ARTICLE)
        importer.run(self.src)
        second = importer.run(self.src)
        self.assertEqual((second["journaux"], second["articles"]), (0, 0))
        self.assertEqual(len(self.db.rows), 1)

    def test_fichiers_hors_format_ignores(self):
        self.put(self.src, "daily/notes-diverses.md", "pas un jour\n")
        self.put(self.src, "daily/2026-11-21.md", "# 2026-11-21\n\nsans entree\n")
        report = importer.run(self.src)
        self.assertEqual((report["journaux"], report["entrees"]), (1, 0))
        self.assertFalse((self.vault / "daily/notes-diverses.md").exists())
        self.db.record_compiled.assert_not_called()

    def test_source_absente(self):
        with self.assertRaises(SystemExit):
            importer.run(self.src / "absent")


if __name__ == "__main__":
    unittest.main()
