"""Page des documents : GET / sert static/index.html, la porte pour deposer, suivre, retirer.

La page n'ajoute aucune route d'ecriture : elle appelle les routes existantes
(/inbox, /documents). Elle est servie sans jeton (page statique, sans secret) ;
les appels qu'elle fait portent le jeton de la box en en-tete s'il existe.

Chaque reponse porte un nonce neuf : la politique de contenu n'autorise que les
scripts et styles marques de ce nonce, donc aucun script injecte ne tourne.
"""
from __future__ import annotations

import logging
import re
import secrets
from pathlib import Path

import config
from fastapi import APIRouter
from fastapi.responses import JSONResponse, Response

PAGE = Path(__file__).resolve().parent / "static" / "index.html"
MARQUEURS = ("__NONCE__", "__ACCEPT__", "__MAX_MB__")

log = logging.getLogger("gateway.home")
router = APIRouter()


def csp(nonce: str) -> str:
    """Politique de contenu de la page : seuls les scripts et styles au nonce tournent."""
    return ("default-src 'none'; "
            f"script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
            "connect-src 'self'; img-src 'self' data:; base-uri 'none'; "
            "form-action 'none'; frame-ancestors 'none'")


def render(page: str, nonce: str) -> str:
    """Remplace les trois marqueurs, partout, en une seule passe."""
    valeurs = {
        "__NONCE__": nonce,
        "__ACCEPT__": ",".join(sorted(config.ALLOWED_SUFFIXES)),
        "__MAX_MB__": str(config.MAX_UPLOAD_BYTES // (1024 * 1024)),
    }
    return re.sub("|".join(MARQUEURS), lambda m: valeurs[m.group(0)], page)


@router.get("/")
def get_home():
    try:
        page = PAGE.read_text(encoding="utf-8")
    except OSError:
        return JSONResponse(status_code=500,
                            content={"error": "page des documents absente"})
    nonce = secrets.token_urlsafe(16)
    return Response(
        content=render(page, nonce),
        media_type="text/html; charset=utf-8",
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": csp(nonce),
        },
    )
