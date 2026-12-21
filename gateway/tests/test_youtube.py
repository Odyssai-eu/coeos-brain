"""Tests de gateway/youtube.py : stdlib seulement, sans reseau ni dependance installee."""
from __future__ import annotations

import json
import sys
import types
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

GATEWAY_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(GATEWAY_DIR))

import convert  # noqa: E402
import youtube  # noqa: E402
from convert import ConversionError  # noqa: E402

VID = "dQw4w9WgXcQ"
SNIPPETS = [
    {"text": "Bonjour", "start": 1.0, "duration": 2.0},
    {"text": "monde", "start": 4.0, "duration": 3.5},
]


class RequestException(Exception):
    """Faux requests.RequestException : seul le nom de la classe compte."""


class FakeSession:
    """Faux requests.Session : enregistre les appels de request()."""

    def __init__(self):
        self.calls = []
        self.closed = False

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return "reponse"

    def close(self):
        self.closed = True


def fake_modules(api_class):
    requests = types.ModuleType("requests")
    requests.Session = FakeSession
    requests.RequestException = RequestException
    yta = types.ModuleType("youtube_transcript_api")
    yta.YouTubeTranscriptApi = api_class
    return {"requests": requests, "youtube_transcript_api": yta}


def fake_api(tracks=(), error=None, sessions=None):
    class FakeApi:
        def __init__(self, http_client=None):
            if sessions is not None:
                sessions.append(http_client)

        def list(self, vid):
            if error is not None:
                raise error
            return list(tracks)

    return FakeApi


def track(lang="fr", generated=False, snippets=SNIPPETS, error=None):
    def fetch():
        if error is not None:
            raise error
        return SimpleNamespace(to_raw_data=lambda: snippets)

    return SimpleNamespace(language_code=lang, is_generated=generated, fetch=fetch)


def piste(lang, generated=False):
    return SimpleNamespace(language_code=lang, is_generated=generated)


def make_error(name, base=Exception):
    return type(name, (base,), {})


def reponse(body: bytes):
    """Faux contexte urlopen : read() rend body."""
    cm = mock.MagicMock()
    cm.__enter__.return_value.read.return_value = body
    cm.__exit__.return_value = False
    return cm


class VideoIdTests(unittest.TestCase):

    def test_adresses_acceptees(self):
        cases = [
            ("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=43s&list=PL1", VID),
            ("https://youtube.com/watch?feature=share&v=dQw4w9WgXcQ", VID),
            ("https://www.youtube.com/watch?v=dQw4w9WgXcQ&v=AAAAAAAAAAA", VID),
            ("https://www.youtube.com/watch/?v=dQw4w9WgXcQ", VID),
            ("https://youtu.be/dQw4w9WgXcQ?si=abc123", VID),
            ("https://www.youtube.com/shorts/dQw4w9WgXcQ", VID),
            ("https://www.youtube.com/embed/dQw4w9WgXcQ", VID),
            ("https://www.youtube.com/live/dQw4w9WgXcQ", VID),
            ("https://www.youtube.com/v/dQw4w9WgXcQ", VID),
            ("https://m.youtube.com/watch?v=dQw4w9WgXcQ", VID),
            ("https://music.youtube.com/watch?v=dQw4w9WgXcQ", VID),
            ("https://WWW.YouTube.COM/watch?v=dQw4w9WgXcQ", VID),
            ("https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ", VID),
            ("https://www.youtube.com./watch?v=dQw4w9WgXcQ", VID),
        ]
        for url, expected in cases:
            with self.subTest(url=url):
                self.assertEqual(youtube.video_id(url), expected)

    def test_adresses_refusees(self):
        urls = [
            "https://www.youtube.com/playlist?list=PL123",
            "https://www.youtube.com/@nom",
            "https://www.youtube.com/",
            "https://www.youtube.com/watch?list=PL123",
            "https://www.youtube.com/watch?v=",
            "https://notyoutube.com/watch?v=dQw4w9WgXcQ",
            "https://youtube.com.evil.com/watch?v=dQw4w9WgXcQ",
            "https://www.youtube.com/watch?v=dQw4w9WgXc",
            "https://www.youtube.com/watch?v=dQw4w9WgXcQQ",
            "https://www.youtube.com/watch?v=dQw4w9Wg!cQ",
            "ftp://www.youtube.com/watch?v=dQw4w9WgXcQ",
            "www.youtube.com/watch?v=dQw4w9WgXcQ",
            "https://youtu.be/",
            "http://[",
            "",
        ]
        for url in urls:
            with self.subTest(url=url):
                self.assertIsNone(youtube.video_id(url))

    def test_valeurs_non_chaine(self):
        for value in [None, 42, b"https://youtu.be/dQw4w9WgXcQ", ["https://youtu.be/dQw4w9WgXcQ"]]:
            with self.subTest(value=value):
                self.assertIsNone(youtube.video_id(value))


