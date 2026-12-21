"""Reglages des actualites (runtime/actu.json), lus par la gateway a chaque minute.

  {"enabled": bool, "feeds": [adresses de flux RSS ou Atom],
   "provider": id d un fournisseur des reglages, "model": nom du modele,
   "interests": ce qui interesse le lecteur, en clair ; le modele ecarte le reste}

Fournisseur et modele vides : les resumes passent par le modele de texte de la box.

Une source se donne par l adresse du site ou par celle de son flux : toute adresse
nouvelle est verifiee par la gateway (POST /actu/resolve), qui rend l adresse du flux.
Les adresses deja enregistrees ne sont pas reverifiees.
"""
from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

import providers

SETTINGS_NAME = "runtime/actu.json"
MAX_FEEDS = 30
URL_MAX = 500
INTERESTS_MAX = 2000
RESOLVE_TIMEOUT = 85          # la gateway essaie la page puis trois flux, 20 s chacun
INDISPONIBLE = "La box ne peut pas vérifier cette adresse pour l'instant : réessayer dans une minute."
Resolve = Callable[[str], dict]
DEFAULT = {"enabled": False, "feeds": [], "provider": "", "model": "", "interests": ""}


class ActuError(Exception):
    """Reglage refuse : message court a montrer tel quel."""


def load(root: Path) -> dict:
    try:
        data = json.loads((root / SETTINGS_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return dict(DEFAULT)
    if not isinstance(data, dict):
        return dict(DEFAULT)
    out = dict(DEFAULT)
    out["enabled"] = data.get("enabled") is True
    out["feeds"] = [f for f in data.get("feeds") or [] if isinstance(f, str)]
    out["provider"] = str(data.get("provider") or "")
    out["model"] = str(data.get("model") or "")
    out["interests"] = str(data.get("interests") or "")
    return out


def _feed(value: str) -> str:
    url = value.strip()
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or len(url) > URL_MAX \
            or any(c.isspace() for c in url):
        raise ActuError(f"Adresse invalide : {url[:80]}. Elle doit commencer par http:// ou https://.")
    return url


def gateway_resolve(url: str, base: str, token: str = "", timeout: int = RESOLVE_TIMEOUT) -> dict:
    """Adresse du flux d un site ou d un flux, verifiee par la gateway : {"feed", "title", "items"}."""
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Admin-Token"] = token
    request = urllib.request.Request(base + "/actu/resolve", data=json.dumps({"url": url}).encode("utf-8"),
                                     headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = None
        if exc.code == 400:
            try:
                detail = json.loads(exc.read().decode("utf-8")).get("detail")
            except (OSError, ValueError, AttributeError):
                detail = None
        raise ActuError(detail if isinstance(detail, str) and detail else INDISPONIBLE) from None
    except (OSError, ValueError, http.client.HTTPException):
        raise ActuError(INDISPONIBLE) from None
    if not isinstance(data, dict) or not isinstance(data.get("feed"), str) or not data["feed"]:
        raise ActuError(INDISPONIBLE)
    return data


def merge(incoming: dict, settings: dict, known: list[str] | tuple = (), resolve: Resolve | None = None) -> dict:
    """Valide ce que la page envoie ; ActuError si un champ est refuse.

    Avec `resolve`, toute adresse absente de `known` est remplacee par l adresse de son flux.
    """
    raw = incoming.get("feeds")
    if isinstance(raw, str):
        raw = raw.splitlines()
    if not isinstance(raw, list):
        raise ActuError("La liste des flux est illisible.")
    feeds: list[str] = []
    for value in raw:
        if not isinstance(value, str) or not value.strip():
            continue
        url = _feed(value)
        if resolve is not None and url not in known and url not in feeds:
            url = _feed(str(resolve(url).get("feed") or ""))
        if url not in feeds:
            feeds.append(url)
        if len(feeds) > MAX_FEEDS:
            raise ActuError(f"{MAX_FEEDS} sources au plus.")
    enabled = incoming.get("enabled") is True
    if enabled and not feeds:
        raise ActuError("Ajouter au moins une adresse pour allumer les actualités.")
    provider = str(incoming.get("provider") or "").strip()
    model = str(incoming.get("model") or "").strip()
    if provider:
        ids = {p.get("id") for p in settings.get("providers") or [] if isinstance(p, dict)}
        if provider not in ids:
            raise ActuError("Fournisseur inconnu pour les actualités.")
        if not model:
            raise ActuError("Nommer le modèle des résumés, ou choisir « Modèle de la box ».")
    if len(model) > providers.MODEL_MAX or any(c.isspace() for c in model):
        raise ActuError("Nom de modèle invalide pour les actualités.")
    interests = str(incoming.get("interests") or "").strip()
    if len(interests) > INTERESTS_MAX:
        raise ActuError(f"Centres d'intérêt trop longs : {INTERESTS_MAX} caractères au plus.")
    return {"enabled": enabled, "feeds": feeds, "provider": provider, "model": model if provider else "",
            "interests": interests}


def save(root: Path, data: dict) -> None:
    providers._write_atomic(root / SETTINGS_NAME, json.dumps(data, ensure_ascii=False, indent=2) + "\n", root)


def add_feed(root: Path, url: str, settings: dict, resolve: Resolve) -> dict:
    """Ajoute une source aux reglages sans toucher au reste ; rien n est ecrit si elle y est deja."""
    current = load(root)
    found = resolve(_feed(url))
    feed = _feed(str(found.get("feed") or ""))
    title = str(found.get("title") or "") or (urlsplit(feed).hostname or feed)
    if feed in current["feeds"]:
        return {"added": False, "feed": feed, "title": title, "feeds": len(current["feeds"])}
    feeds = current["feeds"] + [feed]
    data = merge({**current, "feeds": feeds}, settings, known=feeds)
    save(root, data)
    return {"added": True, "feed": feed, "title": title, "feeds": len(data["feeds"])}
