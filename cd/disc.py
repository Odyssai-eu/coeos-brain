"""Lecture du disque audio : sommaire, plages d'octets, éjection.

Le son n'est jamais encodé : chaque piste est servie comme un WAV dont un
octet correspond à un endroit du disque. Le noyau lit n'importe quel secteur à
la demande (read_sectors), comme dans un fichier : plusieurs plages d'une même
piste se servent en même temps. cdparanoia lit le sommaire, et joue le disque
pour la sortie box (module player).
"""
import ctypes
import fcntl
import hashlib
import os
import re
import struct
import subprocess

DEVICE = "/dev/sr0"
SECTOR = 2352        # octets de son par secteur
HEADER = 44          # octets de l'en-tête WAV

CDROM_LOCKDOOR = 0x5329
CDROMEJECT = 0x5309
CDROM_DRIVE_STATUS = 0x5326
CDS_DISC_OK = 4
CDROMREADAUDIO = 0x530E
CDROM_LBA = 0x01
MAX_FRAMES = 75      # secteurs par appel : le plafond du noyau, une seconde de son

_TRACK_LINE = re.compile(r"^\s*(\d+)\.\s+(\d+)\s+\[[\d:.]+\]\s+(\d+)\s+\[")
_RANGE = re.compile(r"bytes=([0-9]*)-([0-9]*)", re.IGNORECASE)


class DiscError(Exception):
    """Message court en français, montrable à l'utilisateur."""


class RangeError(Exception):
    """Plage demandée hors du fichier."""


