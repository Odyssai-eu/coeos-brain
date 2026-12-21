"""Tests de memory.py : vault temporaire, LightRAG moque, aucun reseau."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

GATEWAY_DIR = Path(__file__).resolve().parent.parent
if str(GATEWAY_DIR) not in sys.path:
    sys.path.insert(0, str(GATEWAY_DIR))

import config  # noqa: E402
import memory  # noqa: E402

RAG_EXAMPLE = """Document Chunks (Each entry has a reference_id refer to the `Reference Document List`):

```json
{"reference_id": "2", "content": "# TEST gateway arret PDF\\n\\nTEST gateway : arret..."}
{"reference_id": "1", "content": "Au niveau europeen..."}
```

Reference Document List (Each entry starts with a [reference_id] that corresponds to entries in the Document Chunks):

```
[1] sources/perso/2026-11/identifiant-europeen-de-la-jurisprudence-5a68812f.md
[2] sources/perso/2026-11/test-gateway-arret-pdf-f73a07ac.md
```"""

LONG_TEXT = "Décision : on garde le vault en Markdown pour la mémoire partagée."


def _response(payload):
    """Faux retour de urllib.request.urlopen (gestionnaire de contexte)."""
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
    response = mock.MagicMock()
    response.read.return_value = body
    context = mock.MagicMock()
    context.__enter__.return_value = response
    context.__exit__.return_value = False
    return context


class VaultTestCase(unittest.TestCase):
    """Vault temporaire, dossier exterieur au vault, LightRAG sans reponse par defaut."""

    def setUp(self):
        base = tempfile.TemporaryDirectory()
        self.addCleanup(base.cleanup)
        self.base = Path(base.name)
        self.vault = self.base / "vault"
        self.vault.mkdir()
        self.outside = self.base / "outside"
        self.outside.mkdir()

        for patcher in (
            mock.patch.object(config, "VAULT_DIR", self.vault),
            mock.patch.object(config, "LIGHTRAG_URL", "http://lightrag.test:8767"),
            mock.patch.object(config, "lightrag_api_key", return_value=""),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        self.urlopen = mock.patch("urllib.request.urlopen").start()
        self.addCleanup(mock.patch.stopall)
        self.urlopen.return_value = _response({"response": memory.NO_CTX})

    def write(self, rel, text):
        path = self.vault / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path


class ParseRagContextTests(unittest.TestCase):
    def test_exemple_reel(self):
        passages = memory.parse_rag_context(RAG_EXAMPLE)
        self.assertEqual(passages, [
            {"path": "sources/perso/2026-11/test-gateway-arret-pdf-f73a07ac.md",
             "content": "# TEST gateway arret PDF\n\nTEST gateway : arret..."},
            {"path": "sources/perso/2026-11/identifiant-europeen-de-la-jurisprudence-5a68812f.md",
             "content": "Au niveau europeen..."},
        ])

    def test_texte_sans_passage(self):
        # Un message de LightRAG n est pas un passage de document.
        self.assertEqual(memory.parse_rag_context("Texte libre sans JSON."), [])

    def test_texte_vide(self):
        self.assertEqual(memory.parse_rag_context(""), [])
        self.assertEqual(memory.parse_rag_context("   \n "), [])

    def test_passage_sans_reference(self):
        text = '{"reference_id": "9", "content": "Orphelin."}'
        self.assertEqual(memory.parse_rag_context(text),
                         [{"path": "", "content": "Orphelin."}])

    def test_ligne_json_illisible_ignoree(self):
        text = '{"reference_id": "1", "content": "Coupe'  + "\n" + \
               '{"reference_id": "1", "content": "Valide."}\n[1] sources/a.md'
        self.assertEqual(memory.parse_rag_context(text),
                         [{"path": "sources/a.md", "content": "Valide."}])


class RagChunksTests(VaultTestCase):
    def test_requete_et_passages(self):
        self.urlopen.return_value = _response({"response": RAG_EXAMPLE})
        chunks = memory.rag_chunks("pipeline", 3)
        self.assertEqual(len(chunks), 2)
        request = self.urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "http://lightrag.test:8767/query")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(json.loads(request.data), {
            "query": "pipeline", "mode": "naive", "top_k": 3, "chunk_top_k": 3,
            "only_need_context": True})
        headers = {k.lower(): v for k, v in request.header_items()}
        self.assertEqual(headers["content-type"], "application/json")
        self.assertNotIn("x-api-key", headers)
        self.assertEqual(self.urlopen.call_args.kwargs["timeout"], 20)

    def test_cle_api_envoyee(self):
        self.urlopen.return_value = _response({"response": RAG_EXAMPLE})
        with mock.patch.object(config, "lightrag_api_key", return_value="cle-test"):
            memory.rag_chunks("pipeline", 3)
        request = self.urlopen.call_args.args[0]
        headers = {k.lower(): v for k, v in request.header_items()}
        self.assertEqual(headers["x-api-key"], "cle-test")

    def test_sans_resultat(self):
        self.urlopen.return_value = _response({"response": memory.NO_CTX})
        self.assertEqual(memory.rag_chunks("rien", 3), [])
        # Reponse reelle de LightRAG 1.4.16 sur un index vide.
        self.urlopen.return_value = _response({"response": (
            "Sorry, I'm not able to provide an answer to that question.[no-context]")})
        self.assertEqual(memory.rag_chunks("rien", 3), [])
        self.urlopen.return_value = _response({"response": ""})
        self.assertEqual(memory.rag_chunks("rien", 3), [])

    def test_erreur_reseau_journalisee(self):
        self.urlopen.side_effect = urllib.error.URLError("refusé")
        with self.assertLogs("gateway.memory", level="WARNING"):
            self.assertEqual(memory.rag_chunks("pipeline", 3), [])

    def test_json_invalide(self):
        self.urlopen.return_value = _response(b"pas du json")
        with self.assertLogs("gateway.memory", level="WARNING"):
            self.assertEqual(memory.rag_chunks("pipeline", 3), [])

    def test_limite_de_passages(self):
        self.urlopen.return_value = _response({"response": RAG_EXAMPLE})
        self.assertEqual(len(memory.rag_chunks("pipeline", 1)), 1)


class SearchTests(VaultTestCase):
    def test_wiki_seul(self):
        self.write("knowledge/concepts/rag-pipeline.md",
                   "---\ntitle: Pipeline RAG\nupdated: 2026-11-20\n---\n\n"
                   "# Pipeline RAG\n\nLe pipeline RAG decoupe les documents.\n")
        out = memory.search("pipeline rag")
        self.assertIn("## Notes du wiki et du journal", out)
        self.assertIn("### Pipeline RAG", out)
        self.assertIn("note: knowledge/concepts/rag-pipeline.md | mis à jour: 2026-11-20", out)
        self.assertIn("Le pipeline RAG decoupe les documents.", out)
        self.assertNotIn("## Passages des documents", out)
        self.assertTrue(out.endswith("Lire une note en entier : memory_read avec son chemin."))

    def test_rag_seul(self):
        self.urlopen.return_value = _response({"response": RAG_EXAMPLE})
        out = memory.search("arret pdf")
        self.assertNotIn("## Notes du wiki", out)
        self.assertIn("## Passages des documents (LightRAG)", out)
        self.assertIn("### sources/perso/2026-11/test-gateway-arret-pdf-f73a07ac.md", out)
        self.assertIn("# TEST gateway arret PDF TEST gateway : arret...", out)

    def test_wiki_et_rag(self):
        self.write("knowledge/concepts/arret.md", "# Arret\n\nNote sur l arret du gateway.\n")
        self.urlopen.return_value = _response({"response": RAG_EXAMPLE})
        out = memory.search("arret gateway")
        self.assertIn("## Notes du wiki et du journal", out)
        self.assertIn("## Passages des documents (LightRAG)", out)
        self.assertLess(out.index("## Notes"), out.index("## Passages"))

    def test_rien(self):
        self.write("knowledge/concepts/autre.md", "Un texte sans rapport.\n")
        self.assertEqual(memory.search("zzqx"), "Aucun résultat pour « zzqx ».")

    def test_query_vide(self):
        with self.assertRaisesRegex(memory.ToolError, "query est vide"):
            memory.search("   ")

    def test_accents_trouvent_sans_accents(self):
        self.write("knowledge/concepts/memoire.md",
                   "---\ntitle: Mémoire partagée\n---\n\nLe journal de la mémoire.\n")
        out = memory.search("memoire")
        self.assertIn("### Mémoire partagée", out)
        out = memory.search("mémoire")
        self.assertIn("### Mémoire partagée", out)

    def test_limit_borne(self):
        for name in ("un", "deux", "trois", "quatre"):
            self.write(f"knowledge/concepts/alpha-{name}.md",
                       f"---\ntitle: Alpha {name}\n---\n\nTexte alpha.\n")
        self.assertEqual(memory.search("alpha", limit=2).count("note: knowledge/"), 2)
        self.assertEqual(memory.search("alpha", limit=0).count("note: knowledge/"), 1)
        self.assertEqual(memory.search("alpha", limit=99).count("note: knowledge/"), 4)

    def test_sources_jamais_parcouru(self):
        self.write("sources/perso/2026-11/alpha.md", "alpha " * 50 + "\n")
        self.assertEqual(memory.search("alpha"), "Aucun résultat pour « alpha ».")

    def test_journal_inclus_et_index_exclu(self):
        self.write("daily/2026-11-29.md", "# Daily Log: 2026-11-29\n\n"
                   "### Capture (10:00) — chat\n\nDécision alpha prise ce jour.\n")
        self.write("knowledge/index.md", "| alpha | index |\n")
        self.write("knowledge/log.md", "alpha log\n")
        out = memory.search("alpha")
        self.assertIn("note: daily/2026-11-29.md | mis à jour: ?", out)
        self.assertNotIn("index.md", out)
        self.assertNotIn("log.md", out)

    def test_extrait_si_different_du_resume(self):
        self.write("knowledge/concepts/detail.md",
                   "Résumé général du sujet.\n\nDétail : la clé alpha sert au test.\n")
        out = memory.search("alpha")
        self.assertIn("Extrait : Détail : la clé alpha sert au test.", out)

    def test_vault_vide(self):
        self.assertEqual(memory.search("pipeline"), "Aucun résultat pour « pipeline ».")


class ReadTests(VaultTestCase):
    def setUp(self):
        super().setUp()
        self.write("knowledge/concepts/rag-pipeline.md",
                   "---\ntitle: Pipeline RAG\n---\n\nCorps de la note.\n")

    def test_chemin_complet(self):
        self.assertIn("Corps de la note.", memory.read("knowledge/concepts/rag-pipeline.md"))

    def test_sans_md(self):
        self.assertIn("Corps de la note.", memory.read("knowledge/concepts/rag-pipeline"))

    def test_crochets(self):
        self.assertIn("Corps de la note.", memory.read("[[knowledge/concepts/rag-pipeline]]"))

    def test_ancien_identifiant(self):
        self.assertIn("Corps de la note.", memory.read("concepts/rag-pipeline"))
        self.assertIn("Corps de la note.", memory.read("concepts/rag-pipeline.md"))

    def test_par_titre(self):
        self.assertIn("Corps de la note.", memory.read("Pipeline RAG"))

    def test_daily_et_sources_lisibles(self):
        self.write("daily/2026-11-29.md", "# Daily Log\n\nJournal du jour.\n")
        self.write("sources/perso/2026-11/x-5a68812f.md", "Document importé.\n")
        self.assertIn("Journal du jour.", memory.read("daily/2026-11-29.md"))
        self.assertIn("Document importé.", memory.read("sources/perso/2026-11/x-5a68812f.md"))

    def test_racine_non_autorisee(self):
        self.write("notes/x.md", "Secret hors racines.\n")
        self.write("racine.md", "Secret a la racine.\n")
        for name in ("notes/x.md", "notes/x", "racine.md"):
            with self.subTest(name=name), self.assertRaisesRegex(
                    memory.ToolError, "Note introuvable"):
                memory.read(name)

    def test_chemin_relatif_qui_sort_du_vault(self):
        self.write("x.md", "placeholder\n")
        (self.outside / "secret.md").write_text("Secret exterieur.\n", encoding="utf-8")
        for name in ("../outside/secret.md", "../outside/secret",
                     "knowledge/../../outside/secret.md"):
            with self.subTest(name=name), self.assertRaisesRegex(
                    memory.ToolError, "Note introuvable"):
                memory.read(name)

    def test_chemin_absolu_hors_vault(self):
        secret = self.outside / "secret.md"
        secret.write_text("Secret exterieur.\n", encoding="utf-8")
        with self.assertRaisesRegex(memory.ToolError, "Note introuvable"):
            memory.read(str(secret))

    def test_lien_symbolique_hors_vault(self):
        secret = self.outside / "secret.md"
        secret.write_text("Secret exterieur.\n", encoding="utf-8")
        os.symlink(secret, self.vault / "knowledge" / "leak.md")
        with self.assertRaisesRegex(memory.ToolError, "Note introuvable"):
            memory.read("knowledge/leak.md")

    def test_introuvable(self):
        with self.assertRaisesRegex(memory.ToolError,
                                    r"Note introuvable : inconnue\. Utiliser memory_search\."):
            memory.read("inconnue")

    def test_path_vide(self):
        with self.assertRaisesRegex(memory.ToolError, "path est vide"):
            memory.read("  ")
        with self.assertRaisesRegex(memory.ToolError, "path est vide"):
            memory.read("[[]]")

    def test_troncature(self):
        self.write("knowledge/concepts/long.md", "a" * 60_500)
        text = memory.read("knowledge/concepts/long.md")
        self.assertEqual(text, "a" * 60_000 + "\n\n...(tronqué)")


class CaptureTests(VaultTestCase):
    def daily_files(self):
        return sorted((self.vault / "daily").glob("*.md"))

    def test_creation_du_journal(self):
        out = memory.capture(LONG_TEXT, "chat")
        self.assertEqual(len(self.daily_files()), 1)
        path = self.daily_files()[0]
        self.assertEqual(out, f"Ajouté à {path.name} ({len(LONG_TEXT)} caractères).")
        content = path.read_text(encoding="utf-8")
        self.assertTrue(content.startswith(
            f"# Daily Log: {path.stem}\n\n## Sessions\n\n## Memory Maintenance\n\n"))
        self.assertIn("### Capture (", content)
        self.assertIn(f"— chat\n\n{LONG_TEXT}\n\n", content)

    def test_ajout_a_un_journal_existant(self):
        memory.capture(LONG_TEXT, "chat")
        second = "Leçon : toujours vérifier le chemin avant d ecrire dans le vault."
        memory.capture(second, "cowork")
        content = self.daily_files()[0].read_text(encoding="utf-8")
        self.assertEqual(content.count("# Daily Log:"), 1)
        self.assertIn(LONG_TEXT, content)
        self.assertIn(second, content)
        self.assertIn("— cowork", content)

    def test_trop_court(self):
        with self.assertRaisesRegex(memory.ToolError,
                                    r"Entrée trop courte pour être utile \(39 caractères\)\."):
            memory.capture("x" * 39)
        memory.capture("y" * 40)  # 40 caracteres : accepte

    def test_trop_long(self):
        with self.assertRaisesRegex(memory.ToolError,
                                    r"Entrée trop longue \(8001 caractères, maximum 8000\)"):
            memory.capture("a" * 8001)

    def test_doublon(self):
        memory.capture(LONG_TEXT)
        self.assertEqual(memory.capture(LONG_TEXT),
                         "Déjà dans la mémoire : rien n'a été ajouté.")
        self.assertEqual(memory.capture("  " + LONG_TEXT.upper() + "  "),
                         "Déjà dans la mémoire : rien n'a été ajouté.")
        self.assertEqual(self.daily_files()[0].read_text(encoding="utf-8").count(LONG_TEXT), 1)

    def test_doublon_hors_des_sept_derniers_journaux(self):
        old = "Ancienne entrée unique, présente seulement dans le plus vieux journal."
        self.write("daily/2026-01-01.md", f"# Daily Log\n\n{old}\n")
        for day in range(2, 9):
            self.write(f"daily/2026-01-0{day}.md",
                       f"# Daily Log\n\nJournal sans rapport numéro {day}, assez long.\n")
        out = memory.capture(old)
        self.assertTrue(out.startswith("Ajouté à "))

    def test_source_nettoyee(self):
        memory.capture(LONG_TEXT, "Mon Source!!")
        self.assertIn("— monsource\n", self.daily_files()[0].read_text(encoding="utf-8"))

    def test_source_vide_ou_longue(self):
        memory.capture(LONG_TEXT, "")
        memory.capture("Deuxième entrée suffisamment longue pour passer le contrôle.", "a" * 25)
        content = self.daily_files()[0].read_text(encoding="utf-8")
        self.assertIn("— chat\n", content)
        self.assertIn("— " + "a" * 20 + "\n", content)
        self.assertNotIn("a" * 21, content)

    def test_vault_sans_knowledge_ni_daily(self):
        self.assertEqual(memory.capture(LONG_TEXT, "code").startswith("Ajouté à "), True)
        self.assertEqual(memory.search("gateway"), "Aucun résultat pour « gateway ».")
        with self.assertRaisesRegex(memory.ToolError, "Note introuvable"):
            memory.read("knowledge/concepts/absent.md")

    def test_ecritures_concurrentes(self):
        def worker(index):
            memory.capture(f"Note concurrente numéro {index:02d} " + "x" * 40, "chat")

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(5)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        content = self.daily_files()[0].read_text(encoding="utf-8")
        for index in range(5):
            self.assertEqual(content.count(f"Note concurrente numéro {index:02d} "), 1)


class FindTests(VaultTestCase):
    def test_wiki_seul(self):
        self.write("knowledge/concepts/rag-pipeline.md",
                   "---\ntitle: Pipeline RAG\nupdated: 2026-11-20\n---\n\n"
                   "# Pipeline RAG\n\nLe pipeline RAG decoupe les documents.\n")
        result = memory.find("pipeline rag")
        self.assertEqual(result["passages"], [])
        self.assertEqual(result["notes"], [{
            "path": "knowledge/concepts/rag-pipeline.md",
            "title": "Pipeline RAG",
            "updated": "2026-11-20",
            "summary": "Le pipeline RAG decoupe les documents.",
            "extract": "",
        }])

    def test_passages_seuls(self):
        self.urlopen.return_value = _response({"response": RAG_EXAMPLE})
        result = memory.find("arret pdf")
        self.assertEqual(result["notes"], [])
        self.assertEqual([p["path"] for p in result["passages"]], [
            "sources/perso/2026-11/test-gateway-arret-pdf-f73a07ac.md",
            "sources/perso/2026-11/identifiant-europeen-de-la-jurisprudence-5a68812f.md",
        ])
        self.assertEqual(result["passages"][0]["text"],
                         "# TEST gateway arret PDF TEST gateway : arret...")

    def test_les_deux(self):
        self.write("knowledge/concepts/arret.md", "# Arret\n\nNote sur l arret du gateway.\n")
        self.urlopen.return_value = _response({"response": RAG_EXAMPLE})
        result = memory.find("arret gateway")
        self.assertEqual(len(result["notes"]), 1)
        self.assertEqual(len(result["passages"]), 2)

    def test_rien(self):
        self.write("knowledge/concepts/autre.md", "Un texte sans rapport.\n")
        self.assertEqual(memory.find("zzqx"), {"notes": [], "passages": []})

    def test_query_vide(self):
        with self.assertRaisesRegex(memory.ToolError, "query est vide"):
            memory.find("   ")

    def test_extrait_vide_quand_il_repete_le_resume(self):
        self.write("knowledge/concepts/court.md", "Le pipeline est court.\n")
        note = memory.find("pipeline")["notes"][0]
        self.assertEqual(note["summary"], "Le pipeline est court.")
        self.assertEqual(note["extract"], "")

    def test_extrait_garde_si_different_du_resume(self):
        self.write("knowledge/concepts/detail.md",
                   "Résumé général du sujet.\n\nDétail : la clé alpha sert au test.\n")
        note = memory.find("alpha")["notes"][0]
        self.assertEqual(note["summary"], "Résumé général du sujet.")
        self.assertEqual(note["extract"], "Détail : la clé alpha sert au test.")

    def test_titre_du_passage_lu_dans_la_note(self):
        self.write("sources/perso/2026-11/test-gateway-arret-pdf-f73a07ac.md",
                   "---\ntitle: Rapport annuel\n---\n\nCorps du rapport.\n")
        self.urlopen.return_value = _response({"response": RAG_EXAMPLE})
        passage = memory.find("arret")["passages"][0]
        self.assertEqual(passage["title"], "Rapport annuel")

    def test_titre_de_repli_si_note_absente(self):
        self.urlopen.return_value = _response({"response": RAG_EXAMPLE})
        passage = memory.find("arret")["passages"][0]
        self.assertEqual(passage["title"], "test-gateway-arret-pdf-f73a07ac")

    def test_passage_sans_source(self):
        self.urlopen.return_value = _response(
            {"response": '{"reference_id": "9", "content": "Orphelin."}'})
        self.assertEqual(memory.find("orphelin")["passages"],
                         [{"path": "", "title": "", "text": "Orphelin."}])

    def test_limit_borne(self):
        for name in ("un", "deux", "trois", "quatre"):
            self.write(f"knowledge/concepts/alpha-{name}.md",
                       f"---\ntitle: Alpha {name}\n---\n\nTexte alpha.\n")
        self.assertEqual(len(memory.find("alpha", limit=2)["notes"]), 2)
        self.assertEqual(len(memory.find("alpha", limit=0)["notes"]), 1)
        self.assertEqual(len(memory.find("alpha", limit=99)["notes"]), 4)


class OpenNoteTests(VaultTestCase):
    NOTE = "---\ntitle: Pipeline RAG\n---\n\nCorps de la note.\n"

    def setUp(self):
        super().setUp()
        self.write("knowledge/concepts/rag-pipeline.md", self.NOTE)

    def test_chemin_complet(self):
        note = memory.open_note("knowledge/concepts/rag-pipeline.md")
        self.assertEqual(note, {
            "path": "knowledge/concepts/rag-pipeline.md",
            "title": "Pipeline RAG",
            "text": self.NOTE,
            "truncated": False,
            "version": memory.version_of(self.NOTE),
        })

    def test_version_du_texte_entier_meme_tronque(self):
        self.write("knowledge/concepts/long.md", "d" * 60_500)
        note = memory.open_note("knowledge/concepts/long.md")
        self.assertTrue(note["truncated"])
        self.assertEqual(note["version"], memory.version_of("d" * 60_500))
        self.assertNotEqual(note["version"], memory.version_of("d" * 60_000))

    def test_version_change_avec_le_texte(self):
        before = memory.open_note("knowledge/concepts/rag-pipeline.md")["version"]
        self.write("knowledge/concepts/rag-pipeline.md", self.NOTE + "Une ligne de plus.\n")
        after = memory.open_note("knowledge/concepts/rag-pipeline.md")["version"]
        self.assertNotEqual(before, after)
        self.assertEqual(
            after, memory.version_of(self.NOTE + "Une ligne de plus.\n"))


    def test_sans_md(self):
        self.assertEqual(memory.open_note("knowledge/concepts/rag-pipeline")["path"],
                         "knowledge/concepts/rag-pipeline.md")

    def test_crochets(self):
        self.assertEqual(memory.open_note("[[knowledge/concepts/rag-pipeline]]")["path"],
                         "knowledge/concepts/rag-pipeline.md")

    def test_ancien_identifiant(self):
        self.assertEqual(memory.open_note("concepts/rag-pipeline")["path"],
                         "knowledge/concepts/rag-pipeline.md")
        self.assertEqual(memory.open_note("concepts/rag-pipeline.md")["path"],
                         "knowledge/concepts/rag-pipeline.md")

    def test_par_titre(self):
        self.assertEqual(memory.open_note("Pipeline RAG")["path"],
                         "knowledge/concepts/rag-pipeline.md")

    def test_chemin_relatif_posix_daily(self):
        self.write("daily/2026-11-29.md", "# Daily Log\n\nJournal du jour.\n")
        note = memory.open_note("daily/2026-11-29.md")
        self.assertEqual(note["path"], "daily/2026-11-29.md")
        self.assertNotIn("\\", note["path"])

    def test_titre_de_repli(self):
        self.write("knowledge/concepts/sans-titre.md", "Pas de frontmatter.\n")
        note = memory.open_note("knowledge/concepts/sans-titre.md")
        self.assertEqual(note["title"], "sans-titre")

    def test_troncature(self):
        self.write("knowledge/concepts/long.md", "a" * 60_500)
        note = memory.open_note("knowledge/concepts/long.md")
        self.assertTrue(note["truncated"])
        self.assertEqual(note["text"], "a" * 60_000)

    def test_max_chars_explicite(self):
        self.write("knowledge/concepts/long.md", "b" * 1_500)
        short = memory.open_note("knowledge/concepts/long.md", 1_000)
        self.assertTrue(short["truncated"])
        self.assertEqual(short["text"], "b" * 1_000)
        full = memory.open_note("knowledge/concepts/long.md", memory.MAX_PAGE_CHARS)
        self.assertFalse(full["truncated"])
        self.assertEqual(full["text"], "b" * 1_500)

    def test_read_reste_identique(self):
        self.write("knowledge/concepts/long.md", "c" * 60_500)
        self.assertEqual(memory.read("knowledge/concepts/long.md"),
                         memory.open_note("knowledge/concepts/long.md")["text"]
                         + "\n\n...(tronqué)")

    def test_racine_non_autorisee(self):
        self.write("notes/x.md", "Secret hors racines.\n")
        for name in ("notes/x.md", "notes/x"):
            with self.subTest(name=name), self.assertRaisesRegex(
                    memory.ToolError, "Note introuvable"):
                memory.open_note(name)

    def test_hors_vault(self):
        self.write("x.md", "placeholder\n")
        (self.outside / "secret.md").write_text("Secret exterieur.\n", encoding="utf-8")
        for name in ("../outside/secret.md", "knowledge/../../outside/secret.md",
                     str(self.outside / "secret.md")):
            with self.subTest(name=name), self.assertRaisesRegex(
                    memory.ToolError, "Note introuvable"):
                memory.open_note(name)

    def test_lien_symbolique_hors_vault(self):
        secret = self.outside / "secret.md"
        secret.write_text("Secret exterieur.\n", encoding="utf-8")
        os.symlink(secret, self.vault / "knowledge" / "leak.md")
        with self.assertRaisesRegex(memory.ToolError, "Note introuvable"):
            memory.open_note("knowledge/leak.md")

    def test_introuvable_message_exact(self):
        with self.assertRaisesRegex(memory.ToolError,
                                    r"Note introuvable : inconnue\. Utiliser memory_search\."):
            memory.open_note("inconnue")

    def test_path_vide(self):
        with self.assertRaisesRegex(memory.ToolError, "path est vide"):
            memory.open_note("  ")
        with self.assertRaisesRegex(memory.ToolError, "path est vide"):
            memory.open_note("[[]]")




class FrontValueTests(unittest.TestCase):
    def test_guillemets_doubles_desechappes(self):
        front = 'title: "Dire \\"non\\" a un C:\\\\chemin"'
        self.assertEqual(memory.front_value(front, "title"), 'Dire "non" a un C:\\chemin')

    def test_valeur_simple_et_apostrophes(self):
        self.assertEqual(memory.front_value("title: Bail", "title"), "Bail")
        self.assertEqual(memory.front_value("title: 'Bail'", "title"), "Bail")
        self.assertEqual(memory.front_value('title: "Bail"', "title"), "Bail")

    def test_antislash_seul_conserve(self):
        self.assertEqual(memory.front_value('title: "A \\x B"', "title"), "A \\x B")

    def test_cle_absente(self):
        self.assertEqual(memory.front_value("title: x", "updated"), "")


class VersionOfTests(unittest.TestCase):
    def test_forme_courte_hexadecimale(self):
        version = memory.version_of("Un texte.")
        self.assertEqual(len(version), 16)
        self.assertRegex(version, r"^[0-9a-f]{16}$")

    def test_stable(self):
        self.assertEqual(memory.version_of("Un texte."), memory.version_of("Un texte."))

    def test_change_avec_le_texte(self):
        self.assertNotEqual(memory.version_of("Un texte."), memory.version_of("Un texte ."))


if __name__ == "__main__":
    unittest.main()
