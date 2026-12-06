"""Tests de gateway/convert.py : stdlib seulement, sans reseau ni outil externe."""
from __future__ import annotations

import email.message
import io
import json
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

GATEWAY_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(GATEWAY_DIR))

import config  # noqa: E402
import convert  # noqa: E402
from convert import ConversionError  # noqa: E402

OCR_UNSET = {"url": "https://ocr.example.test/v1", "model": "", "key": ""}
OCR_SET = {"url": "https://ocr.example.test/v1", "model": "vision-test", "key": ""}


class FakeResponse:
    """Reponse urllib minimale : read(n), headers, usage en context manager."""

    def __init__(self, body: bytes, content_type: str | None = None):
        self._body = body
        self.headers = email.message.Message()
        if content_type is not None:
            self.headers["Content-Type"] = content_type

    def read(self, amount: int = -1) -> bytes:
        if amount is None or amount < 0:
            return self._body
        return self._body[:amount]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _json_reply(obj) -> FakeResponse:
    """Corps JSON 200 renvoye par le fournisseur d'OCR."""
    return FakeResponse(json.dumps(obj).encode("utf-8"))


def _reply(content="texte", finish=None) -> FakeResponse:
    """Reponse OCR normale : un choice, finish_reason optionnel."""
    choice = {"message": {"content": content}}
    if finish is not None:
        choice["finish_reason"] = finish
    return _json_reply({"choices": [choice]})


def _http_error(code: int, body: bytes = b"") -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://ocr.example.test/v1/chat/completions",
                                  code, "msg", {}, io.BytesIO(body))


class CheckUrlTests(unittest.TestCase):

    def test_urls_acceptees(self):
        for url in [
            "https://example.com/a",
            "http://example.org:8080/x?y=1",
            "https://8.8.8.8/",
            "http://192.168.86.18:8000/doc",
            "http://intranet.lan/fichier.pdf",
            "https://[2606:4700::1111]/",
        ]:
            with self.subTest(url=url):
                convert.check_url(url)  # ne doit rien lever

    def test_urls_refusees(self):
        for url in [
            "ftp://example.com/x",
            "file:///etc/passwd",
            "javascript:alert(1)",
            "https://",
            "http://localhost:8000/",
            "http://LOCALHOST/",
            "http://service/foo",
            "http://127.0.0.1/",
            "http://127.3.4.5/",
            "http://169.254.10.20/",
            "http://[::1]/",
            "http://[::ffff:127.0.0.1]/",
        ]:
            with self.subTest(url=url):
                with self.assertRaises(ConversionError):
                    convert.check_url(url)


class ConvertFileTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def test_markdown(self):
        path = self.dir / "a.md"
        path.write_text("# Titre\n\nTexte accentue\n", encoding="utf-8")
        conv = convert.convert_file(path)
        self.assertEqual(conv.title, "a")
        self.assertEqual(conv.markdown, "# Titre\n\nTexte accentue\n")
        self.assertIsNone(conv.original_name)
        self.assertIsNone(conv.original_bytes)

    def test_txt(self):
        path = self.dir / "b.txt"
        path.write_text("ligne un\nligne deux", encoding="utf-8")
        conv = convert.convert_file(path)
        self.assertEqual(conv.title, "b")
        self.assertEqual(conv.markdown, "ligne un\nligne deux")

    def test_suffixe_en_majuscules(self):
        path = self.dir / "C.MD"
        path.write_text("ok", encoding="utf-8")
        self.assertEqual(convert.convert_file(path).markdown, "ok")

    def test_lecture_utf8_tolerante(self):
        path = self.dir / "d.txt"
        path.write_bytes(b"avant \xff apres")
        conv = convert.convert_file(path)
        self.assertIn("avant", conv.markdown)
        self.assertIn("apres", conv.markdown)

    def test_type_non_pris_en_charge(self):
        path = self.dir / "x.xyz"
        path.write_text("x", encoding="utf-8")
        with self.assertRaises(ConversionError) as ctx:
            convert.convert_file(path)
        self.assertEqual(str(ctx.exception), "type non pris en charge : .xyz")

    def test_ocr_non_configure(self):
        path = self.dir / "scan.png"
        path.write_bytes(b"\x89PNG fake")
        with mock.patch("config.ocr", return_value=OCR_UNSET):
            with self.assertRaises(ConversionError) as ctx:
                convert.convert_file(path)
        self.assertEqual(str(ctx.exception),
                         "OCR non configure : choisir un modele d OCR dans l administration (Cles et modeles)")

    def test_pdf_texte_suffisant_sans_ocr(self):
        path = self.dir / "doc.pdf"
        path.write_bytes(b"%PDF fake")
        texte = "x" * 80  # 2 pages x 40 caracteres : juste au seuil

        def fake_run(args):
            if args[0] == "pdftotext":
                return texte + "\n"
            if args[0] == "pdfinfo":
                return "Pages:          2\n"
            raise AssertionError(f"outil inattendu : {args[0]}")

        with mock.patch.object(convert, "run_tool", side_effect=fake_run), \
                mock.patch.object(convert, "ocr_pdf") as ocr_pdf:
            conv = convert.convert_file(path)
        ocr_pdf.assert_not_called()
        self.assertEqual(conv.markdown, texte)
        self.assertEqual(conv.title, "doc")

    def test_pdf_texte_trop_court_bascule_vers_ocr(self):
        path = self.dir / "scan.pdf"
        path.write_bytes(b"%PDF fake")

        def fake_run(args):
            if args[0] == "pdftotext":
                return "  court  \n"
            if args[0] == "pdfinfo":
                return "Pages: 2\n"
            raise AssertionError(f"outil inattendu : {args[0]}")

        with mock.patch.object(convert, "run_tool", side_effect=fake_run), \
                mock.patch.object(convert, "ocr_pdf",
                                  return_value="## Page 1\n\nA\n\n## Page 2\n\nB") as ocr_pdf:
            conv = convert.convert_file(path)
        ocr_pdf.assert_called_once_with(path)
        self.assertEqual(conv.markdown, "## Page 1\n\nA\n\n## Page 2\n\nB")

    def test_ocr_pdf_pages_dans_l_ordre_numerique(self):
        path = self.dir / "scan.pdf"

        def fake_run(args):
            if args[0] == "pdftoppm":
                prefix = args[-1]
                for n in (1, 2, 10):
                    Path(f"{prefix}-{n}.png").write_bytes(b"png")
                return ""
            raise AssertionError(f"outil inattendu : {args[0]}")

        with mock.patch.object(convert, "run_tool", side_effect=fake_run), \
                mock.patch.object(convert, "ocr_image",
                                  side_effect=lambda p: f"texte {Path(p).name}"):
            markdown = convert.ocr_pdf(path)
        self.assertEqual(
            markdown,
            "## Page 1\n\ntexte page-1.png\n\n"
            "## Page 2\n\ntexte page-2.png\n\n"
            "## Page 10\n\ntexte page-10.png",
        )

    def test_ocr_pdf_saute_les_pages_vides(self):
        path = self.dir / "scan.pdf"
        textes = {"page-1.png": "A", "page-2.png": "", "page-3.png": "C"}

        def fake_run(args):
            if args[0] == "pdftoppm":
                prefix = args[-1]
                for name in textes:
                    Path(prefix + name[len("page"):]).write_bytes(b"png")
                return ""
            raise AssertionError(f"outil inattendu : {args[0]}")

        with mock.patch.object(convert, "run_tool", side_effect=fake_run), \
                mock.patch.object(convert, "ocr_image",
                                  side_effect=lambda p: textes[Path(p).name]):
            markdown = convert.ocr_pdf(path)
        self.assertEqual(markdown, "## Page 1\n\nA\n\n## Page 3\n\nC")

    def test_ocr_pdf_sans_aucun_texte(self):
        path = self.dir / "vide.pdf"

        def fake_run(args):
            if args[0] == "pdftoppm":
                prefix = args[-1]
                for n in (1, 2, 3):
                    Path(f"{prefix}-{n}.png").write_bytes(b"png")
                return ""
            raise AssertionError(f"outil inattendu : {args[0]}")

        with mock.patch.object(convert, "run_tool", side_effect=fake_run), \
                mock.patch.object(convert, "ocr_image", return_value=""):
            with self.assertRaises(ConversionError) as ctx:
                convert.ocr_pdf(path)
        self.assertEqual(str(ctx.exception), "aucun texte lu dans ce PDF")

    def test_image_sans_texte_lu(self):
        path = self.dir / "blanc.png"
        path.write_bytes(b"\x89PNG fake")
        with mock.patch.object(convert, "ocr_image", return_value=""):
            with self.assertRaises(ConversionError) as ctx:
                convert.convert_file(path)
        self.assertEqual(str(ctx.exception), "aucun texte lu dans cette image")

    def test_pandoc_pour_docx(self):
        path = self.dir / "rapport.docx"
        path.write_bytes(b"docx fake")
        with mock.patch.object(convert, "run_tool", return_value="# Rapport") as run:
            conv = convert.convert_file(path)
        run.assert_called_once_with(
            ["pandoc", "--from", "docx", "--to", "markdown", str(path)])
        self.assertEqual(conv.markdown, "# Rapport")
        self.assertEqual(conv.title, "rapport")

    def test_pandoc_pour_pptx(self):
        path = self.dir / "deck.pptx"
        path.write_bytes(b"pptx fake")
        with mock.patch.object(convert, "run_tool", return_value="slide") as run:
            convert.convert_file(path)
        self.assertEqual(run.call_args[0][0][:4],
                         ["pandoc", "--from", "pptx", "--to"])

    def test_html_fichier_titre_extrait(self):
        path = self.dir / "page.html"
        path.write_text("<html><title>x</title></html>", encoding="utf-8")
        with mock.patch.object(convert, "html_to_markdown",
                               return_value=("Titre extrait", "# Corps")) as h2m:
            conv = convert.convert_file(path)
        h2m.assert_called_once()
        self.assertEqual(conv.title, "Titre extrait")
        self.assertEqual(conv.markdown, "# Corps")

    def test_html_fichier_sans_titre_prend_le_nom(self):
        path = self.dir / "page.htm"
        path.write_text("<html></html>", encoding="utf-8")
        with mock.patch.object(convert, "html_to_markdown",
                               return_value=("", "# Corps")):
            conv = convert.convert_file(path)
        self.assertEqual(conv.title, "page")


