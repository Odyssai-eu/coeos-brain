"""Sortie son de la box : le disque joue sur la carte son du serveur.

cdparanoia lit le disque secteur par secteur, aplay envoie ce son brut à la
carte son. Un seul lecteur à la fois sur le disque : l'appelant arrête le
lecteur navigateur avant de lancer celui-ci.
"""
import asyncio
import re
import subprocess

import disc

ALSA_DEVICE = "default"
DEFAULT_VOLUME = 50
CHUNK = 16384
SECTORS_PER_SECOND = 75
REPEAT_MODES = ("off", "disc", "track")

_VOLUME_LINE = re.compile(r"\[(\d+)%\].*\[(on|off)\]")


class PlayerError(Exception):
    """Message court en français, montrable à l'utilisateur."""


def run_amixer(*args: str, timeout: int = 10) -> tuple[int, str]:
    """Lance amixer. Ne lève jamais : rend (code, sortie)."""
    try:
        done = subprocess.run(
            ["amixer", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return 124, f"amixer n'a pas répondu en {timeout} s"
    except OSError as exc:
        return 127, f"amixer indisponible : {exc}"
    return done.returncode, (done.stdout or "") + (done.stderr or "")


def parse_volume(text: str) -> dict | None:
    """Volume lu dans la sortie d'amixer : {"percent", "muted"}, ou None."""
    for line in text.splitlines():
        m = _VOLUME_LINE.search(line)
        if m is not None:
            return {"percent": int(m.group(1)), "muted": m.group(2) == "off"}
    return None


def get_volume(run=run_amixer) -> dict:
    """Volume courant de la box."""
    _code, out = run("-M", "sget", "Master")
    volume = parse_volume(out)
    if volume is None:
        raise PlayerError("La box n'a pas de réglage de volume.")
    return volume


def set_volume(percent, run=run_amixer) -> dict:
    """Règle le volume (0 à 100), rouvre le son, rend le volume obtenu."""
    level = max(0, min(100, int(round(percent))))
    code, _out = run("-M", "-q", "sset", "Master", f"{level}%", "unmute")
    if code != 0:
        raise PlayerError("Le volume de la box ne se règle pas.")
    return get_volume(run)


def ensure_audible(run=run_amixer) -> None:
    """Remet un volume audible si la box est coupée ou à zéro."""
    volume = get_volume(run)
    if volume["muted"] or volume["percent"] == 0:
        set_volume(DEFAULT_VOLUME, run)


def locate(tracks: list[dict], sector: int) -> tuple[dict, int]:
    """Piste et secteur dans la piste, pour un secteur absolu du disque.

    Au-delà de la fin du disque : la dernière piste et son dernier secteur.
    """
    if not tracks:
        raise PlayerError("piste inconnue")
    for track in tracks:
        if sector < track["begin"] + track["sectors"]:
            return track, max(0, sector - track["begin"])
    last = tracks[-1]
    return last, last["sectors"] - 1


def reader_args(number: int, first: int) -> list[str]:
    """Commande cdparanoia : la piste `number` à partir du secteur `first`.

    cdparanoia enchaîne ensuite les pistes suivantes jusqu'à la fin du disque.
    """
    return ["cdparanoia", "-q", "-r", "-d", disc.DEVICE, f"{number}[.{first}]-", "-"]


def sink_args() -> list[str]:
    """Commande aplay : son brut 16 bits, stéréo, 44100 Hz, sur la carte son."""
    return ["aplay", "-q", "-D", ALSA_DEVICE, "-f", "cd"]


async def _spawn_reader(args: list[str]):
    """Lance cdparanoia et rend le processus. Couture remplacée par les tests."""
    return await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )


async def _spawn_sink(args: list[str]):
    """Lance aplay et rend le processus. Couture remplacée par les tests."""
    return await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )


async def _kill(proc) -> None:
    """Tue le processus s'il tourne encore, puis attend sa fin."""
    if proc is None:
        return
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    await proc.wait()


