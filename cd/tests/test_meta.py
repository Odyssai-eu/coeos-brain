import base64
import hashlib
import json
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import meta  # noqa: E402

TRACKS = [{"number": n, "begin": b, "sectors": s, "seconds": round(s / 75, 2)} for n, b, s in [
    (1, 0, 18485), (2, 18485, 17625), (3, 36110, 18365), (4, 54475, 19595),
    (5, 74070, 20185), (6, 94255, 15805), (7, 110060, 20842), (8, 130902, 7718),
    (9, 138620, 21517), (10, 160137, 16963), (11, 177100, 22045), (12, 199145, 29152)]]

DID = "H6ZE.0pcYWFvF5lp5GcSWmuSsu4-"
HUSH_ID = "1ae0468f-6eae-4c4e-aaf9-2b5e4d3aab57"

HUSH = {
    "id": DID, "sectors": 228447, "offsets": [150], "offset-count": 12,
    "releases": [
        {"id": HUSH_ID, "title": "The Hush", "date": "1999-05-10", "country": "GB",
         "artist-credit": [{"name": "Texas", "joinphrase": ""}],
         "cover-art-archive": {"front": True},
         "media": [{"position": 1, "format": "CD", "discs": [{"id": DID}],
                    "tracks": [{"position": 1, "title": "In Our Lifetime", "length": 246466},
                               {"position": 2, "title": "Tell Me the Answer"}]}]}]}


def fake_fetch(status, body=b""):
    calls = []

    def fetch(url, timeout=meta.TIMEOUT):
        calls.append(url)
        if isinstance(status, Exception):
            raise status
        return status, body

    fetch.calls = calls
    return fetch


def hush_copy(**changes):
    """Copie profonde de la réponse Hush, avec des champs de release remplacés."""
    body = json.loads(json.dumps(HUSH))
    body["releases"][0].update(changes)
    return body


class DiscIdTest(unittest.TestCase):
    def test_identifiant_reel(self):
        self.assertEqual(meta.disc_id(TRACKS), DID)

    def test_disque_une_piste(self):
        one = [{"number": 1, "begin": 0, "sectors": 20000, "seconds": 266.67}]
        # Premier 1, dernier 1, fin 20150, piste 1 à 150, champs 2..99 à zéro.
        key = "0101" + "%08X" % 20150 + "%08X" % 150 + "00000000" * 98
        digest = base64.b64encode(hashlib.sha1(key.encode("ascii")).digest()).decode("ascii")
        expected = digest.replace("+", ".").replace("/", "_").replace("=", "-")
        self.assertEqual(meta.disc_id(one), expected)
        self.assertEqual(len(expected), 28)
        self.assertNotEqual(expected, DID)


class TocQueryTest(unittest.TestCase):
    def test_valeur_reelle(self):
        q = meta.toc_query(TRACKS)
        self.assertTrue(q.startswith("1+12+228447+150+18635+"))
        self.assertEqual(len(q.split("+")), 15)

    def test_disque_une_piste(self):
        one = [{"number": 1, "begin": 0, "sectors": 20000, "seconds": 266.67}]
        self.assertEqual(meta.toc_query(one), "1+1+20150+150")


class ParseTest(unittest.TestCase):
    def test_cas_a(self):
        r = meta.parse(HUSH, DID, 2)
        self.assertEqual(r, {
            "album": "The Hush",
            "artist": "Texas",
            "year": "1999",
            "titles": ["In Our Lifetime", "Tell Me the Answer"],
            "cover_release": HUSH_ID,
        })

    def test_artistes_multiples_avec_joinphrase(self):
        body = hush_copy(**{"artist-credit": [
            {"name": "Texas", "joinphrase": " & "},
            {"name": "Sharleen Spiteri", "joinphrase": ""}]})
        self.assertEqual(meta.parse(body, DID, 2)["artist"], "Texas & Sharleen Spiteri")

    def test_bon_support_sur_double_cd(self):
        body = hush_copy(media=[
            {"position": 1, "discs": [{"id": "AUTRE"}],
             "tracks": [{"position": 1, "title": "a"}, {"position": 2, "title": "b"}]},
            {"position": 2, "discs": [{"id": DID}],
             "tracks": [{"position": 1, "title": "c"}, {"position": 2, "title": "d"},
                        {"position": 3, "title": "e"}]},
        ])
        self.assertEqual(meta.parse(body, DID, 3)["titles"], ["c", "d", "e"])

    def test_repli_sur_le_nombre_de_pistes(self):
        body = hush_copy(media=[
            {"position": 1, "discs": [{"id": "X"}],
             "tracks": [{"position": 1, "title": "a"}, {"position": 2, "title": "b"}]},
            {"position": 2, "discs": [{"id": "Y"}],
             "tracks": [{"position": 1, "title": "c"}, {"position": 2, "title": "d"},
                        {"position": 3, "title": "e"}]},
        ])
        self.assertEqual(meta.parse(body, DID, 3)["titles"], ["c", "d", "e"])

    def test_pochette_prise_sur_une_autre_release(self):
        body = {"releases": [
            {"id": "R1", "title": "Premier", "media": [{"discs": [{"id": DID}], "tracks": []}],
             "artist-credit": [{"name": "A", "joinphrase": ""}]},
            {"id": "R2", "title": "Second", "media": [{"discs": [{"id": DID}], "tracks": []}],
             "cover-art-archive": {"front": True}},
        ]}
        r = meta.parse(body, DID, 0)
        self.assertEqual(r["album"], "Premier")
        self.assertEqual(r["cover_release"], "R2")

    def test_titres_vides_si_nombre_different(self):
        r = meta.parse(HUSH, DID, 3)
        self.assertEqual(r["titles"], [])
        self.assertEqual(r["album"], "The Hush")

    def test_titre_manquant_donne_titres_vides(self):
        body = hush_copy(media=[{"discs": [{"id": DID}], "tracks": [
            {"position": 1, "title": "a"}, {"position": 2, "title": ""}]}])
        self.assertEqual(meta.parse(body, DID, 2)["titles"], [])

    def test_annee_absente(self):
        self.assertEqual(meta.parse(hush_copy(date=None), DID, 2)["year"], "")
        body = hush_copy()
        del body["releases"][0]["date"]
        self.assertEqual(meta.parse(body, DID, 2)["year"], "")

    def test_annee_garbage(self):
        self.assertEqual(meta.parse(hush_copy(date="XE"), DID, 2)["year"], "")
        self.assertEqual(meta.parse(hush_copy(date="XE99-01-01"), DID, 2)["year"], "")

    def test_toutes_releases_ecartees(self):
        body = hush_copy(media=[{"discs": [{"id": "X"}], "tracks": [{"title": "a"}]}])
        self.assertIsNone(meta.parse(body, DID, 2))

    def test_cas_b_cd_stub(self):
        body = {"title": "Stub", "artist": "Band",
                "tracks": [{"title": "a"}, {"title": "b"}]}
        self.assertEqual(meta.parse(body, DID, 2), {
            "album": "Stub", "artist": "Band", "year": "",
            "titles": ["a", "b"], "cover_release": None})

    def test_cas_b_titres_vides_si_nombre_different(self):
        body = {"title": "Stub", "artist": "Band", "tracks": [{"title": "a"}]}
        self.assertEqual(meta.parse(body, DID, 2)["titles"], [])

    def test_rien_d_utilisable(self):
        self.assertIsNone(meta.parse({}, DID, 2))
        self.assertIsNone(meta.parse({"releases": []}, DID, 2))


