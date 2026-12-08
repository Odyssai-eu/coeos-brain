import asyncio
import base64
import json
import struct
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import app  # noqa: E402
import auth  # noqa: E402

BASE = "https://aiplatform.googleapis.com/v1/projects/projet-essai/locations/global"
CHAT_URL = BASE + "/endpoints/openapi/chat/completions"
MODELS_URL = "https://aiplatform.googleapis.com/v1beta1/publishers/google/models"
EMBED_URL = BASE + "/publishers/google/models/{}:embedContent"

# Retard, en secondes, de la réponse d'embedding selon le texte : sert à faire répondre dans le désordre.
DELAIS = {"un": 0.05, "deux": 0.02, "trois": 0.0}


class FakeTokens:
    """Remplace app.tokens : compte les appels, peut lever une AuthError."""

    def __init__(self):
        self.gets = 0
        self.invalidated = 0
        self.error = None

    def get(self):
        self.gets += 1
        if self.error is not None:
            raise self.error
        return "jeton-essai", "projet-essai"

    def invalidate(self):
        self.invalidated += 1

    def account(self):
        if self.error is not None:
            raise self.error
        return {"project": "projet-essai", "account": "compte-essai@projet-essai.example"}


class Morceaux(httpx.AsyncByteStream):
    """Corps de réponse servi morceau par morceau, comme un flux réseau."""

    def __init__(self, morceaux):
        self.morceaux = morceaux

    async def __aiter__(self):
        for morceau in self.morceaux:
            await asyncio.sleep(0)
            yield morceau


def vecteur(texte: str) -> list[float]:
    return [float(len(texte)), 0.5, -1.25]


class RelayTest(unittest.TestCase):
    def setUp(self):
        app.forget_models()
        self.tokens = FakeTokens()
        self.requests = []
        self.reply = None   # fonction (requête) -> réponse, sync ou async
        for patch in (mock.patch.object(app, "tokens", self.tokens),
                      mock.patch.object(app, "TRANSPORT", httpx.MockTransport(self._handle))):
            patch.start()
            self.addCleanup(patch.stop)
        self.client = TestClient(app.app)
        self.addCleanup(app.forget_models)

    async def _handle(self, request: httpx.Request):
        self.requests.append(request)
        rep = self.reply(request)
        if asyncio.iscoroutine(rep):
            rep = await rep
        return rep

    def upstream_body(self, index=0):
        return json.loads(self.requests[index].content)


class PingStatusTest(RelayTest):
    def test_ping(self):
        r = self.client.get("/api/ping")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"ok": True})

    def test_status_configure_et_ok(self):
        r = self.client.get("/status")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"configured": True, "project": "projet-essai",
                                    "account": "compte-essai@projet-essai.example",
                                    "ok": True, "error": None})

    def test_status_auth_error_reste_200(self):
        self.tokens.error = auth.AuthError("Aucun compte Vertex déposé.")
        r = self.client.get("/status")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertFalse(body["ok"])
        self.assertFalse(body["configured"])
        self.assertEqual(body["error"], "Aucun compte Vertex déposé.")


class ModelsTest(RelayTest):
    def test_pagination_tri_dedoublonnage_et_jeton(self):
        def reply(request):
            if request.url.params.get("pageToken") is None:
                return httpx.Response(200, json={
                    "publisherModels": [
                        {"name": "publishers/google/models/gemini-2.5-pro"},
                        {"name": "publishers/google/models/gemini-2.5-flash"}],
                    "nextPageToken": "page-2"})
            return httpx.Response(200, json={
                "publisherModels": [
                    {"name": "publishers/google/models/Gemini-2.0-flash"},
                    {"name": "publishers/google/models/gemini-2.5-flash"}]})
        self.reply = reply
        r = self.client.get("/v1/models")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["object"], "list")
        self.assertEqual(r.json()["data"], [
            {"id": "Gemini-2.0-flash", "object": "model", "owned_by": "google"},
            {"id": "gemini-2.5-flash", "object": "model", "owned_by": "google"},
            {"id": "gemini-2.5-pro", "object": "model", "owned_by": "google"},
        ])
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.requests[0].url.params["pageSize"], "200")
        self.assertEqual(self.requests[1].url.params["pageToken"], "page-2")
        self.assertEqual(self.requests[0].headers["authorization"], "Bearer jeton-essai")
        self.assertEqual(str(self.requests[0].url).split("?")[0], MODELS_URL)

    def test_cache(self):
        self.reply = lambda request: httpx.Response(200, json={
            "publisherModels": [{"name": "publishers/google/models/gemini-2.5-flash"}]})
        self.client.get("/v1/models")
        self.client.get("/v1/models")
        self.assertEqual(len(self.requests), 1)


