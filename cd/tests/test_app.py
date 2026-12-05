import asyncio
import copy
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

import app  # noqa: E402
import disc  # noqa: E402
import player  # noqa: E402

SECTOR = disc.SECTOR
FAKE_TOC = {
    "present": True,
    "id": "deadbeef",
    "tracks": [
        {"number": 1, "sectors": 3, "begin": 0, "seconds": 0.04},
        {"number": 2, "sectors": 2, "begin": 3, "seconds": 0.03},
    ],
    "seconds": 0.07,
}
TRACK1_SIZE = 44 + 3 * SECTOR  # 7100
SPEC = re.compile(r"(\d+)\[\.(\d+)\]-(\d+)\[\.(\d+)\]")

SPAWNED = []
PROCS = []


def sound(start, stop):
    """Octets du son de la piste aux positions start..stop-1 (valeur p % 251)."""
    return bytes(p % 251 for p in range(start, stop))


class FakeStdout:
    def __init__(self, data):
        self._data = data
        self._pos = 0

    async def read(self, n):
        chunk = self._data[self._pos:self._pos + n]
        self._pos += len(chunk)
        return chunk


class FakeProc:
    def __init__(self, args):
        self.args = args
        self.returncode = None
        spec = next(a for a in args if SPEC.fullmatch(a))
        _, first, _, last = (int(x) for x in SPEC.fullmatch(spec).groups())
        self.stdout = FakeStdout(sound(first * SECTOR, (last + 1) * SECTOR))

    def kill(self):
        self.returncode = -9

    async def wait(self):
        return self.returncode


async def fake_spawn(args):
    SPAWNED.append(list(args))
    proc = FakeProc(args)
    PROCS.append(proc)
    return proc


def fake_toc():
    return copy.deepcopy(FAKE_TOC)