class WatchUrlTests(unittest.TestCase):

    def test_sans_temps(self):
        self.assertEqual(youtube.watch_url(VID), "https://www.youtube.com/watch?v=dQw4w9WgXcQ")

    def test_avec_temps(self):
        self.assertEqual(youtube.watch_url(VID, 62),
                         "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=62s")

    def test_temps_zero(self):
        self.assertEqual(youtube.watch_url(VID, 0),
                         "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=0s")


class ClockTests(unittest.TestCase):

    def test_formats(self):
        cases = [
            (0, "0:00"),
            (5, "0:05"),
            (65, "1:05"),
            (3599, "59:59"),
            (3600, "1:00:00"),
            (3723.9, "1:02:03"),
            (-4, "0:00"),
            (-0.5, "0:00"),
        ]
        for seconds, expected in cases:
            with self.subTest(seconds=seconds):
                self.assertEqual(youtube.clock(seconds), expected)


class PickTrackTests(unittest.TestCase):

    def test_liste_vide(self):
        self.assertIsNone(youtube.pick_track([]))

    def test_auto_et_redigee_de_meme_base(self):
        manual_us = piste("en-US")
        tracks = [piste("fr"), manual_us, piste("en", generated=True)]
        self.assertIs(youtube.pick_track(tracks), manual_us)

    def test_auto_sans_redigee_de_meme_base(self):
        auto = piste("de", generated=True)
        tracks = [piste("fr"), auto]
        self.assertIs(youtube.pick_track(tracks), auto)

    def test_auto_seule(self):
        auto = piste("en", generated=True)
        self.assertIs(youtube.pick_track([auto]), auto)

    def test_base_en_majuscules(self):
        manual = piste("en")
        tracks = [manual, piste("EN", generated=True)]
        self.assertIs(youtube.pick_track(tracks), manual)

    def test_sans_auto_prefere_fr(self):
        fr = piste("fr")
        tracks = [piste("en"), fr]
        self.assertIs(youtube.pick_track(tracks), fr)

    def test_sans_auto_sinon_en(self):
        en_gb = piste("en-GB")
        tracks = [piste("de"), en_gb]
        self.assertIs(youtube.pick_track(tracks), en_gb)

    def test_sans_auto_sinon_premiere(self):
        first = piste("de")
        tracks = [first, piste("es")]
        self.assertIs(youtube.pick_track(tracks), first)