class ChatTest(RelayTest):
    BODY = {"model": "gemini-3.5-flash-lite",
            "messages": [{"role": "user", "content": "bonjour"}],
            "temperature": 0.2}

    def answer(self, body=None):
        body = body or {"id": "x", "choices": [{"message": {"role": "assistant", "content": "salut"}}]}
        self.reply = lambda request: httpx.Response(200, json=body)
        return body

    def test_prefixe_google_et_url(self):
        self.answer()
        self.client.post("/v1/chat/completions", json=self.BODY)
        self.assertEqual(str(self.requests[0].url), CHAT_URL)
        self.assertEqual(self.upstream_body()["model"], "google/gemini-3.5-flash-lite")

    def test_pas_de_prefixe_si_slash(self):
        self.answer()
        self.client.post("/v1/chat/completions", json={**self.BODY, "model": "google/gemini-2.5-flash"})
        self.assertEqual(self.upstream_body()["model"], "google/gemini-2.5-flash")

    def test_corps_relaye_intact_et_reponse_relayee(self):
        expected = self.answer()
        r = self.client.post("/v1/chat/completions", json=self.BODY)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), expected)
        self.assertEqual(self.upstream_body(), {**self.BODY, "model": "google/gemini-3.5-flash-lite"})

    def test_model_manquant_400(self):
        self.answer()
        for body in ({"messages": []}, {"model": 5, "messages": []}):
            with self.subTest(body=body):
                r = self.client.post("/v1/chat/completions", json=body)
                self.assertEqual(r.status_code, 400)
                self.assertEqual(r.json()["error"]["type"], "invalid_request")
        self.assertEqual(self.requests, [])

    def test_corps_pas_un_objet_400(self):
        self.answer()
        r = self.client.post("/v1/chat/completions", content=b"[1, 2]",
                             headers={"Content-Type": "application/json"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["error"]["type"], "invalid_request")

    def test_erreur_vertex_objet(self):
        self.reply = lambda request: httpx.Response(404, json={
            "error": {"code": 404, "message": "Modèle introuvable.", "status": "NOT_FOUND"}})
        r = self.client.post("/v1/chat/completions", json=self.BODY)
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.json(), {"error": {"message": "Modèle introuvable.", "type": "vertex_error"}})

    def test_erreur_vertex_liste(self):
        self.reply = lambda request: httpx.Response(404, json=[
            {"error": {"code": 404, "message": "Modèle introuvable.", "status": "NOT_FOUND"}}])
        r = self.client.post("/v1/chat/completions", json=self.BODY)
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.json()["error"]["message"], "Modèle introuvable.")

    def test_erreur_vertex_sans_message(self):
        self.reply = lambda request: httpx.Response(503, content=b"<html>")
        r = self.client.post("/v1/chat/completions", json=self.BODY)
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json()["error"]["message"], "Vertex a répondu 503")

    def test_401_puis_200_reessaie_une_fois(self):
        answers = iter([httpx.Response(401, json={"error": {"message": "expiré"}}),
                        httpx.Response(200, json={"ok": True})])
        self.reply = lambda request: next(answers)
        r = self.client.post("/v1/chat/completions", json=self.BODY)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"ok": True})
        self.assertEqual(self.tokens.invalidated, 1)
        self.assertEqual(len(self.requests), 2)

    def test_connexion_refusee_502(self):
        def reply(request):
            raise httpx.ConnectError("refusé")
        self.reply = reply
        r = self.client.post("/v1/chat/completions", json=self.BODY)
        self.assertEqual(r.status_code, 502)
        self.assertEqual(r.json(), {"error": {"message": "Vertex ne répond pas.", "type": "vertex_unreachable"}})

    def test_auth_error_503(self):
        self.tokens.error = auth.AuthError("Google a refusé le compte Vertex : invalid_grant")
        r = self.client.post("/v1/chat/completions", json=self.BODY)
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json()["error"]["type"], "vertex_auth")
        self.assertEqual(self.requests, [])

    def test_authorization_de_l_appelant_ignoree(self):
        self.answer()
        self.client.post("/v1/chat/completions", json=self.BODY,
                         headers={"Authorization": "Bearer intrus"})
        self.assertEqual(self.requests[0].headers["authorization"], "Bearer jeton-essai")

    def test_flux_recopie_les_octets(self):
        morceaux = [b'data: {"choices":', b'[]}\n\ndata: [DONE]\n\n']
        sse = b"".join(morceaux)
        # Un vrai flux découpé en morceaux : un Response(content=...) serait lu d'un coup.
        self.reply = lambda request: httpx.Response(200, stream=Morceaux(morceaux))
        r = self.client.post("/v1/chat/completions", json={**self.BODY, "stream": True})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.headers["content-type"].startswith("text/event-stream"))
        self.assertEqual(r.content, sse)
        self.assertTrue(self.upstream_body()["stream"])

    def test_flux_compresse_par_google_repart_lisible(self):
        # Google compresse sa réponse : le relais doit rendre le texte, pas les octets gzip.
        import gzip
        texte = b'data: {"choices":[{"delta":{"content":"un"}}]}\n\ndata: [DONE]\n\n'
        compresse = gzip.compress(texte)
        morceaux = [compresse[:10], compresse[10:]]
        self.reply = lambda request: httpx.Response(
            200, stream=Morceaux(morceaux), headers={"Content-Encoding": "gzip"})
        r = self.client.post("/v1/chat/completions", json={**self.BODY, "stream": True})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.content, texte)
        self.assertNotIn("content-encoding", r.headers)

    def test_flux_erreur_vertex_en_json(self):
        self.reply = lambda request: httpx.Response(429, json={"error": {"message": "Quota dépassé."}})
        r = self.client.post("/v1/chat/completions", json={**self.BODY, "stream": True})
        self.assertEqual(r.status_code, 429)
        self.assertEqual(r.json(), {"error": {"message": "Quota dépassé.", "type": "vertex_error"}})