class Player:
    """Joue le disque sur la carte son de la box. Une seule lecture à la fois.

    `position()` ne change pas pendant une pause : la pause garde simplement
    le compteur de secteurs, et la reprise repart de ce secteur.
    """

    def __init__(self):
        self.state = "stopped"        # "stopped", "playing" ou "paused"
        self.error = None
        self.repeat = "off"           # "off", "disc" ou "track" : réglage, pas état
        self.spawn_reader = _spawn_reader
        self.spawn_sink = _spawn_sink
        self._tracks = []             # pistes de la lecture en cours
        self._start = 0               # secteur absolu de départ de la lecture en cours
        self._sent = 0                # octets déjà envoyés à la sortie
        self._reader = None           # processus cdparanoia
        self._sink = None             # processus aplay
        self._task = None             # tâche de pompage

    def position(self) -> int:
        """Secteur absolu courant : départ + secteurs déjà envoyés."""
        return self._start + self._sent // disc.SECTOR

    def set_repeat(self, mode) -> None:
        """Mode de répétition : "off", "disc" ou "track". Vaut dès le prochain bloc."""
        if mode not in REPEAT_MODES:
            raise PlayerError("mode de répétition inconnu")
        self.repeat = mode

    async def play(self, tracks: list[dict], number: int, seconds: float = 0.0) -> None:
        """Arrête la lecture en cours, puis joue la piste `number` depuis `seconds`."""
        await self.stop()
        track = next((t for t in tracks if t["number"] == number), None)
        if track is None:
            raise PlayerError("piste inconnue")
        sector = min(max(int(seconds * SECTORS_PER_SECOND), 0), track["sectors"] - 1)
        self._tracks = tracks
        await self._launch(track, sector)

    async def pause(self) -> None:
        """Arrête les processus en gardant la position."""
        if self.state != "playing":
            return
        await self._halt()
        self.state = "paused"

    async def resume(self, tracks: list[dict]) -> None:
        """Reprend au secteur où la pause a eu lieu."""
        if self.state != "paused":
            return
        self._tracks = tracks
        track, sector = locate(tracks, self.position())
        await self._launch(track, sector)

    async def stop(self) -> None:
        """Arrête la lecture et remet la position à zéro. Ne lève jamais."""
        if self.state == "stopped":
            return
        await self._halt()
        self.state = "stopped"
        self._start = 0
        self._sent = 0

    def status(self, tracks: list[dict]) -> dict:
        """État pour la page : piste, position et durée dans la piste."""
        out = {"state": self.state, "track": None, "seconds": 0,
               "duration": 0, "error": self.error, "repeat": self.repeat}
        if self.state == "stopped" or not tracks:
            return out
        track, sector = locate(tracks, self.position())
        out["track"] = track["number"]
        out["seconds"] = round(sector / SECTORS_PER_SECOND, 1)
        out["duration"] = round(track["sectors"] / SECTORS_PER_SECOND, 2)
        return out

    async def _launch(self, track: dict, sector: int) -> None:
        """Lance lecteur et sortie à `sector` dans la piste, puis le pompage."""
        self._start = track["begin"] + sector
        self._sent = 0
        try:
            self._reader = await self.spawn_reader(reader_args(track["number"], sector))
            self._sink = await self.spawn_sink(sink_args())
        except OSError as exc:
            await self._halt()
            self.state = "stopped"
            raise PlayerError("La lecture ne démarre pas sur la box.") from exc
        self._task = asyncio.create_task(self._pump())
        self.state = "playing"
        self.error = None

    async def _pump(self) -> None:
        """Recopie le son du lecteur vers la sortie, jusqu'à la fin ou jusqu'à une boucle."""
        reader, sink = self._reader, self._sink
        loop_to = None                # piste où reprendre (répétition de piste)
        try:
            while True:
                chunk = await reader.stdout.read(CHUNK)
                if not chunk:
                    break
                if self.repeat == "track":
                    track, _sector = locate(self._tracks, self.position())
                    end = (track["begin"] + track["sectors"]) * disc.SECTOR
                    left = max(0, end - (self._start * disc.SECTOR + self._sent))
                    if len(chunk) >= left:
                        chunk, loop_to = chunk[:left], track
                sink.stdin.write(chunk)
                await sink.stdin.drain()
                self._sent += len(chunk)
                if loop_to is not None:
                    break
        except (BrokenPipeError, ConnectionResetError):
            # Cette tâche ne s'annule pas elle-même : _halt tue seulement les processus.
            await self._halt()
            self.state = "stopped"
            self.error = "La sortie son de la box ne répond pas."
            return
        if loop_to is None and self._sent == 0:
            # Le lecteur n'a rien donné : on ne reboucle jamais.
            self.error = "Le disque ne se lit pas."
        elif loop_to is None and self.repeat == "disc":
            loop_to = self._tracks[0]
        # Fin de lecture ou fin de piste répétée : la sortie joue ce qui reste.
        sink.stdin.close()
        await sink.wait()
        await self._halt()
        if loop_to is None:
            self.state = "stopped"
            return
        # Un stop() pendant l'arrêt du lecteur gagne : on ne relance pas.
        if self.state != "playing":
            return
        try:
            await self._launch(loop_to, 0)
        except PlayerError as exc:
            self.state = "stopped"
            self.error = str(exc)

    async def _halt(self) -> None:
        """Annule le pompage, puis tue et attend les deux processus. Ne lève jamais."""
        task, self._task = self._task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        reader, sink = self._reader, self._sink
        self._reader = None
        self._sink = None
        await _kill(reader)
        await _kill(sink)
