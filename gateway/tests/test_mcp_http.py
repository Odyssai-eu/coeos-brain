"""Tests de gateway/mcp_http.py : protocole MCP, outils, Host/Origin, route HTTP.

memory, intake et codegraph sont remplaces par de faux modules : aucun reseau,
aucune base, aucun fichier de graphe.
"""
from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path
from unittest import mock

GATEWAY_DIR = Path(__file__).resolve().parent.parent
if str(GATEWAY_DIR) not in sys.path:
    sys.path.insert(0, str(GATEWAY_DIR))


class ToolError(Exception):
    """Substitut de memory.ToolError."""


# Faux modules installes AVANT l'import de mcp_http (intake importe la base),
# puis retires : mcp_http garde ses references, les autres fichiers de tests
# du meme processus importent les vrais modules.
class GraphError(Exception):
    """Substitut de codegraph.GraphError."""


fake_memory = types.ModuleType("memory")
fake_memory.ToolError = ToolError
fake_intake = types.ModuleType("intake")
fake_codegraph = types.ModuleType("codegraph")
fake_codegraph.TOOL_NAMES = ("graph_explain", "graph_path")
fake_codegraph.TOOLS = [
    {"name": "graph_explain", "description": "Explique un symbole du graphe.",
     "inputSchema": {"type": "object",
                     "properties": {"depot": {"type": "string"}, "nom": {"type": "string"},
                                    "branche": {"type": "string"}},
                     "required": ["depot", "nom"], "additionalProperties": False}},
    {"name": "graph_path", "description": "Chemin entre deux symboles.",
     "inputSchema": {"type": "object",
                     "properties": {"depot": {"type": "string"}, "a": {"type": "string"},
                                    "b": {"type": "string"}, "branche": {"type": "string"}},
                     "required": ["depot", "a", "b"], "additionalProperties": False}},
]
fake_codegraph.GraphError = GraphError
fake_codegraph.enabled = mock.Mock(return_value=False)
fake_codegraph.instructions = mock.Mock(return_value="")
fake_codegraph.explain = mock.Mock(return_value="")
fake_codegraph.path = mock.Mock(return_value="")
GRAPH_PHRASE = "Graphe de code : graph_explain et graph_path décrivent les dépôts."
_vrais = {nom: sys.modules.get(nom)
          for nom in ("memory", "intake", "codegraph", "mcp_http")}
sys.modules["memory"] = fake_memory
sys.modules["intake"] = fake_intake
sys.modules["codegraph"] = fake_codegraph
sys.modules.pop("mcp_http", None)

import config  # noqa: E402
import mcp_http  # noqa: E402

for _nom, _module in _vrais.items():
    if _module is None:
        sys.modules.pop(_nom, None)
    else:
        sys.modules[_nom] = _module
from fastapi import FastAPI, HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

DOC = {
    "id": "d-123",
    "status": "queued",
    "duplicate": False,
    "title": "Rapport annuel",
    "origin": "rapport.pdf",
    "space": "perso",
}


class FakesMixin:
    """Remet a neuf les faux memory et intake avant chaque test."""

    def setUp(self):
        super().setUp()
        self.search = mock.Mock(return_value="texte recherche")
        self.read = mock.Mock(return_value="texte note")
        self.capture = mock.Mock(return_value="Ajouté à 2026-11-29.md (50 caractères).")
        self.from_url = mock.AsyncMock(return_value=dict(DOC))
        self.from_text = mock.AsyncMock(return_value=dict(DOC))
        fake_memory.search = self.search
        fake_memory.read = self.read
        fake_memory.capture = self.capture
        fake_intake.from_url = self.from_url
        fake_intake.from_text = self.from_text
        # sujets du wiki neutralises : aucun test ne lit un vrai vault
        self.wiki_subjects = mock.Mock(return_value="")
        patcher = mock.patch.object(mcp_http, "_wiki_subjects", self.wiki_subjects)
        patcher.start()
        self.addCleanup(patcher.stop)
        # graphe de code eteint par defaut : seuls les tests du graphe l allument
        self.graph_enabled = mock.Mock(return_value=False)
        self.graph_instructions = mock.Mock(return_value="")
        self.explain = mock.Mock(return_value="texte graphe")
        self.path = mock.Mock(return_value="texte chemin")
        fake_codegraph.enabled = self.graph_enabled
        fake_codegraph.instructions = self.graph_instructions
        fake_codegraph.explain = self.explain
        fake_codegraph.path = self.path
        # actualites eteintes par defaut : seuls les tests de la rubrique les allument
        # (sans cela, le vrai runtime/actu.json serait lu)
        self.news_enabled = mock.Mock(return_value=False)
        self.news_instructions = mock.Mock(return_value="")
        for nom, faux in (("enabled", self.news_enabled),
                          ("instructions", self.news_instructions)):
            patcher = mock.patch.object(mcp_http.actu, nom, faux)
            patcher.start()
            self.addCleanup(patcher.stop)