class AppTest(unittest.TestCase):
    def setUp(self):
        app._toc = None
        app._reader = None
        SPAWNED.clear()
        PROCS.clear()
        for target, name, new in (
            (disc, "toc", fake_toc),
            (app, "spawn_reader", fake_spawn),
        ):
            patcher = mock.patch.object(target, name, new=new)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = TestClient(app.app)

    def patch_eject(self, new):
        patcher = mock.patch.object(disc, "eject", new=new)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_disc_shape(self):
        r = self.client.get("/api/disc")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(set(body), {"present", "id", "seconds", "tracks"})
        self.assertTrue(body["present"])
        self.assertEqual(body["id"], "deadbeef")
        self.assertEqual([t["number"] for t in body["tracks"]], [1, 2])
        for t in body["tracks"]:
            self.assertEqual(set(t), {"number", "seconds"})

    def test_full_track_200(self):
        r = self.client.get("/api/track/deadbeef/1.wav")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.headers["content-type"].startswith("audio/wav"))
        self.assertEqual(r.headers["content-length"], str(TRACK1_SIZE))
        self.assertEqual(r.headers["accept-ranges"], "bytes")
        self.assertEqual(r.headers["cache-control"], "no-store")
        self.assertNotIn("content-range", r.headers)
        expected = disc.wav_header(3 * SECTOR) + sound(0, 3 * SECTOR)
        self.assertEqual(r.content, expected)
        self.assertEqual(len(SPAWNED), 1)
        # Le lecteur est arrêté à la fin de la réponse.
        self.assertIsNone(app._reader)
        self.assertEqual(PROCS[0].returncode, -9)

    def test_range_header_only(self):
        r = self.client.get("/api/track/deadbeef/1.wav", headers={"Range": "bytes=0-43"})
        self.assertEqual(r.status_code, 206)
        self.assertEqual(r.headers["content-range"], f"bytes 0-43/{TRACK1_SIZE}")
        self.assertEqual(r.headers["content-length"], "44")
        self.assertEqual(r.content, disc.wav_header(3 * SECTOR))
        self.assertEqual(SPAWNED, [])

    def test_range_mid_sector(self):
        start, end = 44 + 1000, 44 + 2852
        r = self.client.get("/api/track/deadbeef/1.wav",
                            headers={"Range": f"bytes={start}-{end}"})
        self.assertEqual(r.status_code, 206)
        self.assertEqual(r.headers["content-range"], f"bytes {start}-{end}/{TRACK1_SIZE}")
        self.assertEqual(r.headers["content-length"], str(end - start + 1))
        self.assertEqual(r.content, sound(1000, 2853))
        self.assertEqual(SPAWNED, [["cdparanoia", "-q", "-r", "-d", "/dev/sr0",
                                    "1[.0]-1[.1]", "-"]])

    def test_range_out_of_file_416(self):
        r = self.client.get("/api/track/deadbeef/1.wav",
                            headers={"Range": f"bytes={TRACK1_SIZE}-{TRACK1_SIZE + 100}"})
        self.assertEqual(r.status_code, 416)
        self.assertEqual(r.headers["content-range"], f"bytes */{TRACK1_SIZE}")

    def test_stale_disc_404(self):
        r = self.client.get("/api/track/ffffffff/1.wav")
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.json()["detail"], "disque changé")

    def test_unknown_track_404(self):
        r = self.client.get("/api/track/deadbeef/9.wav")
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.json()["detail"], "piste inconnue")

    def test_eject(self):
        calls = []
        self.patch_eject(lambda: calls.append(1))
        self.client.get("/api/disc")
        self.assertIsNotNone(app._toc)
        r = self.client.post("/api/eject")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"ejected": True})
        self.assertEqual(calls, [1])
        self.assertIsNone(app._toc)

    def test_eject_error_502(self):
        def broken():
            raise disc.DiscError("Le disque ne s'éjecte pas : test")

        self.patch_eject(broken)
        r = self.client.post("/api/eject")
        self.assertEqual(r.status_code, 502)
        self.assertEqual(r.json()["detail"], "Le disque ne s'éjecte pas : test")

    def test_index_page(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Lecteur de CD", r.text)

    def test_stop_reader_kills_previous(self):
        proc = FakeProc(["cdparanoia", "-q", "-r", "-d", "/dev/sr0", "1[.0]-1[.0]", "-"])
        app._reader = proc
        asyncio.run(app.stop_reader())
        self.assertEqual(proc.returncode, -9)
        self.assertIsNone(app._reader)


class FakePlayer:
    """Remplace app._player : note les appels, ne joue rien."""

    def __init__(self):
        self.calls = []
        self.state = "stopped"
        self.error = None

    async def play(self, tracks, number, seconds=0.0):
        self.calls.append(("play", number, seconds))
        self.state = "playing"

    async def pause(self):
        self.calls.append(("pause",))
        self.state = "paused"

    async def resume(self, tracks):
        self.calls.append(("resume",))
        self.state = "playing"

    async def stop(self):
        self.calls.append(("stop",))
        self.state = "stopped"

    def status(self, tracks):
        return {"state": self.state, "track": None, "seconds": 0,
                "duration": 0, "error": self.error}


class PlayerApiTest(unittest.TestCase):
    def setUp(self):
        app._toc = None
        app._reader = None
        SPAWNED.clear()
        PROCS.clear()
        self.fake = FakePlayer()
        self.toc_calls = 0
        self.disc_present = True
        self.box_sound = True
        self.volume_error = None
        self.volume_calls = []
        self.eject_calls = []

        def toc():
            self.toc_calls += 1
            if not self.disc_present:
                return {"present": False, "id": None, "tracks": [], "seconds": 0}
            return fake_toc()

        def get_volume(run=None):
            self.volume_calls.append(("get",))
            if self.volume_error is not None:
                raise self.volume_error
            return {"percent": 50, "muted": False}

        def set_volume(percent, run=None):
            self.volume_calls.append(("set", percent))
            if self.volume_error is not None:
                raise self.volume_error
            return {"percent": int(percent), "muted": False}

        def ensure_audible(run=None):
            self.volume_calls.append(("ensure",))

        patches = [
            mock.patch.object(app, "_player", new=self.fake),
            mock.patch.object(app, "spawn_reader", new=fake_spawn),
            mock.patch.object(app, "box_output_available", new=lambda: self.box_sound),
            mock.patch.object(disc, "toc", new=toc),
            mock.patch.object(disc, "eject", new=lambda: self.eject_calls.append(1)),
            mock.patch.object(player, "get_volume", new=get_volume),
            mock.patch.object(player, "set_volume", new=set_volume),
            mock.patch.object(player, "ensure_audible", new=ensure_audible),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = TestClient(app.app)

    def test_outputs_avec_carte_son(self):
        r = self.client.get("/api/outputs")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["outputs"], [
            {"id": "browser", "name": "Cet appareil"},
            {"id": "box", "name": "La box (haut-parleur ou prise casque)"},
        ])

    def test_outputs_sans_carte_son(self):
        self.box_sound = False
        r = self.client.get("/api/outputs")
        self.assertEqual(r.json()["outputs"], [{"id": "browser", "name": "Cet appareil"}])

    def test_play_lance_la_box_et_arrete_le_navigateur(self):
        app._reader = FakeProc(["cdparanoia", "-q", "-r", "-d", "/dev/sr0", "1[.0]-1[.0]", "-"])
        proc = app._reader
        r = self.client.post("/api/player/play", json={"track": 2, "seconds": 3.5})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.fake.calls, [("play", 2, 3.5)])
        self.assertIn(("ensure",), self.volume_calls)
        self.assertEqual(proc.returncode, -9)
        self.assertIsNone(app._reader)
        self.assertEqual(r.json()["state"], "playing")

    def test_play_sans_disque_409(self):
        self.disc_present = False
        r = self.client.post("/api/player/play", json={"track": 1})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["detail"], "Aucun CD audio dans le lecteur.")
        self.assertEqual(self.fake.calls, [])

    def test_play_piste_inconnue_404(self):
        r = self.client.post("/api/player/play", json={"track": 9})
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.json()["detail"], "piste inconnue")
        self.assertEqual(self.fake.calls, [])

    def test_play_corps_invalide_400(self):
        r = self.client.post("/api/player/play", json={"track": "deux"})
        self.assertEqual(r.status_code, 400)

    def test_pause_resume_stop(self):
        for path in ("/api/player/pause", "/api/player/resume", "/api/player/stop"):
            with self.subTest(path=path):
                r = self.client.post(path)
                self.assertEqual(r.status_code, 200)
                self.assertIn("state", r.json())
        self.assertEqual(self.fake.calls, [("pause",), ("resume",), ("stop",)])

    def test_volume_ok(self):
        r = self.client.post("/api/volume", json={"percent": 30})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"volume": {"percent": 30, "muted": False}})
        self.assertIn(("set", 30), self.volume_calls)

    def test_volume_erreur_502(self):
        self.volume_error = player.PlayerError("Le volume de la box ne se règle pas.")
        r = self.client.post("/api/volume", json={"percent": 30})
        self.assertEqual(r.status_code, 502)
        self.assertEqual(r.json()["detail"], "Le volume de la box ne se règle pas.")

    def test_volume_corps_invalide_400(self):
        for body in ({"percent": "fort"}, {}, {"percent": True}):
            with self.subTest(body=body):
                r = self.client.post("/api/volume", json=body)
                self.assertEqual(r.status_code, 400)

    def test_statut_avec_volume(self):
        r = self.client.get("/api/player")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["state"], "stopped")
        self.assertEqual(r.json()["volume"], {"percent": 50, "muted": False})

    def test_statut_volume_illisible(self):
        self.volume_error = player.PlayerError("illisible")
        r = self.client.get("/api/player")
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(r.json()["volume"])

    def test_piste_wav_arrete_la_box(self):
        self.client.get("/api/disc")
        r = self.client.get("/api/track/deadbeef/1.wav")
        self.assertEqual(r.status_code, 200)
        self.assertIn(("stop",), self.fake.calls)

    def test_disque_pas_relu_pendant_la_lecture_box(self):
        app._toc = fake_toc()
        self.fake.state = "playing"
        r = self.client.get("/api/disc")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.toc_calls, 0)

    def test_eject_arrete_la_box(self):
        r = self.client.post("/api/eject")
        self.assertEqual(r.status_code, 200)
        self.assertIn(("stop",), self.fake.calls)
        self.assertEqual(self.eject_calls, [1])


if __name__ == "__main__":
    unittest.main()
