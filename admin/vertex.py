"""Compte Vertex de la box : depot du fichier de compte de service Google.

Une seule regle : Vertex est un fournisseur comme un autre. Le relais (service
"vertex" du compose, module eteint par defaut) lit runtime/vertex.json, tient le
jeton Google a jour et presente Vertex a une adresse compatible OpenAI. Deposer
le fichier ajoute le fournisseur "Vertex" aux reglages ; les roles se choisissent
ensuite dans la page, comme pour tout fournisseur.

Stdlib seule. Le fichier de compte ne ressort jamais par l'API.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Callable

import providers

KEY_NAME = "runtime/vertex.json"
RELAY_URL = "http://vertex:8092"
PROVIDER_ID = "vertex"
PROVIDER_NAME = "Vertex"
STATUS_TIMEOUT = 25            # le relais peut demander un jeton a Google avant de repondre
KEY_MAX = 10000                # caracteres ; une cle RSA 2048 en PEM en fait 1700
TEXT_MAX = 300

PAS_UN_COMPTE = ("Ce fichier n'est pas un compte de service Google : déposer le fichier .json "
                 "téléchargé depuis la console Google Cloud.")


class VertexError(Exception):
    """Refus a montrer tel quel : message court, en francais, sans secret."""


def _field(data: dict, name: str, limit: int = TEXT_MAX) -> str:
    value = data.get(name)
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise VertexError(PAS_UN_COMPTE)
    return value


def validate(data) -> dict:
    """Compte de service reduit aux champs que le relais lit. Leve VertexError."""
    if not isinstance(data, dict) or data.get("type") != "service_account":
        raise VertexError(PAS_UN_COMPTE)
    key = _field(data, "private_key", KEY_MAX)
    if "-----BEGIN" not in key or "PRIVATE KEY-----" not in key:
        raise VertexError(PAS_UN_COMPTE)
    key_id = data.get("private_key_id")
    return {
        "type": "service_account",
        "project_id": _field(data, "project_id").strip(),
        "private_key_id": key_id if isinstance(key_id, str) and len(key_id) <= TEXT_MAX else "",
        "private_key": key,
        "client_email": _field(data, "client_email").strip(),
    }


def account(root: Path) -> dict | None:
    """Projet et adresse du compte depose ; None s'il n'y en a pas ou s'il est illisible."""
    try:
        data = validate(json.loads((root / KEY_NAME).read_text(encoding="utf-8")))
    except (OSError, ValueError, VertexError):
        return None
    return {"project": data["project_id"], "account": data["client_email"]}


def _roles_on_vertex(settings: dict) -> list[str]:
    roles = settings.get("roles") if isinstance(settings.get("roles"), dict) else {}
    return [providers.LABELS[r] for r in providers.ROLES
            if isinstance(roles.get(r), dict) and roles[r].get("provider") == PROVIDER_ID]


def _has_provider(settings: dict) -> bool:
    return any(isinstance(p, dict) and p.get("id") == PROVIDER_ID
               for p in settings.get("providers") or [])


def status(root: Path, fetch: Callable[..., dict | None]) -> dict:
    """Etat montre par la page. 'fetch' est update.http_json (GET qui rend un objet ou None)."""
    relay = fetch(RELAY_URL + "/status", timeout=STATUS_TIMEOUT)
    known = account(root)
    settings = providers.load(root)
    return {
        "available": relay is not None,             # le module est allume
        "configured": known is not None,
        "project": known["project"] if known else None,
        "account": known["account"] if known else None,
        "ok": bool(relay and relay.get("ok")),      # Google a delivre un jeton
        "error": (relay or {}).get("error") if known else None,
        "provider": _has_provider(settings),
        "roles": _roles_on_vertex(settings),
    }


def deposit(root: Path, data) -> None:
    """Ecrit le compte et ajoute le fournisseur Vertex s'il manque."""
    text = json.dumps(validate(data), ensure_ascii=False, indent=2) + "\n"
    providers._write_atomic(root / KEY_NAME, text, root)
    settings = providers.load(root)
    if _has_provider(settings):
        return
    settings = copy.deepcopy(settings)
    names = {str(p.get("name", "")).casefold() for p in settings.get("providers") or []
             if isinstance(p, dict)}
    name = PROVIDER_NAME if PROVIDER_NAME.casefold() not in names else PROVIDER_NAME + " (box)"
    settings.setdefault("providers", []).append(
        {"id": PROVIDER_ID, "name": name, "url": RELAY_URL + "/v1", "key": ""})
    providers.save(root, settings)


def remove(root: Path) -> None:
    """Retire le compte et son fournisseur. Refuse tant qu'un role passe par Vertex."""
    settings = providers.load(root)
    used = _roles_on_vertex(settings)
    if used:
        raise VertexError("Vertex sert encore à : " + ", ".join(used) + ". Choisir un autre "
                          "fournisseur pour ces rôles avant de retirer le compte.")
    if _has_provider(settings):
        settings = copy.deepcopy(settings)
        settings["providers"] = [p for p in settings["providers"]
                                 if not (isinstance(p, dict) and p.get("id") == PROVIDER_ID)]
        providers.save(root, settings)
    try:
        (root / KEY_NAME).unlink()
    except FileNotFoundError:
        pass
