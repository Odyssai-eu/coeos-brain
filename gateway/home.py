"""Page des documents : GET / sert static/index.html, la porte pour deposer, suivre, retirer.

La page n'ajoute aucune route d'ecriture : elle appelle les routes existantes
(/inbox, /documents). Elle est servie sans jeton (page statique, sans secret) ;
les appels qu'elle fait portent le jeton de la box en en-tete s'il existe.

Chaque reponse porte un nonce neuf : la politique de contenu n'autorise que les
scripts et styles marques de ce nonce, donc aucun script injecte ne tourne.

GET /cd est l'adresse courte du lecteur de CD (module a part, port 8090) : elle
y renvoie le navigateur s'il tourne, et dit qu'il est eteint sinon.
"""
from __future__ import annotations

import http.client
import logging
import re
import secrets
import urllib.request
from pathlib import Path

import config
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from hostcheck import host_refusal

PAGE = Path(__file__).resolve().parent / "static" / "index.html"
MARQUEURS = ("__NONCE__", "__ACCEPT__", "__MAX_MB__")
CD_PING = "http://cd:8090/api/ping"   # le module CD, par le reseau interne de la box
CD_PORT = 8090                        # son port, vu du reseau local
CD_TIMEOUT = 1.5
CD_ETEINT = """<!doctype html>
<html lang="fr">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Lecteur de CD</title>
<style nonce="__NONCE__">
body { margin:0; padding:32px 20px; background:#0f1216; color:#dde3ea;
       font:15px/1.5 -apple-system,"Segoe UI",Roboto,sans-serif; }
main { max-width:520px; margin:0 auto; }
h1 { font-size:18px; margin:0 0 12px; }
code { background:#171c22; border:1px solid #242c35; border-radius:6px; padding:2px 6px; }
a { color:#4da3ff; }
</style>
<main>
<h1>Le lecteur de CD est éteint</h1>
<p>Il s'allume une fois, sur la box : <code>~/coeos-brain/scripts/module.sh cd on</code></p>
<p><a href="/">Retour à la mémoire</a></p>
</main>
</html>
"""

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


def cd_running(url: str = CD_PING, timeout: float = CD_TIMEOUT) -> bool:
    """Vrai si le lecteur de CD repond. Module eteint : son nom n'existe pas, reponse immediate."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as reponse:
            return reponse.status == 200
    except (OSError, ValueError, http.client.HTTPException):
        return False


@router.get("/cd")
def get_cd(request: Request):
    """Adresse courte du lecteur de CD : renvoie vers son port, sur le nom demande."""
    # Le renvoi reprend le nom de la requete : un nom etranger a la box est refuse.
    refus = host_refusal(request.headers.get("host"), None, config.get("BRAIN_HOST"))
    if refus is not None:
        raise HTTPException(403, refus)
    if not cd_running():
        nonce = secrets.token_urlsafe(16)
        return Response(
            content=CD_ETEINT.replace("__NONCE__", nonce),
            status_code=503,
            media_type="text/html; charset=utf-8",
            headers={
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": csp(nonce),
            },
        )
    nom = request.url.hostname or ""
    hote = "[%s]" % nom if ":" in nom else nom
    return RedirectResponse("http://%s:%d/" % (hote, CD_PORT), status_code=302,
                            headers={"Cache-Control": "no-store"})
