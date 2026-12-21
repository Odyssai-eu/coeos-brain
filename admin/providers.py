"""Fournisseurs et roles de la box : reglages, fichier LightRAG, liste des modeles.

Une seule regle : un role = un fournisseur + un modele. Un fournisseur = un nom,
une adresse d'API compatible OpenAI et une cle. Trois roles : llm (extraction et
requete de LightRAG), embedding (vecteurs, avec une dimension), ocr (scans et
images, modele facultatif).

Les reglages vivent dans <root>/runtime/settings.json. <root>/runtime/lightrag.env
en est derive ; le conteneur LightRAG le lit a son demarrage.

Stdlib seule. Une seule fonction ouvre une connexion : http_get_json(). list_models()
accepte une fonction de lecture injectable, ce qui permet de tester sans reseau.
"""
from __future__ import annotations

import copy
import json
import os
import re
import tempfile
import unicodedata
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

SETTINGS_NAME = "runtime/settings.json"
LIGHTRAG_ENV_NAME = "runtime/lightrag.env"
OPENROUTER_URL = "https://openrouter.ai/api/v1"
MASK = "…"                 # caractere present dans toute cle masquee
EMPTY_KEY = "none"              # cle ecrite pour un fournisseur sans cle (serveur local)

ROLES = ("llm", "embedding", "ocr")
LABELS = {
    "llm": "l'extraction LightRAG",
    "embedding": "les embeddings",
    "ocr": "l'OCR",
}
NAME_MAX = 60
MODEL_MAX = 200
DIM_MIN = 1
DIM_MAX = 65536
DEFAULT_DIM = 1024


class SettingsError(Exception):
    """Reglage refuse : message court a montrer tel quel."""


# Lecture, migration et chargement

def read_env_file(path: Path) -> dict[str, str]:
    """Lit un .env (lignes CLE=valeur) ; fichier absent ou illisible -> {}."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return {}
    env: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, value = line.partition("=")
        if sep:
            env[name.strip()] = value.strip()
    return env


def _bare_url(url: str) -> str:
    """Adresse sans espaces ni '/' final."""
    return url.strip().rstrip("/")


def _legacy_provider(providers: list[dict], host: str, pid: str, name: str,
                     key: str) -> str:
    """Ajoute le fournisseur d'un ancien .env si l'hote n'est pas OpenRouter ; rend son id."""
    if host in ("", _bare_url(OPENROUTER_URL)):
        return "openrouter"
    providers.append({"id": pid, "name": name, "url": host, "key": key})
    return pid


def migrate(env: dict[str, str]) -> dict:
    """Reglages construits depuis un ancien .env (dict de read_env_file)."""
    key = env.get("OPENROUTER_API_KEY", "")
    providers = [{"id": "openrouter", "name": "OpenRouter", "url": OPENROUTER_URL, "key": key}]

    emb_id = _legacy_provider(providers, _bare_url(env.get("EMBEDDING_BINDING_HOST", "")),
                              "embeddings", "Embeddings", key)
    try:
        dim = int(env.get("EMBEDDING_DIM") or DEFAULT_DIM)
    except ValueError:
        dim = DEFAULT_DIM

    ocr_id = _legacy_provider(providers, _bare_url(env.get("OCR_URL", "")),
                              "ocr", "OCR", env.get("OCR_API_KEY") or key)
    return {
        "providers": providers,
        "roles": {
            "llm": {"provider": "openrouter", "model": env.get("LLM_MODEL", "")},
            "embedding": {"provider": emb_id, "model": env.get("EMBEDDING_MODEL", ""),
                          "dim": dim},
            "ocr": {"provider": ocr_id, "model": env.get("OCR_MODEL", "")},
        },
    }


