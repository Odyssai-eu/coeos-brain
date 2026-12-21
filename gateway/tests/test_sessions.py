"""Tests de gateway/sessions.py : lecture des sessions, resume, POST et GET /sessions.

intake est remplace par un faux module : aucun reseau, aucune base, aucun modele.
urllib.request.urlopen et time.sleep sont moques pour ask_llm.
"""
from __future__ import annotations

import io
import json
import sys
import tempfile
import types
import unittest
import urllib.error
from datetime import datetime
from pathlib import Path
from unittest import mock

GATEWAY_DIR = Path(__file__).resolve().parent.parent
if str(GATEWAY_DIR) not in sys.path:
    sys.path.insert(0, str(GATEWAY_DIR))

# Faux module intake installe AVANT l'import de sessions (et de clip, qu'il importe),
# puis retire : sessions garde sa reference, les autres fichiers de tests du meme
# processus importent les vrais modules.
fake_intake = types.ModuleType("intake")
fake_intake.from_session = mock.AsyncMock()  # remplace par test dans RouteBase
_vrais = {nom: sys.modules.get(nom) for nom in ("intake", "clip", "sessions")}
sys.modules["intake"] = fake_intake
sys.modules.pop("clip", None)
sys.modules.pop("sessions", None)

import config  # noqa: E402
import sessions  # noqa: E402

for _nom, _module in _vrais.items():
    if _module is None:
        sys.modules.pop(_nom, None)
    else:
        sys.modules[_nom] = _module
from fastapi import FastAPI, HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

GOOD_HEADERS = {"Content-Type": "application/json"}
ROW = {"id": "s-1", "status": "queued", "duplicate": False, "title": "Session",
       "origin": "session", "space": "perso"}
CONTEXTE_DEUX_TOURS = "**User:** Bonjour\n\n**Assistant:** Salut\n"
TRANSCRIPT = "\n".join([
    json.dumps({"type": "user", "message": {"content": "Bonjour"}}),
    json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "Salut"}]}}),
])
VALID_BODY = {"event": "SessionEnd", "session_id": "abc", "cwd": "/Users/camille/projet",
              "client": "claude-code", "transcript": TRANSCRIPT}


def claude(kind, **champs):
    """Entree au format Claude Code : type + message, plus les champs donnes."""
    entry = {"type": kind, "message": champs.pop("message", {})}
    entry.update(champs)
    return entry


def kimi(kind, **champs):
    entry = {"type": kind}
    entry.update(champs)
    return entry


def ligne(entry):
    return json.dumps(entry, ensure_ascii=False)


def reponse_ok(content):
    """Reponse de urlopen : un contexte qui rend le corps JSON du modele."""
    corps = json.dumps({"choices": [{"message": {"content": content}}]}).encode("utf-8")
    cm = mock.MagicMock()
    cm.__enter__.return_value.read.return_value = corps
    cm.__exit__.return_value = False
    return cm