class HostRefusalTests(unittest.TestCase):
    def test_nom_local_accepte(self):
        self.assertIsNone(mcp_http.host_refusal("memory.local", None))

    def test_ipv4_avec_port_acceptee(self):
        self.assertIsNone(mcp_http.host_refusal("192.168.1.10:80", None))

    def test_ipv6_entre_crochets_avec_port_acceptee(self):
        self.assertIsNone(mcp_http.host_refusal("[::1]:8000", None))

    def test_noms_du_reseau_local_acceptes(self):
        # Le DNS d'un routeur donne souvent nautilus.lan : meme box, autre nom.
        for nom in ("nautilus.lan", "box.home", "box.internal", "box.home.arpa",
                    "box.localdomain", "NAUTILUS.LAN:80"):
            self.assertIsNone(mcp_http.host_refusal(nom, None), nom)
        self.assertIsNone(mcp_http.host_refusal("nautilus.lan", "http://nautilus.lan"))

    def test_suffixe_local_seulement_en_fin_de_nom(self):
        self.assertEqual(mcp_http.host_refusal("lan.example.com", None),
                         "hote refuse : lan.example.com")
        self.assertEqual(mcp_http.host_refusal("evil.lanx", None), "hote refuse : evil.lanx")

    def test_localhost_accepte(self):
        self.assertIsNone(mcp_http.host_refusal("localhost:8000", None))

    def test_nom_sans_point_accepte(self):
        self.assertIsNone(mcp_http.host_refusal("gateway", None))

    def test_domaine_etranger_refuse(self):
        self.assertEqual(mcp_http.host_refusal("evil.example.com", None),
                         "hote refuse : evil.example.com")

    def test_allowed_host_accepte(self):
        self.assertIsNone(mcp_http.host_refusal("brain.example.test", None,
                                                allowed_host="brain.example.test"))

    def test_allowed_host_vide_refuse(self):
        self.assertEqual(mcp_http.host_refusal("brain.example.test", None, ""),
                         "hote refuse : brain.example.test")

    def test_origine_egale_acceptee(self):
        self.assertIsNone(mcp_http.host_refusal("memory.local:80", "http://memory.local"))

    def test_origine_egale_avec_port_acceptee(self):
        self.assertIsNone(mcp_http.host_refusal("memory.local:8080",
                                                "http://memory.local:8080"))

    def test_origine_ipv6_egale_acceptee(self):
        self.assertIsNone(mcp_http.host_refusal("[::1]:8000", "http://[::1]:8000"))

    def test_origine_differente_refusee(self):
        self.assertEqual(mcp_http.host_refusal("memory.local", "http://other.local"),
                         "origine refusee : http://other.local")

    def test_origine_extension_chrome_acceptee(self):
        self.assertIsNone(mcp_http.host_refusal(
            "memory.local", "chrome-extension://lngadighglbnfeimgmllacnbppoodlnc"))

    def test_origine_extension_hote_etranger_refuse(self):
        self.assertEqual(mcp_http.host_refusal(
            "evil.example.com", "chrome-extension://lngadighglbnfeimgmllacnbppoodlnc"),
            "hote refuse : evil.example.com")

    def test_origine_extension_sans_id_refusee(self):
        self.assertEqual(mcp_http.host_refusal("memory.local", "chrome-extension://"),
                         "origine refusee : chrome-extension://")

    def test_origine_null_refusee(self):
        self.assertEqual(mcp_http.host_refusal("memory.local", "null"),
                         "origine refusee : null")

    def test_host_absent(self):
        self.assertEqual(mcp_http.host_refusal(None, None), "en-tete Host manquant")
        self.assertEqual(mcp_http.host_refusal("", None), "en-tete Host manquant")


class ToolsListTests(unittest.TestCase):
    def test_quatre_outils(self):
        names = [tool["name"] for tool in mcp_http.TOOLS]
        self.assertEqual(names, ["memory_search", "memory_read", "memory_capture",
                                 "memory_ingest"])

    def test_schemas_complets(self):
        for tool in mcp_http.TOOLS:
            with self.subTest(tool=tool["name"]):
                schema = tool["inputSchema"]
                self.assertEqual(schema["type"], "object")
                self.assertIsInstance(schema["properties"], dict)
                self.assertIsInstance(schema["required"], list)
                self.assertIs(schema["additionalProperties"], False)

    def test_memory_read_declare_path_seul(self):
        read = next(t for t in mcp_http.TOOLS if t["name"] == "memory_read")
        self.assertEqual(set(read["inputSchema"]["properties"]), {"path"})
        self.assertEqual(read["inputSchema"]["required"], ["path"])


