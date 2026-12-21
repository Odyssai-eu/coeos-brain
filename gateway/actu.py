"""Actualites : les derniers articles de quelques flux, resumes en francais, gardes 7 jours.

Reglages dans runtime/actu.json, ecrit par l administration :
  {"enabled": true, "feeds": ["https://…/rss.xml"], "provider": "<id>", "model": "<nom>"}
Sans fournisseur ni modele, les resumes passent par le modele de texte de la box.

A midi et a minuit (heure de la box), des que les reglages changent et sur la
touche « Relever maintenant », un fil de fond :
1. retire les articles de plus de 7 jours ;
2. lit chaque flux RSS ou Atom et note les articles des dernieres 24 heures
   (20 au plus par flux) : les nouvelles du jour s ajoutent jour apres jour ;
3. fait juger chaque article en attente par le modele, au regard des centres
   d interet regles et des titres deja publies : sans interet ou deja vu, il
   est ecarte ; sinon il est resume en francais (titre traduit + 3 a 5 phrases).

Un article garde part dans la memoire comme une page web (intake.from_url) :
il suit alors le chemin de tout depot, journal puis wiki. Un article efface
disparait de la liste et n y revient pas.

Une source peut aussi etre ajoutee sans passer par les reglages : resolve
trouve et verifie le flux d un site (route POST /actu/resolve), et les outils
MCP news_sources (lecture) et news_add (ajout, via le service admin) quand la
rubrique est allumee.
"""
from __future__ import annotations

import hashlib
import html
import json
import logging
import os
import re
import threading
import urllib.error
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import config
import convert
import db
import intake
import sessions
from fastapi import APIRouter, Body, HTTPException, Request
from hostcheck import host_refusal
from starlette.concurrency import run_in_threadpool

log = logging.getLogger("gateway.actu")
router = APIRouter()

SETTINGS_NAME = "runtime/actu.json"
KEEP_DAYS = 7
FRESH_HOURS = 24              # un releve ne prend que les articles du jour
SLOTS = (0, 12)               # heures des releves, heure locale de la box
PER_FEED = 20                 # articles nouveaux retenus par flux et par releve
PER_RUN = 60                  # resumes au plus par releve, le reste attend le suivant
MAX_FEEDS = 30
MAX_ATTEMPTS = 3
TICK = 60                     # le fil regarde l heure et les reglages chaque minute
FEED_MAX_BYTES = 5 * 1024 * 1024
TEXT_MAX = 12000              # caracteres de l article envoyes au modele
TITLE_MAX = 300
SUMMARY_MAX = 2000
INTERESTS_MAX = 2000
SEEN_MAX = 80                 # titres deja publies montres au modele pour les doublons
RESOLVE_TIMEOUT = 20          # secondes par telechargement quand on verifie une adresse
CANDIDATES_MAX = 3            # flux annonces par un site qu on essaie
FEED_TYPES = ("application/rss+xml", "application/atom+xml", "application/rdf+xml")
ADMIN_URL = os.environ.get("ADMIN_URL", "http://admin:8080").rstrip("/")
ADMIN_TIMEOUT = 90
TOOL_NAMES = ("news_sources", "news_add")

