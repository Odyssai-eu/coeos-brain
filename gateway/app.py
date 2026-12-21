"""API FastAPI de la gateway coeos-brain : porte d'entree unique du second brain.

POST /inbox accepte un fichier, une URL ou un texte, l'enregistre dans Postgres
(catalogue et file de travaux) puis rend la main. Le worker convertit ensuite
l'entree en note Markdown et l'envoie a LightRAG. POST /mcp sert les memes
portes aux harness, en outils MCP (mcp_http.py).
"""
from __future__ import annotations

import asyncio
import logging
import secrets
import uuid
from contextlib import asynccontextmanager
from datetime import datetime

import actu
import codegraph
import config
import db
import clip
import home
import intake
import mcp_http
import memory
import sessions
import vaultsync
import wiki
import wikisite
import worker
from hostcheck import host_refusal
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
# request.form() rend des UploadFile de starlette ; celui de fastapi en est une
# sous-classe, un isinstance contre lui ne reconnaitrait aucun fichier recu.
from starlette.datastructures import UploadFile

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("gateway")

STATUSES = ("queued", "processing", "done", "failed", "deleting")
DB_ESSAIS = 30
DB_ATTENTE = 2
# Chemins servis sans jeton : pages statiques, sans secret (/clip a son propre jeton).
# /cd renvoie vers le lecteur de CD : un lien suivi ne porte pas d en-tete.
PUBLIC_PATHS = ("/", "/health", "/clip", "/cd", "/wiki")
# Recherche et lecture depuis la page de la box (memes fonctions que Claude).
SEARCH_MAX_CHARS = 500
SEARCH_LIMIT = 8


# ---------------------------------------------------------------- utilitaires
def _local_only(request: Request) -> None:
    """Refuse (403) une ecriture adressee a un nom etranger a la box (DNS rebinding)
    ou envoyee par une page web d une autre origine. Sans cela, en mode ouvert, un
    site quelconque ouvert sur un poste du reseau pourrait ecrire dans la memoire."""
    refus = host_refusal(request.headers.get("host"), request.headers.get("origin"),
                         config.get("BRAIN_HOST"))
    if refus is not None:
        raise HTTPException(403, refus)


def _statuts(valeur: str | None) -> list[str] | None:
    """Statuts demandes, separes par des virgules ; None si aucun (pas de filtre)."""
    if valeur is None:
        return None
    statuts: list[str] = []
    for brut in valeur.split(","):
        nom = brut.strip()
        if not nom or nom in statuts:
            continue
        if nom not in STATUSES:
            raise HTTPException(400, f"statut inconnu : {nom}")
        statuts.append(nom)
    return statuts or None

def _text_field(value: object) -> str | None:
    """Champ texte nettoye, ou None si absent, vide, ou pas une chaine (fichier)."""
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _serialize(row: dict) -> dict:
    """Ligne de base en JSON : pas de space_id, uuid et dates en chaines."""
    out: dict = {}
    for cle, valeur in row.items():
        if cle == "space_id":
            continue
        if isinstance(valeur, uuid.UUID):
            valeur = str(valeur)
        elif isinstance(valeur, datetime):
            valeur = valeur.isoformat()
        elif cle == "meta" and isinstance(valeur, dict) and "context" in valeur:
            # Session en attente de resume : la conversation ne sort pas par l API.
            valeur = {k: v for k, v in valeur.items() if k != "context"}
        out[cle] = valeur
    return out


# ---------------------------------------------------------------- application
@asynccontextmanager
async def lifespan(_app: FastAPI):
    dernier: Exception | None = None
    for essai in range(1, DB_ESSAIS + 1):
        try:
            await run_in_threadpool(db.init_schema)
            break
        except Exception as exc:
            dernier = exc
            log.warning("base indisponible (essai %d/%d) : %s",
                        essai, DB_ESSAIS, exc)
            if essai < DB_ESSAIS:
                await asyncio.sleep(DB_ATTENTE)
    else:
        raise RuntimeError("base indisponible apres %d essais" % DB_ESSAIS) from dernier

    await run_in_threadpool(db.requeue_stale, 30)
    stop, _threads = worker.start(config.WORKERS)
    # Tout ce que la box ecrit dans le vault part sur sa forge (vaultsync.py).
    sync_stop, _sync = vaultsync.start()
    # Actualites : releve horaire des flux regles dans l administration (actu.py).
    actu_stop, _actu = actu.start()
    # Graphes de code des depots de la forge, reconstruits en arriere-plan (codegraph.py).
    graph_stop, _graph = codegraph.start()
    log.info("gateway prete, %d worker(s)", config.WORKERS)
    try:
        yield
    finally:
        stop.set()
        sync_stop.set()
        actu_stop.set()
        graph_stop.set()