class LookupTest(unittest.TestCase):
    def test_trouve(self):
        fetch = fake_fetch(200, json.dumps(HUSH).encode("utf-8"))
        r = meta.lookup(TRACKS, fetch=fetch)
        self.assertTrue(r["found"])
        self.assertEqual(r["album"], "The Hush")
        url = fetch.calls[0]
        self.assertIn(DID, url)
        self.assertIn("toc=1+12+228447", url)

    def test_absent_404(self):
        r = meta.lookup(TRACKS, fetch=fake_fetch(404))
        self.assertEqual(r, {"found": False, "album": "", "artist": "", "year": "",
                             "titles": [], "cover_release": None})

    def test_json_invalide(self):
        r = meta.lookup(TRACKS, fetch=fake_fetch(200, b"<html>pas du json"))
        self.assertFalse(r["found"])

    def test_json_pas_un_objet(self):
        r = meta.lookup(TRACKS, fetch=fake_fetch(200, b"[1, 2]"))
        self.assertFalse(r["found"])

    def test_503_leve_metaerror(self):
        with self.assertRaises(meta.MetaError):
            meta.lookup(TRACKS, fetch=fake_fetch(503))

    def test_metaerror_du_fetch_se_propage(self):
        with self.assertRaises(meta.MetaError):
            meta.lookup(TRACKS, fetch=fake_fetch(meta.MetaError("coupé")))


class CoverTest(unittest.TestCase):
    MBID = "1ae0468f-6eae-4c4e-aaf9-2b5e4d3aab57"

    def test_image(self):
        fetch = fake_fetch(200, b"\xff\xd8jpeg")
        self.assertEqual(meta.cover(self.MBID, fetch=fetch), b"\xff\xd8jpeg")
        self.assertIn(self.MBID, fetch.calls[0])

    def test_404(self):
        self.assertIsNone(meta.cover(self.MBID, fetch=fake_fetch(404)))

    def test_corps_vide(self):
        self.assertIsNone(meta.cover(self.MBID, fetch=fake_fetch(200, b"")))

    def test_metaerror_avale(self):
        self.assertIsNone(meta.cover(self.MBID, fetch=fake_fetch(meta.MetaError("coupé"))))


class FetchTest(unittest.TestCase):
    def test_reponse_200_avec_user_agent(self):
        resp = mock.MagicMock()
        resp.__enter__.return_value.status = 200
        resp.__enter__.return_value.read.return_value = b"abc"
        with mock.patch("urllib.request.urlopen", return_value=resp) as opener:
            self.assertEqual(meta.fetch("https://exemple.test/x"), (200, b"abc"))
        req = opener.call_args.args[0]
        self.assertEqual(req.full_url, "https://exemple.test/x")
        self.assertEqual(req.get_header("User-agent"), meta.USER_AGENT)

    def test_http_404_rend_le_code(self):
        err = urllib.error.HTTPError("https://exemple.test/x", 404, "Not Found", None, None)
        with mock.patch("urllib.request.urlopen", side_effect=err):
            self.assertEqual(meta.fetch("https://exemple.test/x"), (404, b""))

    def test_urlerror_leve_metaerror(self):
        err = urllib.error.URLError("hôte introuvable")
        with mock.patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(meta.MetaError):
                meta.fetch("https://exemple.test/x")

    def test_timeout_leve_metaerror(self):
        with mock.patch("urllib.request.urlopen", side_effect=TimeoutError()):
            with self.assertRaises(meta.MetaError):
                meta.fetch("https://exemple.test/x")


if __name__ == "__main__":
    unittest.main()
