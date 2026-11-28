"""API FastAPI de la gateway coeos-brain : porte d'entree unique du second brain.

POST /inbox accepte un fichier, une URL ou un texte, l'enregistre dans Postgres
(catalogue et file de travaux) puis rend la main. Le worker convertit ensuite
l'entree en note Markdown et l'envoie a LightRAG.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import secrets
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

import config
import convert
import db
import worker
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
# request.form() rend des UploadFile de starlette ; celui de fastapi en est une
# sous-classe, un isinstance contre lui ne reconnaitrait aucun fichier recu.
from starlette.datastructures import UploadFile

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("gateway")

CHUNK = 1024 * 1024
STATUSES = ("queued", "processing", "done", "failed")
DB_ESSAIS = 30
DB_ATTENTE = 2


# ---------------------------------------------------------------- utilitaires
def _now() -> datetime:
    return datetime.now(timezone.utc)


def _tmp_path() -> Path:
    """Chemin d'un fichier temporaire dans le vault (meme volume que la destination)."""
    dossier = config.VAULT_DIR / "originals" / ".tmp"
    dossier.mkdir(parents=True, exist_ok=True)
    return dossier / f"{uuid.uuid4().hex}.part"


def _text_field(value: object) -> str | None:
    """Champ texte nettoye, ou None si absent, vide, ou pas une chaine (fichier)."""
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _accepted(row: dict, created: bool) -> dict:
    return {
        "id": str(row["id"]),
        "status": row["status"],
        "duplicate": not created,
        "title": row["title"],
        "origin": row["origin"],
        "space": row["space"],
    }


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
        out[cle] = valeur
    return out


def _move_into_vault(tmp: Path, rel: str) -> None:
    dest = config.VAULT_DIR / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    os.replace(tmp, dest)


def _write_atomic(dest: Path, data: bytes) -> None:
    tmp = _tmp_path()
    try:
        tmp.write_bytes(data)
        dest.parent.mkdir(parents=True, exist_ok=True)
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


async def _stream_to_tmp(upload: UploadFile) -> tuple[Path, str, int]:
    """Ecrit le fichier recu par blocs ; rend (temporaire, sha256, taille).

    Le contenu n'est jamais charge entier en memoire. Depassement de
    MAX_UPLOAD_BYTES : 413 et temporaire supprime.
    """
    tmp = _tmp_path()
    empreinte = hashlib.sha256()
    taille = 0
    try:
        with tmp.open("wb") as fh:
            while True:
                bloc = await upload.read(CHUNK)
                if not bloc:
                    break
                taille += len(bloc)
                if taille > config.MAX_UPLOAD_BYTES:
                    raise HTTPException(413, "fichier trop volumineux")
                empreinte.update(bloc)
                fh.write(bloc)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return tmp, empreinte.hexdigest(), taille


async def _enqueue_stored(space: str, kind: str, origin: str, title: str,
                          sha: str, rel: str) -> dict:
    """Inscrit l'entree en base ; le fichier deja place dans le vault est repris
    si la base refuse l'entree ou si elle existe deja sous un autre chemin."""
    dest = config.VAULT_DIR / rel
    try:
        row, created = await run_in_threadpool(
            db.enqueue, space, kind, origin, title, sha, rel)
    except KeyError:
        dest.unlink(missing_ok=True)
        raise HTTPException(404, f"espace inconnu : {space}")
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    if not created and row.get("original_path") != rel:
        dest.unlink(missing_ok=True)
    return _accepted(row, created)


# ---------------------------------------------------------------- entrees
async def _from_file(upload: UploadFile, title: str | None, space: str) -> dict:
    nom = Path(upload.filename or "").name
    if not nom or Path(nom).suffix.lower() not in config.ALLOWED_SUFFIXES:
        raise HTTPException(415, "type de fichier non pris en charge")
    tmp, sha, taille = await _stream_to_tmp(upload)
    if taille == 0:
        tmp.unlink(missing_ok=True)
        raise HTTPException(400, "fichier vide")
    try:
        existant = await run_in_threadpool(db.find, space, sha)
        if existant is not None:
            tmp.unlink(missing_ok=True)
            return _accepted(existant, False)
        rel = worker.original_relpath(space, nom, sha, _now())
        await run_in_threadpool(_move_into_vault, tmp, rel)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return await _enqueue_stored(space, "file", nom, title or Path(nom).stem,
                                 sha, rel)


async def _from_url(url: str, title: str | None, space: str) -> dict:
    try:
        convert.check_url(url)
    except convert.ConversionError as exc:
        raise HTTPException(400, str(exc))
    sha = hashlib.sha256(("url:" + url).encode("utf-8")).hexdigest()
    try:
        row, created = await run_in_threadpool(
            db.enqueue, space, "url", url, title or url, sha)
    except KeyError:
        raise HTTPException(404, f"espace inconnu : {space}")
    return _accepted(row, created)


async def _from_text(texte: str, title: str | None, space: str) -> dict:
    libelle = title or "note"
    sha = hashlib.sha256(texte.encode("utf-8")).hexdigest()
    existant = await run_in_threadpool(db.find, space, sha)
    if existant is not None:
        return _accepted(existant, False)
    rel = worker.original_relpath(space, worker.slugify(libelle) + ".md",
                                  sha, _now())
    await run_in_threadpool(_write_atomic, config.VAULT_DIR / rel,
                            texte.encode("utf-8"))
    return await _enqueue_stored(space, "text", libelle, libelle, sha, rel)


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
    log.info("gateway prete, %d worker(s)", config.WORKERS)
    try:
        yield
    finally:
        stop.set()


app = FastAPI(title="brain-gateway", docs_url=None, redoc_url=None,
              lifespan=lifespan)


@app.middleware("http")
async def auth(request: Request, call_next):
    if request.url.path == "/health" or config.open_mode():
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
    return {"ok": True, "db": ok, "queue": queue}


@app.post("/inbox", status_code=202)
async def inbox_create(request: Request) -> dict:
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
        return await _from_file(fichier, title, space)
    if url is not None:
        return await _from_url(url, title, space)
    return await _from_text(texte, title, space)


@app.get("/inbox/{doc_id}")
def inbox_get(doc_id: str) -> dict:
    row = db.get(doc_id)
    if row is None:
        raise HTTPException(404, "entree inconnue")
    return _serialize(row)


@app.post("/inbox/{doc_id}/retry")
def inbox_retry(doc_id: str) -> dict:
    row = db.get(doc_id)
    if row is None:
        raise HTTPException(404, "entree inconnue")
    if row["status"] != "failed":
        raise HTTPException(409, "seule une entree en echec peut etre relancee")
    if not db.retry(doc_id):
        raise HTTPException(409, "entree deja relancee ou en cours de traitement")
    return {"id": str(row["id"]), "status": "queued"}


@app.get("/documents")
def documents(status: str | None = None, space: str | None = None,
              limit: int = 50, offset: int = 0) -> dict:
    status = status or None
    space = space or None
    if status is not None and status not in STATUSES:
        raise HTTPException(400, f"statut inconnu : {status}")
    limit = min(max(limit, 1), 200)
    offset = max(offset, 0)
    lignes = db.list_documents(status=status, space=space, limit=limit,
                               offset=offset)
    return {"items": [_serialize(r) for r in lignes], "counts": db.counts()}
