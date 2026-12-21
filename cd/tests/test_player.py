import asyncio
import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import disc  # noqa: E402
import player  # noqa: E402
from player import PlayerError  # noqa: E402

VOLUME_ON = """Simple mixer control 'Master',0
  Capabilities: pvolume pvolume-joined pswitch pswitch-joined
  Playback channels: Mono
  Limits: Playback 0 - 127
  Mono: Playback 95 [50%] [-16.00dB] [on]
"""
VOLUME_OFF = """Simple mixer control 'Master',0
  Capabilities: pvolume pvolume-joined pswitch pswitch-joined
  Playback channels: Mono
  Limits: Playback 0 - 127
  Mono: Playback 0 [0%] [-63.50dB] [off]
"""
VOLUME_ZERO_ON = VOLUME_ON.replace("Playback 95 [50%] [-16.00dB] [on]",
                                   "Playback 0 [0%] [-63.50dB] [on]")


class FakeAmixer:
    """Fait semblant d'être amixer : mémorise les appels, rend un volume donné."""

    def __init__(self, text=VOLUME_ON, code=0, set_code=0):
        self.calls = []
        self.text = text
        self.code = code
        self.set_code = set_code

    def __call__(self, *args, timeout=10):
        self.calls.append(args)
        if "sset" in args:
            return self.set_code, ""
        return self.code, self.text


class VolumeTest(unittest.TestCase):
    def test_parse_audible(self):
        self.assertEqual(player.parse_volume(VOLUME_ON), {"percent": 50, "muted": False})

    def test_parse_coupe(self):
        self.assertEqual(player.parse_volume(VOLUME_OFF), {"percent": 0, "muted": True})

    def test_parse_illisible(self):
        self.assertIsNone(player.parse_volume("rien d'utile\n"))
        self.assertIsNone(player.parse_volume(""))

    def test_run_amixer_outil_absent(self):
        with mock.patch.object(subprocess, "run", side_effect=FileNotFoundError("amixer")):
            code, _out = player.run_amixer("-M", "sget", "Master")
        self.assertEqual(code, 127)

    def test_run_amixer_timeout(self):
        err = subprocess.TimeoutExpired(cmd="amixer", timeout=10)
        with mock.patch.object(subprocess, "run", side_effect=err):
            code, _out = player.run_amixer("-M", "sget", "Master")
        self.assertEqual(code, 124)

    def test_get_volume(self):
        run = FakeAmixer()
        self.assertEqual(player.get_volume(run), {"percent": 50, "muted": False})
        self.assertEqual(run.calls, [("-M", "sget", "Master")])

    def test_get_volume_illisible(self):
        with self.assertRaises(PlayerError):
            player.get_volume(FakeAmixer(text="n'importe quoi"))

    def test_set_volume_arguments(self):
        run = FakeAmixer()
        result = player.set_volume(50, run)
        self.assertEqual(run.calls[0], ("-M", "-q", "sset", "Master", "50%", "unmute"))
        self.assertEqual(result, {"percent": 50, "muted": False})

    def test_set_volume_bornes(self):
        run = FakeAmixer()
        player.set_volume(150, run)
        self.assertEqual(run.calls[0][4], "100%")
        run = FakeAmixer()
        player.set_volume(-5, run)
        self.assertEqual(run.calls[0][4], "0%")

    def test_set_volume_echec(self):
        with self.assertRaises(PlayerError):
            player.set_volume(30, FakeAmixer(set_code=1))

    def test_ensure_audible_coupe(self):
        run = FakeAmixer(text=VOLUME_OFF)
        player.ensure_audible(run)
        self.assertIn(("-M", "-q", "sset", "Master", "50%", "unmute"), run.calls)

    def test_ensure_audible_zero(self):
        run = FakeAmixer(text=VOLUME_ZERO_ON)
        player.ensure_audible(run)
        self.assertIn(("-M", "-q", "sset", "Master", "50%", "unmute"), run.calls)

    def test_ensure_audible_deja_audible(self):
        run = FakeAmixer(text=VOLUME_ON)
        player.ensure_audible(run)
        self.assertEqual([c for c in run.calls if "sset" in c], [])


