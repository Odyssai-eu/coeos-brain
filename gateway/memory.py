"""Outils de la memoire sur le vault : recherche, lecture, capture.

Port de la logique de extension/server/memory_server.py (shared-memory) vers
le vault de la box. Fonctions synchrones (E/S bloquantes) : l appelant les
lance dans un threadpool. Aucune dependance a fastapi, a la base ou a intake.

Le vault (config.VAULT_DIR) contient knowledge/ (wiki), daily/ (journal) et
sources/ (documents importes, couverts par LightRAG et jamais parcourus ici).
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

import config

log = logging.getLogger("gateway.memory")

NOT_ARTICLES = {"index.md", "log.md"}
ROOTS = ("knowledge", "daily", "sources")
WIKI_ROOTS = ("knowledge", "daily")
MAX_SEARCH_LIMIT = 10
MAX_READ_CHARS = 60_000
MAX_PAGE_CHARS = 1_000_000   # lecture depuis la page de la box
MAX_CAPTURE_CHARS = 8_000
MIN_CAPTURE_CHARS = 40
DEDUP_DAYS = 7
RAG_TIMEOUT_SEC = 20
RAG_PASSAGE_CHARS = 1200
NO_CTX = "No relevant context found for the query."
# Reponse de LightRAG quand l index est vide ou que rien ne correspond :
# « Sorry, I'm not able to provide an answer to that question.[no-context] ».
NO_CONTEXT_MARK = "[no-context]"

STOPWORDS = set(
    "a an and are as at be by for from how in is it of on or that the this to was what "
    "when where which who why with au aux avec ce ces comment dans de des du elle en est "
    "et il la le les mais ou où par pas pour quand que quel quelle qui quoi sur un une"
    .split()
)

_REF_LINE = re.compile(r"^\[(\d+)\]\s+(\S.*)$")
_CAPTURE_LOCK = threading.RLock()


class ToolError(Exception):
    """Erreur a montrer telle quelle a l utilisateur de l outil (message court, francais)."""


# ------------------------------------------------------------- mots et notes

def version_of(text: str) -> str:
    """Empreinte courte d un texte de note : sert a detecter un changement."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def fold(text):
    """Minuscules sans accents, pour que 'memoire' trouve 'memoire' (accent retire)."""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def tokens(text):
    return [t for t in re.findall(r"[a-z0-9][a-z0-9_.-]*", fold(text))
            if len(t) > 1 and t not in STOPWORDS]


def split_frontmatter(raw):
    if raw.startswith("---\n"):
        end = raw.find("\n---", 4)
        if end != -1:
            return raw[4:end], raw[end + 4:].lstrip("\n")
    return "", raw


def front_value(front, key):
    match = re.search(r"^%s:\s*(.+)$" % re.escape(key), front, re.MULTILINE)
    if not match:
        return ""
    value = match.group(1).strip()
    if len(value) >= 2 and value[0] == value[-1] == '"':
        # Chaine entre guillemets doubles : la box y echappe l antislash et le guillemet.
        return re.sub(r'\\(["\\])', r"\1", value[1:-1])
    return value.strip("\"'")


def summary_of(body):
    """Premier vrai paragraphe : ni titre, ni tableau, ni ligne 'Updated:'."""
    for block in re.split(r"\n\s*\n", body):
        line = " ".join(block.strip().split())
        if not line or line[0] in "#|>-" or line.lower().startswith("updated:"):
            continue
        return line[:300] + ("..." if len(line) > 300 else "")
    return ""


def starts(word, text):
    """Nombre de mots de `text` qui commencent par `word`."""
    return len(re.findall(r"(?<![a-z0-9])%s" % re.escape(word), text))


