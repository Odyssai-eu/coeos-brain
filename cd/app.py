"""Lecteur de CD : sommaire, lecture, éjection.

Deux sorties du son. Le navigateur : chaque piste part en WAV (en-tête + PCM
brut) vers la balise audio, avec les requêtes Range. Le disque se lit comme un
fichier, secteur par secteur : plusieurs plages se servent en même temps (Safari
demande le fichier entier et sa fin à la fois). La box : le serveur joue le
disque sur sa carte son (module player), la page n'est qu'une télécommande.
Les titres et la pochette viennent de MusicBrainz (module meta), une fois par
disque ; sans internet, les pistes restent numérotées.
"""
import asyncio
import logging
import math
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

import disc
import meta
import player

STATIC_DIR = Path(__file__).resolve().parent / "static"
BATCH = disc.MAX_FRAMES       # secteurs par lecture : une seconde de son

app = FastAPI(title="Lecteur de CD")
log = logging.getLogger("uvicorn.error")

# État du module. Le disque va au navigateur ou à la box, jamais aux deux.
_toc: dict | None = None      # dernier sommaire lu
_lock = asyncio.Lock()        # protège le passage du disque d'une sortie à l'autre
_disc_lock = asyncio.Lock()   # une lecture de secteurs à la fois, chacun son tour
_epoch = 0                    # avance quand le disque part à la box ou sort du lecteur
_streams = 0                  # envois de piste en cours vers des navigateurs
_player = player.Player()     # sortie box : le disque joue sur la carte son
_info: dict | None = None     # titres du dernier disque cherché, avec son "id"
_cover: dict | None = None    # pochette du dernier disque : {"id", "data"}
_meta_lock = asyncio.Lock()   # une recherche à la fois : deux pages n'interrogent pas deux fois

if STATIC_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


async def read_sectors(lba: int, count: int) -> bytes:
    """Lit des secteurs du disque sans bloquer le serveur. Couture pour les tests."""
    return await asyncio.to_thread(disc.read_sectors, lba, count)


async def lookup(tracks: list[dict]) -> dict:
    """Cherche le disque sur MusicBrainz sans bloquer le serveur. Couture pour les tests."""
    return await asyncio.to_thread(meta.lookup, tracks)


async def fetch_cover(mbid: str) -> bytes | None:
    """Télécharge la pochette sans bloquer le serveur. Couture pour les tests."""
    return await asyncio.to_thread(meta.cover, mbid)


def release_disc() -> None:
    """Le disque quitte le navigateur : les envois de piste en cours s'arrêtent."""
    global _epoch
    _epoch += 1


def _public(toc: dict) -> dict:
    """Ce que voit le navigateur : le numéro et la durée de chaque piste."""
    return {
        "present": toc["present"],
        "id": toc["id"],
        "seconds": toc["seconds"],
        "tracks": [{"number": t["number"], "seconds": t["seconds"]}
                   for t in toc["tracks"]],
    }


async def _stream(track: dict, p: dict):
    """Envoie l'en-tête puis le son lu sur le disque, en jetant le superflu."""
    global _streams
    if p["head"]:
        yield p["head"]
    if p["first"] is None:
        return
    async with _lock:
        await _player.stop()
        epoch = _epoch
    _streams += 1
    try:
        lba = track["begin"] + p["first"]
        last = track["begin"] + p["last"]
        skip, left = p["skip"], p["take"]
        while left > 0 and lba <= last:
            count = min(BATCH, last - lba + 1)
            async with _disc_lock:
                if epoch != _epoch:
                    return
                try:
                    data = await read_sectors(lba, count)
                except disc.DiscError:
                    return
            lba += count
            chunk = data[skip:skip + left]
            skip = 0
            left -= len(chunk)
            if chunk:
                yield chunk
    finally:
        # Exécuté aussi quand le navigateur coupe la connexion.
        _streams -= 1


def box_output_available() -> bool:
    """Vrai si la box a une carte son. Les tests la remplacent."""
    return Path("/dev/snd").exists()


def _pistes() -> list[dict]:
    """Pistes du sommaire en mémoire, ou une liste vide s'il n'y a pas de disque."""
    if _toc is None or not _toc["present"]:
        return []
    return _toc["tracks"]


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


async def _json(request: Request) -> dict:
    """Corps JSON en dictionnaire ; corps absent ou illisible : dictionnaire vide."""
    try:
        body = await request.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


async def _player_state() -> dict:
    """État de la sortie box, complété par le volume (None si illisible)."""
    body = _player.status(_pistes())
    try:
        body["volume"] = await asyncio.to_thread(player.get_volume)
    except player.PlayerError:
        body["volume"] = None
    return body


@app.get("/api/ping")
async def ping():
    return {"ok": True}


@app.get("/api/disc")
async def get_disc():
    global _toc
    # Pas de relecture pendant que la box joue ou est en pause.
    busy = _streams > 0 or _player.state != "stopped"
    if _toc is None or not busy:
        _toc = await asyncio.to_thread(disc.toc)
    return _public(_toc)


def _public_info(disc_id: str, info: dict | None, reason: str = "") -> dict:
    """Ce que la page affiche du disque : album, artiste, année, titres, pochette ou non."""
    info = info or {}
    return {
        "id": disc_id,
        "found": bool(info.get("found")),
        "reason": reason,
        "album": info.get("album", ""),
        "artist": info.get("artist", ""),
        "year": info.get("year", ""),
        "titles": info.get("titles", []),
        "cover": bool(info.get("cover_release")),
    }