class RunToolTests(unittest.TestCase):

    def test_outil_absent(self):
        with mock.patch("convert.subprocess.run", side_effect=FileNotFoundError("pdftotext")):
            with self.assertRaises(ConversionError) as ctx:
                convert.run_tool(["pdftotext", "-layout", "x.pdf", "-"])
        self.assertEqual(str(ctx.exception), "outil absent : pdftotext")

    def test_outil_en_erreur(self):
        err = subprocess.CalledProcessError(2, ["pandoc"])
        with mock.patch("convert.subprocess.run", side_effect=err):
            with self.assertRaises(ConversionError) as ctx:
                convert.run_tool(["pandoc", "x.docx"])
        self.assertEqual(str(ctx.exception), "pandoc a echoue (code 2)")


class OcrImageTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def test_consigne_une_phrase_courte(self):
        # DeepSeek-OCR rend une reponse vide (donc un document vide, sans
        # erreur) des que la consigne depasse une phrase courte.
        self.assertEqual(convert.OCR_PROMPT.count("."), 1)
        self.assertLessEqual(len(convert.OCR_PROMPT), 40)

    def test_requete_format_openai(self):
        path = self.dir / "photo.jpg"
        path.write_bytes(b"\xff\xd8 fake jpeg")
        reply = json.dumps({"choices": [{"message": {"content": "  texte lu  "}}]})
        fake = FakeResponse(reply.encode("utf-8"))
        ocr = dict(OCR_SET, key="sk-test")
        with mock.patch("config.ocr", return_value=ocr), \
                mock.patch("urllib.request.urlopen", return_value=fake) as urlopen:
            text = convert.ocr_image(path)
        self.assertEqual(text, "texte lu")
        request = urlopen.call_args[0][0]
        self.assertEqual(request.full_url, OCR_SET["url"] + "/chat/completions")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(urlopen.call_args[1]["timeout"], 180)
        self.assertEqual(request.get_header("Authorization"), "Bearer sk-test")
        body = json.loads(request.data.decode("utf-8"))
        self.assertEqual(body["model"], "vision-test")
        self.assertEqual(body["max_tokens"], 16000)
        image_url = body["messages"][0]["content"][1]["image_url"]["url"]
        self.assertTrue(image_url.startswith("data:image/jpeg;base64,"))

    def test_png_et_webp_mime(self):
        for name, mime in [("a.png", "image/png"), ("b.webp", "image/webp")]:
            path = self.dir / name
            path.write_bytes(b"fake")
            reply = json.dumps({"choices": [{"message": {"content": "ok"}}]})
            with mock.patch("config.ocr", return_value=OCR_SET), \
                    mock.patch("urllib.request.urlopen",
                               return_value=FakeResponse(reply.encode())) as urlopen:
                convert.ocr_image(path)
            body = json.loads(urlopen.call_args[0][0].data.decode("utf-8"))
            url = body["messages"][0]["content"][1]["image_url"]["url"]
            self.assertTrue(url.startswith(f"data:{mime};base64,"), name)

    def test_sans_cle_pas_d_en_tete_authorization(self):
        path = self.dir / "c.png"
        path.write_bytes(b"fake")
        reply = json.dumps({"choices": [{"message": {"content": "ok"}}]})
        with mock.patch("config.ocr", return_value=OCR_SET), \
                mock.patch("urllib.request.urlopen",
                           return_value=FakeResponse(reply.encode())) as urlopen:
            convert.ocr_image(path)
        self.assertFalse(urlopen.call_args[0][0].has_header("Authorization"))

    def _ocr(self, replies):
        """ocr_image sur une image factice ; urlopen rend ou leve chaque element de replies.

        Rend (texte ou ConversionError, mock urlopen, mock time.sleep). Aucun vrai delai.
        """
        path = self.dir / "scan.png"
        path.write_bytes(b"fake")
        with mock.patch("config.ocr", return_value=OCR_SET), \
                mock.patch("urllib.request.urlopen", side_effect=replies) as urlopen, \
                mock.patch("convert.time.sleep") as sleep:
            try:
                result = convert.ocr_image(path)
            except ConversionError as e:
                result = e
        return result, urlopen, sleep

    def test_erreur_reseau(self):
        result, urlopen, sleep = self._ocr([urllib.error.URLError("refuse")] * 3)
        self.assertIsInstance(result, ConversionError)
        self.assertTrue(str(result).startswith("OCR indisponible"))
        self.assertEqual(urlopen.call_count, 3)
        self.assertEqual(sleep.call_args_list, [mock.call(5), mock.call(20)])

    def test_reponse_illisible(self):
        path = self.dir / "e.png"
        path.write_bytes(b"fake")
        with mock.patch("config.ocr", return_value=OCR_SET), \
                mock.patch("urllib.request.urlopen",
                           return_value=FakeResponse(b"pas du json")):
            with self.assertRaises(ConversionError) as ctx:
                convert.ocr_image(path)
        self.assertEqual(str(ctx.exception), "reponse OCR illisible")

    def test_503_puis_succes(self):
        result, urlopen, sleep = self._ocr([_http_error(503), _reply("texte lu")])
        self.assertEqual(result, "texte lu")
        self.assertEqual(urlopen.call_count, 2)
        sleep.assert_called_once_with(5)

    def test_503_trois_fois(self):
        result, urlopen, sleep = self._ocr([_http_error(503)] * 3)
        self.assertIsInstance(result, ConversionError)
        self.assertEqual(str(result), "OCR indisponible : HTTP 503")
        self.assertEqual(urlopen.call_count, 3)
        self.assertEqual(sleep.call_args_list, [mock.call(5), mock.call(20)])

    def test_400_du_fournisseur_detail_dans_les_metadonnees(self):
        body = json.dumps({"error": {
            "message": "Provider returned error",
            "metadata": {"raw": json.dumps({"message": "image exceeds 5 MB maximum"})},
        }}).encode("utf-8")
        result, urlopen, sleep = self._ocr([_http_error(400, body)])
        self.assertIsInstance(result, ConversionError)
        self.assertEqual(str(result),
                         "OCR refuse par le fournisseur (HTTP 400) : image exceeds 5 MB maximum")
        self.assertEqual(urlopen.call_count, 1)
        sleep.assert_not_called()

    def test_401_corps_vide(self):
        result, urlopen, sleep = self._ocr([_http_error(401)])
        self.assertIsInstance(result, ConversionError)
        self.assertEqual(str(result), "OCR refuse par le fournisseur (HTTP 401)")
        self.assertEqual(urlopen.call_count, 1)
        sleep.assert_not_called()

    def test_200_erreur_429_puis_succes(self):
        result, urlopen, sleep = self._ocr([
            _json_reply({"error": {"code": 429, "message": "x"}}),
            _reply("apres retry"),
        ])
        self.assertEqual(result, "apres retry")
        self.assertEqual(urlopen.call_count, 2)
        sleep.assert_called_once_with(5)

    def test_200_erreur_400_refus_immediat(self):
        result, urlopen, sleep = self._ocr([
            _json_reply({"error": {"code": 400, "message": "bad image"}}),
        ])
        self.assertIsInstance(result, ConversionError)
        self.assertEqual(str(result), "OCR refuse par le fournisseur : bad image")
        self.assertEqual(urlopen.call_count, 1)
        sleep.assert_not_called()

    def test_200_sans_choices_ni_erreur_illisible(self):
        result, urlopen, sleep = self._ocr([_json_reply({"id": "x"})])
        self.assertIsInstance(result, ConversionError)
        self.assertEqual(str(result), "reponse OCR illisible")
        self.assertEqual(urlopen.call_count, 1)

    def test_finish_length_refus_immediat(self):
        result, urlopen, sleep = self._ocr([_reply("texte coupe", finish="length")])
        self.assertIsInstance(result, ConversionError)
        self.assertEqual(str(result),
                         "OCR : page trop dense, texte coupe par le modele ; "
                         "choisir un autre modele d OCR")
        self.assertEqual(urlopen.call_count, 1)
        sleep.assert_not_called()

    def test_finish_error_puis_succes(self):
        result, urlopen, sleep = self._ocr([
            _reply("", finish="error"),
            _reply("texte propre", finish="stop"),
        ])
        self.assertEqual(result, "texte propre")
        self.assertEqual(urlopen.call_count, 2)
        sleep.assert_called_once_with(5)

    def test_finish_error_trois_fois(self):
        result, urlopen, sleep = self._ocr([_reply("", finish="error")] * 3)
        self.assertIsInstance(result, ConversionError)
        self.assertEqual(str(result), "OCR : le modele a renvoye une erreur")
        self.assertEqual(urlopen.call_count, 3)

    def test_finish_stop_contenu_vide_page_blanche(self):
        result, urlopen, sleep = self._ocr([_reply("", finish="stop")])
        self.assertEqual(result, "")
        self.assertEqual(urlopen.call_count, 1)

    def test_sans_finish_reason_fonctionne(self):
        result, urlopen, sleep = self._ocr([_reply("  sans finish  ")])
        self.assertEqual(result, "sans finish")
        self.assertEqual(urlopen.call_count, 1)

    def test_contenu_nul_page_blanche(self):
        result, urlopen, sleep = self._ocr([_json_reply(
            {"choices": [{"finish_reason": "stop", "message": {"content": None}}]})])
        self.assertEqual(result, "")
        self.assertEqual(urlopen.call_count, 1)

    def test_contenu_non_texte_illisible(self):
        for message in ({"content": ["a"]}, {"content": 3}, "texte", None):
            with self.subTest(message=message):
                result, urlopen, sleep = self._ocr([_json_reply(
                    {"choices": [{"finish_reason": "stop", "message": message}]})])
                self.assertIsInstance(result, ConversionError)
                self.assertEqual(str(result), "reponse OCR illisible")