def score(article, wanted):
    title = fold(article["title"])
    labels = fold(article["labels"])
    slug = fold(article["slug"])
    body = fold(article["body"])
    total, found = 0, 0
    for word in wanted:
        hits = 8 * starts(word, title) + 6 * starts(word, labels) + 3 * starts(word, slug)
        hits += min(starts(word, body), 5)
        if hits:
            found += 1
            total += hits
    if found * 2 < len(wanted):
        return 0  # moins de la moitie des mots : du bruit, mieux vaut rien
    if found == len(wanted) and len(wanted) > 1:
        total *= 2  # tous les mots de la question sont presents
    return total


def matching_line(article, wanted):
    for line in article["body"].splitlines():
        folded = fold(line)
        if line.strip() and not line.startswith("#") and any(starts(w, folded) for w in wanted):
            line = " ".join(line.split())
            return line[:240] + ("..." if len(line) > 240 else "")
    return ""


def _inside(child, parent):
    return child == parent or parent in child.parents


def _note_path(rel):
    """Chemin resolu d une note du vault, ou None si elle n est pas lisible.

    Refuse ce qui sort du vault (y compris par lien symbolique), ce qui n est
    pas sous knowledge/, daily/ ou sources/, ce qui n est pas en .md, et ce
    qui n est pas un fichier.
    """
    vault = config.VAULT_DIR.resolve()
    try:
        full = (vault / rel).resolve()
        if full.suffix != ".md" or not full.is_file():
            return None
    except (OSError, RuntimeError, ValueError):
        return None
    if not _inside(full, vault):
        return None
    if not any(_inside(full, (vault / root).resolve()) for root in ROOTS):
        return None
    return full


def _iter_notes():
    """Notes du wiki (knowledge/, sans index ni log) et du journal (daily/).

    sources/ n est jamais parcouru ici : c est LightRAG qui le couvre.
    """
    vault = config.VAULT_DIR
    notes = []
    for root in WIKI_ROOTS:
        base = vault / root
        if not base.is_dir():
            continue
        found = base.rglob("*.md") if root == "knowledge" else base.glob("*.md")
        for path in sorted(found):
            if root == "knowledge" and path.name in NOT_ARTICLES:
                continue
            rel = path.relative_to(vault).as_posix()
            full = _note_path(rel)
            if full is None:
                continue
            try:
                raw = full.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            front, body = split_frontmatter(raw)
            notes.append({
                "id": rel,
                "slug": rel[len(root) + 1:-3],
                "path": full,
                "title": front_value(front, "title") or path.stem,
                "labels": front_value(front, "aliases") + " " + front_value(front, "tags"),
                "updated": front_value(front, "updated"),
                "body": body,
            })
    return notes


# --------------------------------------------------------------- LightRAG

def parse_rag_context(text):
    """Passages du format de contexte de LightRAG : [{"path", "content"}, ...]."""
    if not (text or "").strip():
        return []
    passages = []
    refs = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("{"):
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict) and "reference_id" in item and "content" in item:
                content = str(item["content"] or "")
                if content.strip():
                    passages.append((str(item["reference_id"]), content))
            continue
        match = _REF_LINE.match(line)
        if match:
            refs[match.group(1)] = match.group(2).strip()
    # Un texte sans passage lisible n est pas un passage : LightRAG y met ses
    # messages (« pas de contexte »), jamais du contenu de document.
    return [{"path": refs.get(ref_id, ""), "content": content}
            for ref_id, content in passages]


