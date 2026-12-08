"""Relais Vertex : API compatible OpenAI, traduite vers Google Vertex AI.

Les autres services de la box appellent /v1/chat/completions, /v1/embeddings
et /v1/models comme n'importe quel fournisseur OpenAI, sans clé. Le relais
ajoute le jeton du compte de service (module auth), réécrit le modèle et
traduit les embeddings vers l'appel natif de Vertex.
"""
import asyncio
import base64
import json
import os
import struct
import time
from collections.abc import Callable

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

import auth

LOCATION = os.environ.get("VERTEX_LOCATION", "global")
PUBLISHER = "google"
EMBED_PARALLEL = 4     # appels d'embedding simultanés
MODELS_TTL = 600       # secondes de cache de la liste des modèles
MODELS_PAGES = 10      # pages lues au plus pour la liste des modèles
TRANSPORT = None       # les tests y mettent un httpx.MockTransport
tokens = auth.Tokens()

app = FastAPI(title="Relais Vertex")

_models: tuple[float, list[str]] | None = None   # (instant monotonic, ids) de la liste en cache
_client: tuple[object, httpx.AsyncClient] | None = None   # (TRANSPORT du moment, client partagé)


class Erreur(Exception):
    """Erreur du relais : code HTTP, type et message montrés à l'appelant."""

    def __init__(self, code: int, kind: str, message: str):
        super().__init__(message)
        self.code = code
        self.kind = kind
        self.message = message


def host() -> str:
    if LOCATION == "global":
        return "aiplatform.googleapis.com"
    return f"{LOCATION}-aiplatform.googleapis.com"


def base(project: str) -> str:
    return f"https://{host()}/v1/projects/{project}/locations/{LOCATION}"


def client() -> httpx.AsyncClient:
    """Client partagé : les connexions vers Google sont gardées ouvertes d'un appel à l'autre
    (un lot d'embeddings fait un appel par texte). Refait si TRANSPORT a changé."""
    global _client
    if _client is None or _client[0] is not TRANSPORT:
        _client = (TRANSPORT, httpx.AsyncClient(
            transport=TRANSPORT, timeout=httpx.Timeout(300, connect=10)))
    return _client[1]


def forget_models() -> None:
    """Vide le cache de la liste des modèles."""
    global _models
    _models = None


def _reponse_erreur(code: int, kind: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"message": message, "type": kind}}, status_code=code)


@app.exception_handler(Erreur)
async def _gere_erreur(_request, exc: Erreur):
    return _reponse_erreur(exc.code, exc.kind, exc.message)


@app.exception_handler(auth.AuthError)
async def _gere_auth(_request, exc: auth.AuthError):
    return _reponse_erreur(503, "vertex_auth", str(exc))


@app.exception_handler(httpx.HTTPError)
async def _gere_reseau(_request, exc: httpx.HTTPError):
    return _reponse_erreur(502, "vertex_unreachable", "Vertex ne répond pas.")


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _inattendu() -> Erreur:
    return Erreur(502, "vertex_error", "Réponse Vertex inattendue.")


def _vertex_erreur(code: int, raw: bytes) -> Erreur:
    """Erreur renvoyée par Vertex, avec le même code HTTP et son message."""
    message = f"Vertex a répondu {code}"
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    if isinstance(data, list) and data:
        data = data[0]
    if isinstance(data, dict) and isinstance(data.get("error"), dict):
        texte = data["error"].get("message")
        if isinstance(texte, str) and texte:
            message = texte
    return Erreur(code, "vertex_error", message)


def _ok_json(rep: httpx.Response) -> dict:
    """Corps JSON d'une réponse Vertex réussie ; lève Erreur sinon."""
    if rep.status_code != 200:
        raise _vertex_erreur(rep.status_code, rep.content)
    try:
        data = rep.json()
    except ValueError:
        raise _inattendu() from None
    if not isinstance(data, dict):
        raise _inattendu()
    return data


async def _corps(request: Request) -> dict:
    """Corps JSON en dictionnaire ; sinon 400."""
    try:
        corps = await request.json()
    except ValueError:
        corps = None
    if not isinstance(corps, dict):
        raise Erreur(400, "invalid_request", "Le corps doit être un objet JSON.")
    return corps


async def _open(method: str, url_de: Callable[[str], str], body=None, params=None):
    """Envoie la requête à Vertex avec le jeton. Sur un 401, oublie le jeton et réessaie une fois.

    Rend la réponse avec le corps encore ouvert : l'appelant la ferme.
    """
    for essai in (1, 2):
        jeton, projet = await asyncio.to_thread(tokens.get)
        c = client()
        requete = c.build_request(
            method, url_de(projet), json=body, params=params,
            headers={"Authorization": f"Bearer {jeton}"})
        rep = await c.send(requete, stream=True)
        if rep.status_code == 401 and essai == 1:
            await rep.aclose()
            tokens.invalidate()
            continue
        return rep


async def _call(method: str, url_de: Callable[[str], str], body=None, params=None) -> httpx.Response:
    """Appel Vertex complet : le corps est lu avant de rendre la réponse."""
    rep = await _open(method, url_de, body, params)
    try:
        await rep.aread()
    finally:
        await rep.aclose()
    return rep


async def _flux(body: dict) -> Response:
    """Chat en flux : les octets de Vertex sont recopiés au fil de l'eau."""
    rep = await _open("POST", _chat_url, body)
    if rep.status_code != 200:
        try:
            await rep.aread()
            erreur = _vertex_erreur(rep.status_code, rep.content)
        finally:
            await rep.aclose()
        raise erreur

    async def octets():
        try:
            # aiter_bytes, pas aiter_raw : Google compresse sa réponse (gzip), et les octets
            # bruts repartiraient illisibles, sans l'en-tête qui annonce la compression.
            async for morceau in rep.aiter_bytes():
                yield morceau
        finally:
            await rep.aclose()

    return StreamingResponse(octets(), media_type="text/event-stream")


