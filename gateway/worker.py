"""Chemins du vault, frontmatter, et traitement des entrées en file.

Les fonctions pures n'utilisent que la bibliothèque standard, pour que les tests
tournent sans psycopg. `db` et `convert` sont importés dans les fonctions qui s'en servent.
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

import config

log = logging.getLogger("gateway.worker")

REQUEUE_EVERY_SECONDS = 300
STALE_MINUTES = 30
WIKI_EVERY_SECONDS = 300
INDEX_POLL_SECONDS = 2


# ---------------------------------------------------------------- fonctions pures

def slugify(name: str) -> str:
    """Minuscules, accents retirés, séparateurs en tirets, 80 caractères max."""
    text = unicodedata.normalize("NFKD", name)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    text = text[:80].rstrip("-")
    return text or "document"


def month_of(when: datetime) -> str:
    return when.strftime("%Y-%m")


def original_relpath(space: str, filename: str, sha256: str, when: datetime) -> str:
    name = Path(filename).name
    suffix = Path(name).suffix.lower()
    return (f"originals/{space}/{month_of(when)}/"
            f"{sha256[:8]}-{slugify(Path(name).stem)}{suffix}")


def note_relpath(space: str, title: str, sha256: str, when: datetime) -> str:
    return f"sources/{space}/{month_of(when)}/{slugify(title)}-{sha256[:8]}.md"


def _yaml_str(value: Any) -> str:
    """Chaine YAML entre guillemets : antislash, guillemets et retours a la ligne echappes."""
    text = str(value).replace("\\", "\\\\").replace('"', '\\"')
    text = text.replace("\r", " ").replace("\n", " ")
    return f'"{text}"'


def frontmatter(doc: dict, title: str, original_path: str | None) -> str:
    created = doc["created_at"]
    lines = [
        "---",
        f"title: {_yaml_str(title)}",
        f"source: {_yaml_str(doc['origin'])}",
        f"imported: {created.strftime('%Y-%m-%d')}",
        f"space: {doc['space']}",
        f"id: {doc['id']}",
        f"sha256: {doc['sha256']}",
    ]
    if original_path:
        lines.append(f"original: {_yaml_str('[[' + original_path + ']]')}")
    lines.append("---")
    return "\n".join(lines) + "\n\n"


# ---------------------------------------------------------------- index LightRAG

def send_to_lightrag(text: str, file_source: str) -> str | None:
    """Envoie le texte à LightRAG. Rend le track_id, ou None si LIGHTRAG_URL est vide."""
    base = config.LIGHTRAG_URL
    if not base:
        return None
    body = json.dumps({"text": text, "file_source": file_source}).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    key = config.lightrag_api_key()
    if key:
        headers["X-API-Key"] = key
    req = urllib.request.Request(f"{base}/documents/text", data=body,
                                 headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"index : HTTP {exc.code}") from exc
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", None) or exc
        raise RuntimeError(f"index : {str(reason)[:200]}") from exc
    try:
        payload = json.loads(raw or "{}")
    except ValueError as exc:
        raise RuntimeError("index : reponse non JSON") from exc
    track = payload.get("track_id") if isinstance(payload, dict) else None
    return str(track) if track else None


def index_busy() -> bool:
    """LightRAG travaille-t-il ? Un index absent ou muet ne bloque pas la file."""
    base = config.LIGHTRAG_URL
    if not base:
        return False
    headers: dict[str, str] = {}
    key = config.lightrag_api_key()
    if key:
        headers["X-API-Key"] = key
    req = urllib.request.Request(f"{base}/documents/pipeline_status", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read())
    except (OSError, ValueError):
        return False
    return isinstance(payload, dict) and payload.get("busy") is True


def lightrag_doc_ids(track: str) -> list[str]:
    """Identifiants LightRAG des documents rattachés à un track_id. [] si absent (404)."""
    base = config.LIGHTRAG_URL
    headers: dict[str, str] = {}
    key = config.lightrag_api_key()
    if key:
        headers["X-API-Key"] = key
    url = f"{base}/documents/track_status/{urllib.parse.quote(track, safe='')}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return []
        raise RuntimeError(f"index : HTTP {exc.code}") from exc
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", None) or exc
        raise RuntimeError(f"index : {str(reason)[:200]}") from exc
    try:
        payload = json.loads(raw or b"{}")
        return [str(doc["id"]) for doc in payload["documents"]]
    except (ValueError, KeyError, TypeError) as exc:
        raise RuntimeError("index : reponse illisible") from exc


def lightrag_delete(doc_ids: list[str]) -> str:
    """Demande à LightRAG de supprimer ces documents. Rend son statut
    (deletion_started, busy ou not_allowed)."""
    base = config.LIGHTRAG_URL
    body = json.dumps({"doc_ids": doc_ids, "delete_file": False,
                       "delete_llm_cache": True}).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    key = config.lightrag_api_key()
    if key:
        headers["X-API-Key"] = key
    req = urllib.request.Request(f"{base}/documents/delete_document", data=body,
                                 headers=headers, method="DELETE")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"index : HTTP {exc.code}") from exc
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", None) or exc
        raise RuntimeError(f"index : {str(reason)[:200]}") from exc
    try:
        payload = json.loads(raw or b"{}")
        return str(payload["status"])
    except (ValueError, KeyError, TypeError) as exc:
        raise RuntimeError("index : reponse illisible") from exc


def vault_file(rel: str | None) -> Path | None:
    """Chemin absolu d'un fichier du vault qu'on peut supprimer (strictement sous
    sources/ ou originals/), ou None. Un chemin qui sort du vault (.., absolu, lien
    symbolique) donne None."""
    if not rel:
        return None
    root = config.VAULT_DIR.resolve()
    try:
        path = (config.VAULT_DIR / rel).resolve()
    except (OSError, RuntimeError):
        return None
    for folder in ("sources", "originals"):
        if (root / folder).resolve() in path.parents:
            return path
    return None


def forget(doc: dict) -> bool:
    """Une passe de suppression : index, note, original, puis ligne en base.
    True quand le document a entièrement disparu, False quand il faut repasser plus tard.
    Peut lever une exception (l'appelant note l'erreur)."""
    track = doc.get("rag_track")
    if track and config.LIGHTRAG_URL:
        ids = lightrag_doc_ids(track)
        if ids:
            status = lightrag_delete(ids)
            if status in ("deletion_started", "busy"):
                log.info("suppression de %s en attente dans l'index : %s", track, status)
                return False
            raise RuntimeError(f"index : suppression refusee ({status})")
    for rel in (doc.get("source_path"), doc.get("original_path")):
        path = vault_file(rel)
        if path is not None:
            path.unlink(missing_ok=True)
    import db
    db.remove(str(doc["id"]))
    return True


# ---------------------------------------------------------------- traitement

def _strip_frontmatter(note: str) -> str:
    """Corps d'une note : ce qui suit le frontmatter YAML."""
    if note.startswith("---\n"):
        end = note.find("\n---\n", 4)
        if end != -1:
            return note[end + 5:].lstrip("\n")
    return note


