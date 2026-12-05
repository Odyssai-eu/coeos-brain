import re
import struct
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import disc  # noqa: E402

SAMPLE = """cdparanoia III release 10.2 (September 11, 2008)


Table of contents (audio tracks only):
track        length               begin        copy pre ch
===========================================================
  1.    18485 [04:06.35]        0 [00:00.00]    no   no  2
  2.    17625 [03:55.00]    18485 [04:06.35]    no   no  2
  3.    18365 [04:04.65]    36110 [08:01.35]    no   no  2
 12.    29152 [06:28.52]   199145 [44:15.20]    no   no  2
TOTAL  228297 [50:43.72]    (audio only)
"""

NO_DISC = """cdparanoia III release 10.2 (September 11, 2008)

Table of contents (audio tracks only):
TOTAL  0 [00:00.00]    (audio only)
"""


def fake_run(code, text):
    calls = []

    def run(*args, **kwargs):
        calls.append(args)
        return code, text

    run.calls = calls
    return run


class ParseTocTest(unittest.TestCase):
    def test_sample(self):
        tracks = disc.parse_toc(SAMPLE)
        self.assertEqual(len(tracks), 4)
        self.assertEqual(tracks[0], {"number": 1, "sectors": 18485, "begin": 0, "seconds": 246.47})
        self.assertEqual(tracks[1], {"number": 2, "sectors": 17625, "begin": 18485, "seconds": 235.0})
        self.assertEqual(tracks[2], {"number": 3, "sectors": 18365, "begin": 36110, "seconds": 244.87})
        self.assertEqual(tracks[3], {"number": 12, "sectors": 29152, "begin": 199145, "seconds": 388.69})

    def test_no_track(self):
        self.assertEqual(disc.parse_toc(NO_DISC), [])
        self.assertEqual(disc.parse_toc(""), [])


class TocTest(unittest.TestCase):
    def test_disc_present(self):
        run = fake_run(0, SAMPLE)
        result = disc.toc(run=run, ready=lambda: True)
        tracks = disc.parse_toc(SAMPLE)
        self.assertEqual(run.calls, [("-Q", "-d", disc.DEVICE)])
        self.assertTrue(result["present"])
        self.assertEqual(result["id"], disc.disc_id(tracks))
        self.assertEqual(result["tracks"], tracks)
        self.assertEqual(result["seconds"], round((18485 + 17625 + 18365 + 29152) / 75, 2))

    def test_no_disc(self):
        result = disc.toc(run=fake_run(1, NO_DISC), ready=lambda: True)
        self.assertEqual(result, {"present": False, "id": None, "tracks": [], "seconds": 0})

    def test_lecteur_vide_cdparanoia_n_est_pas_lance(self):
        # cdparanoia ouvre le lecteur d une facon qui ravale un disque ejecte :
        # sans disque charge, on ne le lance pas.
        run = fake_run(0, SAMPLE)
        result = disc.toc(run=run, ready=lambda: False)
        self.assertEqual(run.calls, [])
        self.assertFalse(result["present"])


class DiscIdTest(unittest.TestCase):
    def test_stable_and_distinct(self):
        a = disc.parse_toc(SAMPLE)
        b = disc.parse_toc(SAMPLE)
        other = [dict(t, begin=t["begin"] + 1) for t in a]
        self.assertEqual(disc.disc_id(a), disc.disc_id(b))
        self.assertNotEqual(disc.disc_id(a), disc.disc_id(other))
        self.assertEqual(len(disc.disc_id(a)), 8)
        int(disc.disc_id(a), 16)


class WavHeaderTest(unittest.TestCase):
    def test_fields(self):
        h = disc.wav_header(1000)
        self.assertEqual(len(h), 44)
        self.assertEqual(h[:4], b"RIFF")
        self.assertEqual(h[8:12], b"WAVE")
        self.assertEqual(h[12:16], b"fmt ")
        self.assertEqual(h[36:40], b"data")
        riff_size, = struct.unpack("<I", h[4:8])
        self.assertEqual(riff_size, 36 + 1000)
        fields = struct.unpack("<4sI4s4sIHHIIHH4sI", h)
        self.assertEqual(fields[4], 16)        # taille du bloc fmt
        self.assertEqual(fields[5], 1)         # PCM
        self.assertEqual(fields[6], 2)         # stéréo
        self.assertEqual(fields[7], 44100)     # fréquence
        self.assertEqual(fields[8], 176400)    # octets par seconde
        self.assertEqual(fields[9], 4)         # alignement
        self.assertEqual(fields[10], 16)       # bits par échantillon
        self.assertEqual(fields[12], 1000)     # taille des données


class ParseRangeTest(unittest.TestCase):
    SIZE = 10000

    def test_whole_file(self):
        full = (0, self.SIZE - 1)
        self.assertEqual(disc.parse_range(None, self.SIZE), full)
        self.assertEqual(disc.parse_range("", self.SIZE), full)
        self.assertEqual(disc.parse_range("bytes=0-", self.SIZE), full)
        self.assertEqual(disc.parse_range("bytes=-", self.SIZE), full)
        self.assertEqual(disc.parse_range("n'importe quoi", self.SIZE), full)
        self.assertEqual(disc.parse_range("bytes=0-1,5-6", self.SIZE), full)

    def test_bounded(self):
        self.assertEqual(disc.parse_range("bytes=100-199", self.SIZE), (100, 199))

    def test_end_clamped(self):
        self.assertEqual(disc.parse_range("bytes=9000-99999", self.SIZE), (9000, 9999))

    def test_suffix(self):
        self.assertEqual(disc.parse_range("bytes=-500", self.SIZE), (9500, 9999))
        self.assertEqual(disc.parse_range("bytes=-20000", self.SIZE), (0, 9999))

    def test_errors(self):
        for header in ("bytes=10000-", "bytes=5-3", "bytes=-0"):
            with self.subTest(header=header):
                with self.assertRaises(disc.RangeError):
                    disc.parse_range(header, self.SIZE)

    def test_is_range(self):
        self.assertTrue(disc.is_range("bytes=0-"))
        self.assertTrue(disc.is_range("bytes=-500"))
        self.assertFalse(disc.is_range(None))
        self.assertFalse(disc.is_range("bytes=-"))
        self.assertFalse(disc.is_range("n'importe quoi"))


