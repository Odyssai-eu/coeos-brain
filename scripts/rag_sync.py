"""Send the memory to LightRAG: every new or changed file once, never twice.

What goes in (scripts/settings.py, `rag_sources`): the wiki articles, the
session docs of every repository and the cross-project session reports. Not
the raw daily logs: they are the material the articles are compiled from.

No duplicates, by construction:

  - LightRAG names a document `doc-<md5 of its stripped text>` and refuses a
    text it already holds, whatever the file it comes from, as well as a
    second document for a file name it already knows (checked on 1.4.16).
  - A local ledger (rag/ledger.json) remembers, per file, the hash that was
    sent. An unchanged file costs no network call. A changed file has its
    previous document deleted before the new text is sent; if the deletion is
    still running, the file simply waits for the next run.

Runs after each flush (flush.py) with a small limit, so a session doc written
today is in the RAG at the next session end. The first load is a manual run.

Usage:
    python3 rag_sync.py sync [--limit N] [--dry-run]
    python3 rag_sync.py status

Standard library only. Never raises into a caller that treats it as optional.
"""

from __future__ import annotations

import argparse
import fcntl
import glob
import hashlib
import json
import logging
import os
import re
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

import settings

MIN_CHARS = 200
TIMEOUT_SEC = 60
NOT_DOCUMENTS = {"index.md", "log.md"}

# The embedding tokenizer rejects literal special tokens and the document
# ends up FAILED (seen on this stack, 2026-07): neutralise them.
SPECIAL_TOKEN = re.compile(r"<\|(endoftext|im_start|im_end|endofprompt|fim_[a-z]+)\|>")


class RagUnavailable(RuntimeError):
    pass


# ---------------------------------------------------------------- LightRAG

def _call(method: str, path: str, body: dict | None = None) -> dict:
    config = settings.lightrag()
    if not config["url"]:
        raise RagUnavailable("no LightRAG address configured")
    headers = {"Content-Type": "application/json"}
    if config["api_key"]:
        headers["X-API-Key"] = config["api_key"]
    request = urllib.request.Request(
        config["url"] + path,
        json.dumps(body).encode() if body is not None else None,
        headers, method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SEC) as response:
            return json.loads(response.read().decode())
    except urllib.error.HTTPError as e:
        raise RagUnavailable(f"{method} {path}: HTTP {e.code} {e.read().decode(errors='replace')[:200]}")
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
        raise RagUnavailable(f"{method} {path}: {type(e).__name__}: {e}")


def doc_id_of(text: str) -> str:
    """The id LightRAG gives this text."""
    return "doc-" + hashlib.md5(text.strip().encode()).hexdigest()


def find_doc_by_source(source: str) -> str:
    """Id of the document LightRAG holds for this file name, or ''."""
    page = 1
    while True:
        data = _call("POST", "/documents/paginated", {"page": page, "page_size": 200})
        documents = data.get("documents") or []
        for document in documents:
            if document.get("file_path") == source:
                return document.get("id") or ""
        if len(documents) < 200:
            return ""
        page += 1


# ------------------------------------------------------------------ files

def source_id(path: Path) -> str:
    """Stable name of a file in the RAG: its path from the home folder."""
    try:
        return path.resolve().relative_to(Path.home()).as_posix()
    except ValueError:
        return path.resolve().as_posix().lstrip("/")


def source_files() -> list[Path]:
    """Every file to keep in the RAG, newest first."""
    found: dict[str, Path] = {}
    for pattern in settings.rag_sources():
        for name in glob.glob(os.path.expanduser(pattern), recursive=True):
            path = Path(name)
            if path.is_file() and path.suffix == ".md" and path.name not in NOT_DOCUMENTS:
                found[str(path.resolve())] = path
    return sorted(found.values(), key=lambda p: p.stat().st_mtime, reverse=True)


def read_clean(path: Path) -> str:
    text = path.read_text(encoding="utf-8", errors="replace")
    return SPECIAL_TOKEN.sub(lambda m: "<" + m.group(1) + ">", text).strip()


# ----------------------------------------------------------------- ledger

def ledger_path() -> Path:
    return settings.memory_dir() / "rag" / "ledger.json"


