"""Tests de gateway/mcp_http.py : protocole MCP, outils, Host/Origin, route HTTP.

memory et intake sont remplaces par de faux modules : aucun reseau, aucune base.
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
fake_memory = types.ModuleType("memory")
fake_memory.ToolError = ToolError
fake_intake = types.ModuleType("intake")
_vrais = {nom: sys.modules.get(nom) for nom in ("memory", "intake", "mcp_http")}
sys.modules["memory"] = fake_memory
sys.modules["intake"] = fake_intake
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


class HostRefusalTests(unittest.TestCase):
    def test_nom_local_accepte(self):
        self.assertIsNone(mcp_http.host_refusal("memory.local", None))

    def test_ipv4_avec_port_acceptee(self):
        self.assertIsNone(mcp_http.host_refusal("192.168.1.10:80", None))

    def test_ipv6_entre_crochets_avec_port_acceptee(self):
        self.assertIsNone(mcp_http.host_refusal("[::1]:8000", None))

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


if __name__ == "__main__":
    unittest.main()
