"""Porte du bouton du navigateur : GET /clip sert la fenetre, POST /clip recoit la page.

La fenetre (static/clip.html) recoit de la page d origine son adresse, son titre et
son HTML, puis les envoie ici. Sans HTML, seule l adresse est envoyee : la box
telecharge la page elle-meme. Le POST exige un Host/Origin locaux et le jeton du
bouton (en-tete X-Clip-Token).
"""
from __future__ import annotations

import json
import logging
import secrets
import unicodedata
from pathlib import Path
from urllib.parse import urldefrag, urlsplit

import config
import intake
import youtube
from hostcheck import host_refusal
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response

PAGE = Path(__file__).resolve().parent / "static" / "clip.html"
TITLE_MAX = 300
URL_MAX = 2000
SCHEMES = ("http", "https")

log = logging.getLogger("gateway.clip")
router = APIRouter()


def clean_url(value: object) -> str | None:
    """Adresse nettoyee, ou None si elle est refusee (schema, hote, caracteres, longueur)."""
    if not isinstance(value, str):
        return None
    url, _fragment = urldefrag(value.strip())
    if len(url) > URL_MAX:
        return None
    if any(c.isspace() or unicodedata.category(c) == "Cc" for c in url):
        return None
    try:
        parts = urlsplit(url)
        hostname = parts.hostname
    except ValueError:
        return None
    if parts.scheme.lower() not in SCHEMES or not hostname:
        return None
    return url


async def read_json(request: Request, limit: int) -> object:
    """Corps JSON decode, en comptant les octets : au-dela de limit, 413 sans lire la suite."""
    declared = request.headers.get("content-length")
    if declared is not None and declared.isascii() and declared.isdigit() \
            and int(declared) > limit:
        raise HTTPException(status_code=413, detail="page trop volumineuse")
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise HTTPException(status_code=413, detail="page trop volumineuse")
        chunks.append(chunk)
    try:
        return json.loads(b"".join(chunks).decode("utf-8"))
    except ValueError:
        raise HTTPException(status_code=400, detail="corps JSON illisible") from None


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": message})


def _clean_title(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    return " ".join(value.split())[:TITLE_MAX] or None


@router.get("/clip")
async def get_clip():
    try:
        page = PAGE.read_bytes()
    except OSError:
        return _error(500, "page du bouton absente")
    return Response(
        content=page,
        media_type="text/html; charset=utf-8",
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/clip")
async def post_clip(request: Request):
    refusal = host_refusal(request.headers.get("host"), request.headers.get("origin"),
                           config.get("BRAIN_HOST"))
    if refusal is not None:
        return _error(403, refusal)
    if "application/json" not in request.headers.get("content-type", "").lower():
        return _error(415, "Content-Type application/json attendu")

    expected = config.clip_token()
    if expected is None:
        return _error(503, "Bouton non initialisé : ouvrir la page d'administration de la box.")
    presented = request.headers.get("x-clip-token") or ""
    if not secrets.compare_digest(presented.encode("utf-8"), expected.encode("utf-8")):
        return _error(401, "Bouton non reconnu : le réinstaller depuis la page "
                           "d'administration de la box.")

    try:
        body = await read_json(request, config.MAX_CLIP_BYTES)
    except HTTPException as exc:
        return _error(exc.status_code, str(exc.detail))
    if not isinstance(body, dict):
        return _error(400, "objet JSON attendu")

    url = clean_url(body.get("url"))
    if url is None:
        return _error(400, "Adresse de page invalide.")
    title = _clean_title(body.get("title"))
    html = body.get("html")

    try:
        if youtube.video_id(url):
            # Video YouTube : la box lit la transcription elle-meme, le HTML de la page
            # ne sert a rien et le titre de l onglet cede la place a celui de la video.
            mode = "video"
            doc = await intake.from_url(url, None, config.DEFAULT_SPACE)
        elif isinstance(html, str) and html.strip():
            mode = "page"
            doc = await intake.from_page(url, html, title, config.DEFAULT_SPACE)
        else:
            mode = "url"
            doc = await intake.from_url(url, title, config.DEFAULT_SPACE)
        return JSONResponse(content={
            "id": doc["id"],
            "status": doc["status"],
            "duplicate": doc["duplicate"],
            "title": doc["title"],
            "mode": mode,
        })
    except HTTPException as exc:
        return _error(exc.status_code, str(exc.detail))
    except Exception:
        log.exception("clip : echec de l enregistrement de %s", url)
        return _error(500, "Erreur interne de la box.")