TRACK = {"number": 1, "sectors": 3, "begin": 0, "seconds": 0.04}
TRACK_SIZE = 44 + 3 * 2352  # 7100


class PlanTest(unittest.TestCase):
    def test_track_size(self):
        self.assertEqual(disc.track_size(TRACK), TRACK_SIZE)

    def test_whole_file(self):
        p = disc.plan(TRACK, 0, TRACK_SIZE - 1)
        self.assertEqual(p["head"], disc.wav_header(3 * 2352))
        self.assertEqual((p["first"], p["last"], p["skip"], p["take"]), (0, 2, 0, 7056))

    def test_header_only(self):
        p = disc.plan(TRACK, 0, 43)
        self.assertEqual(p["head"], disc.wav_header(3 * 2352))
        self.assertEqual((p["first"], p["last"], p["skip"], p["take"]), (None, None, 0, 0))

    def test_straddles_header_and_sound(self):
        p = disc.plan(TRACK, 40, 100)
        self.assertEqual(p["head"], disc.wav_header(3 * 2352)[40:44])
        self.assertEqual((p["first"], p["last"], p["skip"], p["take"]), (0, 0, 0, 57))

    def test_mid_sector(self):
        start, end = 44 + 1000, 44 + 2852
        p = disc.plan(TRACK, start, end)
        self.assertEqual(p["head"], b"")
        self.assertEqual((p["first"], p["last"], p["skip"], p["take"]), (0, 1, 1000, 1853))

    def test_mid_second_sector(self):
        start, end = 44 + 2352 + 10, 44 + 2352 + 20
        p = disc.plan(TRACK, start, end)
        self.assertEqual((p["first"], p["last"], p["skip"], p["take"]), (1, 1, 10, 11))

    def test_last_byte(self):
        p = disc.plan(TRACK, TRACK_SIZE - 1, TRACK_SIZE - 1)
        self.assertEqual(p["head"], b"")
        self.assertEqual((p["first"], p["last"], p["skip"], p["take"]), (2, 2, 2351, 1))


def absolute_sound(lba, count):
    """Son attendu des secteurs lba..lba+count-1, indexé par octet absolu."""
    return bytes(p % 251 for p in range(lba * disc.SECTOR, (lba + count) * disc.SECTOR))


class ReadSectorsTest(unittest.TestCase):
    """disc.read_sectors sans vrai lecteur : os.open et os.close sont remplacés."""

    def setUp(self):
        self.reads = []
        self.fake_open = mock.patch.object(disc.os, "open", return_value=7)
        self.fake_close = mock.patch.object(disc.os, "close")
        self.open = self.fake_open.start()
        self.close = self.fake_close.start()
        self.addCleanup(self.fake_open.stop)
        self.addCleanup(self.fake_close.stop)

    def read(self, fd, lba, n):
        self.reads.append((fd, lba, n))
        return absolute_sound(lba, n)

    def test_decoupe_par_paquets_de_75_et_concatene(self):
        out = disc.read_sectors(1000, 160, read=self.read)
        self.assertEqual(self.reads, [(7, 1000, 75), (7, 1075, 75), (7, 1150, 10)])
        self.assertEqual(out, absolute_sound(1000, 160))
        self.assertEqual(len(out), 160 * disc.SECTOR)
        self.close.assert_called_once_with(7)

    def test_zero_secteur(self):
        out = disc.read_sectors(5, 0, read=self.read)
        self.assertEqual(out, b"")
        self.assertEqual(self.reads, [])

    def test_erreur_de_lecture_devient_discerror_et_ferme(self):
        def broken(fd, lba, n):
            raise OSError("E/S")

        with self.assertRaises(disc.DiscError):
            disc.read_sectors(5, 10, read=broken)
        self.close.assert_called_once_with(7)

    def test_erreur_d_ouverture_devient_discerror(self):
        self.open.side_effect = OSError("absent")
        with self.assertRaises(disc.DiscError):
            disc.read_sectors(5, 10, read=self.read)
        self.assertEqual(self.reads, [])
        self.close.assert_not_called()


class ReadAudioTest(unittest.TestCase):
    def test_appel_ioctl_cdromreadaudio(self):
        with mock.patch.object(disc.fcntl, "ioctl", return_value=0) as ioctl:
            out = disc.read_audio(7, 1234, 3)
        self.assertEqual(ioctl.call_count, 1)
        fd, request, arg = ioctl.call_args.args
        self.assertEqual(fd, 7)
        self.assertEqual(request, disc.CDROMREADAUDIO)
        self.assertEqual(len(arg), 24)
        lba, fmt, count, addr = struct.unpack("iBiP", arg)
        self.assertEqual((lba, fmt, count), (1234, disc.CDROM_LBA, 3))
        self.assertNotEqual(addr, 0)
        self.assertEqual(len(out), 3 * disc.SECTOR)


if __name__ == "__main__":
    unittest.main()