class ProviderDetailTests(unittest.TestCase):

    def detail(self, obj) -> str:
        return convert._provider_detail(json.dumps(obj).encode("utf-8"))

    def test_erreur_dans_une_liste_comme_chez_google(self):
        self.assertEqual(self.detail([{"error": {
            "code": 402, "status": "RESOURCE_EXHAUSTED",
            "message": "Your prepayment credits are depleted.",
        }}]), "Your prepayment credits are depleted.")
        self.assertEqual(self.detail([]), "")
        self.assertEqual(self.detail(["texte"]), "")

    def test_metadata_raw_json(self):
        self.assertEqual(self.detail({"error": {
            "message": "Provider returned error",
            "metadata": {"raw": '{"message":"image exceeds 5 MB maximum"}'},
        }}), "image exceeds 5 MB maximum")

    def test_metadata_raw_texte_brut(self):
        self.assertEqual(self.detail({"error": {
            "message": "generique", "metadata": {"raw": "quota depasse"},
        }}), "quota depasse")

    def test_metadata_raw_vide_repli_sur_message(self):
        self.assertEqual(self.detail({"error": {
            "message": "bad", "metadata": {"raw": "   "},
        }}), "bad")

    def test_message_seul(self):
        self.assertEqual(self.detail({"error": {"message": "bad image"}}), "bad image")

    def test_rien_d_utile(self):
        self.assertEqual(self.detail({"error": {}}), "")
        self.assertEqual(self.detail({"choices": []}), "")

    def test_octets_invalides(self):
        self.assertEqual(convert._provider_detail(b"\xff\x00 pas du json"), "")
        self.assertEqual(convert._provider_detail(b""), "")

    def test_coupe_a_200_caracteres(self):
        detail = self.detail({"error": {"message": "a" * 300}})
        self.assertEqual(detail, "a" * 200)

    def test_retours_a_la_ligne_replies(self):
        self.assertEqual(self.detail({"error": {"message": "ligne un\n\n  ligne\tdeux\n"}}),
                         "ligne un ligne deux")