@app.get("/api/disc/info")
async def get_disc_info():
    """Titres du disque. Cherchés une fois par disque ; une panne n'est pas retenue."""
    global _toc, _info
    if _toc is None:
        _toc = await asyncio.to_thread(disc.toc)
    toc = _toc
    if not toc["present"]:
        raise HTTPException(status_code=404, detail="Aucun CD audio dans le lecteur.")
    async with _meta_lock:
        if _info is None or _info["id"] != toc["id"]:
            try:
                found = await lookup(toc["tracks"])
            except meta.MetaError as exc:
                log.warning("titres du disque %s introuvables pour l'instant : %s", toc["id"], exc)
                return _public_info(toc["id"], None, "offline")
            _info = {**found, "id": toc["id"]}
        info = _info
    return _public_info(toc["id"], info, "" if info["found"] else "unknown")


@app.get("/api/cover/{disc_id}")
async def get_cover(disc_id: str):
    """Pochette du disque, téléchargée à la première demande puis gardée."""
    global _cover
    info = _info
    if info is None or info["id"] != disc_id or not info.get("cover_release"):
        raise HTTPException(status_code=404, detail="pas de pochette")
    async with _meta_lock:
        if _cover is None or _cover["id"] != disc_id:
            data = await fetch_cover(info["cover_release"])
            if data is None:
                raise HTTPException(status_code=404, detail="pas de pochette")
            _cover = {"id": disc_id, "data": data}
        data = _cover["data"]
    return Response(content=data, media_type="image/jpeg",
                    headers={"Cache-Control": "private, max-age=86400"})


@app.get("/api/track/{disc_id}/{number}.wav")
async def get_track(disc_id: str, number: int, request: Request):
    global _toc
    if _toc is None:
        _toc = await asyncio.to_thread(disc.toc)
    toc = _toc
    if not toc["present"] or toc["id"] != disc_id:
        raise HTTPException(status_code=404, detail="disque changé")
    track = next((t for t in toc["tracks"] if t["number"] == number), None)
    if track is None:
        raise HTTPException(status_code=404, detail="piste inconnue")

    size = disc.track_size(track)
    header = request.headers.get("range")
    try:
        start, end = disc.parse_range(header, size)
    except disc.RangeError:
        return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})

    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(end - start + 1),
        "Cache-Control": "no-store",
    }
    status = 200
    if disc.is_range(header):
        status = 206
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    return StreamingResponse(
        _stream(track, disc.plan(track, start, end)),
        status_code=status,
        media_type="audio/wav",
        headers=headers,
    )


@app.get("/api/outputs")
async def outputs():
    items = [{"id": "browser", "name": "Cet appareil"}]
    if box_output_available():
        items.append({"id": "box", "name": "La box (haut-parleur ou prise casque)"})
    return {"outputs": items}


@app.get("/api/player")
async def player_status():
    return await _player_state()


@app.post("/api/player/play")
async def player_play(request: Request):
    global _toc
    body = await _json(request)
    number = body.get("track")
    seconds = body.get("seconds", 0.0)
    if not _is_int(number) or not _is_number(seconds):
        raise HTTPException(status_code=400, detail="Corps invalide.")
    if _toc is None or not _toc["present"]:
        _toc = await asyncio.to_thread(disc.toc)
    if not _toc["present"]:
        raise HTTPException(status_code=409, detail="Aucun CD audio dans le lecteur.")
    tracks = _toc["tracks"]
    if not any(t["number"] == number for t in tracks):
        raise HTTPException(status_code=404, detail="piste inconnue")
    async with _lock:
        release_disc()
        try:
            await asyncio.to_thread(player.ensure_audible)
        except player.PlayerError:
            pass
        try:
            await _player.play(tracks, number, float(seconds))
        except player.PlayerError as exc:
            raise HTTPException(status_code=502, detail=str(exc))
    return await _player_state()


@app.post("/api/player/pause")
async def player_pause():
    async with _lock:
        await _player.pause()
    return await _player_state()


@app.post("/api/player/resume")
async def player_resume():
    async with _lock:
        release_disc()
        try:
            await _player.resume(_pistes())
        except player.PlayerError as exc:
            raise HTTPException(status_code=502, detail=str(exc))
    return await _player_state()


@app.post("/api/player/stop")
async def player_stop():
    async with _lock:
        await _player.stop()
    return await _player_state()


@app.post("/api/player/repeat")
async def player_repeat(request: Request):
    body = await _json(request)
    try:
        _player.set_repeat(body.get("mode"))
    except player.PlayerError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return await _player_state()


@app.post("/api/volume")
async def volume_set(request: Request):
    body = await _json(request)
    percent = body.get("percent")
    if not _is_number(percent):
        raise HTTPException(status_code=400, detail="Corps invalide.")
    try:
        volume = await asyncio.to_thread(player.set_volume, percent)
    except player.PlayerError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return {"volume": volume}


@app.post("/api/eject")
async def eject():
    global _toc
    async with _lock:
        await _player.stop()
        release_disc()
    try:
        await asyncio.to_thread(disc.eject)
    except disc.DiscError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    _toc = None
    return {"ejected": True}


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html")