class HandleProtocolTests(FakesMixin, unittest.IsolatedAsyncioTestCase):
    async def test_initialize_version_connue_renvoyee(self):
        reply = await mcp_http.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                       "params": {"protocolVersion": "2025-03-26"}})
        result = reply["result"]
        self.assertEqual(reply["jsonrpc"], "2.0")
        self.assertEqual(reply["id"], 1)
        self.assertEqual(result["protocolVersion"], "2025-03-26")
        self.assertEqual(result["capabilities"], {"tools": {}})
        self.assertEqual(result["serverInfo"],
                         {"name": "coeos-memory", "version": mcp_http.VERSION})
        self.assertTrue(result["instructions"])

    async def test_initialize_version_inconnue_remplacee(self):
        reply = await mcp_http.handle({"jsonrpc": "2.0", "id": 2, "method": "initialize",
                                       "params": {"protocolVersion": "1999-01-01"}})
        self.assertEqual(reply["result"]["protocolVersion"], mcp_http.PROTOCOLS[0])

    async def test_initialize_sans_params(self):
        reply = await mcp_http.handle({"id": 3, "method": "initialize"})
        self.assertEqual(reply["result"]["protocolVersion"], mcp_http.PROTOCOLS[0])

    async def test_ping(self):
        reply = await mcp_http.handle({"id": 4, "method": "ping"})
        self.assertEqual(reply, {"jsonrpc": "2.0", "id": 4, "result": {}})

    async def test_tools_list(self):
        reply = await mcp_http.handle({"id": 5, "method": "tools/list"})
        self.assertEqual(reply["result"]["tools"], mcp_http.TOOLS)
        self.assertEqual(len(reply["result"]["tools"]), 4)

    async def test_notification_sans_id_ne_repond_pas(self):
        self.assertIsNone(await mcp_http.handle({"jsonrpc": "2.0",
                                                 "method": "notifications/initialized"}))

    async def test_reponse_client_ne_repond_pas(self):
        self.assertIsNone(await mcp_http.handle({"id": 6, "result": {}}))
        self.assertIsNone(await mcp_http.handle({"id": 6, "error": {"code": 1}}))

    async def test_corps_non_dict(self):
        for bad in ("bonjour", 5, None, ["x"]):
            with self.subTest(bad=bad):
                reply = await mcp_http.handle(bad)
                self.assertEqual(reply["error"]["code"], -32600)
                self.assertIsNone(reply["id"])

    async def test_dict_avec_id_sans_method(self):
        reply = await mcp_http.handle({"id": 7, "params": {}})
        self.assertEqual(reply["id"], 7)
        self.assertEqual(reply["error"]["code"], -32600)
        self.assertEqual(reply["error"]["message"], "invalid request")

    async def test_method_non_chaine(self):
        reply = await mcp_http.handle({"id": 8, "method": 12})
        self.assertEqual(reply["id"], 8)
        self.assertEqual(reply["error"]["code"], -32600)

    async def test_methode_inconnue(self):
        reply = await mcp_http.handle({"id": 9, "method": "resources/list"})
        self.assertEqual(reply["error"], {"code": -32601,
                                          "message": "method not found: resources/list"})

    async def test_outil_inconnu(self):
        reply = await mcp_http.handle({"id": 10, "method": "tools/call",
                                       "params": {"name": "nope", "arguments": {}}})
        self.assertEqual(reply["error"], {"code": -32602, "message": "unknown tool: nope"})

    async def test_call_tool_outil_inconnu_ne_leve_pas(self):
        result = await mcp_http.call_tool("nope", {})
        self.assertTrue(result["isError"])

    async def test_arguments_non_objet(self):
        result = await mcp_http.call_tool("memory_search", "texte")
        self.assertTrue(result["isError"])
        self.search.assert_not_called()