_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS actu_items (
      id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
      url_sha text UNIQUE NOT NULL,
      url text NOT NULL,
      feed text NOT NULL,
      source text NOT NULL,
      title text NOT NULL,
      title_fr text,
      excerpt text NOT NULL DEFAULT '',
      summary text,
      attempts int NOT NULL DEFAULT 0,
      published_at timestamptz NOT NULL,
      fetched_at timestamptz NOT NULL DEFAULT now(),
      kept_doc uuid
    )""",
    "CREATE INDEX IF NOT EXISTS actu_items_published ON actu_items (published_at DESC)",
    "ALTER TABLE actu_items ADD COLUMN IF NOT EXISTS dismissed boolean NOT NULL DEFAULT false",
    "ALTER TABLE actu_items ADD COLUMN IF NOT EXISTS verdict text",
    """CREATE TABLE IF NOT EXISTS actu_runs (
      id int PRIMARY KEY,
      last_run timestamptz NOT NULL,
      errors jsonb NOT NULL DEFAULT '{}'
    )""",
]

_STATE = {"running": False}
_LOCK = threading.Lock()
_WAKE = threading.Event()


# ---------------------------------------------------------------- reglages
def settings() -> dict:
    """Reglages des actualites ; eteint et sans flux s ils manquent ou sont illisibles."""
    try:
        data = json.loads((config.BRAIN_DIR / SETTINGS_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    feeds = [f.strip() for f in data.get("feeds") or [] if isinstance(f, str) and f.strip()]
    return {
        "enabled": data.get("enabled") is True,
        "feeds": feeds[:MAX_FEEDS],
        "provider": str(data.get("provider") or ""),
        "model": str(data.get("model") or ""),
        "interests": str(data.get("interests") or "").strip()[:INTERESTS_MAX],
    }


def target(conf: dict) -> dict[str, str]:
    """Adresse du modele des resumes : celui des reglages, sinon le modele de texte de la box."""
    if conf.get("provider") and conf.get("model"):
        for provider in config.settings().get("providers") or []:
            if isinstance(provider, dict) and provider.get("id") == conf["provider"]:
                key = str(provider.get("key") or "")
                return {"url": str(provider.get("url") or "").rstrip("/"),
                        "model": conf["model"], "key": "" if key == "none" else key}
    return config.llm()


# ---------------------------------------------------------------- flux
def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def _child(node: ET.Element, *names: str) -> ET.Element | None:
    for child in node:
        if _local(child.tag) in names:
            return child
    return None


def _text(node: ET.Element | None) -> str:
    return "".join(node.itertext()).strip() if node is not None else ""


def strip_html(value: str) -> str:
    """Texte brut d un fragment HTML de flux (balises retirees, entites decodees)."""
    value = re.sub(r"<(script|style)\b.*?</\1>", " ", value or "", flags=re.S | re.I)
    value = re.sub(r"<[^>]+>", " ", value)
    return re.sub(r"\s+", " ", html.unescape(value)).strip()


def _date(value: str) -> datetime | None:
    value = (value or "").strip()
    if not value:
        return None
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        when = None
    if when is None:
        try:
            when = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _link(entry: ET.Element) -> str:
    for child in entry:
        if _local(child.tag) != "link":
            continue
        href = child.get("href")
        if href and child.get("rel", "alternate") == "alternate":
            return href.strip()
        if not href and _text(child):
            return _text(child)
    guid = _child(entry, "guid", "id")
    value = _text(guid)
    return value if value.startswith(("http://", "https://")) else ""


def parse_feed(raw: bytes) -> tuple[str, list[dict]]:
    """(nom de la source, articles) d un flux RSS 1.0/2.0 ou Atom.

    Chaque article : url, title, excerpt, published (datetime ou None).
    Leve ValueError si ce n est pas un flux lisible.
    """
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ValueError(f"flux illisible ({exc})") from None
    if _local(root.tag) not in ("rss", "feed", "rdf"):
        raise ValueError("ce n'est pas un flux RSS ou Atom")
    channel = _child(root, "channel")
    source = _text(_child(channel if channel is not None else root, "title"))
    items: list[dict] = []
    for node in root.iter():
        if _local(node.tag) not in ("item", "entry"):
            continue
        url = _link(node)
        title = strip_html(_text(_child(node, "title")))
        if not url.startswith(("http://", "https://")) or not title:
            continue
        excerpt = strip_html(_text(_child(node, "description", "summary"))
                             or _text(_child(node, "encoded", "content")))
        published = _date(_text(_child(node, "pubdate", "published", "updated", "date")))
        items.append({"url": url, "title": title[:TITLE_MAX], "excerpt": excerpt[:SUMMARY_MAX],
                      "published": published})
    return source, items


def fetch_feed(url: str) -> tuple[str, list[dict]]:
    convert.check_url(url)
    content, _ctype, _charset = convert._download(url)
    if len(content) > FEED_MAX_BYTES:
        raise ValueError("flux trop volumineux")
    return parse_feed(content)


class ActuError(Exception):
    """Refus ou echec explique a l utilisateur : le message est montre tel quel."""


# ---------------------------------------------------------------- decouverte
class _Liens(HTMLParser):
    """Recolte les balises link qui annoncent un flux (rel alternate, type RSS ou Atom)."""

    def __init__(self, base: str):
        super().__init__(convert_charrefs=True)
        self.base = base
        self.found: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag != "link":
            return
        attr = {name: (value or "") for name, value in attrs}
        if "alternate" not in attr.get("rel", "").lower().split():
            return
        kind = attr.get("type", "").split(";")[0].strip().lower()
        href = attr.get("href", "").strip()
        if kind not in FEED_TYPES or not href:
            return
        link = urljoin(self.base, href)
        if link not in self.found:
            self.found.append(link)


def feed_links(page: str, base: str) -> list[str]:
    """Adresses absolues des flux annonces par une page, sans doublon, dans l ordre de la page."""
    parser = _Liens(base)
    parser.feed(page or "")
    parser.close()
    return parser.found


def _read_feed(url: str, content: bytes) -> dict | None:
    """Description du flux si ces octets en sont un ; None sinon."""
    if len(content) > FEED_MAX_BYTES:
        return None
    try:
        source, entries = parse_feed(content)
    except ValueError:
        return None
    return {"feed": url, "title": source or urlsplit(url).hostname or url, "items": len(entries)}


def resolve(url: str) -> dict:
    """Adresse du flux trouvee pour un site ou pour un flux : {"feed", "title", "items"}."""
    url = url.strip()
    try:
        convert.check_url(url)
    except convert.ConversionError as exc:
        raise ActuError(f"Adresse refusée : {url[:80]} ({exc}).") from None
    try:
        content, _ctype, charset = convert._download(url, timeout=RESOLVE_TIMEOUT)
    except (convert.ConversionError, OSError) as exc:
        raise ActuError(f"Site injoignable : {url[:80]} ({exc}).") from None
    direct = _read_feed(url, content)
    if direct is not None:
        return direct
    candidates = feed_links(convert._decode(content, charset), url)[:CANDIDATES_MAX]
    if not candidates:
        raise ActuError(f"Aucun flux RSS ou Atom trouvé sur {url[:80]}. Coller l'adresse du flux "
                        "de ce site : elle finit souvent par /rss, /feed ou .xml.")
    for candidate in candidates:
        try:
            convert.check_url(candidate)
            body, _ctype, _charset = convert._download(candidate, timeout=RESOLVE_TIMEOUT)
        except (convert.ConversionError, OSError, ValueError):
            continue
        found = _read_feed(candidate, body)
        if found is not None:
            return found
    raise ActuError(f"Le flux annoncé par {url[:80]} est illisible. Coller l'adresse du flux de ce site.")


# ---------------------------------------------------------------- base
def init_schema() -> None:
    with db.pool().connection() as conn:
        for statement in _SCHEMA:
            conn.execute(statement)


def purge(days: int = KEEP_DAYS) -> int:
    with db.pool().connection() as conn:
        cur = conn.execute("DELETE FROM actu_items WHERE published_at < now() - %s * interval '1 day'",
                           (days,))
        return cur.rowcount or 0


def add_items(feed: str, source: str, items: list[dict], now: datetime) -> int:
    """Note les articles nouveaux des dernieres 24 heures, les plus recents d abord."""
    oldest = now - timedelta(hours=FRESH_HOURS)
    fresh = []
    for item in items:
        when = item["published"] or now
        if when > now:
            when = now
        if when >= oldest:
            fresh.append({**item, "published": when})
    fresh.sort(key=lambda i: i["published"], reverse=True)
    added = 0
    with db.pool().connection() as conn:
        for item in fresh[:PER_FEED]:
            sha = hashlib.sha256(item["url"].encode("utf-8")).hexdigest()
            cur = conn.execute(
                """INSERT INTO actu_items (url_sha, url, feed, source, title, excerpt, published_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (url_sha) DO NOTHING""",
                (sha, item["url"], feed, source, item["title"], item["excerpt"], item["published"]))
            added += cur.rowcount or 0
    return added


def pending(limit: int = PER_RUN) -> list[dict]:
    with db.pool().connection() as conn:
        return conn.execute(
            """SELECT * FROM actu_items WHERE summary IS NULL AND attempts < %s AND NOT dismissed
               ORDER BY published_at DESC LIMIT %s""", (MAX_ATTEMPTS, limit)).fetchall()


def set_summary(item_id, title_fr: str | None, summary: str | None, verdict: str | None = None) -> None:
    with db.pool().connection() as conn:
        if verdict:
            conn.execute("UPDATE actu_items SET dismissed = true, verdict = %s, attempts = attempts + 1 "
                         "WHERE id = %s", (verdict[:300], item_id))
        elif summary:
            conn.execute("UPDATE actu_items SET title_fr = %s, summary = %s, attempts = attempts + 1 "
                         "WHERE id = %s", (title_fr, summary, item_id))
        else:
            conn.execute("UPDATE actu_items SET attempts = attempts + 1 WHERE id = %s", (item_id,))


def items(feeds: list[str]) -> list[dict]:
    with db.pool().connection() as conn:
        return conn.execute(
            """SELECT id, url, feed, source, title, title_fr, excerpt, summary, attempts,
                      published_at, kept_doc
                 FROM actu_items WHERE feed = ANY(%s) AND NOT dismissed ORDER BY published_at DESC""",
            (feeds,)).fetchall()


def seen_titles(limit: int = SEEN_MAX) -> list[str]:
    """Titres des articles deja publies, pour que le modele reconnaisse une nouvelle deja vue."""
    with db.pool().connection() as conn:
        rows = conn.execute(
            """SELECT coalesce(title_fr, title) AS t FROM actu_items
                WHERE summary IS NOT NULL AND NOT dismissed ORDER BY published_at DESC LIMIT %s""",
            (limit,)).fetchall()
    return [r["t"] for r in rows]


def filtered(feeds: list[str]) -> int:
    """Articles ecartes par le modele (sans interet ou deja vus) dans les sources reglees."""
    with db.pool().connection() as conn:
        row = conn.execute("SELECT count(*) AS n FROM actu_items WHERE feed = ANY(%s) AND verdict IS NOT NULL",
                           (feeds,)).fetchone()
    return int(row["n"]) if row else 0


def get_item(item_id: str) -> dict | None:
    try:
        uid = str(uuid.UUID(str(item_id)))
    except (ValueError, TypeError):
        return None
    with db.pool().connection() as conn:
        return conn.execute("SELECT * FROM actu_items WHERE id = %s", (uid,)).fetchone()


def dismiss(item_id) -> bool:
    """Efface un article de la liste ; il reste note pour ne pas revenir au releve suivant."""
    try:
        uid = str(uuid.UUID(str(item_id)))
    except (ValueError, TypeError):
        return False
    with db.pool().connection() as conn:
        cur = conn.execute("UPDATE actu_items SET dismissed = true WHERE id = %s", (uid,))
        return (cur.rowcount or 0) > 0


def last_run() -> tuple[datetime | None, dict]:
    with db.pool().connection() as conn:
        row = conn.execute("SELECT last_run, errors FROM actu_runs WHERE id = 1").fetchone()
    return (row["last_run"], row["errors"] or {}) if row else (None, {})


def record_run(when: datetime, errors: dict) -> None:
    with db.pool().connection() as conn:
        conn.execute("""INSERT INTO actu_runs (id, last_run, errors) VALUES (1, %s, %s)
                        ON CONFLICT (id) DO UPDATE SET last_run = EXCLUDED.last_run, errors = EXCLUDED.errors""",
                     (when, json.dumps(errors)))


def slot(now: datetime) -> datetime:
    """Dernier horaire de releve passe (minuit ou midi), a l heure locale de la box."""
    hour = max(h for h in SLOTS if h <= now.hour)
    return now.replace(hour=hour, minute=0, second=0, microsecond=0)


def mark_kept(item_id, doc_id) -> None:
    with db.pool().connection() as conn:
        conn.execute("UPDATE actu_items SET kept_doc = %s WHERE id = %s", (doc_id, item_id))


# ---------------------------------------------------------------- resume
SYSTEM = ("Tu tries et résumes des articles d'actualité pour un lecteur francophone exigeant. "
          "Tu restes factuel, sans avis ni formule d'introduction.")
DEFAULT_INTERESTS = "Toute vraie nouvelle, utile à un lecteur averti."
_VERDICT = re.compile(r"^\W*(?P<kind>[ÉE]CART[ÉE]|DOUBLON)\W*\s*:?\s*(?P<why>.*)$", re.I)


def build_prompt(item: dict, text: str, interests: str = "", seen: list[str] | None = None) -> str:
    seen_block = "\n".join("- " + t for t in (seen or [])) or "(aucun)"
    return (f"Centres d'intérêt du lecteur :\n{interests or DEFAULT_INTERESTS}\n\n"
            f"Titres déjà publiés cette semaine :\n{seen_block}\n\n"
            f"Source : {item['source']}\nTitre : {item['title']}\n\nArticle :\n{text}\n\n"
            "Réponds en français, exactement sous l'une de ces trois formes :\n"
            "1. si l'article n'entre pas dans les centres d'intérêt, ou n'apporte rien de concret "
            "(publicité, opinion vague, simple teasing) : une seule ligne « ÉCARTÉ : raison en quelques mots » ;\n"
            "2. s'il raconte la même nouvelle qu'un titre déjà publié : une seule ligne "
            "« DOUBLON : le titre déjà publié » ;\n"
            "3. sinon : première ligne le titre en français (traduit s'il ne l'est pas), "
            "puis une ligne vide, puis un résumé de 3 à 5 phrases en un seul paragraphe, sans liste.")


def verdict_of(answer: str) -> str | None:
    """« écarté : … » ou « doublon : … » si le modele ecarte l article, sinon None."""
    first = next((l.strip() for l in (answer or "").splitlines() if l.strip()), "")
    m = _VERDICT.match(first)
    if not m:
        return None
    kind = "doublon" if m.group("kind").upper().startswith("D") else "écarté"
    why = m.group("why").strip(" *«»\"")
    return kind + (" : " + why if why else "")


def parse_answer(answer: str) -> tuple[str | None, str | None]:
    """(titre en francais, resume) tires de la reponse ; (None, None) si elle est vide."""
    lines = [l.strip() for l in (answer or "").strip().splitlines()]
    lines = [re.sub(r"^titre\s*:\s*", "", l.strip("*# "), flags=re.I).strip("*# ") for l in lines]
    blocks = [b for b in "\n".join(lines).split("\n\n") if b.strip()]
    if not blocks:
        return None, None
    if len(blocks) == 1:
        return None, blocks[0].strip()[:SUMMARY_MAX]
    title = blocks[0].strip().splitlines()[0][:TITLE_MAX]
    summary = " ".join(" ".join(blocks[1:]).split())
    summary = re.sub(r"^(r[ée]sum[ée]\s*:)\s*", "", summary, flags=re.I)
    return title or None, summary[:SUMMARY_MAX] or None


def article_text(item: dict) -> str:
    """Texte de l article lu sur son site ; a defaut, l extrait du flux."""
    try:
        convert.check_url(item["url"])
        content, ctype, charset = convert._download(item["url"])
        if ctype in ("text/html", "application/xhtml+xml", ""):
            _title, markdown = convert.html_to_markdown(convert._decode(content, charset), item["url"])
            if len(markdown) > len(item.get("excerpt") or ""):
                return markdown[:TEXT_MAX]
    except Exception as exc:  # site fermé, page vide : l extrait du flux suffit
        log.info("actu : article non lu (%s) : %s", item["url"], exc)
    return (item.get("excerpt") or item["title"])[:TEXT_MAX]


def summarize(item: dict, model: dict, interests: str = "",
              seen: list[str] | None = None) -> tuple[str | None, str | None, str | None]:
    """(verdict, titre en francais, resume) : un verdict seul quand l article est ecarte."""
    answer = sessions.ask_llm(build_prompt(item, article_text(item), interests, seen), system=SYSTEM,
                              max_tokens=1200, label="actualités", target=model)
    verdict = verdict_of(answer)
    if verdict:
        return verdict, None, None
    return (None, *parse_answer(answer))


# ---------------------------------------------------------------- releve
def run_once() -> dict:
    """Un releve complet ; rend le compte rendu (ajouts, resumes, erreurs par flux)."""
    conf = settings()
    report = {"added": 0, "summarized": 0, "filtered": 0, "removed": 0, "errors": {}}
    if not conf["enabled"]:
        return report
    with _LOCK:
        _STATE["running"] = True
    try:
        report["removed"] = purge()
        now = datetime.now(timezone.utc)
        for feed in conf["feeds"]:
            try:
                source, entries = fetch_feed(feed)
                report["added"] += add_items(feed, source or feed, entries, now)
            except Exception as exc:
                report["errors"][feed] = str(exc)[:200]
                log.warning("actu : flux %s : %s", feed, exc)
        model = target(conf)
        for item in pending():
            if settings() != conf:
                break  # reglages changes : le prochain releve reprend avec les nouveaux
            try:
                verdict, title_fr, summary = summarize(item, model, conf["interests"], seen_titles())
            except Exception as exc:
                log.warning("actu : resume de %s : %s", item["url"], exc)
                verdict, title_fr, summary = None, None, None
            set_summary(item["id"], title_fr, summary, verdict)
            report["summarized"] += 1 if summary else 0
            report["filtered"] += 1 if verdict else 0
    finally:
        with _LOCK:
            _STATE["running"] = False
        try:
            record_run(datetime.now(timezone.utc), report["errors"])
        except Exception:
            log.exception("actu : releve non enregistre")
    return report


def state() -> dict:
    with _LOCK:
        running = _STATE["running"]
    try:
        when, errors = last_run()
    except Exception:  # table pas encore creee
        when, errors = None, {}
    return {"last_run": when.isoformat() if when else None, "running": running, "errors": errors}


def wake() -> None:
    _WAKE.set()


def run_forever(stop: threading.Event) -> None:
    try:
        init_schema()
    except Exception:
        log.exception("actu : table impossible a creer")
        return
    last_conf = settings()
    while not stop.is_set():
        conf = settings()
        try:
            done, _errors = last_run()
        except Exception:
            done = None
        now = datetime.now().astimezone()
        # Midi ou minuit passe depuis le dernier releve (box eteinte a l heure dite comprise).
        due = done is None or done < slot(now) or conf != last_conf or _WAKE.is_set()
        if conf["enabled"] and conf["feeds"] and due:
            _WAKE.clear()
            last_conf = conf
            try:
                report = run_once()
                log.info("actu : %d ajout(s), %d resume(s), %d ecarte(s), %d retrait(s)",
                         report["added"], report["summarized"], report["filtered"], report["removed"])
            except Exception:
                log.exception("actu : releve interrompu")
        elif not conf["enabled"]:
            last_conf = conf
        stop.wait(TICK)


def start() -> tuple[threading.Event, threading.Thread]:
    stop = threading.Event()
    thread = threading.Thread(target=run_forever, args=(stop,), name="actu", daemon=True)
    thread.start()
    return stop, thread


# ---------------------------------------------------------------- routes
def _local_only(request: Request) -> None:
    refus = host_refusal(request.headers.get("host"), request.headers.get("origin"),
                         config.get("BRAIN_HOST"))
    if refus is not None:
        raise HTTPException(403, refus)


def _public(row: dict) -> dict:
    return {
        "id": str(row["id"]),
        "url": row["url"],
        "source": row["source"],
        "title": row["title_fr"] or row["title"],
        "original_title": row["title"],
        "summary": row["summary"] or "",
        "excerpt": row["excerpt"] if not row["summary"] else "",
        "waiting": row["summary"] is None and row["attempts"] < MAX_ATTEMPTS,
        "published_at": row["published_at"].isoformat(),
        "kept": row["kept_doc"] is not None,
    }


@router.get("/actu")
def get_actu() -> dict:
    """Les actualites des 7 derniers jours, des sources reglees, les plus recentes d abord."""
    conf = settings()
    rows: list[dict] = []
    skipped = 0
    if conf["enabled"] and conf["feeds"]:
        try:
            rows = items(conf["feeds"])
            skipped = filtered(conf["feeds"])
        except Exception:  # table pas encore creee : premier demarrage
            rows = []
    return {"enabled": conf["enabled"], "feeds": len(conf["feeds"]), "keep_days": KEEP_DAYS,
            "filtered": skipped,
            **state(), "items": [_public(r) for r in rows]}


@router.post("/actu/refresh", status_code=202)
def refresh(request: Request) -> dict:
    _local_only(request)
    if not settings()["enabled"]:
        raise HTTPException(409, "les actualités sont éteintes (Réglages de la box, Modèles)")
    wake()
    return {"queued": True}


@router.post("/actu/resolve")
def resolve_route(payload: dict = Body(...)) -> dict:
    """Trouve et verifie le flux d un site ou d un flux ; pas de _local_only : appele par l admin."""
    url = payload.get("url")
    if not isinstance(url, str) or not url.strip():
        raise HTTPException(400, "url manquante")
    try:
        return resolve(url)
    except ActuError as exc:
        raise HTTPException(400, str(exc))


@router.post("/actu/{item_id}/dismiss")
def dismiss_item(item_id: str, request: Request) -> dict:
    _local_only(request)
    if not dismiss(item_id):
        raise HTTPException(404, "article inconnu (plus de 7 jours ?)")
    return {"dismissed": True}


@router.post("/actu/{item_id}/keep")
async def keep(item_id: str, request: Request) -> dict:
    """Envoie l article dans la memoire, comme une page web deposee a la main."""
    _local_only(request)
    row = await run_in_threadpool(get_item, item_id)
    if row is None:
        raise HTTPException(404, "article inconnu (plus de 7 jours ?)")
    accepted = await intake.from_url(row["url"], row["title_fr"] or row["title"], config.DEFAULT_SPACE)
    await run_in_threadpool(mark_kept, row["id"], accepted["id"])
    return {"kept": True, "document": accepted}


# ---------------------------------------------------------------- outils MCP
TOOLS = [
    {"name": "news_sources",
     "description": ("Lecture seule. Liste les sites dont la box suit les actualités : adresse de chaque flux, "
                     "erreur éventuelle au dernier relevé, centres d'intérêt du lecteur. À appeler avant news_add."),
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "news_add",
     "description": ("Ajoute un site aux actualités suivies par la box, quand l'utilisateur le demande. Donner "
                     "l'adresse du site ou celle de son flux RSS ou Atom : la box trouve le flux et le vérifie. "
                     "Chaque source fait lire au modèle jusqu'à 20 articles par relevé, facturés avec un "
                     "fournisseur payant. N'en retire aucune : le retrait se fait dans les Réglages de la box."),
     "inputSchema": {"type": "object",
                     "properties": {"url": {"type": "string",
                                            "description": "Adresse du site ou du flux, par exemple https://exemple.fr."}},
                     "required": ["url"], "additionalProperties": False}},
]


def enabled() -> bool:
    return settings()["enabled"]


def instructions() -> str:
    """Consigne ajoutee au serveur MCP quand la rubrique est allumee ; sinon rien."""
    if not enabled():
        return ""
    return ("Actualités suivies par la box : news_sources liste les sources, news_add en ajoute une "
            "quand l'utilisateur le demande.")


def tool_sources() -> str:
    """Texte de news_sources : sources suivies, erreurs du dernier releve, centres d interet."""
    conf = settings()
    current = state()
    head = f"Actualités allumées : {len(conf['feeds'])} source(s) suivie(s), {MAX_FEEDS} au plus."
    if current["last_run"]:
        head += f" Dernier relevé : {current['last_run']}."
    lines = [head]
    if not conf["feeds"]:
        lines.append("Aucune source pour l'instant.")
    for feed in conf["feeds"]:
        line = f"- {feed}"
        if feed in current["errors"]:
            line += f" (erreur au dernier relevé : {current['errors'][feed]})"
        lines.append(line)
    if conf["interests"]:
        lines.append(f"Centres d'intérêt : {conf['interests']}")
    return "\n".join(lines)


def _admin_detail(exc: urllib.error.HTTPError) -> str:
    """Message detail du corps d une erreur de l admin, ou chaine vide."""
    try:
        data = json.loads(exc.read().decode("utf-8"))
    except (OSError, ValueError):
        return ""
    detail = data.get("detail") if isinstance(data, dict) else None
    return detail if isinstance(detail, str) else ""


def _admin_post(path: str, body: dict) -> dict:
    """POST JSON vers le service admin ; rend sa reponse. Tout echec devient une ActuError."""
    headers = {"Content-Type": "application/json"}
    token = config.admin_token()
    if token is not None:
        headers["X-Admin-Token"] = token
    request = urllib.request.Request(ADMIN_URL + path, data=json.dumps(body).encode("utf-8"),
                                     headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=ADMIN_TIMEOUT) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        detail = _admin_detail(exc)
        raise ActuError(detail or f"Les réglages de la box ont refusé la source (HTTP {exc.code}).") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ActuError("Les réglages de la box ne répondent pas : la source n'est pas ajoutée.") from None
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise ActuError("Les réglages de la box ont répondu sans rien de lisible.")
    return data


def tool_add(url: str) -> str:
    """Ajoute un site ou un flux aux sources suivies, via le service admin."""
    reply = _admin_post("/api/actu/feeds", {"url": url})
    feed = str(reply.get("feed") or url)
    title = str(reply.get("title") or feed)
    if reply.get("added"):
        return (f"Source ajoutée : « {title} » ({feed}). {reply.get('feeds', 0)} source(s) suivie(s). "
                "Ses articles du jour arrivent au prochain relevé, dans la minute.")
    return f"Déjà suivie : « {title} » ({feed})."