class SpokenClaudeTests(unittest.TestCase):
    def test_message_utilisateur_texte(self):
        entry = claude("user", message={"content": "bonjour"})
        self.assertEqual(sessions.spoken(entry), ("User", "bonjour"))

    def test_message_utilisateur_en_blocs(self):
        entry = claude("user", message={"content": [
            {"type": "text", "text": "a"},
            {"type": "tool_result", "content": "ignore"},
            {"type": "text", "text": "b"},
        ]})
        self.assertEqual(sessions.spoken(entry), ("User", "a\nb"))

    def test_is_meta_ignore(self):
        self.assertIsNone(sessions.spoken(claude("user", isMeta=True,
                                                 message={"content": "texte"})))

    def test_is_compact_summary_ignore(self):
        self.assertIsNone(sessions.spoken(claude("user", isCompactSummary=True,
                                                 message={"content": "resume"})))

    def test_is_sidechain_ignore_cote_utilisateur_et_assistant(self):
        self.assertIsNone(sessions.spoken(claude("user", isSidechain=True,
                                                 message={"content": "x"})))
        self.assertIsNone(sessions.spoken(claude("assistant", isSidechain=True,
                                                 message={"content": "x"})))

    def test_origine_non_humaine_ignoree(self):
        entry = claude("user", origin={"kind": "task-notification"},
                       message={"content": "notification"})
        self.assertIsNone(sessions.spoken(entry))

    def test_origine_humaine_gardee(self):
        entry = claude("user", origin={"kind": "human"}, message={"content": "salut"})
        self.assertEqual(sessions.spoken(entry), ("User", "salut"))

    def test_origine_qui_n_est_pas_un_objet_ignoree(self):
        entry = claude("user", origin="human", message={"content": "salut"})
        self.assertIsNone(sessions.spoken(entry))

    def test_marqueur_du_harnais_ignore(self):
        for texte in ("<command-name>/clear</command-name>",
                      "Base directory for this skill: /x",
                      "Caveat: the messages below were generated"):
            with self.subTest(texte=texte):
                self.assertIsNone(sessions.spoken(claude("user", message={"content": texte})))

    def test_system_reminder_retire(self):
        entry = claude("user", message={"content": "Bonjour <system-reminder>secret</system-reminder> suite"})
        said = sessions.spoken(entry)
        self.assertEqual(said[0], "User")
        self.assertNotIn("secret", said[1])
        self.assertIn("Bonjour", said[1])
        self.assertIn("suite", said[1])

    def test_message_qui_n_est_que_rappel_ignore(self):
        entry = claude("user", message={"content": "<system-reminder>seul</system-reminder>"})
        self.assertIsNone(sessions.spoken(entry))

    def test_assistant_texte(self):
        entry = claude("assistant", message={"content": [{"type": "text", "text": "réponse"}]})
        self.assertEqual(sessions.spoken(entry), ("Assistant", "réponse"))

    def test_assistant_sans_texte_seulement_tool_use(self):
        entry = claude("assistant", message={"content": [
            {"type": "tool_use", "name": "Read", "input": {}}]})
        self.assertIsNone(sessions.spoken(entry))

    def test_assistant_synthetique_ignore(self):
        entry = claude("assistant", message={"model": "<synthetic>", "content": "erreur"})
        self.assertIsNone(sessions.spoken(entry))

    def test_erreur_api_ignoree(self):
        entry = claude("assistant", isApiErrorMessage=True,
                       message={"content": [{"type": "text", "text": "API Error"}]})
        self.assertIsNone(sessions.spoken(entry))

    def test_message_absent_ou_type_inconnu(self):
        self.assertIsNone(sessions.spoken({"type": "user"}))
        self.assertIsNone(sessions.spoken({"type": "user", "message": "texte"}))
        self.assertIsNone(sessions.spoken({"type": "summary", "message": {"content": "x"}}))


class SpokenKimiTests(unittest.TestCase):
    def test_message_utilisateur_humain(self):
        entry = kimi("context.append_message", message={
            "role": "user", "origin": {"kind": "user"}, "content": "bonjour"})
        self.assertEqual(sessions.spoken(entry), ("User", "bonjour"))

    def test_message_utilisateur_non_humain_ignore(self):
        entry = kimi("context.append_message", message={
            "role": "user", "origin": {"kind": "system"}, "content": "x"})
        self.assertIsNone(sessions.spoken(entry))

    def test_message_assistant_dans_append_message_ignore(self):
        entry = kimi("context.append_message", message={
            "role": "assistant", "origin": {"kind": "user"}, "content": "x"})
        self.assertIsNone(sessions.spoken(entry))

    def test_rappel_retire_et_marqueur_ignore(self):
        entry = kimi("context.append_message", message={
            "role": "user", "origin": {"kind": "user"},
            "content": "<system-reminder>r</system-reminder>"})
        self.assertIsNone(sessions.spoken(entry))

    def test_texte_assistant(self):
        entry = kimi("context.append_loop_event", event={
            "type": "content.part", "part": {"type": "text", "text": " reponse "}})
        self.assertEqual(sessions.spoken(entry), ("Assistant", "reponse"))

    def test_partie_non_texte_ignoree(self):
        entry = kimi("context.append_loop_event", event={
            "type": "content.part", "part": {"type": "think", "text": "reflexion"}})
        self.assertIsNone(sessions.spoken(entry))
        entry = kimi("context.append_loop_event", event={"type": "tool.call"})
        self.assertIsNone(sessions.spoken(entry))

    def test_texte_vide_ignore(self):
        entry = kimi("context.append_loop_event", event={
            "type": "content.part", "part": {"type": "text", "text": "   "}})
        self.assertIsNone(sessions.spoken(entry))