class ToolCallTests(FakesMixin, unittest.IsolatedAsyncioTestCase):
    async def call(self, name, arguments=None):
        reply = await mcp_http.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                       "params": {"name": name, "arguments": arguments}})
        self.assertIn("result", reply)
        return reply["result"]

    # memory_search
    async def test_search_succes(self):
        result = await self.call("memory_search", {"query": "question", "limit": 3})
        self.assertEqual(result, {"content": [{"type": "text", "text": "texte recherche"}],
                                  "isError": False})
        self.search.assert_called_once_with("question", 3)

    async def test_search_limit_par_defaut(self):
        await self.call("memory_search", {"query": "question"})
        self.search.assert_called_once_with("question", 5)

    async def test_search_limit_bornee(self):
        await self.call("memory_search", {"query": "question", "limit": 50})
        self.search.assert_called_once_with("question", 10)

    async def test_search_query_absente(self):
        result = await self.call("memory_search", {})
        self.assertTrue(result["isError"])
        self.assertEqual(result["content"][0]["text"], "query est obligatoire.")
        self.search.assert_not_called()

    async def test_search_query_pas_chaine(self):
        result = await self.call("memory_search", {"query": 5})
        self.assertTrue(result["isError"])
        self.search.assert_not_called()

    async def test_search_limit_pas_entier(self):
        for bad in ("3", True, 2.5):
            with self.subTest(bad=bad):
                result = await self.call("memory_search", {"query": "q", "limit": bad})
                self.assertTrue(result["isError"])
        self.search.assert_not_called()

    async def test_search_tool_error(self):
        self.search.side_effect = ToolError("query est vide.")
        result = await self.call("memory_search", {"query": "   "})
        self.assertEqual(result["content"][0]["text"], "query est vide.")
        self.assertTrue(result["isError"])

    async def test_search_exception_inattendue(self):
        self.search.side_effect = RuntimeError("boom")
        with self.assertLogs("gateway.mcp", level="ERROR"):
            result = await self.call("memory_search", {"query": "q"})
        self.assertTrue(result["isError"])
        self.assertEqual(result["content"][0]["text"], "RuntimeError: boom")

    # memory_read
    async def test_read_succes(self):
        result = await self.call("memory_read", {"path": "knowledge/concepts/x.md"})
        self.assertFalse(result["isError"])
        self.assertEqual(result["content"][0]["text"], "texte note")
        self.read.assert_called_once_with("knowledge/concepts/x.md")

    async def test_read_accepte_article(self):
        result = await self.call("memory_read", {"article": "concepts/x.md"})
        self.assertFalse(result["isError"])
        self.read.assert_called_once_with("concepts/x.md")

    async def test_read_path_absent(self):
        result = await self.call("memory_read", {})
        self.assertTrue(result["isError"])
        self.read.assert_not_called()

    async def test_read_tool_error(self):
        self.read.side_effect = ToolError("Note introuvable : x. Utiliser memory_search.")
        result = await self.call("memory_read", {"path": "x"})
        self.assertTrue(result["isError"])
        self.assertEqual(result["content"][0]["text"],
                         "Note introuvable : x. Utiliser memory_search.")

    async def test_read_exception_inattendue(self):
        self.read.side_effect = OSError("disque")
        with self.assertLogs("gateway.mcp", level="ERROR"):
            result = await self.call("memory_read", {"path": "x.md"})
        self.assertEqual(result["content"][0]["text"], "OSError: disque")

    # memory_capture
    async def test_capture_succes_source_par_defaut(self):
        result = await self.call("memory_capture", {"content": "une decision assez longue"})
        self.assertFalse(result["isError"])
        self.capture.assert_called_once_with("une decision assez longue", "chat")

    async def test_capture_source_fournie(self):
        await self.call("memory_capture", {"content": "texte", "source": "cowork"})
        self.capture.assert_called_once_with("texte", "cowork")

    async def test_capture_content_absent(self):
        result = await self.call("memory_capture", {"source": "chat"})
        self.assertTrue(result["isError"])
        self.capture.assert_not_called()

    async def test_capture_tool_error(self):
        self.capture.side_effect = ToolError("Entrée trop courte pour être utile (3 caractères).")
        result = await self.call("memory_capture", {"content": "abc"})
        self.assertTrue(result["isError"])
        self.assertIn("trop courte", result["content"][0]["text"])

    async def test_capture_exception_inattendue(self):
        self.capture.side_effect = ValueError("mauvais")
        with self.assertLogs("gateway.mcp", level="ERROR"):
            result = await self.call("memory_capture", {"content": "texte long assez"})
        self.assertEqual(result["content"][0]["text"], "ValueError: mauvais")

    # memory_ingest
    async def test_ingest_url(self):
        result = await self.call("memory_ingest", {"url": "https://example.test/a.pdf"})
        self.assertFalse(result["isError"])
        self.from_url.assert_awaited_once_with("https://example.test/a.pdf", None,
                                               config.DEFAULT_SPACE)
        self.from_text.assert_not_awaited()
        self.assertEqual(
            result["content"][0]["text"],
            "Reçu : « Rapport annuel » (id d-123). Conversion et indexation en cours : "
            "le document sera trouvable par memory_search dans quelques minutes.")

    async def test_ingest_text_avec_titre(self):
        result = await self.call("memory_ingest", {"text": "  Un texte assez long  ",
                                                   "title": "Mon titre"})
        self.assertFalse(result["isError"])
        self.from_text.assert_awaited_once_with("Un texte assez long", "Mon titre",
                                                config.DEFAULT_SPACE)
        self.from_url.assert_not_awaited()

    async def test_ingest_url_et_text_refuses(self):
        result = await self.call("memory_ingest", {"url": "https://example.test/a",
                                                   "text": "texte"})
        self.assertTrue(result["isError"])
        self.assertEqual(result["content"][0]["text"], "Donner soit url, soit text.")
        self.from_url.assert_not_awaited()
        self.from_text.assert_not_awaited()

    async def test_ingest_aucun_refuse(self):
        for args in ({}, {"url": "   ", "text": ""}, {"title": "seul"}):
            with self.subTest(args=args):
                result = await self.call("memory_ingest", args)
                self.assertTrue(result["isError"])
                self.assertEqual(result["content"][0]["text"], "Donner soit url, soit text.")
        self.from_url.assert_not_awaited()
        self.from_text.assert_not_awaited()

    async def test_ingest_doublon(self):
        self.from_url.return_value = dict(DOC, duplicate=True, status="done")
        result = await self.call("memory_ingest", {"url": "https://example.test/a.pdf"})
        self.assertFalse(result["isError"])
        self.assertEqual(result["content"][0]["text"],
                         "Déjà dans la mémoire : « Rapport annuel » (id d-123, statut done).")

    async def test_ingest_http_exception(self):
        self.from_url.side_effect = HTTPException(status_code=400, detail="URL refusee")
        result = await self.call("memory_ingest", {"url": "http://localhost/a"})
        self.assertTrue(result["isError"])
        self.assertEqual(result["content"][0]["text"], "URL refusee")

    async def test_ingest_exception_inattendue(self):
        self.from_text.side_effect = ConnectionError("base absente")
        with self.assertLogs("gateway.mcp", level="ERROR"):
            result = await self.call("memory_ingest", {"text": "un texte"})
        self.assertTrue(result["isError"])
        self.assertEqual(result["content"][0]["text"], "ConnectionError: base absente")

    async def test_ingest_arguments_pas_chaines(self):
        result = await self.call("memory_ingest", {"url": 5})
        self.assertTrue(result["isError"])
        self.from_url.assert_not_awaited()