def _write_atomic(rel: str, content: str) -> None:
    target = config.VAULT_DIR / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=".tmp-", suffix=".part")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _write_bytes(rel: str, data: bytes) -> None:
    target = config.VAULT_DIR / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)


def process_session(doc: dict) -> None:
    """Fin de conversation : le modele de texte en tire une entree de journal, ou
    juge qu il n y a rien a retenir. Pas de note, pas d index : le journal suffit."""
    import db
    import sessions

    meta = doc.get("meta") if isinstance(doc.get("meta"), dict) else {}
    context = str(meta.get("context") or "")
    if not context.strip():
        raise RuntimeError("session : conversation absente, a renvoyer depuis le poste")
    entry = sessions.summarize(context)
    daily = None
    if entry is not None:
        # L heure de l entree est celle de l arrivee de la session, pas du resume.
        when: datetime = doc["created_at"].astimezone()
        daily = sessions.write_entry(entry, when, str(meta.get("project") or "session"))
    db.finish_session(str(doc["id"]), "entry" if entry is not None else "nothing", daily)


def process(doc: dict) -> None:
    import convert
    import db

    if doc["kind"] == "session":
        process_session(doc)
        return
    if doc["kind"] == "wiki":
        import wiki
        wiki.process(doc)
        return

    doc_id = str(doc["id"])
    space = doc["space"]
    kind = doc["kind"]
    when: datetime = doc["created_at"]
    sha256 = doc["sha256"]
    source_path = doc.get("source_path")

    note_abs = config.VAULT_DIR / source_path if source_path else None
    if note_abs is not None and note_abs.is_file():
        # Relance après échec de l'index : la note existe déjà, on ne reconvertit pas.
        body = _strip_frontmatter(note_abs.read_text(encoding="utf-8"))
        title = doc["title"]
        note_rel = source_path
    else:
        original_path = doc.get("original_path")
        page = config.VAULT_DIR / original_path if original_path else None
        if (kind == "url" and page is not None and page.is_file()
                and page.suffix.lower() in config.HTML_SUFFIXES):
            # Page captee par le bouton du navigateur : le HTML recu fait foi.
            converted_title, markdown = convert.html_to_markdown(
                page.read_text(encoding="utf-8", errors="replace"), doc["origin"])
        elif kind == "url":
            converted = convert.convert_url(doc["origin"])
            if converted.original_bytes is not None:
                name = converted.original_name or "document"
                original_path = original_relpath(space, name, sha256, when)
                _write_bytes(original_path, converted.original_bytes)
            converted_title = converted.title
            markdown = converted.markdown
        else:
            if not original_path:
                raise RuntimeError("chemin d'origine absent de la base")
            converted = convert.convert_file(config.VAULT_DIR / original_path)
            converted_title = converted.title
            markdown = converted.markdown

        if kind == "text":
            # Pour une note texte, origin et title valent le titre donné : c'est le titre voulu.
            title = doc["title"]
        elif doc["title"] != doc["origin"]:
            title = doc["title"]
        else:
            title = converted_title or doc["origin"]

        body = markdown.strip() + "\n"
        note_rel = note_relpath(space, title, sha256, when)
        _write_atomic(note_rel, frontmatter(doc, title, original_path) + body)
        db.set_paths(doc_id, title=title, source_path=note_rel, original_path=original_path)

    rag_track = send_to_lightrag(f"# {title}\n\n{body}", note_rel)
    db.finish(doc_id, rag_track=rag_track)