class HtmlToMarkdownTests(unittest.TestCase):

    def setUp(self):
        self.fake_trafilatura = mock.MagicMock()
        patcher = mock.patch.dict(sys.modules, {"trafilatura": self.fake_trafilatura})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_titre_et_markdown(self):
        self.fake_trafilatura.extract.return_value = "# Titre\n\nTexte [lien](https://a.test)\n"
        self.fake_trafilatura.extract_metadata.return_value = SimpleNamespace(title="Mon titre")
        title, markdown = convert.html_to_markdown("<html></html>", url="https://a.test/p")
        self.assertEqual(title, "Mon titre")
        self.assertEqual(markdown, "# Titre\n\nTexte [lien](https://a.test)")
        self.fake_trafilatura.extract.assert_called_once_with(
            "<html></html>", url="https://a.test/p", output_format="markdown",
            include_links=True, include_tables=True)

    def test_page_sans_contenu(self):
        self.fake_trafilatura.extract.return_value = None
        with self.assertRaises(ConversionError) as ctx:
            convert.html_to_markdown("<html></html>")
        self.assertEqual(str(ctx.exception), "page sans contenu lisible")

    def test_page_blanche(self):
        self.fake_trafilatura.extract.return_value = "   \n"
        with self.assertRaises(ConversionError):
            convert.html_to_markdown("<html></html>")

    def test_sans_titre_declare(self):
        self.fake_trafilatura.extract.return_value = "corps"
        self.fake_trafilatura.extract_metadata.return_value = None
        title, markdown = convert.html_to_markdown("<html>corps</html>")
        self.assertEqual(title, "")
        self.assertEqual(markdown, "corps")


