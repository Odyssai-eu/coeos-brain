"""Lecteur de CD audio : sommaire, lecture secteur par secteur, éjection.

Rien n'est encodé : chaque piste part en WAV (en-tête + PCM brut) vers la
balise audio du navigateur, avec les requêtes Range.
"""
import asyncio
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

import disc

STATIC_DIR = Path(__file__).resolve().parent / "static"
CHUNK = 65536

app = FastAPI(title="Lecteur de CD")

# État du module : un seul lecteur à la fois sur le disque.
_toc: dict | None = None      # dernier sommaire lu
_reader = None                # processus cdparanoia en cours
_lock = asyncio.Lock()        # protège l'arrêt puis le lancement d'un lecteur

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


@app.get("/api/ping")
async def ping():
    return {"ok": True}


@app.get("/api/disc")
async def get_disc():
    global _toc
    if _toc is None or not _reader_running():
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


@app.post("/api/eject")
async def eject():
    global _toc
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