def run_forever(stop: threading.Event) -> None:
    import db

    next_requeue = 0.0
    next_wiki = 0.0
    while not stop.is_set():
        try:
            if time.monotonic() >= next_requeue:
                recovered = db.requeue_stale(STALE_MINUTES)
                if recovered:
                    log.warning("%d travaux bloques remis en file", recovered)
                next_requeue = time.monotonic() + REQUEUE_EVERY_SECONDS
            # L index et la file partagent le meme modele de texte : un seul a la fois.
            if index_busy():
                stop.wait(INDEX_POLL_SECONDS)
                continue
            doc = db.claim()
            doomed = None if doc is not None else db.claim_deleting()
        except Exception:
            log.exception("erreur de base dans la boucle de travail")
            stop.wait(5)
            continue
        if doc is None:
            if doomed is None:
                # File vide : le wiki met en file les jours termines, au plus toutes
                # les WIKI_EVERY_SECONDS. Une ligne ajoutee est prise au tour suivant.
                now = time.monotonic()
                if now >= next_wiki:
                    next_wiki = now + WIKI_EVERY_SECONDS
                    try:
                        import wiki
                        added = wiki.enqueue_due()
                    except Exception:
                        log.exception("echec de la mise en file du wiki")
                    else:
                        if added > 0:
                            log.info("wiki : %d compilation(s) mise(s) en file", added)
                            continue
                stop.wait(2)
                continue
            try:
                forget(doomed)
            except Exception as exc:
                log.exception("echec de la suppression %s", doomed.get("id"))
                message = str(exc) or type(exc).__name__
                try:
                    db.delete_error(str(doomed["id"]), message)
                except Exception:
                    log.exception("impossible de noter l'echec de suppression %s",
                                  doomed.get("id"))
            continue
        try:
            process(doc)
        except Exception as exc:
            log.exception("echec du travail %s", doc.get("id"))
            message = str(exc) or type(exc).__name__
            try:
                db.fail(str(doc["id"]), message)
            except Exception:
                log.exception("impossible de marquer le travail %s en echec", doc.get("id"))
        else:
            if doc.get("kind") not in ("session", "wiki"):
                # LightRAG repond avant de commencer : lui laisser le temps de se dire occupe.
                stop.wait(INDEX_POLL_SECONDS)


def start(count: int) -> tuple[threading.Event, list[threading.Thread]]:
    stop = threading.Event()
    threads: list[threading.Thread] = []
    for i in range(max(1, count)):
        thread = threading.Thread(target=run_forever, args=(stop,),
                                  name=f"worker-{i + 1}", daemon=True)
        thread.start()
        threads.append(thread)
    return stop, threads
