"""Le wiki en site web : GET /wiki sert static/wiki.html, GET /wiki/assets/<nom> ses polices et son logo.

La page n'ajoute aucune route de donnees : elle lit l'index et les fiches par
/note et cherche par /search, avec le jeton de la box s'il existe. Elle est
servie sans jeton (page statique, sans secret), comme la page de la memoire.

Un seul reglage, par box : WIKI_THEME dans le .env (par defaut « box », le look
de la box ; « tetraox », celui du site de Thierry ; « coeos », celui de coeos.io).
Il est relu a chaque page.
"""
from __future__ import annotations

import logging
import re
import secrets
from pathlib import Path

import config
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, JSONResponse, Response

STATIC = Path(__file__).resolve().parent / "static"
PAGE = STATIC / "wiki.html"
ASSETS = STATIC / "wiki"
THEMES = ("box", "tetraox", "coeos")
# Seuls ces fichiers sortent du dossier des polices et du logo.
ASSET_TYPES = {
    "bebas-neue-400.woff2": "font/woff2",
    "georama-400.woff2": "font/woff2",
    "georama-600.woff2": "font/woff2",
    "georama-700.woff2": "font/woff2",
    "tetraox-logo.png": "image/png",
    "fraunces.woff2": "font/woff2",
    "fraunces-italic.woff2": "font/woff2",
    "dm-sans.woff2": "font/woff2",
    "jetbrains-mono.woff2": "font/woff2",
}

log = logging.getLogger("gateway.wikisite")
router = APIRouter()


def theme() -> str:
    """Theme de la box ; une valeur inconnue revient au theme de la box."""
    valeur = config.get("WIKI_THEME", "box").strip().lower()
    return valeur if valeur in THEMES else "box"


def csp(nonce: str) -> str:
    """Politique de contenu : scripts et styles au nonce, polices et images de la box seulement."""
    return ("default-src 'none'; "
            f"script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
            "connect-src 'self'; img-src 'self' data:; font-src 'self'; base-uri 'none'; "
            "form-action 'none'; frame-ancestors 'none'")


def render(page: str, nonce: str, nom_theme: str) -> str:
    """Remplace __NONCE__ et __THEME__, partout, en une seule passe."""
    valeurs = {"__NONCE__": nonce, "__THEME__": nom_theme}
    return re.sub("__NONCE__|__THEME__", lambda m: valeurs[m.group(0)], page)


@router.get("/wiki")
def get_wiki():
    try:
        page = PAGE.read_text(encoding="utf-8")
    except OSError:
        return JSONResponse(status_code=500, content={"error": "page du wiki absente"})
    nonce = secrets.token_urlsafe(16)
    return Response(
        content=render(page, nonce, theme()),
        media_type="text/html; charset=utf-8",
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": csp(nonce),
        },
    )


@router.get("/wiki/assets/{name}")
def get_asset(name: str):
    media = ASSET_TYPES.get(name)
    if media is None:
        raise HTTPException(404, "fichier inconnu")
    return FileResponse(ASSETS / name, media_type=media,
                        headers={"Cache-Control": "public, max-age=604800",
                                 "X-Content-Type-Options": "nosniff"})
