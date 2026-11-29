"""Reglages de la gateway : une seule source, lue a l usage.

Les valeurs qui peuvent changer depuis l admin UI (cles, modeles) sont lues
dans le .env du compose, monte en lecture seule sur /brain, a chaque appel :
un changement de cle ne demande aucun redemarrage. L environnement du
conteneur sert de repli.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

BRAIN_DIR = Path(os.environ.get("BRAIN_DIR", "/brain"))
VAULT_DIR = Path(os.environ.get("VAULT_DIR", "/vault"))
ENV_FILE = BRAIN_DIR / ".env"
TOKEN_FILE = BRAIN_DIR / ".admin-token"
SETTINGS_FILE = BRAIN_DIR / "runtime" / "settings.json"
CLIP_TOKEN_FILE = BRAIN_DIR / "runtime" / "clip-token"
MAX_CLIP_BYTES = int(os.environ.get("MAX_CLIP_BYTES", str(20 * 1024 * 1024)))
MAX_SESSION_BYTES = int(os.environ.get("MAX_SESSION_BYTES", str(20 * 1024 * 1024)))

DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql://brain:brain@postgres:5432/brain")
LIGHTRAG_URL = os.environ.get("LIGHTRAG_URL", "http://lightrag:8767").rstrip("/")
WORKERS = max(1, int(os.environ.get("WORKERS", "1")))
MAX_UPLOAD_BYTES = int(os.environ.get("MAX_UPLOAD_BYTES", str(200 * 1024 * 1024)))
MAX_DOWNLOAD_BYTES = int(os.environ.get("MAX_DOWNLOAD_BYTES", str(50 * 1024 * 1024)))
DEFAULT_SPACE = "perso"

PDF_SUFFIXES = {".pdf"}
PANDOC_SUFFIXES = {".docx", ".pptx"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
TEXT_SUFFIXES = {".md", ".txt"}
HTML_SUFFIXES = {".html", ".htm"}
ALLOWED_SUFFIXES = (PDF_SUFFIXES | PANDOC_SUFFIXES | IMAGE_SUFFIXES
                    | TEXT_SUFFIXES | HTML_SUFFIXES)


def read_env() -> dict[str, str]:
    env: dict[str, str] = {}
    try:
        lines = ENV_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return env
    for line in lines:
        if "=" in line and not line.lstrip().startswith("#"):
            key, _, value = line.partition("=")
            env[key.strip()] = value.strip()
    return env


def get(key: str, default: str = "") -> str:
    """Valeur du .env du compose, sinon de l environnement, sinon `default`."""
    return read_env().get(key) or os.environ.get(key) or default


def open_mode() -> bool:
    return get("ADMIN_OPEN") == "true"


def admin_token() -> str | None:
    try:
        return TOKEN_FILE.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def clip_token() -> str | None:
    """Jeton du bouton du navigateur, cree par l admin ; None tant qu il n existe pas."""
    try:
        return CLIP_TOKEN_FILE.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def settings() -> dict:
    """Reglages de l admin (fournisseurs et roles), lus a l usage ; {} s ils manquent."""
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def llm() -> dict[str, str]:
    """Adresse compatible OpenAI du modele de texte : le role « llm » des reglages de
    l admin (un fournisseur + un modele), celui qui sert deja a LightRAG. Les variables
    du .env ne servent qu avant la premiere ecriture des reglages.
    """
    data = settings()
    roles = data.get("roles")
    role = roles.get("llm") if isinstance(roles, dict) else None
    if isinstance(role, dict):
        for provider in data.get("providers") or []:
            if isinstance(provider, dict) and provider.get("id") == role.get("provider"):
                key = str(provider.get("key") or "")
                return {
                    "url": str(provider.get("url") or "").rstrip("/"),
                    "model": str(role.get("model") or ""),
                    "key": "" if key == "none" else key,
                }
    return {
        "url": "https://openrouter.ai/api/v1",
        "model": get("LLM_MODEL"),
        "key": get("OPENROUTER_API_KEY"),
    }


def ocr() -> dict[str, str]:
    """Adresse compatible OpenAI pour l OCR. Sans modele nomme, pas d OCR.

    Le role « ocr » des reglages de l admin (un fournisseur + un modele) fait
    foi ; les variables OCR_* du .env ne servent qu avant sa premiere ecriture.
    """
    data = settings()
    roles = data.get("roles")
    role = roles.get("ocr") if isinstance(roles, dict) else None
    if isinstance(role, dict):
        for provider in data.get("providers") or []:
            if isinstance(provider, dict) and provider.get("id") == role.get("provider"):
                return {
                    "url": str(provider.get("url") or "").rstrip("/"),
                    "model": str(role.get("model") or ""),
                    "key": str(provider.get("key") or ""),
                }
    return {
        "url": get("OCR_URL", "https://openrouter.ai/api/v1").rstrip("/"),
        "model": get("OCR_MODEL"),
        "key": get("OCR_API_KEY") or get("OPENROUTER_API_KEY"),
    }


def lightrag_api_key() -> str:
    return get("LIGHTRAG_API_KEY")