def run_cdparanoia(*args: str, timeout: int = 30) -> tuple[int, str]:
    """Lance cdparanoia. Ne lève jamais : rend (code, sortie)."""
    try:
        done = subprocess.run(
            ["cdparanoia", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return 124, f"cdparanoia n'a pas répondu en {timeout} s"
    except OSError as exc:
        return 127, f"cdparanoia indisponible : {exc}"
    return done.returncode, (done.stdout or "") + (done.stderr or "")


def parse_toc(text: str) -> list[dict]:
    """Une entrée par ligne de piste du sommaire ; le reste est ignoré."""
    tracks = []
    for line in text.splitlines():
        m = _TRACK_LINE.match(line)
        if m is None:
            continue
        sectors = int(m.group(2))
        tracks.append({
            "number": int(m.group(1)),
            "sectors": sectors,
            "begin": int(m.group(3)),
            "seconds": round(sectors / 75, 2),
        })
    return tracks


def disc_id(tracks: list[dict]) -> str:
    """Empreinte du sommaire : sert à ne pas confondre deux disques."""
    key = ",".join(f"{t['begin']}:{t['sectors']}" for t in tracks)
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:8]


def disc_ready() -> bool:
    """Vrai si un disque est chargé dans le lecteur.

    L'ouverture non bloquante ne fait que questionner le lecteur. Une ouverture
    ordinaire, celle de cdparanoia, lui demande de se refermer : sur un lecteur
    à fente, elle ravalerait le disque qu'on vient d'éjecter.
    """
    try:
        fd = os.open(DEVICE, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return False
    try:
        return fcntl.ioctl(fd, CDROM_DRIVE_STATUS, 0) == CDS_DISC_OK
    except OSError:
        return False
    finally:
        os.close(fd)


def toc(run=run_cdparanoia, ready=disc_ready) -> dict:
    """Sommaire du disque présent. Pas de piste lisible = pas de disque."""
    absent = {"present": False, "id": None, "tracks": [], "seconds": 0}
    if not ready():
        return absent
    _code, out = run("-Q", "-d", DEVICE)
    tracks = parse_toc(out)
    if not tracks:
        return absent
    return {
        "present": True,
        "id": disc_id(tracks),
        "tracks": tracks,
        "seconds": round(sum(t["sectors"] for t in tracks) / 75, 2),
    }


def wav_header(data_bytes: int) -> bytes:
    """En-tête WAV canonique : PCM 16 bits, stéréo, 44100 Hz."""
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + data_bytes, b"WAVE",
        b"fmt ", 16, 1, 2, 44100, 176400, 4, 16,
        b"data", data_bytes,
    )


def track_size(track: dict) -> int:
    """Taille du WAV d'une piste, en-tête compris."""
    return HEADER + track["sectors"] * SECTOR


def _bounds(header: str | None) -> tuple[str, str] | None:
    """(a, b) de l'en-tête `bytes=a-b` ; None si absent ou mal formé."""
    if not header or not header.strip():
        return None
    m = _RANGE.fullmatch(header.strip())
    if m is None:
        return None
    a, b = m.group(1), m.group(2)
    if a == "" and b == "":
        return None
    return a, b


def is_range(header: str | None) -> bool:
    """Vrai si l'en-tête Range est une plage valable (une seule, bien formée)."""
    return _bounds(header) is not None


def parse_range(header: str | None, size: int) -> tuple[int, int]:
    """Plage (début, fin) INCLUSE. Absente ou mal formée : le fichier entier."""
    whole = (0, size - 1)
    bounds = _bounds(header)
    if bounds is None:
        return whole
    a, b = bounds
    if a == "":
        n = int(b)
        if n == 0:
            raise RangeError("plage vide")
        n = min(n, size)
        return size - n, size - 1
    start = int(a)
    if start >= size:
        raise RangeError("début hors du fichier")
    if b == "":
        return start, size - 1
    end = int(b)
    if end < start:
        raise RangeError("fin avant le début")
    return start, min(end, size - 1)


def plan(track: dict, start: int, end: int) -> dict:
    """Ce qu'il faut envoyer pour les octets start..end inclus du WAV."""
    head_all = wav_header(track["sectors"] * SECTOR)
    head = head_all[start:end + 1] if start < HEADER else b""
    pcm_start = max(start, HEADER) - HEADER
    pcm_end = end - HEADER
    if pcm_end < pcm_start:
        return {"head": head, "first": None, "last": None, "skip": 0, "take": 0}
    first = pcm_start // SECTOR
    last = pcm_end // SECTOR
    return {
        "head": head,
        "first": first,
        "last": last,
        "skip": pcm_start - first * SECTOR,
        "take": pcm_end - pcm_start + 1,
    }


def read_audio(fd: int, lba: int, count: int) -> bytes:
    """Un appel au noyau : le son brut de `count` secteurs à partir de `lba`."""
    buf = ctypes.create_string_buffer(count * SECTOR)
    # struct cdrom_read_audio : adresse, format d'adresse, nombre, tampon.
    arg = struct.pack("iBiP", lba, CDROM_LBA, count, ctypes.addressof(buf))
    fcntl.ioctl(fd, CDROMREADAUDIO, arg)
    return buf.raw


def read_sectors(lba: int, count: int, read=read_audio) -> bytes:
    """Son brut des secteurs lba..lba+count-1 du disque, 2352 octets chacun.

    L'ouverture non bloquante ne ravale pas un disque éjecté (voir disc_ready).
    """
    try:
        fd = os.open(DEVICE, os.O_RDONLY | os.O_NONBLOCK)
    except OSError as exc:
        raise DiscError("Le lecteur ne répond pas : " + str(exc)) from exc
    out = bytearray()
    try:
        while count > 0:
            n = min(count, MAX_FRAMES)
            out += read(fd, lba, n)
            lba += n
            count -= n
    except OSError as exc:
        raise DiscError("Le disque ne se lit pas : " + str(exc)) from exc
    finally:
        os.close(fd)
    return bytes(out)


def eject() -> None:
    """Déverrouille puis éjecte le lecteur."""
    fd = None
    try:
        fd = os.open(DEVICE, os.O_RDONLY | os.O_NONBLOCK)
        try:
            fcntl.ioctl(fd, CDROM_LOCKDOOR, 0)
        except OSError:
            pass
        fcntl.ioctl(fd, CDROMEJECT)
    except OSError as exc:
        raise DiscError("Le disque ne s'éjecte pas : " + str(exc)) from exc
    finally:
        if fd is not None:
            os.close(fd)
