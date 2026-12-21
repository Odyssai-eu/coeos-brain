import asyncio
import copy
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

import app  # noqa: E402
import disc  # noqa: E402
import meta  # noqa: E402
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
TRACK2_SIZE = 44 + 2 * SECTOR  # 4748

READS = []  # appels (lba, count) reçus par la couture de lecture


def sound(start, stop):
    """Octets du son aux positions ABSOLUES start..stop-1 du disque (valeur p % 251)."""
    return bytes(p % 251 for p in range(start, stop))


async def fake_read_sectors(lba, count):
    """Couture de app.read_sectors : son déterministe, indexé par secteur absolu."""
    READS.append((lba, count))
    await asyncio.sleep(0)  # rend la main : les envois concurrents se croisent
    return sound(lba * SECTOR, (lba + count) * SECTOR)


def fake_toc():
    return copy.deepcopy(FAKE_TOC)


def long_track(number, begin, sectors):
    return {"number": number, "sectors": sectors, "begin": begin,
            "seconds": round(sectors / 75, 2)}


async def collect(gen):
    """Rassemble tous les morceaux d'un envoi de piste."""
    return b"".join([chunk async for chunk in gen])


class FakePlayer:
    """Remplace app._player : note les appels, ne joue rien."""

    def __init__(self):
        self.calls = []
        self.state = "stopped"
        self.error = None
        self.repeat = "off"

    def set_repeat(self, mode):
        self.calls.append(("repeat", mode))
        if mode not in player.REPEAT_MODES:
            raise player.PlayerError("mode de répétition inconnu")
        self.repeat = mode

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
                "duration": 0, "error": self.error, "repeat": self.repeat}


class AppTest(unittest.TestCase):
    def setUp(self):
        app._toc = None
        self.saved_state = (app._epoch, app._streams)
        app._epoch = 0
        app._streams = 0
        self.addCleanup(self.restore_state)
        READS.clear()
        self.fake = FakePlayer()
        self.toc_calls = 0

        def toc():
            self.toc_calls += 1
            return fake_toc()

        for target, name, new in (
            (app, "_player", self.fake),
            (app, "read_sectors", fake_read_sectors),
            (disc, "toc", toc),
        ):
            patcher = mock.patch.object(target, name, new=new)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = TestClient(app.app)

    def restore_state(self):
        app._epoch, app._streams = self.saved_state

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
        self.assertEqual(READS, [(0, 3)])
        # Le lecteur box est arrêté avant l'envoi, et l'envoi est terminé.
        self.assertIn(("stop",), self.fake.calls)
        self.assertEqual(app._streams, 0)

    def test_range_header_only(self):
        r = self.client.get("/api/track/deadbeef/1.wav", headers={"Range": "bytes=0-43"})
        self.assertEqual(r.status_code, 206)
        self.assertEqual(r.headers["content-range"], f"bytes 0-43/{TRACK1_SIZE}")
        self.assertEqual(r.headers["content-length"], "44")
        self.assertEqual(r.content, disc.wav_header(3 * SECTOR))
        self.assertEqual(READS, [])

    def test_range_mid_sector(self):
        start, end = 44 + 1000, 44 + 2852
        r = self.client.get("/api/track/deadbeef/1.wav",
                            headers={"Range": f"bytes={start}-{end}"})
        self.assertEqual(r.status_code, 206)
        self.assertEqual(r.headers["content-range"], f"bytes {start}-{end}/{TRACK1_SIZE}")
        self.assertEqual(r.headers["content-length"], str(end - start + 1))
        self.assertEqual(r.content, sound(1000, 2853))
        self.assertEqual(READS, [(0, 2)])

    def test_plage_de_la_piste_2_lit_les_secteurs_absolus(self):
        # Piste 2 : commence au secteur 3. Octets 2406..2455 du WAV = son
        # du secteur absolu 4, décalage 10, 50 octets.
        start = 44 + SECTOR + 10
        end = start + 49
        r = self.client.get("/api/track/deadbeef/2.wav",
                            headers={"Range": f"bytes={start}-{end}"})
        self.assertEqual(r.status_code, 206)
        self.assertEqual(r.headers["content-range"], f"bytes {start}-{end}/{TRACK2_SIZE}")
        self.assertEqual(r.headers["content-length"], "50")
        self.assertEqual(READS, [(4, 1)])
        self.assertEqual(r.content, sound(4 * SECTOR + 10, 4 * SECTOR + 60))

    def test_piste_longue_lue_par_paquets_de_75(self):
        track = long_track(number=1, begin=10, sectors=160)
        app._toc = {"present": True, "id": "longue", "tracks": [track],
                    "seconds": round(160 / 75, 2)}
        r = self.client.get("/api/track/longue/1.wav")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(READS, [(10, 75), (85, 75), (160, 10)])
        self.assertEqual(r.content,
                         disc.wav_header(160 * SECTOR) + sound(10 * SECTOR, 170 * SECTOR))

    def test_deux_plages_en_meme_temps(self):
        # Deux envois de la même piste en même temps : aucun ne tronque l'autre.
        track = long_track(number=3, begin=10, sectors=160)
        size = disc.track_size(track)
        whole = disc.plan(track, 0, size - 1)
        tail = disc.plan(track, size - 500, size - 1)

        async def both():
            return await asyncio.gather(
                collect(app._stream(track, whole)),
                collect(app._stream(track, tail)),
            )

        full_body, tail_body = asyncio.run(both())
        self.assertEqual(full_body,
                         disc.wav_header(160 * SECTOR) + sound(10 * SECTOR, 170 * SECTOR))
        self.assertEqual(tail_body, sound(170 * SECTOR - 500, 170 * SECTOR))
        self.assertEqual(app._streams, 0)

    def test_release_disc_arrete_un_envoi_en_cours(self):
        track = long_track(number=3, begin=10, sectors=160)
        size = disc.track_size(track)
        p = disc.plan(track, disc.HEADER, size - 1)  # son seul, sans en-tête

        async def scenario():
            gen = app._stream(track, p)
            first = await gen.__anext__()
            app.release_disc()
            rest = [chunk async for chunk in gen]
            return first, rest

        first, rest = asyncio.run(scenario())
        self.assertEqual(first, sound(10 * SECTOR, 85 * SECTOR))
        self.assertEqual(rest, [])
        self.assertEqual(READS, [(10, 75)])
        self.assertEqual(app._streams, 0)

    def test_erreur_de_lecture_termine_l_envoi(self):
        track = FAKE_TOC["tracks"][0]
        p = disc.plan(track, 0, disc.track_size(track) - 1)

        async def boom(lba, count):
            raise disc.DiscError("Le disque ne se lit pas : test")

        async def scenario():
            with mock.patch.object(app, "read_sectors", new=boom):
                return await collect(app._stream(track, p))

        body = asyncio.run(scenario())
        # L'en-tête part, le son ne part pas, et rien ne remonte en exception.
        self.assertEqual(body, disc.wav_header(3 * SECTOR))
        self.assertEqual(app._streams, 0)

    def test_disque_pas_relu_pendant_un_envoi(self):
        app._streams = 1
        app._toc = fake_toc()
        r = self.client.get("/api/disc")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.toc_calls, 0)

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


