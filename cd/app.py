"""Lecteur de CD : sommaire, lecture, éjection.

Deux sorties du son. Le navigateur : chaque piste part en WAV (en-tête + PCM
brut) vers la balise audio, avec les requêtes Range. La box : le serveur joue
le disque sur sa carte son (module player), la page n'est qu'une télécommande.
"""
import asyncio
import math
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

import disc
import player

STATIC_DIR = Path(__file__).resolve().parent / "static"
CHUNK = 65536

app = FastAPI(title="Lecteur de CD")

# État du module : un seul lecteur à la fois sur le disque.
_toc: dict | None = None      # dernier sommaire lu
_reader = None                # processus cdparanoia en cours (sortie navigateur)
_lock = asyncio.Lock()        # protège l'arrêt puis le lancement d'un lecteur
_player = player.Player()     # sortie box : le disque joue sur la carte son

if STATIC_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


async def spawn_reader(args: list[str]):
    """Lance cdparanoia et rend le processus. Couture remplacée par les tests."""
    return await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )


async def stop_reader() -> None:
    """Arrête le lecteur en cours, s'il tourne encore."""
    global _reader
    proc = _reader
    _reader = None
    if proc is not None and proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        await proc.wait()


def _reader_running() -> bool:
    return _reader is not None and _reader.returncode is None


def _public(toc: dict) -> dict:
    """Ce que voit le navigateur : le numéro et la durée de chaque piste."""
    return {
        "present": toc["present"],
        "id": toc["id"],
        "seconds": toc["seconds"],
        "tracks": [{"number": t["number"], "seconds": t["seconds"]}
                   for t in toc["tracks"]],
    }


async def _stream(number: int, p: dict):
    """Envoie l'en-tête puis le son lu sur le disque, en jetant le superflu."""
    global _reader
    proc = None
    try:
        if p["head"]:
            yield p["head"]
        if p["first"] is not None:
            async with _lock:
                await _player.stop()
                await stop_reader()
                proc = await spawn_reader(disc.reader_args(number, p["first"], p["last"]))
                _reader = proc
            skip, left = p["skip"], p["take"]
            while left > 0:
                chunk = await proc.stdout.read(CHUNK)
                if not chunk:
                    break
                if skip:
                    cut = min(skip, len(chunk))
                    chunk = chunk[cut:]
                    skip -= cut
                    if not chunk:
                        continue
                chunk = chunk[:left]
                left -= len(chunk)
                yield chunk
    finally:
        # Exécuté aussi quand le navigateur coupe la connexion.
        # Rien d'utile après un await : la tâche peut déjà être annulée.
        if proc is not None:
            if _reader is proc:
                _reader = None
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()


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
    busy = _reader_running() or _player.state != "stopped"
    if _toc is None or not busy:
        _toc = await asyncio.to_thread(disc.toc)
    return _public(_toc)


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
        _stream(number, disc.plan(track, start, end)),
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
        await stop_reader()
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
        await stop_reader()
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
        await stop_reader()
    try:
        await asyncio.to_thread(disc.eject)
    except disc.DiscError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    _toc = None
    return {"ejected": True}


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html")