class ToolsWithTests(unittest.TestCase):
    def test_sans_sujet_meme_objet(self):
        self.assertIs(mcp_http.tools_with(""), mcp_http.TOOLS)

    def test_avec_sujets_copie_memory_search_seul(self):
        original = mcp_http.TOOLS[0]["description"]
        announced = mcp_http.tools_with("A ; B")
        self.assertIsNot(announced, mcp_http.TOOLS)
        self.assertEqual([tool["name"] for tool in announced],
                         [tool["name"] for tool in mcp_http.TOOLS])
        self.assertEqual(announced[0]["name"], "memory_search")
        self.assertEqual(announced[0]["description"],
                         original + mcp_http.SUBJECTS_INTRO + "A ; B" + mcp_http.SUBJECTS_OUTRO)
        self.assertIsNot(announced[0], mcp_http.TOOLS[0])
        for new, old in zip(announced[1:], mcp_http.TOOLS[1:]):
            self.assertIs(new, old)

    def test_tools_module_inchange(self):
        original = mcp_http.TOOLS[0]["description"]
        mcp_http.tools_with("A ; B")
        self.assertEqual(mcp_http.TOOLS[0]["description"], original)
        self.assertNotIn("A ; B", mcp_http.TOOLS[0]["description"])


class InstructionsWithTests(unittest.TestCase):
    def test_sans_sujet(self):
        self.assertEqual(mcp_http.instructions_with(""), mcp_http.INSTRUCTIONS)
        # Sans hooks (Claude Desktop, Cowork), seule la consigne fait enregistrer.
        self.assertIn("memory_search", mcp_http.INSTRUCTIONS)
        self.assertIn("memory_capture", mcp_http.INSTRUCTIONS)

    def test_avec_sujets(self):
        self.assertEqual(mcp_http.instructions_with("A ; B"),
                         mcp_http.INSTRUCTIONS + mcp_http.SUBJECTS_INTRO + "A ; B"
                         + mcp_http.SUBJECTS_OUTRO)


class WikiSubjectsReadTests(unittest.TestCase):
    def test_sujets_lus_depuis_wiki(self):
        fake = types.ModuleType("wiki")
        fake.subjects = mock.Mock(return_value="A ; B")
        with mock.patch.dict(sys.modules, {"wiki": fake}):
            self.assertEqual(mcp_http._wiki_subjects(), "A ; B")
        fake.subjects.assert_called_once_with()

    def test_exception_donne_chaine_vide(self):
        fake = types.ModuleType("wiki")
        fake.subjects = mock.Mock(side_effect=OSError("vault absent"))
        with mock.patch.dict(sys.modules, {"wiki": fake}):
            with self.assertLogs("gateway.mcp", level="ERROR"):
                self.assertEqual(mcp_http._wiki_subjects(), "")


class HandleSubjectsTests(FakesMixin, unittest.IsolatedAsyncioTestCase):
    async def test_tools_list_annonce_les_sujets(self):
        self.wiki_subjects.return_value = "A ; B"
        reply = await mcp_http.handle({"id": 12, "method": "tools/list"})
        tools = reply["result"]["tools"]
        self.assertEqual(len(tools), 4)
        self.assertTrue(tools[0]["description"].endswith(
            mcp_http.SUBJECTS_INTRO + "A ; B" + mcp_http.SUBJECTS_OUTRO))

    async def test_initialize_annonce_les_sujets(self):
        self.wiki_subjects.return_value = "A ; B"
        reply = await mcp_http.handle({"id": 13, "method": "initialize"})
        self.assertEqual(reply["result"]["instructions"],
                         mcp_http.INSTRUCTIONS + mcp_http.SUBJECTS_INTRO + "A ; B"
                         + mcp_http.SUBJECTS_OUTRO)

    async def test_sans_sujet_protocole_inchange(self):
        reply = await mcp_http.handle({"id": 14, "method": "tools/list"})
        self.assertIs(reply["result"]["tools"], mcp_http.TOOLS)
        reply = await mcp_http.handle({"id": 15, "method": "initialize"})
        self.assertEqual(reply["result"]["instructions"], mcp_http.INSTRUCTIONS)


class BatchAndErrorTests(FakesMixin, unittest.IsolatedAsyncioTestCase):
    async def test_erreur_jsonrpc_pour_outil_inconnu_dans_handle(self):
        reply = await mcp_http.handle({"id": 11, "method": "tools/call",
                                       "params": {"name": "memory_delete"}})
        self.assertEqual(reply["error"]["code"], -32602)
        self.assertEqual(reply["id"], 11)