class ExtractTests(unittest.TestCase):
    def test_transcript_vide(self):
        self.assertEqual(sessions.extract(""), ("", 0))
        self.assertEqual(sessions.extract("\n\n  \n"), ("", 0))

    def test_tours_dans_l_ordre_et_lignes_defectueuses_ignorees(self):
        transcript = "\n".join([
            ligne(claude("user", message={"content": "Bonjour"})),
            "{pas du json",
            "[1, 2]",
            "",
            ligne(claude("assistant", message={"content": [{"type": "text", "text": "Salut"}]})),
        ])
        self.assertEqual(sessions.extract(transcript), (CONTEXTE_DEUX_TOURS, 2))

    def test_premiere_ligne_tronquee_ignoree(self):
        transcript = "\n".join([
            '{"type": "user", "mess',
            ligne(claude("user", message={"content": "apres la coupure"})),
        ])
        self.assertEqual(sessions.extract(transcript), ("**User:** apres la coupure\n", 1))

    def test_format_kimi_accepte(self):
        transcript = "\n".join([
            ligne(kimi("context.append_message", message={
                "role": "user", "origin": {"kind": "user"}, "content": "question"})),
            ligne(kimi("context.append_loop_event", event={
                "type": "content.part", "part": {"type": "text", "text": "reponse"}})),
        ])
        self.assertEqual(sessions.extract(transcript),
                         ("**User:** question\n\n**Assistant:** reponse\n", 2))

    def test_separateur_u2028_dans_un_texte_ne_coupe_pas_le_tour(self):
        transcript = ligne(claude("user", message={"content": "a\u2028b"}))
        context, turns = sessions.extract(transcript)
        self.assertEqual(turns, 1)
        self.assertIn("a\u2028b", context)

    def test_au_plus_trente_derniers_tours(self):
        transcript = "\n".join(ligne(claude("user", message={"content": f"tour {i}"}))
                               for i in range(35))
        context, turns = sessions.extract(transcript)
        self.assertEqual(turns, 30)
        self.assertIn("**User:** tour 34\n", context)
        self.assertIn("**User:** tour 5\n", context)
        self.assertNotIn("**User:** tour 4\n", context)

    def test_contexte_coupe_a_15000_sur_une_frontiere_de_tour(self):
        transcript = "\n".join(
            ligne(claude("user", message={"content": f"{i:02d}" + "x" * 990}))
            for i in range(30))
        context, turns = sessions.extract(transcript)
        self.assertEqual(turns, 30)
        self.assertLessEqual(len(context), sessions.MAX_CONTEXT_CHARS)
        self.assertTrue(context.startswith("**"))
        self.assertIn("29xxx", context)
        self.assertNotIn("**User:** 00", context)


class EventNameTests(unittest.TestCase):
    def test_precompact_reconnu(self):
        self.assertEqual(sessions.event_name("PreCompact"), "PreCompact")

    def test_tout_le_reste_est_session_end(self):
        for valeur in ("SessionEnd", "precompact", "", None, 5, ["PreCompact"]):
            with self.subTest(valeur=valeur):
                self.assertEqual(sessions.event_name(valeur), "SessionEnd")


class ProjectNameTests(unittest.TestCase):
    def test_chemin_unix(self):
        self.assertEqual(sessions.project_name("/Users/camille/Claude/code/coeos-brain"),
                         "coeos-brain")

    def test_chemin_windows(self):
        self.assertEqual(sessions.project_name("C:\\Users\\camille\\projet"), "projet")

    def test_barre_finale_ignoree(self):
        self.assertEqual(sessions.project_name("/Users/camille/projet/"), "projet")

    def test_absent_ou_vide_devient_session(self):
        for valeur in (None, "", "   ", "/", "\\", 42):
            with self.subTest(valeur=valeur):
                self.assertEqual(sessions.project_name(valeur), "session")

    def test_espaces_internes_compactes(self):
        self.assertEqual(sessions.project_name("/x/  mon   projet  "), "mon projet")

    def test_coupe_a_soixante(self):
        nom = sessions.project_name("/x/" + "a" * 100)
        self.assertEqual(nom, "a" * 60)