def rag_chunks(query, limit):
    """Passages LightRAG pour la question, [] si indisponible ou sans resultat."""
    limit = max(1, min(int(limit), MAX_SEARCH_LIMIT))
    # En mode naive, c est chunk_top_k qui borne le nombre de passages rendus.
    body = {"query": query, "mode": "naive", "top_k": limit, "chunk_top_k": limit,
            "only_need_context": True}
    headers = {"Content-Type": "application/json"}
    api_key = config.lightrag_api_key()
    if api_key:
        headers["X-API-Key"] = api_key
    request = urllib.request.Request(
        config.LIGHTRAG_URL.rstrip("/") + "/query",
        data=json.dumps(body).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=RAG_TIMEOUT_SEC) as response:
            data = json.loads(response.read().decode("utf-8"))
        text = str(data.get("response") or "").strip()
    except Exception as e:  # toute erreur : la recherche par mots-cles reste disponible
        log.warning("LightRAG indisponible pour memory_search : %s: %s", type(e).__name__, e)
        return []
    if not text or text == NO_CTX or NO_CONTEXT_MARK in text:
        return []
    chunks = parse_rag_context(text)
    if not chunks:
        log.warning("contexte LightRAG sans passage lisible : %s", text[:200])
    return chunks[:limit]


def _passage_text(content):
    text = " ".join(str(content).split())
    if len(text) > RAG_PASSAGE_CHARS:
        return text[:RAG_PASSAGE_CHARS].rstrip() + "..."
    return text


# ------------------------------------------------------------------ outils

def _title_of(rel):
    """Titre d un passage : frontmatter de la note, sinon nom de fichier sans .md.

    Ne leve jamais : une note illisible rend son nom de fichier.
    """
    if not rel:
        return ""
    fallback = Path(rel).stem
    full = _note_path(rel)
    if full is None:
        return fallback
    try:
        with open(full, encoding="utf-8", errors="replace") as handle:
            head = handle.read(4096)
    except OSError:
        return fallback
    front, _ = split_frontmatter(head)
    return front_value(front, "title") or fallback


def find(query, limit=5) -> dict:
    """Resultats structures : {"notes": [...], "passages": [...]}."""
    query = str(query or "").strip()
    if not query:
        raise ToolError("query est vide.")
    limit = max(1, min(int(limit), MAX_SEARCH_LIMIT))
    wanted = tokens(query)

    notes = []
    if wanted:
        scored = []
        for note in _iter_notes():
            value = score(note, wanted)
            if value > 0:
                scored.append((value, note))
        scored.sort(key=lambda pair: -pair[0])
        notes = [note for _, note in scored[:limit]]
    chunks = rag_chunks(query, limit)

    found_notes = []
    for note in notes:
        summary = summary_of(note["body"])
        extract = matching_line(note, wanted)
        if not extract or extract[:60] == summary[:60]:
            extract = ""
        found_notes.append({
            "path": note["id"],
            "title": note["title"],
            "updated": note["updated"],
            "summary": summary,
            "extract": extract,
        })
    passages = [{
        "path": chunk["path"],
        "title": _title_of(chunk["path"]),
        "text": _passage_text(chunk["content"]),
    } for chunk in chunks]
    return {"notes": found_notes, "passages": passages}


def search(query, limit=5):
    cleaned = str(query or "").strip()
    result = find(cleaned, limit)
    notes = result["notes"]
    chunks = result["passages"]

    if not notes and not chunks:
        return f"Aucun résultat pour « {cleaned} »."

    sections = []
    if notes:
        lines = ["## Notes du wiki et du journal", ""]
        for note in notes:
            lines.append(f"### {note['title']}")
            lines.append(f"note: {note['path']} | mis à jour: {note['updated'] or '?'}")
            if note["summary"]:
                lines.append(note["summary"])
            if note["extract"]:
                lines.append(f"Extrait : {note['extract']}")
            lines.append("")
        sections.append("\n".join(lines).rstrip())
    if chunks:
        lines = ["## Passages des documents (LightRAG)", ""]
        for chunk in chunks:
            lines.append(f"### {chunk['path'] or '(source inconnue)'}")
            lines.append(chunk["text"])
            lines.append("")
        sections.append("\n".join(lines).rstrip())
    sections.append("Lire une note en entier : memory_read avec son chemin.")
    return "\n\n".join(sections)