class PlayerApiTest(unittest.TestCase):
    def setUp(self):
        app._toc = None
        self.saved_state = (app._epoch, app._streams)
        app._epoch = 0
        app._streams = 0
        self.addCleanup(self.restore_state)
        READS.clear()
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
            mock.patch.object(app, "read_sectors", new=fake_read_sectors),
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

    def restore_state(self):
        app._epoch, app._streams = self.saved_state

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

    def test_play_lance_la_box(self):
        r = self.client.post("/api/player/play", json={"track": 2, "seconds": 3.5})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.fake.calls, [("play", 2, 3.5)])
        self.assertIn(("ensure",), self.volume_calls)
        self.assertEqual(r.json()["state"], "playing")

    def test_play_box_arrete_les_envois_navigateur(self):
        before = app._epoch
        r = self.client.post("/api/player/play", json={"track": 2})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(app._epoch, before + 1)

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

    def test_eject_arrete_les_envois_navigateur(self):
        before = app._epoch
        r = self.client.post("/api/eject")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(app._epoch, before + 1)

    def test_repeat_disc(self):
        r = self.client.post("/api/player/repeat", json={"mode": "disc"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.fake.calls, [("repeat", "disc")])
        self.assertEqual(r.json()["repeat"], "disc")

    def test_repeat_mode_inconnu_400(self):
        r = self.client.post("/api/player/repeat", json={"mode": "boucle"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["detail"], "mode de répétition inconnu")
        # Corps absent : mode None, refusé pareil.
        r = self.client.post("/api/player/repeat")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.fake.repeat, "off")


FOUND = {"found": True, "album": "Album", "artist": "Artiste", "year": "1999",
         "titles": ["Un", "Deux"], "cover_release": "mbid-1"}
NOT_FOUND = {"found": False, "album": "", "artist": "", "year": "",
             "titles": [], "cover_release": None}
JPEG = b"\xff\xd8\xff fausse pochette"


class FakeLookup:
    """Remplace app.lookup : note les pistes reçues, répond ce qu'on lui donne."""

    def __init__(self, result):
        self.result = result
        self.error = None
        self.calls = []

    async def __call__(self, tracks):
        self.calls.append(tracks)
        if self.error is not None:
            raise self.error
        return self.result


class FakeCover:
    """Remplace app.fetch_cover : note les identifiants reçus, renvoie self.data."""

    def __init__(self):
        self.data = JPEG
        self.calls = []

    async def __call__(self, mbid):
        self.calls.append(mbid)
        return self.data


class DiscInfoApiTest(unittest.TestCase):
    def setUp(self):
        app._toc = None
        app._info = None
        app._cover = None
        self.saved_state = (app._epoch, app._streams)
        app._epoch = 0
        app._streams = 0
        self.addCleanup(self.restore_state)
        self.disc_present = True
        self.lookup = FakeLookup(FOUND)
        self.cover = FakeCover()

        def toc():
            if not self.disc_present:
                return {"present": False, "id": None, "tracks": [], "seconds": 0}
            return fake_toc()

        patches = [
            mock.patch.object(app, "lookup", new=self.lookup),
            mock.patch.object(app, "fetch_cover", new=self.cover),
            mock.patch.object(disc, "toc", new=toc),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = TestClient(app.app)

    def restore_state(self):
        app._epoch, app._streams = self.saved_state

    def test_info_trouve(self):
        r = self.client.get("/api/disc/info")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {
            "id": "deadbeef", "found": True, "reason": "",
            "album": "Album", "artist": "Artiste", "year": "1999",
            "titles": ["Un", "Deux"], "cover": True,
        })
        self.assertEqual(self.lookup.calls, [FAKE_TOC["tracks"]])

    def test_info_cachee(self):
        self.client.get("/api/disc/info")
        r = self.client.get("/api/disc/info")
        self.assertTrue(r.json()["found"])
        self.assertEqual(len(self.lookup.calls), 1)

    def test_info_inconnue_cachee(self):
        self.lookup.result = NOT_FOUND
        r = self.client.get("/api/disc/info")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertFalse(body["found"])
        self.assertEqual(body["reason"], "unknown")
        self.assertEqual(body["titles"], [])
        self.assertFalse(body["cover"])
        self.client.get("/api/disc/info")
        self.assertEqual(len(self.lookup.calls), 1)

    def test_info_hors_ligne_pas_cachee(self):
        self.lookup.error = meta.MetaError("le service ne répond pas : test")
        r = self.client.get("/api/disc/info")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.json()["found"])
        self.assertEqual(r.json()["reason"], "offline")
        # Pas de réponse gardée : la prochaine demande relance la recherche.
        self.lookup.error = None
        r = self.client.get("/api/disc/info")
        self.assertEqual(len(self.lookup.calls), 2)
        self.assertTrue(r.json()["found"])
        self.assertEqual(r.json()["reason"], "")

    def test_info_disque_change(self):
        self.client.get("/api/disc/info")
        changed = fake_toc()
        changed["id"] = "cafe0001"
        changed["tracks"] = [{"number": 1, "sectors": 5, "begin": 0, "seconds": 0.07}]
        app._toc = changed
        r = self.client.get("/api/disc/info")
        self.assertEqual(r.json()["id"], "cafe0001")
        self.assertEqual(len(self.lookup.calls), 2)
        self.assertEqual(self.lookup.calls[1], changed["tracks"])

    def test_info_sans_disque_404(self):
        self.disc_present = False
        r = self.client.get("/api/disc/info")
        self.assertEqual(r.status_code, 404)
        self.assertEqual(self.lookup.calls, [])

    def test_pochette_200(self):
        self.client.get("/api/disc/info")
        r = self.client.get("/api/cover/deadbeef")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["content-type"], "image/jpeg")
        self.assertEqual(r.content, JPEG)
        self.assertEqual(self.cover.calls, ["mbid-1"])

    def test_pochette_gardee(self):
        self.client.get("/api/disc/info")
        self.client.get("/api/cover/deadbeef")
        r = self.client.get("/api/cover/deadbeef")
        self.assertEqual(r.content, JPEG)
        self.assertEqual(self.cover.calls, ["mbid-1"])

    def test_pochette_absente_pas_gardee(self):
        self.cover.data = None
        self.client.get("/api/disc/info")
        r = self.client.get("/api/cover/deadbeef")
        self.assertEqual(r.status_code, 404)
        r = self.client.get("/api/cover/deadbeef")
        self.assertEqual(r.status_code, 404)
        self.assertEqual(self.cover.calls, ["mbid-1", "mbid-1"])

    def test_pochette_autre_disque_404(self):
        self.client.get("/api/disc/info")
        r = self.client.get("/api/cover/ffffffff")
        self.assertEqual(r.status_code, 404)
        self.assertEqual(self.cover.calls, [])

    def test_pochette_sans_cover_release_404(self):
        self.lookup.result = {**FOUND, "cover_release": None}
        self.client.get("/api/disc/info")
        r = self.client.get("/api/cover/deadbeef")
        self.assertEqual(r.status_code, 404)
        self.assertEqual(self.cover.calls, [])

    def test_pochette_avant_info_404(self):
        r = self.client.get("/api/cover/deadbeef")
        self.assertEqual(r.status_code, 404)
        self.assertEqual(self.cover.calls, [])
        self.assertEqual(self.lookup.calls, [])


if __name__ == "__main__":
    unittest.main()
