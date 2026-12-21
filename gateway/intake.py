"""Entree d'un document dans la file : la meme pour POST /inbox et pour l'outil MCP.

Un fichier, une URL ou un texte est range dans le vault (original), inscrit dans
Postgres (catalogue et file de travaux), puis la main est rendue : le worker
convertit et indexe ensuite. Les refus sont des HTTPException (code, message court).
"""
from __future__ import annotations

import hashlib
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

import config
import convert
import db
import worker
import youtube
from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool
# request.form() rend des UploadFile de starlette ; celui de fastapi en est une
# sous-classe, un isinstance contre lui ne reconnaitrait aucun fichier recu.
from starlette.datastructures import UploadFile

CHUNK = 1024 * 1024


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _tmp_path() -> Path:
    """Chemin d'un fichier temporaire dans le vault (meme volume que la destination)."""
    dossier = config.VAULT_DIR / "originals" / ".tmp"
    dossier.mkdir(parents=True, exist_ok=True)
    return dossier / f"{uuid.uuid4().hex}.part"


def _accepted(row: dict, created: bool) -> dict:
    return {
        "id": str(row["id"]),
        "status": row["status"],
        "duplicate": not created,
        "title": row["title"],
        "origin": row["origin"],
        "space": row["space"],
    }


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


async def from_file(upload: UploadFile, title: str | None, space: str) -> dict:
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


async def from_url(url: str, title: str | None, space: str) -> dict:
    try:
        convert.check_url(url)
    except convert.ConversionError as exc:
        raise HTTPException(400, str(exc))
    video = youtube.video_id(url)
    if video:
        # Une video n a qu une adresse en memoire, quelle que soit la forme recue
        # (youtu.be, shorts, parametres de suivi) : la cle de doublon en depend.
        url = youtube.watch_url(video)
    sha = hashlib.sha256(("url:" + url).encode("utf-8")).hexdigest()
    try:
        row, created = await run_in_threadpool(
            db.enqueue, space, "url", url, title or url, sha)
    except KeyError:
        raise HTTPException(404, f"espace inconnu : {space}")
    return _accepted(row, created)


async def from_text(texte: str, title: str | None, space: str) -> dict:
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


async def from_page(url: str, html: str, title: str | None, space: str) -> dict:
    """Page captee dans le navigateur : son HTML est archive tel quel, rien n est
    retelecharge (la box ne verrait pas une page derriere une connexion).

    Meme cle de doublon que from_url : une adresse deja memorisee n est pas reprise.
    """
    sha = hashlib.sha256(("url:" + url).encode("utf-8")).hexdigest()
    existant = await run_in_threadpool(db.find, space, sha)
    if existant is not None:
        return _accepted(existant, False)
    rel = worker.original_relpath(space, "page.html", sha, _now())
    await run_in_threadpool(_write_atomic, config.VAULT_DIR / rel,
                            html.encode("utf-8"))
    return await _enqueue_stored(space, "url", url, title or url, sha, rel)


async def from_session(context: str, meta: dict, space: str) -> dict:
    """Fin de conversation envoyee par un hook : inscrite en file pour etre resumee
    dans le journal. Le texte voyage dans `meta` (il quitte la base une fois resume) :
    ce n est pas un document, rien n est range dans le vault a ce stade.

    Cle de doublon : le texte lui-meme. Deux hooks qui envoient la meme fin de
    conversation (compaction puis fermeture sans nouvel echange) ne font qu une entree.
    """
    sha = hashlib.sha256(("session:" + context).encode("utf-8")).hexdigest()
    projet = str(meta.get("project") or "session")
    origine = str(meta.get("session_id") or "unknown")
    try:
        row, created = await run_in_threadpool(
            db.enqueue, space, "session", origine, f"Session {projet}", sha, None, meta)
    except KeyError:
        raise HTTPException(404, f"espace inconnu : {space}")
    return _accepted(row, created)