class ParagraphsTests(unittest.TestCase):

    def test_decoupe_a_60_secondes(self):
        snippets = [
            {"text": "a", "start": 0.0, "duration": 1.0},
            {"text": "b", "start": 10.0, "duration": 1.0},
            {"text": "c", "start": 59.9, "duration": 1.0},
            {"text": "d", "start": 60.0, "duration": 1.0},
            {"text": "e", "start": 130.0, "duration": 1.0},
        ]
        self.assertEqual(youtube.paragraphs(snippets),
                         [(0.0, "a b c"), (60.0, "d"), (130.0, "e")])

    def test_span_personnalise(self):
        snippets = [{"text": "a", "start": 0.0, "duration": 1.0},
                    {"text": "b", "start": 10.0, "duration": 1.0}]
        self.assertEqual(youtube.paragraphs(snippets, span=10),
                         [(0.0, "a"), (10.0, "b")])

    def test_nettoyage_des_retours_ligne(self):
        snippets = [{"text": "  un\n\tdeux  \n trois", "start": 2.5, "duration": 1.0}]
        self.assertEqual(youtube.paragraphs(snippets), [(2.5, "un deux trois")])

    def test_extraits_vides_ignores(self):
        snippets = [
            {"text": " \n ", "start": 0.0, "duration": 1.0},
            {"text": "", "start": 1.0, "duration": 1.0},
            {"text": "x", "start": 5.0, "duration": 1.0},
        ]
        self.assertEqual(youtube.paragraphs(snippets), [(5.0, "x")])

    def test_liste_vide(self):
        self.assertEqual(youtube.paragraphs([]), [])


class RenderTests(unittest.TestCase):

    def test_sortie_exacte(self):
        snippets = [
            {"text": "Bonjour\n tout le monde", "start": 1.2, "duration": 2.0},
            {"text": "suite", "start": 62.5, "duration": 3.0},
        ]
        expected = (
            "Vidéo YouTube : https://www.youtube.com/watch?v=abcdefghijk\n"
            "\n"
            "Chaîne : Ma chaîne. Durée : 1:05. Sous-titres : fr, rédigés.\n"
            "\n"
            "## Transcription\n"
            "\n"
            "[0:01](https://www.youtube.com/watch?v=abcdefghijk&t=1s) Bonjour tout le monde\n"
            "\n"
            "[1:02](https://www.youtube.com/watch?v=abcdefghijk&t=62s) suite\n"
        )
        self.assertEqual(
            youtube.render("abcdefghijk", "Ma chaîne", "fr", False, snippets), expected)

    def test_sans_chaine(self):
        out = youtube.render(VID, "", "fr", False, SNIPPETS)
        self.assertEqual(out.split("\n")[2],
                         "Durée : 0:07. Sous-titres : fr, rédigés.")

    def test_automatique(self):
        out = youtube.render(VID, "Chaine", "en", True, SNIPPETS)
        self.assertIn("Chaîne : Chaine. Durée : 0:07. Sous-titres : en, automatiques.", out)

    def test_sans_extrait(self):
        out = youtube.render(VID, "Chaine", "fr", False, [])
        self.assertIn("Durée : 0:00.", out)

    def test_fin_par_un_seul_retour_ligne(self):
        out = youtube.render(VID, "Chaine", "fr", False, SNIPPETS)
        self.assertTrue(out.endswith("\n"))
        self.assertFalse(out.endswith("\n\n"))


class FetchMetaTests(unittest.TestCase):

    def test_succes(self):
        body = b'{"title": " Titre\\n long ", "author_name": "Ma  chaine"}'
        with mock.patch("urllib.request.urlopen", return_value=reponse(body)) as urlopen:
            result = youtube.fetch_meta(VID)
        self.assertEqual(result, ("Titre long", "Ma chaine"))
        request = urlopen.call_args.args[0]
        self.assertEqual(
            request.full_url,
            "https://www.youtube.com/oembed?format=json&url="
            "https%3A%2F%2Fwww.youtube.com%2Fwatch%3Fv%3DdQw4w9WgXcQ")
        self.assertEqual(request.get_header("User-agent"), convert.USER_AGENT)
        self.assertEqual(urlopen.call_args.kwargs["timeout"], 30)

    def test_champs_absents(self):
        with mock.patch("urllib.request.urlopen", return_value=reponse(b"{}")):
            self.assertEqual(youtube.fetch_meta(VID), ("", ""))

    def test_http_401(self):
        err = urllib.error.HTTPError("https://www.youtube.com/oembed", 401, "Unauthorized", None, None)
        with mock.patch("urllib.request.urlopen", side_effect=err):
            self.assertEqual(youtube.fetch_meta(VID), ("", ""))

    def test_erreur_reseau(self):
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("panne")):
            self.assertEqual(youtube.fetch_meta(VID), ("", ""))

    def test_delai_depasse(self):
        with mock.patch("urllib.request.urlopen", side_effect=TimeoutError()):
            self.assertEqual(youtube.fetch_meta(VID), ("", ""))

    def test_json_illisible(self):
        with mock.patch("urllib.request.urlopen", return_value=reponse(b"pas du json")):
            self.assertEqual(youtube.fetch_meta(VID), ("", ""))

    def test_reponse_non_objet(self):
        with mock.patch("urllib.request.urlopen", return_value=reponse(b'["titre"]')):
            self.assertEqual(youtube.fetch_meta(VID), ("", ""))