class BuildPromptTests(unittest.TestCase):
    def test_contexte_entre_les_balises(self):
        prompt = sessions.build_prompt("**User:** CONTEXTE-TEST")
        self.assertIn("<conversation>\n**User:** CONTEXTE-TEST\n</conversation>", prompt)

    def test_regle_de_langue_en_dernier(self):
        # Placee au milieu de la consigne, le modele de la box l ignorait : elle doit
        # rester la derniere chose lue, apres la conversation.
        prompt = sessions.build_prompt("x")
        regle = ("Language of the entry: every sentence in the language the user writes "
                 "in (a\nconversation in French gives an entry in French). Only the five "
                 "section\nheadings stay in English, exactly as written above.")
        self.assertTrue(prompt.endswith(regle), prompt[-300:])
        self.assertGreater(prompt.index(regle), prompt.index("</conversation>"))

    def test_choix_explicite_entre_rien_et_une_entree(self):
        # « Rien a retenir » doit etre une reponse a part entiere, apres la
        # conversation : dit en passant, le modele ecrivait une entree creuse.
        prompt = sessions.build_prompt("x")
        choix = "answer with the single word FLUSH_OK and nothing more"
        self.assertIn(choix, prompt)
        self.assertGreater(prompt.index(choix), prompt.index("</conversation>"))

    def test_consigne_flush_ok(self):
        self.assertIn("respond with exactly: FLUSH_OK", sessions.build_prompt("x"))


class ClassifyTests(unittest.TestCase):
    def test_flush_ok_seul(self):
        for reponse in ("FLUSH_OK", "  FLUSH_OK  ", "`FLUSH_OK`", "**FLUSH_OK**", "FLUSH_OK."):
            with self.subTest(reponse=reponse):
                self.assertEqual(sessions.classify(reponse), "nothing")

    def test_entree_qui_cite_flush_ok_reste_entree(self):
        reponse = "**Context:** le capture renvoie FLUSH_OK parfois"
        self.assertEqual(sessions.classify(reponse), "entry")

    def test_une_section_suffit(self):
        self.assertEqual(sessions.classify("**Decisions Made:**\n- on garde"), "entry")

    def test_texte_libre_inattendu(self):
        self.assertEqual(sessions.classify("Not logged in"), "unexpected")
        self.assertEqual(sessions.classify(""), "unexpected")