def load(root: Path) -> dict:
    """Contenu de settings.json s'il est complet ; sinon migration du .env. N'ecrit rien."""
    try:
        data = json.loads((root / SETTINGS_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    if (isinstance(data, dict) and isinstance(data.get("providers"), list)
            and isinstance(data.get("roles"), dict)):
        return data
    return migrate(read_env_file(root / ".env"))


def ensure(root: Path) -> dict:
    """Charge les reglages et ecrit les deux fichiers s'il en manque un."""
    settings = load(root)
    if not (root / SETTINGS_NAME).exists() or not (root / LIGHTRAG_ENV_NAME).exists():
        save(root, settings)
    return settings


# Affichage

def mask(key: str) -> str:
    """Cle masquee pour la page : jamais la cle complete."""
    if not key:
        return ""
    if len(key) <= 12:
        return MASK
    return key[:6] + MASK + key[-4:]


def public(settings: dict) -> dict:
    """Copie des reglages ou chaque cle est masquee ; 'has_key' indique si elle existe."""
    result = copy.deepcopy(settings)
    for provider in result.get("providers", []):
        key = _text(provider.get("key"))
        provider["key"] = mask(key)
        provider["has_key"] = bool(key)
    return result


# Fusion des reglages envoyes par la page

def _text(value) -> str:
    return "" if value is None else str(value)


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _is_control(char: str) -> bool:
    return ord(char) < 32 or ord(char) == 127


def _check_control(text: str, name: str) -> None:
    if any(_is_control(char) for char in text):
        raise SettingsError(f"Caractère interdit dans les réglages de {name}.")


def _valid_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return parts.scheme in ("http", "https") and bool(parts.hostname)
    except ValueError:
        return False


def _slug(name: str) -> str:
    plain = unicodedata.normalize("NFKD", name.lower()).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")
    return slug or "fournisseur"


def _provider_id(entry: dict, name: str, old: dict, reserved: set, used: set) -> str:
    """Id gardee si elle existe deja ; sinon slug du nom, rendu unique."""
    wanted = entry.get("id")
    if isinstance(wanted, str) and wanted in old and wanted not in used:
        return wanted
    base = _slug(name)
    candidate, number = base, 2
    while candidate in reserved or candidate in used:
        candidate = f"{base}-{number}"
        number += 1
    return candidate


def _provider_key(entry: dict, old: dict, name: str) -> str:
    """Cle absente ou masquee : celle de l'ancien fournisseur. Sinon la valeur saisie."""
    raw = entry.get("key")
    if raw is None or MASK in str(raw):
        return _text(old.get("key"))
    key = str(raw).strip()
    _check_control(key, name)
    return key


def _role_provider(value, by_id: dict, by_name: dict, label: str) -> str:
    """Id du fournisseur designe par son id, ou par son nom (sans casse)."""
    text = _text(value).strip()
    if text in by_id:
        return text
    if text.casefold() in by_name:
        return by_name[text.casefold()]
    raise SettingsError(f"Fournisseur inconnu pour {label}.")


def _dim(value) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        number = value
    elif isinstance(value, str) and re.fullmatch(r"[0-9]+", value.strip()):
        number = int(value.strip())
    else:
        raise SettingsError("Dimension d'embedding invalide.")
    if not DIM_MIN <= number <= DIM_MAX:
        raise SettingsError("Dimension d'embedding invalide.")
    return number


def merge(current: dict, incoming: dict) -> dict:
    """Valide 'incoming' (ce que la page envoie) et rend les nouveaux reglages complets.

    Ne modifie ni 'current' ni 'incoming'. Toute erreur leve SettingsError.
    """
    entries = incoming.get("providers")
    if not isinstance(entries, list) or not entries:
        raise SettingsError("Au moins un fournisseur est nécessaire.")

    old = {p["id"]: p for p in current.get("providers", [])
           if isinstance(p, dict) and isinstance(p.get("id"), str)}
    reserved = set(old)
    reserved.update(e["id"] for e in entries
                    if isinstance(e, dict) and isinstance(e.get("id"), str))

    providers: list[dict] = []
    used: set[str] = set()
    names: set[str] = set()
    for item in entries:
        entry = _dict(item)
        name = _text(entry.get("name")).strip()
        if not name or len(name) > NAME_MAX:
            raise SettingsError("Un fournisseur doit avoir un nom.")
        _check_control(name, name)
        if name.casefold() in names:
            raise SettingsError(f"Deux fournisseurs portent le même nom : {name}.")
        names.add(name.casefold())

        url = _text(entry.get("url")).strip().rstrip("/")
        _check_control(url, name)
        if not _valid_url(url):
            raise SettingsError(f"Adresse invalide pour {name} : "
                                "elle doit commencer par http:// ou https://.")

        pid = _provider_id(entry, name, old, reserved, used)
        key = _provider_key(entry, old.get(pid, {}), name)
        providers.append({"id": pid, "name": name, "url": url, "key": key})
        used.add(pid)

    by_id = {p["id"]: p for p in providers}
    by_name = {p["name"].casefold(): p["id"] for p in providers}
    incoming_roles = _dict(incoming.get("roles"))
    current_roles = _dict(current.get("roles"))
    roles: dict[str, dict] = {}
    for role in ROLES:
        label = LABELS[role]
        kept = role not in incoming_roles
        source = _dict(current_roles.get(role) if kept else incoming_roles.get(role))
        pid = _role_provider(source.get("provider"), by_id, by_name, label)
        if kept:
            roles[role] = {**source, "provider": pid}
            continue

        model = _text(source.get("model")).strip()
        if not model and role != "ocr":
            raise SettingsError(f"Le modèle est obligatoire pour {label}.")
        if len(model) > MODEL_MAX or any(c.isspace() or _is_control(c) for c in model):
            raise SettingsError(f"Nom de modèle invalide pour {label}.")
        roles[role] = {"provider": pid, "model": model}
        if role == "embedding":
            roles[role]["dim"] = _dim(source.get("dim"))

    return {"providers": providers, "roles": roles}


# Fichier lu par LightRAG

def _resolve(settings: dict, role: str) -> tuple[dict, dict]:
    """(fournisseur, role) du role ; SettingsError si le fournisseur n'existe pas."""
    role_data = _dict(_dict(settings.get("roles")).get(role))
    wanted = role_data.get("provider")
    for provider in settings.get("providers") or []:
        if wanted and isinstance(provider, dict) and provider.get("id") == wanted:
            return provider, role_data
    raise SettingsError(f"Fournisseur inconnu pour {LABELS[role]}.")


def _quote(value) -> str:
    """Valeur entre apostrophes simples, lisible par le shell (. fichier)."""
    return "'" + str(value).replace("'", "'\\''") + "'"


def lightrag_env(settings: dict) -> str:
    """Texte de lightrag.env : une ligne CLE='valeur' par variable, saut de ligne final."""
    llm, llm_role = _resolve(settings, "llm")
    emb, emb_role = _resolve(settings, "embedding")
    pairs = (
        ("LLM_BINDING_HOST", llm.get("url", "")),
        ("LLM_BINDING_API_KEY", llm.get("key") or EMPTY_KEY),
        ("LLM_MODEL", llm_role.get("model", "")),
        ("EMBEDDING_BINDING_HOST", emb.get("url", "")),
        ("EMBEDDING_BINDING_API_KEY", emb.get("key") or EMPTY_KEY),
        ("EMBEDDING_MODEL", emb_role.get("model", "")),
        ("EMBEDDING_DIM", emb_role.get("dim", DEFAULT_DIM)),
    )
    return "".join(f"{name}={_quote(value)}\n" for name, value in pairs)


def lightrag_changed(old: dict, new: dict) -> bool:
    """Vrai si le fichier LightRAG change ; des reglages anciens illisibles comptent comme change."""
    try:
        before = lightrag_env(old)
    except SettingsError:
        return True
    return before != lightrag_env(new)


def _embedding_key(settings: dict) -> tuple:
    provider, role = _resolve(settings, "embedding")
    return (provider.get("url"), role.get("model"), role.get("dim"))


def embedding_changed(old: dict, new: dict) -> bool:
    """Vrai si l'URL, le modele ou la dimension des embeddings changent (pas la cle ni le nom)."""
    try:
        before = _embedding_key(old)
    except SettingsError:
        return True
    return before != _embedding_key(new)


# Ecriture

def _write_atomic(path: Path, text: str, owner: Path) -> None:
    """Ecrit 'text' dans 'path' via un fichier temporaire, mode 0600."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    # Le conteneur admin tourne en root : on garde le proprietaire du dossier.
    try:
        owner_stat = os.stat(owner)
        os.chown(path, owner_stat.st_uid, owner_stat.st_gid)
    except OSError:
        pass


def save(root: Path, settings: dict) -> None:
    """Ecrit settings.json puis lightrag.env. Une SettingsError ne laisse rien d'ecrit."""
    env_text = lightrag_env(settings)
    settings_text = json.dumps(settings, ensure_ascii=False, indent=2) + "\n"
    _write_atomic(root / SETTINGS_NAME, settings_text, root)
    _write_atomic(root / LIGHTRAG_ENV_NAME, env_text, root)


# Liste des modeles d'un fournisseur

def models_urls(url: str, kind: str) -> list[str]:
    """Adresses a interroger pour lister les modeles ('chat' ou 'embedding'), dans l'ordre."""
    base = url.rstrip("/")
    if kind == "chat":
        return [base + "/models"]
    if kind == "embedding":
        # OpenRouter sert ses modeles d'embedding a part ; les autres n'ont que /models.
        return [base + "/embeddings/models", base + "/models"]
    raise SettingsError("Type de modèle inconnu.")


def _model_ids(data) -> list[str] | None:
    """Identifiants d'une reponse exploitable, ou None."""
    items = data.get("data") if isinstance(data, dict) else data
    if not isinstance(items, list) or not items:
        return None
    ids = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            return None
        ids.append(item["id"])
    return ids


def list_models(provider: dict, kind: str, fetch=None) -> list[str]:
    """Modeles du fournisseur, sans doublon, tries sans tenir compte de la casse."""
    addresses = models_urls(_text(provider.get("url")), kind)
    if fetch is None:
        fetch = http_get_json
    key = _text(provider.get("key"))
    for address in addresses:
        try:
            data = fetch(address, key)
        except Exception:  # une adresse en echec passe a la suivante
            continue
        ids = _model_ids(data)
        if ids is not None:
            return sorted(set(ids), key=lambda ident: (ident.casefold(), ident))
    raise SettingsError(f"Liste des modèles indisponible chez {_text(provider.get('name'))}.")


def http_get_json(url: str, key: str = "", timeout: int = 30) -> object:
    """GET avec 'Authorization: Bearer' si la cle est non vide ; rend le JSON decode."""
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))