class FetchTranscriptTests(unittest.TestCase):

    def run_fetch(self, api_class):
        with mock.patch.dict(sys.modules, fake_modules(api_class)):
            return youtube.fetch_transcript(VID)

    def test_succes(self):
        api = fake_api(tracks=[track("en", generated=True)])
        self.assertEqual(self.run_fetch(api), ("en", True, SNIPPETS))

    def test_client_timeout_par_defaut(self):
        sessions = []
        self.run_fetch(fake_api(tracks=[track()], sessions=sessions))
        sessions[0].request("GET", "https://www.youtube.com/api")
        self.assertEqual(sessions[0].calls[-1][2]["timeout"], 30)

    def test_client_timeout_explicite_respecte(self):
        sessions = []
        self.run_fetch(fake_api(tracks=[track()], sessions=sessions))
        sessions[0].request("GET", "https://www.youtube.com/api", timeout=5)
        self.assertEqual(sessions[0].calls[-1][2]["timeout"], 5)

    def test_session_fermee_apres_succes(self):
        sessions = []
        self.run_fetch(fake_api(tracks=[track()], sessions=sessions))
        self.assertTrue(sessions[0].closed)

    def test_session_fermee_en_cas_derreur(self):
        sessions = []
        exc = make_error("VideoUnavailable")("boom")
        with self.assertRaises(ConversionError):
            self.run_fetch(fake_api(error=exc, sessions=sessions))
        self.assertTrue(sessions[0].closed)

    def test_erreurs_traduites(self):
        cases = [
            (make_error("TranscriptsDisabled"), "Vidéo sans sous-titres : rien à transcrire."),
            (make_error("NoTranscriptFound"), "Vidéo sans sous-titres : rien à transcrire."),
            (make_error("VideoUnavailable"),
             "Vidéo introuvable ou illisible (privée, retirée ou en direct)."),
            (make_error("InvalidVideoId"),
             "Vidéo introuvable ou illisible (privée, retirée ou en direct)."),
            (make_error("VideoUnplayable"),
             "Vidéo introuvable ou illisible (privée, retirée ou en direct)."),
            (make_error("AgeRestricted"),
             "Vidéo soumise à une limite d'âge : YouTube exige un compte connecté."),
            (make_error("RequestBlocked"),
             "YouTube refuse pour le moment les demandes de la box : relancer plus tard."),
            (make_error("IpBlocked"),
             "YouTube refuse pour le moment les demandes de la box : relancer plus tard."),
            (RequestException, "YouTube injoignable : relancer plus tard."),
            (make_error("ErreurInconnue"),
             "Sous-titres illisibles : YouTube a peut-être changé. "
             "Relancer plus tard ou mettre la box à jour."),
        ]
        for cls, message in cases:
            with self.subTest(cls=cls.__name__):
                exc = cls("boom")
                with self.assertRaises(ConversionError) as ctx:
                    self.run_fetch(fake_api(error=exc))
                self.assertEqual(str(ctx.exception), message)
                self.assertIs(ctx.exception.__cause__, exc)

    def test_sous_classe_dune_classe_connue(self):
        base = make_error("TranscriptsDisabled")
        sous_classe = make_error("SousClasse", base)
        with self.assertRaises(ConversionError) as ctx:
            self.run_fetch(fake_api(error=sous_classe("boom")))
        self.assertEqual(str(ctx.exception), "Vidéo sans sous-titres : rien à transcrire.")

    def test_erreur_a_la_recuperation_des_extraits(self):
        api = fake_api(tracks=[track(error=make_error("ErreurInconnue")("x"))])
        with self.assertRaises(ConversionError) as ctx:
            self.run_fetch(api)
        self.assertEqual(
            str(ctx.exception),
            "Sous-titres illisibles : YouTube a peut-être changé. "
            "Relancer plus tard ou mettre la box à jour.")

    def test_aucune_piste(self):
        with self.assertRaises(ConversionError) as ctx:
            self.run_fetch(fake_api(tracks=()))
        self.assertEqual(str(ctx.exception), "Vidéo sans sous-titres : rien à transcrire.")
        self.assertIsNone(ctx.exception.__cause__)

    def test_extraits_vides(self):
        with self.assertRaises(ConversionError) as ctx:
            self.run_fetch(fake_api(tracks=[track(snippets=[])]))
        self.assertEqual(str(ctx.exception), "Vidéo sans sous-titres : rien à transcrire.")

    def test_modules_absents(self):
        with mock.patch.dict(sys.modules, {"requests": None, "youtube_transcript_api": None}):
            with self.assertRaises(ConversionError) as ctx:
                youtube.fetch_transcript(VID)
        self.assertEqual(str(ctx.exception), "outil absent : youtube-transcript-api")