LOC_TRACKS = [
    {"number": 1, "begin": 0, "sectors": 100, "seconds": 1.33},
    {"number": 2, "begin": 100, "sectors": 50, "seconds": 0.67},
    {"number": 3, "begin": 150, "sectors": 30, "seconds": 0.4},
]


class LocateTest(unittest.TestCase):
    def test_debut_du_disque(self):
        self.assertEqual(player.locate(LOC_TRACKS, 0), (LOC_TRACKS[0], 0))

    def test_milieu_d_une_piste(self):
        self.assertEqual(player.locate(LOC_TRACKS, 125), (LOC_TRACKS[1], 25))

    def test_premier_secteur_piste_suivante(self):
        self.assertEqual(player.locate(LOC_TRACKS, 100), (LOC_TRACKS[1], 0))

    def test_dernier_secteur_piste_precedente(self):
        self.assertEqual(player.locate(LOC_TRACKS, 99), (LOC_TRACKS[0], 99))

    def test_au_dela_de_la_fin(self):
        self.assertEqual(player.locate(LOC_TRACKS, 500), (LOC_TRACKS[2], 29))


class CommandTest(unittest.TestCase):
    def test_reader_args(self):
        self.assertEqual(
            player.reader_args(3, 10),
            ["cdparanoia", "-q", "-r", "-d", "/dev/sr0", "3[.10]-", "-"],
        )

    def test_sink_args(self):
        self.assertEqual(player.sink_args(), ["aplay", "-q", "-D", "default", "-f", "cd"])


TRACKS = [
    {"number": 1, "begin": 0, "sectors": 150, "seconds": 2.0},
    {"number": 2, "begin": 150, "sectors": 150, "seconds": 2.0},
    {"number": 3, "begin": 300, "sectors": 4, "seconds": 0.05},
]
TOTAL_SECTORS = 304
SOUND = bytes(p % 251 for p in range(TOTAL_SECTORS * disc.SECTOR))
SPEC = re.compile(r"(\d+)\[\.(\d+)\]-")


class FakeStdout:
    """Sortie du lecteur. Si `hold`, reste muette après ses données (lecture en cours)."""

    def __init__(self, data, hold=False):
        self._data = data
        self._pos = 0
        self._hold = hold

    async def read(self, n):
        if self._pos >= len(self._data):
            if self._hold:
                await asyncio.Event().wait()
            return b""
        chunk = self._data[self._pos:self._pos + n]
        self._pos += len(chunk)
        return chunk


class FakeStdin:
    """Entrée de la sortie. Si `fail`, l'écriture casse comme un tuyau fermé.

    `hook(n)` est appelé après la n-ième écriture (pour changer un réglage en cours).
    """

    def __init__(self, fail=False, hook=None):
        self.buf = bytearray()
        self.fail = fail
        self.closed = False
        self.hook = hook
        self.writes = 0

    def write(self, data):
        if self.fail:
            raise BrokenPipeError()
        self.buf += data
        self.writes += 1
        if self.hook is not None:
            self.hook(self.writes)

    async def drain(self):
        pass

    def close(self):
        self.closed = True


class FakeProc:
    """Processus factice. Si `block_wait`, attendre sa fin bloque jusqu'à l'annulation."""

    def __init__(self, args, stdout=None, stdin=None, block_wait=False):
        self.args = args
        self.stdout = stdout
        self.stdin = stdin
        self.block_wait = block_wait
        self.returncode = None

    def kill(self):
        self.returncode = -9

    async def wait(self):
        if self.block_wait and self.returncode is None:
            await asyncio.Event().wait()
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


SMALL = [
    {"number": 1, "begin": 0, "sectors": 10, "seconds": 0.13},
    {"number": 2, "begin": 10, "sectors": 10, "seconds": 0.13},
]


class PlayerTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.readers = []
        self.sinks = []
        self.sink_fail = False
        self.sink_hold = False       # attendre la fin de la sortie bloque (boucle en cours)
        self.write_hook = None       # appelé après chaque écriture dans la sortie
        self.disc_tracks = TRACKS    # pistes du disque vu par le lecteur factice
        self.reader_sectors = None   # None : tout le disque ; n : n secteurs puis silence
        self.reader_hold = True      # False : sans secteurs, le lecteur finit tout de suite
        self.silent_after_first = False  # True : les relances du lecteur ne donnent rien
        patcher = mock.patch.object(player, "CHUNK", disc.SECTOR)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.p = player.Player()
        self.p.spawn_reader = self.spawn_reader
        self.p.spawn_sink = self.spawn_sink
        self.addAsyncCleanup(self.p.stop)

    async def spawn_reader(self, args):
        number, first = (int(x) for x in SPEC.fullmatch(args[5]).groups())
        begin = next(t["begin"] for t in self.disc_tracks if t["number"] == number)
        start = (begin + first) * disc.SECTOR
        if self.silent_after_first and self.readers:
            data, hold = b"", True
        elif self.reader_sectors is None:
            data = SOUND[start:]
            hold = False
        else:
            data = SOUND[start:start + self.reader_sectors * disc.SECTOR]
            hold = self.reader_hold
        proc = FakeProc(args, stdout=FakeStdout(data, hold=hold))
        self.readers.append(proc)
        return proc

    async def spawn_sink(self, args):
        proc = FakeProc(args, stdin=FakeStdin(fail=self.sink_fail, hook=self._on_write),
                        block_wait=self.sink_hold)
        self.sinks.append(proc)
        return proc

    def _on_write(self, n):
        if self.write_hook is not None:
            self.write_hook(n)

    def sent(self):
        return bytes(self.sinks[-1].stdin.buf)

    async def wait_end(self):
        for _ in range(2000):
            if self.p.state != "playing":
                return
            await asyncio.sleep(0.001)
        self.fail("la lecture ne s'arrête pas")

    async def wait_boucle(self, n):
        """Attend que la lecture ait relancé `n` fois (lecteur et sortie)."""
        for _ in range(2000):
            if len(self.readers) >= n and len(self.sinks) >= n:
                return
            await asyncio.sleep(0.001)
        self.fail("la boucle ne relance pas la lecture")

    async def test_play_au_bon_secteur_jusqu_a_la_fin(self):
        await self.p.play(TRACKS, 1, seconds=1.0)
        self.assertEqual(self.readers[0].args,
                         ["cdparanoia", "-q", "-r", "-d", "/dev/sr0", "1[.75]-", "-"])
        self.assertEqual(self.sinks[0].args, player.sink_args())
        await self.wait_end()
        # Les octets arrivent dans la sortie, dans l'ordre, jusqu'à la fin du disque.
        self.assertEqual(self.sent(), SOUND[75 * disc.SECTOR:])
        self.assertTrue(self.sinks[0].stdin.closed)
        self.assertEqual(self.p.state, "stopped")
        self.assertIsNone(self.p.error)

    async def test_play_secteur_hors_piste_est_ramene(self):
        self.reader_sectors = 0
        await self.p.play(TRACKS, 3, seconds=999)
        self.assertEqual(self.readers[0].args[5], "3[.3]-")

    async def test_piste_inconnue(self):
        with self.assertRaises(PlayerError):
            await self.p.play(TRACKS, 9)
        self.assertEqual(self.p.state, "stopped")

    async def test_pause_retient_la_position_et_resume_reprend(self):
        self.reader_sectors = 5
        await self.p.play(TRACKS, 2, seconds=0.0)   # secteur absolu 150
        await asyncio.sleep(0.01)                    # le pompage envoie 5 secteurs, puis se tait
        self.assertEqual(self.p.position(), 155)

        await self.p.pause()
        self.assertEqual(self.p.state, "paused")
        self.assertEqual(self.readers[0].returncode, -9)
        st = self.p.status(TRACKS)
        self.assertEqual((st["state"], st["track"], st["seconds"], st["duration"]),
                         ("paused", 2, 0.1, 2.0))

        self.reader_sectors = None
        await self.p.resume(TRACKS)
        self.assertEqual(self.readers[-1].args[5], "2[.5]-")
        await self.wait_end()
        self.assertEqual(self.sent(), SOUND[155 * disc.SECTOR:])

    async def test_pause_sans_lecture_ne_fait_rien(self):
        await self.p.pause()
        self.assertEqual(self.p.state, "stopped")
        await self.p.resume(TRACKS)
        self.assertEqual(self.p.state, "stopped")
        self.assertEqual(self.readers, [])

    async def test_stop_remet_a_zero(self):
        self.reader_sectors = 3
        await self.p.play(TRACKS, 1, seconds=0.0)
        await asyncio.sleep(0.01)
        await self.p.stop()
        self.assertEqual(self.p.state, "stopped")
        self.assertEqual(self.p.position(), 0)
        self.assertEqual(self.readers[0].returncode, -9)
        st = self.p.status(TRACKS)
        self.assertIsNone(st["track"])
        self.assertEqual(st["seconds"], 0)
        await self.p.stop()   # sans effet, ne lève pas

    async def test_sortie_qui_casse(self):
        self.sink_fail = True
        await self.p.play(TRACKS, 1, seconds=0.0)
        await self.wait_end()
        self.assertEqual(self.p.state, "stopped")
        self.assertEqual(self.p.error, "La sortie son de la box ne répond pas.")
        self.assertEqual(self.readers[0].returncode, -9)
        self.assertEqual(self.p.status(TRACKS)["error"],
                         "La sortie son de la box ne répond pas.")

    async def test_status_pendant_la_lecture(self):
        self.reader_sectors = 0
        await self.p.play(TRACKS, 1, seconds=1.0)
        await asyncio.sleep(0.01)
        self.assertEqual(self.p.status(TRACKS), {
            "state": "playing", "track": 1, "seconds": 1.0,
            "duration": 2.0, "error": None, "repeat": "off",
        })

    async def test_set_repeat_accepte_les_trois_modes(self):
        for mode in ("off", "disc", "track"):
            self.p.set_repeat(mode)
            self.assertEqual(self.p.repeat, mode)

    async def test_set_repeat_refuse_un_autre_mode(self):
        self.p.set_repeat("track")
        with self.assertRaises(PlayerError):
            self.p.set_repeat("loop")
        self.assertEqual(self.p.repeat, "track")

    async def test_status_porte_le_mode_de_repetition(self):
        self.p.set_repeat("disc")
        self.assertEqual(self.p.status(TRACKS)["repeat"], "disc")   # arrêté
        self.reader_sectors = 0
        await self.p.play(TRACKS, 1)
        await asyncio.sleep(0.01)
        self.assertEqual(self.p.status(TRACKS)["repeat"], "disc")   # en lecture

    async def test_repetition_off_s_arrete_en_fin_de_disque(self):
        await self.p.play(TRACKS, 1)
        await self.wait_end()
        self.assertEqual(self.p.state, "stopped")
        self.assertEqual(len(self.readers), 1)

    async def test_repetition_disque_reboucle_au_debut(self):
        self.p.set_repeat("disc")
        self.silent_after_first = True
        await self.p.play(TRACKS, 2, seconds=1.0)
        await self.wait_boucle(2)
        self.assertEqual(self.readers[1].args,
                         ["cdparanoia", "-q", "-r", "-d", "/dev/sr0", "1[.0]-", "-"])
        self.assertEqual(self.p.state, "playing")
        st = self.p.status(TRACKS)
        self.assertEqual((st["track"], st["seconds"]), (1, 0.0))
        await self.p.stop()

    async def test_repetition_piste_ne_joue_que_la_piste(self):
        self.p.set_repeat("track")
        self.disc_tracks = SMALL
        self.silent_after_first = True
        await self.p.play(SMALL, 1)
        await self.wait_boucle(2)
        self.assertEqual(bytes(self.sinks[0].stdin.buf), SOUND[:10 * disc.SECTOR])
        self.assertTrue(self.sinks[0].stdin.closed)
        self.assertEqual(self.readers[1].args[5], "1[.0]-")
        self.assertEqual(self.p.state, "playing")
        await self.p.stop()

    async def test_repetition_piste_coupe_un_bloc_qui_chevauche(self):
        patch = mock.patch.object(player, "CHUNK", 3136)   # 1,33 secteur : 7,5 blocs par piste
        patch.start()
        self.addCleanup(patch.stop)
        self.p.set_repeat("track")
        self.disc_tracks = SMALL
        self.silent_after_first = True
        await self.p.play(SMALL, 1)
        await self.wait_boucle(2)
        self.assertEqual(bytes(self.sinks[0].stdin.buf), SOUND[:10 * disc.SECTOR])
        self.assertEqual(self.readers[1].args[5], "1[.0]-")
        await self.p.stop()

    async def test_repetition_piste_depuis_la_piste_2(self):
        self.p.set_repeat("track")
        self.silent_after_first = True
        await self.p.play(TRACKS, 2, seconds=1.0)   # secteur absolu 225, fin de piste 300
        await self.wait_boucle(2)
        self.assertEqual(bytes(self.sinks[0].stdin.buf), SOUND[225 * disc.SECTOR:300 * disc.SECTOR])
        self.assertEqual(self.readers[1].args[5], "2[.0]-")
        st = self.p.status(TRACKS)
        self.assertEqual((st["track"], st["seconds"]), (2, 0.0))
        await self.p.stop()

    async def test_repetition_piste_activee_en_cours_de_lecture(self):
        self.silent_after_first = True

        def passe_en_piste(n):
            if n == 3:
                self.p.set_repeat("track")

        self.write_hook = passe_en_piste
        await self.p.play(TRACKS, 1)   # mode "off" jusqu'au 3e bloc
        await self.wait_boucle(2)
        # Les 3 premiers secteurs passent en "off", le reste en "track" : la piste 1 seule.
        self.assertEqual(bytes(self.sinks[0].stdin.buf), SOUND[:150 * disc.SECTOR])
        self.assertEqual(self.readers[1].args[5], "1[.0]-")
        await self.p.stop()

    async def test_repetition_lecteur_muet_ne_boucle_pas(self):
        self.p.set_repeat("disc")
        self.reader_sectors = 0
        self.reader_hold = False
        await self.p.play(TRACKS, 1)
        await self.wait_end()
        self.assertEqual(self.p.state, "stopped")
        self.assertEqual(self.p.error, "Le disque ne se lit pas.")
        await asyncio.sleep(0.01)
        self.assertEqual(len(self.readers), 1)

    async def test_stop_pendant_la_boucle(self):
        self.p.set_repeat("disc")
        self.sink_hold = True       # la sortie ne finit jamais : on attend dedans
        await self.p.play(TRACKS, 1)
        await asyncio.sleep(0.01)
        self.assertTrue(self.sinks[0].stdin.closed)
        await self.p.stop()
        await asyncio.sleep(0.01)
        self.assertEqual(self.p.state, "stopped")
        self.assertIsNone(self.p.error)
        self.assertEqual(len(self.readers), 1)

    async def test_stop_garde_le_mode_de_repetition(self):
        self.p.set_repeat("track")
        self.reader_sectors = 3
        await self.p.play(TRACKS, 1, seconds=0.0)
        await asyncio.sleep(0.01)
        await self.p.stop()
        self.assertEqual(self.p.state, "stopped")
        self.assertEqual(self.p.repeat, "track")


if __name__ == "__main__":
    unittest.main()