async def _modeles() -> list[str]:
    """Ids des modèles Google, triés sans tenir compte de la casse. Gardés MODELS_TTL secondes."""
    global _models
    if _models is not None and time.monotonic() - _models[0] < MODELS_TTL:
        return _models[1]
    url = f"https://{host()}/v1beta1/publishers/{PUBLISHER}/models"
    noms: list[str] = []
    jeton = None
    for _ in range(MODELS_PAGES):
        params = {"pageSize": 200}
        if jeton:
            params["pageToken"] = jeton
        donnees = _ok_json(await _call("GET", lambda _p: url, params=params))
        modeles = donnees.get("publisherModels", [])
        for m in modeles if isinstance(modeles, list) else []:
            nom = m.get("name") if isinstance(m, dict) else None
            if isinstance(nom, str) and nom:
                noms.append(nom.rsplit("/", 1)[-1])
        jeton = donnees.get("nextPageToken")
        if not isinstance(jeton, str) or not jeton:
            break
    ids = sorted(dict.fromkeys(noms), key=lambda s: (s.lower(), s))
    _models = (time.monotonic(), ids)
    return ids


def _chat_url(projet: str) -> str:
    return base(projet) + "/endpoints/openapi/chat/completions"


def _embed_url(projet: str, modele: str) -> str:
    return f"{base(projet)}/publishers/{PUBLISHER}/models/{modele}:embedContent"


def _valeurs(rep: dict) -> list[float]:
    """Valeurs du vecteur d'un embedding Vertex."""
    try:
        valeurs = rep["embedding"]["values"]
    except (KeyError, TypeError):
        raise _inattendu() from None
    if not isinstance(valeurs, list) or not all(_is_number(v) for v in valeurs):
        raise _inattendu()
    return [float(v) for v in valeurs]


def _tokens(rep: dict) -> int:
    """Nombre de jetons facturés pour un embedding ; 0 si Vertex ne le dit pas."""
    usage = rep.get("usageMetadata")
    n = usage.get("promptTokenCount") if isinstance(usage, dict) else None
    return n if _is_int(n) and n >= 0 else 0


@app.get("/api/ping")
async def ping():
    return {"ok": True}


@app.get("/status")
async def statut():
    """Toujours 200 : dit si le compte est déposé et si Google donne un jeton."""
    corps = {"configured": False, "project": None, "account": None, "ok": False, "error": None}
    try:
        compte = await asyncio.to_thread(tokens.account)
        corps.update(configured=True, project=compte["project"], account=compte["account"])
        await asyncio.to_thread(tokens.get)
        corps["ok"] = True
    except auth.AuthError as exc:
        corps["error"] = str(exc)
    return corps


@app.get("/v1/models")
async def modeles():
    ids = await _modeles()
    return {"object": "list",
            "data": [{"id": i, "object": "model", "owned_by": PUBLISHER} for i in ids]}


@app.post("/v1/chat/completions")
async def chat(request: Request):
    body = await _corps(request)
    model = body.get("model")
    if not isinstance(model, str) or not model:
        raise Erreur(400, "invalid_request", "Le champ model est manquant.")
    if "/" not in model:
        body["model"] = f"{PUBLISHER}/{model}"
    if body.get("stream") is True:
        return await _flux(body)
    rep = await _call("POST", _chat_url, body)
    if rep.status_code != 200:
        raise _vertex_erreur(rep.status_code, rep.content)
    return Response(content=rep.content, media_type="application/json")


@app.post("/v1/embeddings")
async def embeddings(request: Request):
    body = await _corps(request)
    recu = body.get("model")
    modele = recu.rsplit("/", 1)[-1] if isinstance(recu, str) else ""
    if not modele:
        raise Erreur(400, "invalid_request", "Le champ model est manquant.")
    entree = body.get("input")
    if isinstance(entree, str):
        textes = [entree]
    elif isinstance(entree, list) and entree and all(isinstance(t, str) for t in entree):
        textes = entree
    else:
        raise Erreur(400, "invalid_request", "input doit être un texte ou une liste de textes.")
    dims = body.get("dimensions")
    if dims is not None and (not _is_int(dims) or dims < 1):
        raise Erreur(400, "invalid_request", "dimensions doit être un entier positif.")
    fmt = body.get("encoding_format", "float")
    if fmt not in ("float", "base64"):
        raise Erreur(400, "invalid_request", "encoding_format doit être float ou base64.")

    semaphore = asyncio.Semaphore(EMBED_PARALLEL)

    async def un(texte: str) -> dict:
        corps = {"content": {"parts": [{"text": texte}]}}
        if dims is not None:
            corps["outputDimensionality"] = dims
        async with semaphore:
            rep = await _call("POST", lambda p: _embed_url(p, modele), corps)
        return _ok_json(rep)

    taches = [asyncio.create_task(un(t)) for t in textes]
    try:
        reponses = await asyncio.gather(*taches)
    except BaseException:
        for t in taches:
            t.cancel()
        raise

    donnees = []
    total = 0
    for i, rep in enumerate(reponses):
        valeurs = _valeurs(rep)
        total += _tokens(rep)
        if fmt == "base64":
            try:
                emb = base64.b64encode(struct.pack("<%df" % len(valeurs), *valeurs)).decode("ascii")
            except (OverflowError, struct.error):
                raise _inattendu() from None
        else:
            emb = valeurs
        donnees.append({"object": "embedding", "index": i, "embedding": emb})
    return {"object": "list", "data": donnees, "model": recu,
            "usage": {"prompt_tokens": total, "total_tokens": total}}