class EmbeddingsTest(RelayTest):
    def embed(self, request):
        """Réponse Vertex pour embedContent : vecteur dépendant du texte, retard et quota selon le texte."""
        corps = json.loads(request.content)
        texte = corps["content"]["parts"][0]["text"]
        return self._embed_later(texte, corps)

    async def _embed_later(self, texte, corps):
        await asyncio.sleep(DELAIS.get(texte, 0))
        if texte == getattr(self, "quota_sur", None):
            return httpx.Response(429, json={"error": {"message": "Quota dépassé."}})
        return httpx.Response(200, json={
            "embedding": {"values": vecteur(texte)},
            "usageMetadata": {"promptTokenCount": len(texte.split())}})

    def setUp(self):
        super().setUp()
        self.reply = self.embed

    def test_chaine_unique(self):
        r = self.client.post("/v1/embeddings", json={"model": "gemini-embedding-2", "input": "un"})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["object"], "list")
        self.assertEqual(body["model"], "gemini-embedding-2")
        self.assertEqual(body["data"], [{"object": "embedding", "index": 0, "embedding": vecteur("un")}])
        self.assertEqual(str(self.requests[0].url), EMBED_URL.format("gemini-embedding-2"))

    def test_liste_ordre_conserve_meme_si_reponses_dans_le_desordre(self):
        r = self.client.post("/v1/embeddings", json={"model": "gemini-embedding-2",
                                                     "input": ["un", "deux", "trois"]})
        self.assertEqual(r.status_code, 200)
        data = r.json()["data"]
        self.assertEqual([d["index"] for d in data], [0, 1, 2])
        self.assertEqual([d["embedding"] for d in data],
                         [vecteur("un"), vecteur("deux"), vecteur("trois")])
        self.assertEqual(len(self.requests), 3)

    def test_dimensions_transmises(self):
        self.client.post("/v1/embeddings", json={"model": "gemini-embedding-2", "input": "un",
                                                 "dimensions": 256})
        self.assertEqual(self.upstream_body()["outputDimensionality"], 256)

    def test_sans_dimensions_pas_de_champ(self):
        self.client.post("/v1/embeddings", json={"model": "gemini-embedding-2", "input": "un"})
        self.assertNotIn("outputDimensionality", self.upstream_body())

    def test_base64_decodable(self):
        r = self.client.post("/v1/embeddings", json={"model": "gemini-embedding-2", "input": "un",
                                                     "encoding_format": "base64"})
        self.assertEqual(r.status_code, 200)
        raw = base64.b64decode(r.json()["data"][0]["embedding"])
        values = struct.unpack("<%df" % (len(raw) // 4), raw)
        for got, want in zip(values, vecteur("un")):
            self.assertAlmostEqual(got, want, delta=1e-6)
        self.assertEqual(len(values), 3)

    def test_nom_de_modele_avec_prefixe(self):
        r = self.client.post("/v1/embeddings", json={"model": "google/gemini-embedding-2", "input": "un"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(str(self.requests[0].url), EMBED_URL.format("gemini-embedding-2"))
        self.assertEqual(r.json()["model"], "google/gemini-embedding-2")

    def test_usage_additionne(self):
        r = self.client.post("/v1/embeddings", json={"model": "gemini-embedding-2",
                                                     "input": ["un", "deux", "un deux trois"]})
        self.assertEqual(r.json()["usage"], {"prompt_tokens": 5, "total_tokens": 5})

    def test_entree_invalide_400(self):
        for entree in (5, [], ["un", 3], None):
            with self.subTest(input=entree):
                r = self.client.post("/v1/embeddings", json={"model": "gemini-embedding-2",
                                                             "input": entree})
                self.assertEqual(r.status_code, 400)
                self.assertEqual(r.json()["error"]["message"],
                                 "input doit être un texte ou une liste de textes.")
        self.assertEqual(self.requests, [])

    def test_encoding_format_inconnu_400(self):
        r = self.client.post("/v1/embeddings", json={"model": "gemini-embedding-2", "input": "un",
                                                     "encoding_format": "hex"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.requests, [])

    def test_un_appel_en_429_fait_echouer_la_requete(self):
        self.quota_sur = "deux"
        r = self.client.post("/v1/embeddings", json={"model": "gemini-embedding-2",
                                                     "input": ["un", "deux", "trois"]})
        self.assertEqual(r.status_code, 429)
        self.assertEqual(r.json()["error"], {"message": "Quota dépassé.", "type": "vertex_error"})


if __name__ == "__main__":
    unittest.main()