def open_note(path, max_chars=MAX_READ_CHARS) -> dict:
    """Note du vault : {"path", "title", "text", "truncated", "version"}.

    "version" est l empreinte du texte entier (pas du texte coupe) : elle sert a
    detecter qu une fiche a change depuis sa lecture."""
    given = str(path or "").strip()
    name = given
    if name.startswith("[[") and name.endswith("]]"):
        name = name[2:-2]
    name = name.strip()
    if not name:
        raise ToolError("path est vide.")
    if not name.endswith(".md"):
        name += ".md"

    candidates = [name]
    if name.split("/", 1)[0] not in ROOTS:
        candidates.append("knowledge/" + name)  # ancien identifiant : concepts/x
    full = None
    for rel in candidates:
        full = _note_path(rel)
        if full is not None:
            break

    if full is None:
        wanted = fold(name[:-3])
        for note in _iter_notes():
            if wanted in (fold(note["title"]), fold(note["id"][:-3]), fold(Path(note["id"]).stem)):
                full = note["path"]
                break
    if full is None:
        raise ToolError(f"Note introuvable : {given}. Utiliser memory_search.")

    raw = full.read_text(encoding="utf-8", errors="replace")
    front, _ = split_frontmatter(raw)
    return {
        "path": full.relative_to(config.VAULT_DIR.resolve()).as_posix(),
        "title": front_value(front, "title") or full.stem,
        "text": raw[:max_chars],
        "truncated": len(raw) > max_chars,
        "version": version_of(raw),
    }


def read(path):
    note = open_note(path)
    text = note["text"]
    if note["truncated"]:
        text += "\n\n...(tronqué)"
    return text


def _normalized(text):
    return " ".join(fold(text).split())


def _already_captured(daily, text):
    """Vrai si le meme texte est dans l un des derniers journaux."""
    needle = _normalized(text)
    if not daily.is_dir():
        return False
    for path in sorted(daily.glob("*.md"), reverse=True)[:DEDUP_DAYS]:
        try:
            body = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if needle in _normalized(body):
            return True
    return False


def capture(content, source="chat"):
    text = str(content or "").strip()
    clean_source = re.sub(r"[^a-z0-9_-]", "", fold(str(source or "chat")))[:20] or "chat"
    if len(text) < MIN_CAPTURE_CHARS:
        raise ToolError(f"Entrée trop courte pour être utile ({len(text)} caractères).")
    if len(text) > MAX_CAPTURE_CHARS:
        raise ToolError(
            f"Entrée trop longue ({len(text)} caractères, maximum {MAX_CAPTURE_CHARS}). "
            "La résumer.")
    vault = config.VAULT_DIR
    if not vault.is_dir():
        raise ToolError(f"Dossier de mémoire introuvable : {vault}")
    daily = vault / "daily"

    with _CAPTURE_LOCK:
        if _already_captured(daily, text):
            return "Déjà dans la mémoire : rien n'a été ajouté."
        now = datetime.now().astimezone()
        day = now.strftime("%Y-%m-%d")
        append_daily(f"### Capture ({now.strftime('%H:%M')}) — {clean_source}\n\n{text}\n\n", now)
    return f"Ajouté à {day}.md ({len(text)} caractères)."


def append_daily(block: str, when: datetime) -> str:
    """Ajoute un bloc au journal du jour de `when`, cree avec son en-tete s il manque.
    Rend le chemin du journal, relatif au vault. Une seule ecriture a la fois : les
    captures de Claude et les resumes de session partagent ce verrou."""
    day = when.strftime("%Y-%m-%d")
    daily = config.VAULT_DIR / "daily"
    with _CAPTURE_LOCK:
        daily.mkdir(parents=True, exist_ok=True)
        log_path = daily / f"{day}.md"
        if not log_path.exists():
            log_path.write_text(
                f"# Daily Log: {day}\n\n## Sessions\n\n## Memory Maintenance\n\n",
                encoding="utf-8",
            )
        with open(log_path, "a", encoding="utf-8") as handle:
            handle.write(block)
    return f"daily/{day}.md"