class AskLlmTests(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self._patch(mock.patch.object(config, "llm", return_value={
            "url": "http://llm.test/v1", "model": "modele-test", "key": ""}))
        self.urlopen = mock.Mock()
        self._patch(mock.patch.object(sessions.urllib.request, "urlopen", self.urlopen))
        self.sleep = mock.Mock()
        self._patch(mock.patch.object(sessions.time, "sleep", self.sleep))

    def _patch(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_corps_et_en_tetes_exacts(self):
        self.urlopen.return_value = reponse_ok("**Context:** x")
        sessions.ask_llm("PROMPT")
        request = self.urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "http://llm.test/v1/chat/completions")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(json.loads(request.data), {
            "model": "modele-test",
            "messages": [{"role": "user", "content": "PROMPT"}],
            "max_tokens": 4000,
            "stream": False,
        })
        self.assertEqual(request.get_header("Content-type"), "application/json")
        self.assertEqual(self.urlopen.call_args.kwargs["timeout"], 300)

    def test_pas_d_authorization_sans_cle(self):
        self.urlopen.return_value = reponse_ok("**Context:** x")
        sessions.ask_llm("PROMPT")
        self.assertFalse(self.urlopen.call_args.args[0].has_header("Authorization"))

    def test_cle_envoyee_en_bearer(self):
        with mock.patch.object(config, "llm", return_value={
                "url": "http://llm.test/v1", "model": "m", "key": "cle-test"}):
            self.urlopen.return_value = reponse_ok("**Context:** x")
            sessions.ask_llm("PROMPT")
        self.assertEqual(self.urlopen.call_args.args[0].get_header("Authorization"),
                         "Bearer cle-test")

    def test_think_retire(self):
        self.urlopen.return_value = reponse_ok("<think>je reflechis</think>\n**Context:** x ")
        self.assertEqual(sessions.ask_llm("PROMPT"), "**Context:** x")

    def test_modele_non_regle(self):
        for reglage in ({"url": "http://llm.test/v1", "model": "", "key": ""},
                        {"url": "", "model": "m", "key": ""}):
            with self.subTest(reglage=reglage), \
                    mock.patch.object(config, "llm", return_value=reglage):
                with self.assertRaises(sessions.SessionError) as cm:
                    sessions.ask_llm("PROMPT")
                self.assertEqual(str(cm.exception),
                                 "résumé : aucun modèle de texte réglé (administration, Clés & modèles)")
        self.urlopen.assert_not_called()

    def test_reussite_au_second_essai_apres_503(self):
        self.urlopen.side_effect = [
            urllib.error.HTTPError("http://llm.test", 503, "indisponible", None, io.BytesIO(b"")),
            reponse_ok("**Context:** x"),
        ]
        self.assertEqual(sessions.ask_llm("PROMPT"), "**Context:** x")
        self.assertEqual(self.urlopen.call_count, 2)
        self.sleep.assert_called_once_with(5)

    def test_trois_echecs_reseau(self):
        self.urlopen.side_effect = urllib.error.URLError("connexion refusee")
        with self.assertRaises(sessions.SessionError) as cm:
            sessions.ask_llm("PROMPT")
        self.assertEqual(str(cm.exception), "résumé : URLError")
        self.assertEqual(self.urlopen.call_count, 3)
        self.assertEqual([c.args[0] for c in self.sleep.call_args_list], [5, 30])

    def test_delai_depasse_puis_succes(self):
        self.urlopen.side_effect = [TimeoutError(), reponse_ok("**Context:** y")]
        self.assertEqual(sessions.ask_llm("PROMPT"), "**Context:** y")
        self.sleep.assert_called_once_with(5)

    def test_429_et_504_sont_repris(self):
        self.urlopen.side_effect = [
            urllib.error.HTTPError("http://llm.test", 429, "lent", None, io.BytesIO(b"")),
            urllib.error.HTTPError("http://llm.test", 504, "passerelle", None, io.BytesIO(b"")),
            reponse_ok("**Context:** z"),
        ]
        self.assertEqual(sessions.ask_llm("PROMPT"), "**Context:** z")
        self.assertEqual(self.urlopen.call_count, 3)

    def test_http_401_sans_nouvel_essai(self):
        self.urlopen.side_effect = urllib.error.HTTPError(
            "http://llm.test", 401, "non autorise", None, io.BytesIO(b"cle invalide"))
        with self.assertRaises(sessions.SessionError) as cm:
            sessions.ask_llm("PROMPT")
        self.assertEqual(str(cm.exception), "résumé : HTTP 401 cle invalide")
        self.assertEqual(self.urlopen.call_count, 1)
        self.sleep.assert_not_called()

    def test_reponse_illisible_sans_nouvel_essai(self):
        for corps in (b"pas du json", b'{"choices": []}', b'{"autre": 1}',
                      b'{"choices": [{"message": {"content": null}}]}'):
            with self.subTest(corps=corps):
                self.urlopen.reset_mock()
                self.urlopen.side_effect = None
                cm = mock.MagicMock()
                cm.__enter__.return_value.read.return_value = corps
                cm.__exit__.return_value = False
                self.urlopen.return_value = cm
                with self.assertRaises(sessions.SessionError) as err:
                    sessions.ask_llm("PROMPT")
                self.assertTrue(str(err.exception).startswith("résumé : "))
                self.assertEqual(self.urlopen.call_count, 1)
        self.sleep.assert_not_called()

    def test_cle_absente_du_message_d_erreur(self):
        cle = "cle-tres-secrete"
        with mock.patch.object(config, "llm", return_value={
                "url": "http://llm.test/v1", "model": "m", "key": cle}):
            self.urlopen.side_effect = urllib.error.HTTPError(
                "http://llm.test", 401, "non autorise", None,
                io.BytesIO(f"jeton {cle} refuse".encode()))
            with self.assertRaises(sessions.SessionError) as err:
                sessions.ask_llm("PROMPT")
        self.assertNotIn(cle, str(err.exception))
        self.assertIn("HTTP 401", str(err.exception))

    def test_cle_absente_du_message_apres_echecs_reseau(self):
        cle = "cle-tres-secrete"
        with mock.patch.object(config, "llm", return_value={
                "url": "http://llm.test/v1", "model": "m", "key": cle}):
            self.urlopen.side_effect = OSError(f"connexion {cle}")
            with self.assertRaises(sessions.SessionError) as err:
                sessions.ask_llm("PROMPT")
        self.assertNotIn(cle, str(err.exception))

    def test_systeme_et_max_tokens_dans_le_corps(self):
        self.urlopen.return_value = reponse_ok("texte")
        sessions.ask_llm("PROMPT", system="SYSTEME", max_tokens=8000)
        self.assertEqual(json.loads(self.urlopen.call_args.args[0].data), {
            "model": "modele-test",
            "messages": [{"role": "system", "content": "SYSTEME"},
                         {"role": "user", "content": "PROMPT"}],
            "max_tokens": 8000,
            "stream": False,
        })

    def test_sans_systeme_un_seul_message(self):
        self.urlopen.return_value = reponse_ok("texte")
        sessions.ask_llm("PROMPT", max_tokens=123)
        body = json.loads(self.urlopen.call_args.args[0].data)
        self.assertEqual(body["messages"], [{"role": "user", "content": "PROMPT"}])
        self.assertEqual(body["max_tokens"], 123)

    def test_label_prefixe_les_erreurs(self):
        with mock.patch.object(config, "llm", return_value={
                "url": "", "model": "", "key": ""}):
            with self.assertRaises(sessions.SessionError) as err:
                sessions.ask_llm("PROMPT", label="wiki")
        self.assertEqual(str(err.exception),
                         "wiki : aucun modèle de texte réglé (administration, Clés & modèles)")
        self.urlopen.side_effect = urllib.error.HTTPError(
            "http://llm.test", 401, "non autorise", None, io.BytesIO(b"refus"))
        with self.assertRaises(sessions.SessionError) as err:
            sessions.ask_llm("PROMPT", label="wiki")
        self.assertEqual(str(err.exception), "wiki : HTTP 401 refus")

    def test_label_prefixe_la_reponse_illisible(self):
        cm = mock.MagicMock()
        cm.__enter__.return_value.read.return_value = b"pas du json"
        cm.__exit__.return_value = False
        self.urlopen.return_value = cm
        with self.assertRaises(sessions.SessionError) as err:
            sessions.ask_llm("PROMPT", label="wiki")
        self.assertTrue(str(err.exception).startswith("wiki : "))


class SummarizeTests(unittest.TestCase):
    def test_entree_rendue(self):
        with mock.patch.object(sessions, "ask_llm",
                               return_value="**Context:** travail") as ask:
            self.assertEqual(sessions.summarize("**User:** CTX"), "**Context:** travail")
        prompt = ask.call_args.args[0]
        self.assertIn("<conversation>\n**User:** CTX\n</conversation>", prompt)

    def test_flush_ok_donne_none(self):
        with mock.patch.object(sessions, "ask_llm", return_value="FLUSH_OK"):
            self.assertIsNone(sessions.summarize("**User:** bonjour"))

    def test_reponse_inattendue_leve_et_journalise(self):
        with mock.patch.object(sessions, "ask_llm", return_value="Not logged in"):
            with self.assertLogs("gateway.sessions", level="WARNING"):
                with self.assertRaises(sessions.SessionError) as err:
                    sessions.summarize("**User:** bonjour")
        self.assertEqual(str(err.exception), "résumé : réponse inattendue du modèle")


class WriteEntryTests(unittest.TestCase):
    def test_bloc_exact_et_chemin_rendu(self):
        quand = datetime(2026, 11, 29, 14, 5)
        with mock.patch.object(sessions.memory, "append_daily",
                               return_value="daily/2026-11-29.md") as append:
            chemin = sessions.write_entry("  **Context:** x \n", quand, "coeos-brain")
        append.assert_called_once_with(
            "### Session (14:05) - coeos-brain\n\n**Context:** x\n\n", quand)
        self.assertEqual(chemin, "daily/2026-11-29.md")


class RouteBase(unittest.TestCase):
    """App nue avec le routeur sessions ; intake, jeton et configuration sont remplaces."""

    def setUp(self):
        super().setUp()
        self._patch(mock.patch.object(config, "get",
                                      side_effect=lambda key, default="": default))
        self._patch(mock.patch.object(config, "MAX_SESSION_BYTES", 20 * 1024 * 1024))
        self.from_session = mock.AsyncMock(return_value=dict(ROW))
        self._patch(mock.patch.object(sessions.intake, "from_session", self.from_session))
        app = FastAPI()
        app.include_router(sessions.router)
        self.client = TestClient(app)

    def _patch(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def post(self, payload=None, raw=None, headers=None):
        if raw is None:
            raw = json.dumps(VALID_BODY if payload is None else payload).encode("utf-8")
        return self.client.post("/sessions", content=raw,
                                headers=GOOD_HEADERS if headers is None else headers)


class PostSessionsTests(RouteBase):
    # Controles d'en-tetes

    def test_hote_etranger_403(self):
        client = TestClient(self.client.app, base_url="http://evil.example.com")
        response = client.post("/sessions", content=json.dumps(VALID_BODY).encode(),
                               headers=GOOD_HEADERS)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"error": "hote refuse : evil.example.com"})
        self.from_session.assert_not_awaited()

    def test_origine_differente_403(self):
        response = self.post(headers=dict(GOOD_HEADERS, Origin="http://evil.example.com"))
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(),
                         {"error": "origine refusee : http://evil.example.com"})
        self.from_session.assert_not_awaited()

    def test_origine_egale_acceptee(self):
        response = self.post(headers=dict(GOOD_HEADERS, Origin="http://testserver"))
        self.assertEqual(response.status_code, 202)

    def test_mauvais_content_type_415(self):
        response = self.post(headers={"Content-Type": "text/plain"})
        self.assertEqual(response.status_code, 415)
        self.assertEqual(response.json(), {"error": "Content-Type application/json attendu"})
        self.from_session.assert_not_awaited()

    # Corps

    def test_corps_trop_gros_413(self):
        with mock.patch.object(config, "MAX_SESSION_BYTES", 50):
            response = self.post()
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.json(), {"error": "page trop volumineuse"})
        self.from_session.assert_not_awaited()

    def test_json_illisible_400(self):
        response = self.post(raw=b"{pas du json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"error": "corps JSON illisible"})

    def test_json_non_objet_400(self):
        for raw in (b"[]", b'"texte"', b"5", b"null"):
            with self.subTest(raw=raw):
                response = self.post(raw=raw)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), {"error": "objet JSON attendu"})
        self.from_session.assert_not_awaited()

    def test_transcript_absent_vide_ou_non_chaine_400(self):
        for transcript in (None, "", "   \n", 5, ["ligne"]):
            with self.subTest(transcript=transcript):
                payload = dict(VALID_BODY, transcript=transcript)
                response = self.post(payload=payload)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), {"error": "Fichier de session absent."})
        payload = {"event": "SessionEnd"}
        self.assertEqual(self.post(payload=payload).status_code, 400)
        self.from_session.assert_not_awaited()

    # Tours et seuils

    def test_aucun_tour_skipped(self):
        transcript = ligne(claude("user", isMeta=True, message={"content": "meta"}))
        response = self.post(payload=dict(VALID_BODY, transcript=transcript))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "skipped",
                                           "reason": "Aucun échange à retenir.", "turns": 0})
        self.from_session.assert_not_awaited()

    def test_precompact_quatre_tours_skipped(self):
        transcript = "\n".join(
            ligne(claude("user" if i % 2 == 0 else "assistant",
                         message={"content": f"tour {i}"})) for i in range(4))
        response = self.post(payload=dict(VALID_BODY, event="PreCompact", transcript=transcript))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "skipped",
                                           "reason": "Session trop courte pour être résumée.",
                                           "turns": 4})
        self.from_session.assert_not_awaited()

    def test_precompact_cinq_tours_accepte(self):
        transcript = "\n".join(
            ligne(claude("user" if i % 2 == 0 else "assistant",
                         message={"content": f"tour {i}"})) for i in range(5))
        response = self.post(payload=dict(VALID_BODY, event="PreCompact", transcript=transcript))
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["turns"], 5)

    def test_session_end_un_tour_accepte(self):
        transcript = ligne(claude("user", message={"content": "seul"}))
        response = self.post(payload=dict(VALID_BODY, transcript=transcript))
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["turns"], 1)

    # Arguments et reponse

    def test_arguments_exacts_passes_a_from_session(self):
        response = self.post()
        self.assertEqual(response.status_code, 202)
        self.from_session.assert_awaited_once_with(
            CONTEXTE_DEUX_TOURS,
            {"context": CONTEXTE_DEUX_TOURS, "session_id": "abc",
             "cwd": "/Users/camille/projet", "event": "SessionEnd",
             "client": "claude-code", "turns": 2, "project": "projet"},
            config.DEFAULT_SPACE)
        self.assertEqual(response.json(), {"id": "s-1", "status": "queued",
                                           "duplicate": False, "turns": 2})

    def test_valeurs_par_defaut(self):
        payload = {"transcript": TRANSCRIPT}
        response = self.post(payload=payload)
        self.assertEqual(response.status_code, 202)
        meta = self.from_session.await_args.args[1]
        self.assertEqual(meta["session_id"], "unknown")
        self.assertEqual(meta["client"], "unknown")
        self.assertIsNone(meta["cwd"])
        self.assertEqual(meta["project"], "session")
        self.assertEqual(meta["event"], "SessionEnd")

    def test_session_id_coupe_a_200_et_champs_nettoyes(self):
        payload = dict(VALID_BODY, session_id="  " + "s" * 300 + "  ",
                       client="  " + "c" * 80, cwd="  /x/projet  ")
        self.post(payload=payload)
        meta = self.from_session.await_args.args[1]
        self.assertEqual(meta["session_id"], "s" * 200)
        self.assertEqual(meta["client"], "c" * 50)
        self.assertEqual(meta["cwd"], "/x/projet")
        self.assertEqual(meta["project"], "projet")

    def test_doublon_renvoye(self):
        self.from_session.return_value = dict(ROW, duplicate=True, status="done")
        response = self.post()
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json(), {"id": "s-1", "status": "done",
                                           "duplicate": True, "turns": 2})

    def test_http_exception_d_intake(self):
        self.from_session.side_effect = HTTPException(status_code=422, detail="Session refusee")
        response = self.post()
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json(), {"error": "Session refusee"})

    def test_exception_inattendue_500(self):
        self.from_session.side_effect = RuntimeError("base absente")
        with self.assertLogs("gateway.sessions", level="ERROR"):
            response = self.post()
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json(), {"error": "Erreur interne de la box."})