class RouteTests(FakesMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        app = FastAPI()
        app.include_router(mcp_http.router)
        self.client = TestClient(app)
        patcher = mock.patch.object(config, "get", side_effect=lambda key, default="": default)
        patcher.start()
        self.addCleanup(patcher.stop)

    def post(self, payload, **kwargs):
        return self.client.post("/mcp", json=payload, **kwargs)

    def test_initialize_200_json(self):
        response = self.post({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                              "params": {"protocolVersion": "2024-11-05"}})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["id"], 1)
        self.assertEqual(body["result"]["protocolVersion"], "2024-11-05")

    def test_notification_202_corps_vide(self):
        response = self.post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.content, b"")

    def test_outil_memory_search_via_http(self):
        response = self.post({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                              "params": {"name": "memory_search",
                                         "arguments": {"query": "docker"}}})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["result"]["content"][0]["text"], "texte recherche")
        self.search.assert_called_once_with("docker", 5)

    def test_lot_rend_les_reponses_hors_notifications(self):
        response = self.post([
            {"jsonrpc": "2.0", "id": 1, "method": "ping"},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        ])
        self.assertEqual(response.status_code, 200)
        self.assertEqual([r["id"] for r in response.json()], [1, 2])

    def test_lot_de_notifications_seules_202(self):
        response = self.post([{"jsonrpc": "2.0", "method": "notifications/initialized"}])
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.content, b"")

    def test_lot_vide_400(self):
        response = self.post([])
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], -32600)

    def test_corps_invalide_parse_error(self):
        response = self.client.post("/mcp", content=b"{pas du json",
                                    headers={"Content-Type": "application/json"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"jsonrpc": "2.0", "id": None,
                                           "error": {"code": -32700,
                                                     "message": "parse error"}})

    def test_scalaire_json_400(self):
        response = self.client.post("/mcp", content=b"5",
                                    headers={"Content-Type": "application/json"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], -32600)

    def test_mauvais_content_type_415(self):
        response = self.client.post("/mcp", content=b'{"jsonrpc":"2.0","id":1,"method":"ping"}',
                                    headers={"Content-Type": "text/plain"})
        self.assertEqual(response.status_code, 415)
        self.assertEqual(response.json(),
                         {"error": "Content-Type application/json attendu"})

    def test_get_405(self):
        response = self.client.get("/mcp")
        self.assertEqual(response.status_code, 405)
        self.assertEqual(response.headers["Allow"], "POST")
        self.assertEqual(response.json(), {"error": "POST seulement"})

    def test_delete_405(self):
        response = self.client.delete("/mcp")
        self.assertEqual(response.status_code, 405)
        self.assertEqual(response.headers["Allow"], "POST")

    def test_host_etranger_403(self):
        client = TestClient(self.client.app, base_url="http://evil.example.com")
        response = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"error": "hote refuse : evil.example.com"})

    def test_origine_etrangere_403(self):
        response = self.post({"jsonrpc": "2.0", "id": 1, "method": "ping"},
                             headers={"Origin": "http://evil.example.com"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(),
                         {"error": "origine refusee : http://evil.example.com"})

    def test_brain_host_de_la_config_accepte(self):
        patcher = mock.patch.object(
            config, "get",
            side_effect=lambda key, default="": "brain.example.test"
            if key == "BRAIN_HOST" else default)
        patcher.start()
        self.addCleanup(patcher.stop)
        client = TestClient(self.client.app, base_url="http://brain.example.test")
        response = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["result"], {})


class GraphOffTests(FakesMixin, unittest.IsolatedAsyncioTestCase):
    """Graphe de code desactive : le serveur se comporte exactement comme avant."""

    async def test_tools_list_inchange(self):
        reply = await mcp_http.handle({"id": 20, "method": "tools/list"})
        self.assertIs(reply["result"]["tools"], mcp_http.TOOLS)
        self.assertEqual([tool["name"] for tool in reply["result"]["tools"]],
                         ["memory_search", "memory_read", "memory_capture", "memory_ingest"])

    async def test_graph_explain_inconnu(self):
        reply = await mcp_http.handle({"id": 21, "method": "tools/call",
                                       "params": {"name": "graph_explain",
                                                  "arguments": {"depot": "O/R", "nom": "x"}}})
        self.assertEqual(reply["error"], {"code": -32602,
                                          "message": "unknown tool: graph_explain"})
        self.explain.assert_not_called()

    async def test_graph_path_inconnu_dans_call_tool(self):
        result = await mcp_http.call_tool("graph_path", {"depot": "O/R", "a": "a", "b": "b"})
        self.assertEqual(result, {"content": [{"type": "text", "text": "unknown tool: graph_path"}],
                                  "isError": True})
        self.path.assert_not_called()

    async def test_initialize_instructions_inchangees(self):
        self.graph_instructions.return_value = ""
        reply = await mcp_http.handle({"id": 22, "method": "initialize"})
        self.assertEqual(reply["result"]["instructions"], mcp_http.INSTRUCTIONS)