def load_ledger() -> dict:
    try:
        return json.loads(ledger_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def save_ledger(ledger: dict) -> None:
    path = ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(ledger, ensure_ascii=False, indent=1), encoding="utf-8")
    temporary.replace(path)


def pending(ledger: dict) -> list[tuple[Path, str, str]]:
    """(file, source id, text) for each file that is new or has changed."""
    todo = []
    for path in source_files():
        try:
            text = read_clean(path)
        except OSError:
            continue
        if len(text) < MIN_CHARS:
            continue
        source = source_id(path)
        if ledger.get(source, {}).get("doc_id") != doc_id_of(text):
            todo.append((path, source, text))
    return todo


# ------------------------------------------------------------------- sync

def send(source: str, text: str, ledger: dict) -> str:
    """Send one file. Returns 'sent', 'already' or 'waiting'."""
    new_id = doc_id_of(text)
    previous = ledger.get(source, {}).get("doc_id")
    if previous and previous != new_id:
        # the file changed: its old document must go first
        answer = _call("DELETE", "/documents/delete_document", {"doc_ids": [previous]})
        logging.info("replace %s: delete %s -> %s", source, previous, answer.get("status"))

    answer = _call("POST", "/documents/text", {"text": text, "file_source": source})
    status = answer.get("status")
    message = answer.get("message") or ""
    if status == "success":
        outcome = "sent"
    elif status == "duplicated" and "Identical content" in message:
        outcome = "already"  # the same text is there, under this name or another
    elif status == "duplicated":
        # LightRAG still holds another text under this file name: an old
        # version being deleted, or one this ledger does not know about.
        if not previous:
            stale = find_doc_by_source(source)
            if stale:
                _call("DELETE", "/documents/delete_document", {"doc_ids": [stale]})
                ledger[source] = {"doc_id": stale, "at": _now(), "state": "replacing"}
        logging.info("waiting %s: %s", source, message[:120])
        return "waiting"
    else:
        raise RagUnavailable(f"insert {source}: {status} {message[:160]}")

    ledger[source] = {"doc_id": new_id, "at": _now(), "track_id": answer.get("track_id")}
    return outcome


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def sync(limit: int = 0, dry_run: bool = False) -> dict:
    """Send what is new or changed. `limit` caps the files sent in this run."""
    counts = {"sent": 0, "already": 0, "waiting": 0, "left": 0}
    if not settings.lightrag()["url"]:
        logging.info("RAG sync skipped: no LightRAG address configured")
        return counts

    path = ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "w") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            logging.info("RAG sync skipped: another run holds the ledger")
            return counts
        ledger = load_ledger()
        todo = pending(ledger)
        if dry_run:
            counts["left"] = len(todo)
            return counts
        for index, (_, source, text) in enumerate(todo):
            if limit and counts["sent"] >= limit:
                counts["left"] = len(todo) - index
                break
            try:
                counts[send(source, text, ledger)] += 1
            except RagUnavailable as e:
                logging.error("RAG sync stopped: %s", e)
                counts["left"] = len(todo) - index
                break
            save_ledger(ledger)
    logging.info("RAG sync: %s", counts)
    return counts


def status() -> None:
    config = settings.lightrag()
    print(f"LightRAG : {config['url'] or 'non configuré'}")
    ledger = load_ledger()
    files = source_files()
    print(f"Fichiers suivis : {len(files)} ; au registre : {len(ledger)} ; "
          f"à envoyer : {len(pending(ledger))}")
    if config["url"]:
        try:
            print("Dans LightRAG :", _call("GET", "/documents/status_counts").get("status_counts"))
        except RagUnavailable as e:
            print("LightRAG injoignable :", e)


def main() -> None:
    logging.basicConfig(filename=str(settings.memory_dir() / "scripts" / "rag_sync.log"),
                        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        datefmt="%Y-%m-%d %H:%M:%S")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("sync")
    run.add_argument("--limit", type=int, default=0)
    run.add_argument("--dry-run", action="store_true")
    sub.add_parser("status")
    args = parser.parse_args()
    if args.command == "status":
        status()
    else:
        counts = sync(args.limit, args.dry_run)
        print(f"envoyés {counts['sent']}, déjà présents {counts['already']}, "
              f"en attente {counts['waiting']}, restants {counts['left']}")


if __name__ == "__main__":
    main()