class ConvertUrlTests(unittest.TestCase):

    def test_url_refusee_sans_telechargement(self):
        with mock.patch("urllib.request.urlopen") as urlopen:
            with self.assertRaises(ConversionError):
                convert.convert_url("http://localhost:8000/x")
        urlopen.assert_not_called()

    def test_html(self):
        body = "<html><body>Article</body></html>".encode("utf-8")
        fake = FakeResponse(body, "text/html; charset=utf-8")
        with mock.patch("urllib.request.urlopen", return_value=fake) as urlopen, \
                mock.patch.object(convert, "html_to_markdown",
                                  return_value=("Titre page", "# Corps")) as h2m:
            conv = convert.convert_url("https://news.example.test/article")
        self.assertEqual(urlopen.call_args[0][0].get_header("User-agent"), "coeos-brain/1.0")
        h2m.assert_called_once_with(body.decode("utf-8"), "https://news.example.test/article")
        self.assertEqual(conv.title, "Titre page")
        self.assertEqual(conv.markdown, "# Corps")
        self.assertEqual(conv.original_name, "page.html")
        self.assertEqual(conv.original_bytes, body)

    def test_video_youtube_prend_la_transcription_sans_telecharger(self):
        import youtube
        rendu = convert.Converted(title="Une video", markdown="corps",
                                  original_name="transcription.json",
                                  original_bytes=b"{}")
        with mock.patch("urllib.request.urlopen") as urlopen, \
                mock.patch.object(youtube, "convert", return_value=rendu) as conv:
            resultat = convert.convert_url("https://youtu.be/dQw4w9WgXcQ?si=abc")
        conv.assert_called_once_with("dQw4w9WgXcQ")
        urlopen.assert_not_called()
        self.assertIs(resultat, rendu)

    def test_html_sans_titre_prend_le_domaine(self):
        fake = FakeResponse(b"<html></html>", "text/html")
        with mock.patch("urllib.request.urlopen", return_value=fake), \
                mock.patch.object(convert, "html_to_markdown", return_value=("", "# Corps")):
            conv = convert.convert_url("https://news.example.test/article")
        self.assertEqual(conv.title, "news.example.test")

    def test_pdf_avec_nom_decode(self):
        body = b"%PDF-1.4 fake"
        fake = FakeResponse(body, "application/pdf")

        def fake_run(args):
            if args[0] == "pdftotext":
                return "Texte du rapport assez long pour passer le seuil de caracteres\n"
            if args[0] == "pdfinfo":
                return "Pages: 1\n"
            raise AssertionError(f"outil inattendu : {args[0]}")

        with mock.patch("urllib.request.urlopen", return_value=fake), \
                mock.patch.object(convert, "run_tool", side_effect=fake_run):
            conv = convert.convert_url(
                "https://files.example.test/docs/rapport%20annuel.pdf")
        self.assertEqual(conv.original_name, "rapport annuel.pdf")
        self.assertEqual(conv.title, "rapport annuel")
        self.assertEqual(conv.markdown,
                         "Texte du rapport assez long pour passer le seuil de caracteres")
        self.assertEqual(conv.original_bytes, body)

    def test_type_generique_repli_sur_suffixe_url(self):
        fake = FakeResponse(b"hello", "application/octet-stream")
        with mock.patch("urllib.request.urlopen", return_value=fake):
            conv = convert.convert_url("https://notes.example.test/dir/note.txt")
        self.assertEqual(conv.markdown, "hello")
        self.assertEqual(conv.original_name, "note.txt")
        self.assertEqual(conv.original_bytes, b"hello")

    def test_pas_de_content_type_repli_sur_suffixe(self):
        fake = FakeResponse(b"# Titre", None)
        with mock.patch("urllib.request.urlopen", return_value=fake):
            conv = convert.convert_url("https://notes.example.test/readme.md")
        self.assertEqual(conv.markdown, "# Titre")
        self.assertEqual(conv.title, "readme")

    def test_racine_sans_segment_prend_document_suffixe(self):
        fake = FakeResponse(b"hello", "text/plain")
        with mock.patch("urllib.request.urlopen", return_value=fake):
            conv = convert.convert_url("https://notes.example.test/")
        self.assertEqual(conv.original_name, "document.txt")

    def test_type_non_pris_en_charge(self):
        fake = FakeResponse(b"PK fake", "application/zip")
        with mock.patch("urllib.request.urlopen", return_value=fake):
            with self.assertRaises(ConversionError) as ctx:
                convert.convert_url("https://files.example.test/a.zip")
        self.assertEqual(str(ctx.exception), "type non pris en charge : application/zip")

    def test_trop_volumineux(self):
        fake = FakeResponse(b"x" * 11, "text/plain")
        with mock.patch("config.MAX_DOWNLOAD_BYTES", 10), \
                mock.patch("urllib.request.urlopen", return_value=fake):
            with self.assertRaises(ConversionError):
                convert.convert_url("https://files.example.test/big.txt")

    def test_erreur_reseau(self):
        with mock.patch("urllib.request.urlopen",
                        side_effect=urllib.error.URLError("timeout")):
            with self.assertRaises(ConversionError) as ctx:
                convert.convert_url("https://files.example.test/a.txt")
        self.assertTrue(str(ctx.exception).startswith("telechargement impossible"))

    def test_timeout(self):
        with mock.patch("urllib.request.urlopen", side_effect=TimeoutError()):
            with self.assertRaises(ConversionError):
                convert.convert_url("https://files.example.test/a.txt")


if __name__ == "__main__":
    unittest.main()
