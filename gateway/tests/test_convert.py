"""Tests de gateway/convert.py : stdlib seulement, sans reseau ni outil externe."""
from __future__ import annotations

import email.message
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
        self.assertEqual(body["max_tokens"], 4000)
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

    def test_erreur_reseau(self):
        path = self.dir / "d.png"
        path.write_bytes(b"fake")
        with mock.patch("config.ocr", return_value=OCR_SET), \
                mock.patch("urllib.request.urlopen",
                           side_effect=urllib.error.URLError("refuse")):
            with self.assertRaises(ConversionError) as ctx:
                convert.ocr_image(path)
        self.assertTrue(str(ctx.exception).startswith("OCR indisponible"))

    def test_reponse_illisible(self):
        path = self.dir / "e.png"
        path.write_bytes(b"fake")
        with mock.patch("config.ocr", return_value=OCR_SET), \
                mock.patch("urllib.request.urlopen",
                           return_value=FakeResponse(b"pas du json")):
            with self.assertRaises(ConversionError) as ctx:
                convert.ocr_image(path)
        self.assertEqual(str(ctx.exception), "reponse OCR illisible")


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