class InstallRouteTests(RouteBase):
    def setUp(self):
        super().setUp()
        dossier = tempfile.TemporaryDirectory()
        self.addCleanup(dossier.cleanup)
        self.static = Path(dossier.name)
        self._patch(mock.patch.object(sessions, "STATIC", self.static))

    def ecrire(self, nom, contenu):
        (self.static / nom).write_bytes(contenu)

    def test_installeur_box_url_remplace_partout(self):
        self.ecrire("install_claude_code.py",
                    b"BOX = '__BOX_URL__'\nAUTRE = '__BOX_URL__/x'\n")
        response = self.client.get("/install/claude-code")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.text, "BOX = 'http://testserver'\nAUTRE = 'http://testserver/x'\n")
        self.assertEqual(response.headers["content-type"], "text/x-python; charset=utf-8")
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_installeur_hote_piege_jamais_recopie(self):
        # Un nom sans point passe le controle d hote : il ne doit pas pour autant
        # pouvoir porter du code dans le script servi.
        self.ecrire("install_claude_code.py", b"BOX = '__BOX_URL__'\n")
        for piege in ("box';import os;'", 'box"', "box name", "box\\x", "box#x"):
            response = self.client.get("/install/claude-code", headers={"Host": piege})
            self.assertEqual(response.status_code, 403, piege)
            self.assertNotIn("import os", response.text)
        for bon in ("memory.local", "192.168.1.20:80", "[fe80::1]:80", "memory"):
            response = self.client.get("/install/claude-code", headers={"Host": bon})
            self.assertEqual(response.status_code, 200, bon)
            self.assertEqual(response.text, f"BOX = 'http://{bon}'\n")

    def test_bloc_texte_non_textuel_ignore_sans_erreur(self):
        entry = {"type": "assistant", "message": {"content": [
            {"type": "text", "text": None}, {"type": "text", "text": "bonjour"}]}}
        self.assertEqual(sessions.spoken(entry), ("Assistant", "bonjour"))

    def test_installeur_hote_refuse_403(self):
        self.ecrire("install_claude_code.py", b"BOX = '__BOX_URL__'\n")
        client = TestClient(self.client.app, base_url="http://evil.example.com")
        response = client.get("/install/claude-code")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"error": "hote refuse : evil.example.com"})

    def test_installeur_absent_500(self):
        response = self.client.get("/install/claude-code")
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json(), {"error": "installeur absent"})

    def test_installeur_relu_a_chaque_requete(self):
        self.ecrire("install_claude_code.py", b"v1 __BOX_URL__")
        self.client.get("/install/claude-code")
        self.ecrire("install_claude_code.py", b"v2 __BOX_URL__")
        self.assertEqual(self.client.get("/install/claude-code").text, "v2 http://testserver")

    def test_capture_servi_tel_quel(self):
        contenu = b"# capture __BOX_URL__ intact\nprint('ok')\n"
        self.ecrire("capture.py", contenu)
        response = self.client.get("/install/capture.py")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, contenu)
        self.assertEqual(response.headers["content-type"], "text/x-python; charset=utf-8")
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_capture_absent_500(self):
        response = self.client.get("/install/capture.py")
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json(), {"error": "script de capture absent"})


if __name__ == "__main__":
    unittest.main()