class GraphOnTests(FakesMixin, unittest.IsolatedAsyncioTestCase):
    """Graphe de code active : deux outils de plus, appelables."""

    def setUp(self):
        super().setUp()
        self.graph_enabled.return_value = True
        self.graph_instructions.return_value = GRAPH_PHRASE

    async def call(self, name, arguments=None):
        reply = await mcp_http.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                       "params": {"name": name, "arguments": arguments}})
        self.assertIn("result", reply)
        return reply["result"]

    async def test_tools_list_six_outils(self):
        reply = await mcp_http.handle({"id": 23, "method": "tools/list"})
        names = [tool["name"] for tool in reply["result"]["tools"]]
        self.assertEqual(names, ["memory_search", "memory_read", "memory_capture",
                                 "memory_ingest", "graph_explain", "graph_path"])
        self.assertEqual(len(mcp_http.TOOLS), 4)

    async def test_tools_list_avec_sujets_et_graphe(self):
        self.wiki_subjects.return_value = "A ; B"
        reply = await mcp_http.handle({"id": 24, "method": "tools/list"})
        tools = reply["result"]["tools"]
        self.assertEqual(len(tools), 6)
        self.assertTrue(tools[0]["description"].endswith(
            mcp_http.SUBJECTS_INTRO + "A ; B" + mcp_http.SUBJECTS_OUTRO))
        self.assertEqual(tools[4:], fake_codegraph.TOOLS)

    async def test_initialize_finit_par_la_phrase_du_graphe(self):
        reply = await mcp_http.handle({"id": 25, "method": "initialize"})
        self.assertEqual(reply["result"]["instructions"],
                         mcp_http.INSTRUCTIONS + " " + GRAPH_PHRASE)

    async def test_graph_explain_sans_branche(self):
        result = await self.call("graph_explain", {"depot": "O/R", "nom": "x"})
        self.assertEqual(result, {"content": [{"type": "text", "text": "texte graphe"}],
                                  "isError": False})
        self.explain.assert_called_once_with("O/R", "x", "")

    async def test_graph_explain_avec_branche(self):
        await self.call("graph_explain", {"depot": "O/R", "nom": "x", "branche": "main"})
        self.explain.assert_called_once_with("O/R", "x", "main")

    async def test_graph_explain_branche_null(self):
        await self.call("graph_explain", {"depot": "O/R", "nom": "x", "branche": None})
        self.explain.assert_called_once_with("O/R", "x", "")

    async def test_graph_path(self):
        result = await self.call("graph_path", {"depot": "O/R", "a": "a", "b": "b"})
        self.assertFalse(result["isError"])
        self.path.assert_called_once_with("O/R", "a", "b", "")

    async def test_graph_path_avec_branche(self):
        await self.call("graph_path", {"depot": "O/R", "a": "a", "b": "b", "branche": "dev"})
        self.path.assert_called_once_with("O/R", "a", "b", "dev")

    async def test_graph_depot_absent(self):
        result = await self.call("graph_explain", {"nom": "x"})
        self.assertTrue(result["isError"])
        self.assertEqual(result["content"][0]["text"], "depot est obligatoire.")
        self.explain.assert_not_called()

    async def test_graph_branche_pas_chaine(self):
        result = await self.call("graph_explain", {"depot": "O/R", "nom": "x", "branche": 5})
        self.assertTrue(result["isError"])
        self.assertEqual(result["content"][0]["text"], "branche doit être une chaîne.")
        self.explain.assert_not_called()

    async def test_graph_error_message_inchange(self):
        self.explain.side_effect = GraphError("Dépôt inconnu : X.")
        result = await self.call("graph_explain", {"depot": "X", "nom": "x"})
        self.assertEqual(result, {"content": [{"type": "text", "text": "Dépôt inconnu : X."}],
                                  "isError": True})