app = FastAPI(title="brain-gateway", docs_url=None, redoc_url=None,
              lifespan=lifespan)
app.include_router(mcp_http.router)
app.include_router(clip.router)
app.include_router(sessions.router)
app.include_router(home.router)
app.include_router(wikisite.router)
app.include_router(actu.router)
app.include_router(codegraph.router)


@app.middleware("http")
async def auth(request: Request, call_next):
    # /clip (bouton du navigateur) s authentifie par son propre jeton : une
    # fenetre ouverte par un favori ne peut pas envoyer d en-tete. /install/ sert
    # l installeur du poste et son hook : des scripts publics, sans secret.
    # /wiki/assets/ : les polices et le logo du site du wiki.
    if (request.url.path in PUBLIC_PATHS
            or request.url.path.startswith(("/install/", "/wiki/assets/"))
            or config.open_mode()):
        return await call_next(request)
    attendu = config.admin_token()
    if attendu is None:
        return JSONResponse({"error": "token non initialise"}, status_code=503)
    fourni = request.headers.get("X-Admin-Token", "")
    if not secrets.compare_digest(fourni.encode("utf-8"), attendu.encode("utf-8")):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return await call_next(request)


@app.get("/health")
def health() -> dict:
    ok = db.ping()
    queue: dict[str, int] = {}
    if ok:
        try:
            queue = db.counts()
        except Exception:
            log.exception("lecture des compteurs impossible")
            queue = {}
    return {"ok": True, "db": ok, "queue": queue, "vault": vaultsync.status()}


@app.post("/inbox", status_code=202)
async def inbox_create(request: Request) -> dict:
    _local_only(request)
    if "application/json" in request.headers.get("content-type", "").lower():
        try:
            champs = await request.json()
        except ValueError:
            raise HTTPException(400, "JSON invalide")
        if not isinstance(champs, dict):
            raise HTTPException(400, "corps JSON attendu : un objet")
    else:
        try:
            champs = await request.form()
        except Exception:
            raise HTTPException(400, "formulaire illisible")

    brut_fichier = champs.get("file")
    fichier = (brut_fichier
               if isinstance(brut_fichier, UploadFile) and brut_fichier.filename
               else None)
    brut_url = champs.get("url")
    url = brut_url.strip() if isinstance(brut_url, str) and brut_url.strip() else None
    brut_texte = champs.get("text")
    texte = brut_texte if isinstance(brut_texte, str) and brut_texte.strip() else None

    if sum(x is not None for x in (fichier, url, texte)) != 1:
        raise HTTPException(400, "exactement une entree parmi file, url, text")

    title = _text_field(champs.get("title"))
    space = _text_field(champs.get("space")) or config.DEFAULT_SPACE

    if fichier is not None:
        return await intake.from_file(fichier, title, space)
    if url is not None:
        return await intake.from_url(url, title, space)
    return await intake.from_text(texte, title, space)


@app.get("/inbox/{doc_id}")
def inbox_get(doc_id: str, request: Request) -> dict:
    _local_only(request)
    row = db.get(doc_id)
    if row is None:
        raise HTTPException(404, "entree inconnue")
    return _serialize(row)


@app.post("/inbox/{doc_id}/retry")
def inbox_retry(doc_id: str, request: Request) -> dict:
    _local_only(request)
    row = db.get(doc_id)
    if row is None:
        raise HTTPException(404, "entree inconnue")
    if row["status"] != "failed":
        raise HTTPException(409, "Seul un document en échec peut être relancé.")
    if not db.retry(doc_id):
        raise HTTPException(409, "Document déjà relancé ou en cours de traitement.")
    return {"id": str(row["id"]), "status": "queued"}