class ConvertTests(unittest.TestCase):

    def setUp(self):
        patcher_transcript = mock.patch.object(
            youtube, "fetch_transcript", return_value=("fr", False, SNIPPETS))
        patcher_meta = mock.patch.object(
            youtube, "fetch_meta", return_value=("Titre", "Chaine"))
        self.fetch_transcript = patcher_transcript.start()
        self.fetch_meta = patcher_meta.start()
        self.addCleanup(patcher_transcript.stop)
        self.addCleanup(patcher_meta.stop)

    def test_resultat_complet(self):
        result = youtube.convert(VID)
        self.assertEqual(result.title, "Titre")
        self.assertEqual(result.original_name, "transcription.json")
        self.assertEqual(
            result.markdown,
            "Vidéo YouTube : https://www.youtube.com/watch?v=dQw4w9WgXcQ\n"
            "\n"
            "Chaîne : Chaine. Durée : 0:07. Sous-titres : fr, rédigés.\n"
            "\n"
            "## Transcription\n"
            "\n"
            "[0:01](https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=1s) Bonjour monde\n")

    def test_original_bytes_relus(self):
        self.fetch_meta.return_value = ("Été", "Chaine")
        result = youtube.convert(VID)
        self.assertIn("Été".encode("utf-8"), result.original_bytes)
        self.assertEqual(json.loads(result.original_bytes.decode("utf-8")), {
            "video_id": VID,
            "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            "title": "Été",
            "channel": "Chaine",
            "language": "fr",
            "generated": False,
            "snippets": SNIPPETS,
        })

    def test_titre_de_repli(self):
        self.fetch_meta.return_value = ("", "Chaine")
        result = youtube.convert(VID)
        self.assertEqual(result.title, "Vidéo YouTube dQw4w9WgXcQ")

    def test_erreur_de_transcription_traverse(self):
        self.fetch_transcript.side_effect = ConversionError("sans sous-titres")
        with self.assertRaises(ConversionError) as ctx:
            youtube.convert(VID)
        self.assertEqual(str(ctx.exception), "sans sous-titres")
        self.fetch_meta.assert_not_called()


if __name__ == "__main__":
    unittest.main()