class GraphRouteTests(FakesMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.graph_enabled.return_value = True
        app = FastAPI()
        app.include_router(mcp_http.router)
        self.client = TestClient(app)
        patcher = mock.patch.object(config, "get", side_effect=lambda key, default="": default)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_tools_list_via_http_six_outils(self):
        response = self.client.post("/mcp", json={"jsonrpc": "2.0", "id": 1,
                                                  "method": "tools/list"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["result"]["tools"]), 6)


PHRASE_ACTU = "Actualités suivies par la box : news_sources liste les sources, news_add en ajoute une."


class NewsOffTests(FakesMixin, unittest.IsolatedAsyncioTestCase):
    """Actualites eteintes : pas d outil de plus, appel refuse, consigne inchangee."""

    async def test_tools_list_inchange(self):
        reply = await mcp_http.handle({"id": 30, "method": "tools/list"})
        self.assertIs(reply["result"]["tools"], mcp_http.TOOLS)

    async def test_news_add_inconnu(self):
        reply = await mcp_http.handle({"id": 31, "method": "tools/call",
                                       "params": {"name": "news_add",
                                                  "arguments": {"url": "https://ex.fr"}}})
        self.assertEqual(reply["error"], {"code": -32602, "message": "unknown tool: news_add"})

    async def test_initialize_sans_phrase(self):
        reply = await mcp_http.handle({"id": 32, "method": "initialize"})
        self.assertEqual(reply["result"]["instructions"], mcp_http.INSTRUCTIONS)


class NewsOnTests(FakesMixin, unittest.IsolatedAsyncioTestCase):
    """Actualites allumees : deux outils de plus, lisibles et appelables."""

    def setUp(self):
        super().setUp()
        self.news_enabled.return_value = True
        self.news_instructions.return_value = PHRASE_ACTU
        self.reglages = mock.Mock(return_value={
            "enabled": True, "feeds": ["https://ex.fr/rss"], "provider": "", "model": "",
            "interests": "IA"})
        self.etat = mock.Mock(return_value={
            "last_run": "2026-12-09T12:00:00+00:00", "running": False,
            "errors": {"https://ex.fr/rss": "delai depasse"}})
        for nom, faux in (("settings", self.reglages), ("state", self.etat)):
            patcher = mock.patch.object(mcp_http.actu, nom, faux)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def call(self, name, arguments=None):
        reply = await mcp_http.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                       "params": {"name": name, "arguments": arguments}})
        self.assertIn("result", reply)
        return reply["result"]

    async def test_tools_list_avec_deux_outils_actualites(self):
        reply = await mcp_http.handle({"id": 33, "method": "tools/list"})
        tools = reply["result"]["tools"]
        self.assertEqual([tool["name"] for tool in tools],
                         ["memory_search", "memory_read", "memory_capture", "memory_ingest",
                          "news_sources", "news_add"])
        self.assertEqual(tools[4:], mcp_http.actu.TOOLS)

    async def test_tools_list_avec_graphe_puis_actualites(self):
        self.graph_enabled.return_value = True
        reply = await mcp_http.handle({"id": 34, "method": "tools/list"})
        names = [tool["name"] for tool in reply["result"]["tools"]]
        self.assertEqual(names[4:], ["graph_explain", "graph_path", "news_sources", "news_add"])

    async def test_initialize_finit_par_la_phrase_des_actualites(self):
        reply = await mcp_http.handle({"id": 35, "method": "initialize"})
        self.assertEqual(reply["result"]["instructions"], mcp_http.INSTRUCTIONS + " " + PHRASE_ACTU)

    async def test_news_sources_liste_adresses_erreurs_et_interets(self):
        result = await self.call("news_sources", {})
        self.assertFalse(result["isError"])
        self.assertEqual(
            result["content"][0]["text"],
            "Actualités allumées : 1 source(s) suivie(s), %d au plus. "
            "Dernier relevé : 2026-12-09T12:00:00+00:00.\n"
            "- https://ex.fr/rss (erreur au dernier relevé : delai depasse)\n"
            "Centres d'intérêt : IA" % mcp_http.actu.MAX_FEEDS)

    async def test_news_sources_sans_source_ni_relevé(self):
        self.reglages.return_value = {"enabled": True, "feeds": [], "provider": "", "model": "",
                                      "interests": ""}
        self.etat.return_value = {"last_run": None, "running": False, "errors": {}}
        result = await self.call("news_sources")
        self.assertEqual(
            result["content"][0]["text"],
            "Actualités allumées : 0 source(s) suivie(s), %d au plus.\n"
            "Aucune source pour l'instant." % mcp_http.actu.MAX_FEEDS)

    async def test_news_add_ajoute_la_source(self):
        admin = mock.Mock(return_value={"added": True, "feed": "https://ex.fr/feed.xml",
                                        "title": "Le Journal", "feeds": 2})
        with mock.patch.object(mcp_http.actu, "_admin_post", admin):
            result = await self.call("news_add", {"url": "https://ex.fr"})
        self.assertFalse(result["isError"])
        self.assertTrue(result["content"][0]["text"].startswith(
            "Source ajoutée : « Le Journal » (https://ex.fr/feed.xml). 2 source(s) suivie(s)."))
        admin.assert_called_once_with("/api/actu/feeds", {"url": "https://ex.fr"})

    async def test_news_add_deja_suivie(self):
        admin = mock.Mock(return_value={"added": False, "feed": "https://ex.fr/feed.xml",
                                        "title": "Le Journal", "feeds": 2})
        with mock.patch.object(mcp_http.actu, "_admin_post", admin):
            result = await self.call("news_add", {"url": "https://ex.fr/feed.xml"})
        self.assertEqual(result["content"][0]["text"],
                         "Déjà suivie : « Le Journal » (https://ex.fr/feed.xml).")
        self.assertFalse(result["isError"])

    async def test_news_add_erreur_actu_en_is_error(self):
        admin = mock.Mock(side_effect=mcp_http.actu.ActuError("Aucun flux RSS ou Atom trouvé."))
        with mock.patch.object(mcp_http.actu, "_admin_post", admin):
            result = await self.call("news_add", {"url": "https://ex.fr"})
        self.assertTrue(result["isError"])
        self.assertEqual(result["content"][0]["text"], "Aucun flux RSS ou Atom trouvé.")

    async def test_news_add_url_absente(self):
        admin = mock.Mock()
        with mock.patch.object(mcp_http.actu, "_admin_post", admin):
            result = await self.call("news_add", {})
        self.assertTrue(result["isError"])
        self.assertEqual(result["content"][0]["text"], "url est obligatoire.")
        admin.assert_not_called()


if __name__ == "__main__":
    unittest.main()