@app.delete("/inbox/{doc_id}", status_code=202)
def inbox_delete(doc_id: str, request: Request) -> dict:
    """Retire un document de la memoire : index, note, original et catalogue.

    La suppression est un etat de la file (deleting) : LightRAG supprime en
    arriere-plan et refuse quand il est occupe, le worker repasse jusqu au bout.
    """
    _local_only(request)
    existante = db.get(doc_id)
    if existante is None:
        raise HTTPException(404, "entree inconnue")
    if existante.get("kind") == "wiki":
        raise HTTPException(409, "Une compilation du wiki ne se retire pas.")
    row = db.mark_deleting(doc_id)
    if row is None:
        raise HTTPException(
            409, "Document en cours de traitement : réessayer dans un instant.")
    return {"id": str(row["id"]), "status": row["status"], "title": row["title"]}


@app.get("/documents")
def documents(request: Request, status: str | None = None, space: str | None = None,
              limit: int = 50, offset: int = 0) -> dict:
    _local_only(request)
    statuts = _statuts(status)
    space = space or None
    limit = min(max(limit, 1), 200)
    offset = max(offset, 0)
    lignes = db.list_documents(status=statuts, space=space, limit=limit,
                               offset=offset)
    return {"items": [_serialize(r) for r in lignes], "counts": db.counts()}


@app.get("/search")
def search(request: Request, q: str = "", limit: int = SEARCH_LIMIT) -> dict:
    """Cherche dans la memoire (wiki, journal, documents) : lecture seule."""
    _local_only(request)
    question = q.strip()
    if not question:
        raise HTTPException(400, "Question vide.")
    if len(question) > SEARCH_MAX_CHARS:
        raise HTTPException(400, "Question trop longue.")
    borne = min(max(limit, 1), memory.MAX_SEARCH_LIMIT)
    return {"query": question, **memory.find(question, borne)}


@app.get("/note")
def note(request: Request, path: str = "") -> dict:
    """Lit une note du vault, frontmatter compris, avec sa version.

    La lecture ne modifie rien. La correction d une fiche du wiki passe par PUT
    et son retrait par DELETE, sur ce meme chemin.
    """
    _local_only(request)
    chemin = path.strip()
    if not chemin:
        raise HTTPException(400, "Chemin vide.")
    try:
        return memory.open_note(chemin, memory.MAX_PAGE_CHARS)
    except memory.ToolError:
        raise HTTPException(404, "Note introuvable.") from None


def _wiki_http(exc: wiki.WikiError) -> HTTPException:
    """Statut HTTP d une erreur du wiki : 404 introuvable, 400 refuse, 409 occupe ou change."""
    if isinstance(exc, wiki.WikiMissing):
        return HTTPException(404, str(exc))
    if isinstance(exc, wiki.WikiRefused):
        return HTTPException(400, str(exc))
    return HTTPException(409, str(exc))


@app.put("/note")
async def note_correct(request: Request) -> dict:
    """Corrige le texte d une fiche du wiki (sous son frontmatter)."""
    _local_only(request)
    try:
        champs = await request.json()
    except ValueError:
        champs = None
    if not isinstance(champs, dict) or not all(
            isinstance(champs.get(cle), str) for cle in ("path", "text", "version")):
        raise HTTPException(400, "Requête invalide.")
    try:
        return await run_in_threadpool(
            wiki.correct, champs["path"], champs["text"], champs["version"])
    except wiki.WikiError as exc:
        raise _wiki_http(exc) from None


@app.delete("/note")
def note_remove(request: Request, path: str = "") -> dict:
    """Retire une fiche du wiki : le fichier et sa ligne dans l index."""
    _local_only(request)
    chemin = path.strip()
    if not chemin:
        raise HTTPException(400, "Chemin vide.")
    try:
        return wiki.remove(chemin)
    except wiki.WikiError as exc:
        raise _wiki_http(exc) from None
