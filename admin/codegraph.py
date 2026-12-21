"""Reglages du graphe de code (runtime/codegraph.json), lus par la gateway.

  {"enabled": bool, "forge": adresse de la forge, "token": jeton de lecture,
   "repos": ["Proprietaire/Depot", ...]}

Eteint : rien ne tourne. Le jeton ne sort jamais de la box : public() ne le rend pas,
meme masque.
"""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

import providers

SETTINGS_NAME = "runtime/codegraph.json"
MAX_REPOS = 30
URL_MAX = 300
TOKEN_MAX = 500
DEFAULT = {"enabled": False, "forge": "", "token": "", "repos": []}
REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")


class CodegraphError(Exception):
    """Reglage refuse : message court a montrer tel quel."""


def load(root: Path) -> dict:
    try:
        data = json.loads((root / SETTINGS_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return copy.deepcopy(DEFAULT)
    if not isinstance(data, dict):
        return copy.deepcopy(DEFAULT)
    raw = data.get("repos")
    repos = [r for r in raw if isinstance(r, str)] if isinstance(raw, list) else []
    return {"enabled": data.get("enabled") is True, "forge": str(data.get("forge") or ""),
            "token": str(data.get("token") or ""), "repos": repos}


def _forge(value: str) -> str:
    url = value.strip().rstrip("/")
    try:
        parts = urlsplit(url)
        hostname = parts.hostname
    except ValueError:
        parts, hostname = None, None
    if parts is None or parts.scheme not in ("http", "https") or not hostname \
            or len(url) > URL_MAX or any(c.isspace() for c in url):
        raise CodegraphError(
            f"Adresse de la forge invalide : {url[:80]}. "
            "Elle doit commencer par http:// ou https://, sans espace.")
    return url


def _repos(raw) -> list[str]:
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise CodegraphError("La liste des dépôts est illisible.")
    repos: list[str] = []
    seen: set[str] = set()
    for value in raw:
        if not isinstance(value, str):
            raise CodegraphError("La liste des dépôts est illisible.")
        line = value.strip()
        if not line:
            continue
        if ".." in line or not REPO_RE.fullmatch(line):
            raise CodegraphError(
                f"Dépôt invalide : {line[:80]}. Écrire Propriétaire/Dépôt, une ligne par dépôt.")
        key = line.casefold()
        if key in seen:
            continue
        seen.add(key)
        repos.append(line)
    if len(repos) > MAX_REPOS:
        raise CodegraphError(f"{MAX_REPOS} dépôts au plus.")
    return repos


def merge(incoming: dict, current: dict) -> dict:
    """Valide ce que la page envoie ; CodegraphError si un champ est refuse."""
    raw_forge = str(incoming.get("forge") or "").strip()
    forge = _forge(raw_forge) if raw_forge else ""
    repos = _repos(incoming.get("repos"))
    enabled = incoming.get("enabled") is True
    if enabled and not forge:
        raise CodegraphError("Indiquer l'adresse de la forge pour allumer le graphe de code.")
    if enabled and not repos:
        raise CodegraphError("Ajouter au moins un dépôt pour allumer le graphe de code.")

    if incoming.get("clear_token") is True:
        token = ""
    else:
        raw = incoming.get("token")
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            token = str(current.get("token") or "")
        elif not isinstance(raw, str):
            raise CodegraphError("Le jeton est illisible.")
        elif any(c.isspace() for c in raw):
            raise CodegraphError("Le jeton ne doit contenir ni espace ni retour à la ligne.")
        elif len(raw) > TOKEN_MAX:
            raise CodegraphError(f"Jeton trop long : {TOKEN_MAX} caractères au plus.")
        else:
            token = raw
    return {"enabled": enabled, "forge": forge, "token": token, "repos": repos}


def public(data: dict) -> dict:
    """Ce que la page voit : jamais le jeton, ni masque."""
    return {"enabled": data.get("enabled") is True, "forge": str(data.get("forge") or ""),
            "repos": list(data.get("repos") or []), "has_token": bool(data.get("token"))}


def save(root: Path, data: dict) -> None:
    providers._write_atomic(root / SETTINGS_NAME, json.dumps(data, ensure_ascii=False, indent=2) + "\n", root)
