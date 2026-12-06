"""Reglages des actualites (runtime/actu.json), lus par la gateway a chaque minute.

  {"enabled": bool, "feeds": [adresses de flux RSS ou Atom],
   "provider": id d un fournisseur des reglages, "model": nom du modele,
   "interests": ce qui interesse le lecteur, en clair ; le modele ecarte le reste}

Fournisseur et modele vides : les resumes passent par le modele de texte de la box.
"""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlsplit

import providers

SETTINGS_NAME = "runtime/actu.json"
MAX_FEEDS = 30
URL_MAX = 500
INTERESTS_MAX = 2000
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
        raise ActuError(f"Adresse de flux invalide : {url[:80]}. Elle doit commencer par http:// ou https://.")
    return url


def merge(incoming: dict, settings: dict) -> dict:
    """Valide ce que la page envoie ; ActuError si un champ est refuse."""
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
        if url not in feeds:
            feeds.append(url)
    if len(feeds) > MAX_FEEDS:
        raise ActuError(f"{MAX_FEEDS} flux au plus.")
    enabled = incoming.get("enabled") is True
    if enabled and not feeds:
        raise ActuError("Ajouter au moins une adresse de flux pour allumer les actualités.")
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
