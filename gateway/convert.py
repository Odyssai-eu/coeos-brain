"""Conversion pure de documents en Markdown : aucune base, aucun vault.

Outils externes : pdftotext, pdfinfo, pdftoppm (poppler) et pandoc.
OCR : API compatible OpenAI, adresse et modele lus dans config.ocr().
trafilatura n'est importe qu'a l'interieur de html_to_markdown.
"""
from __future__ import annotations

import base64
import ipaddress
import json
import re
import subprocess
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

import config

DOWNLOAD_TIMEOUT = 60
OCR_TIMEOUT = 180
OCR_MAX_TOKENS = 4000
OCR_DPI = 150
MIN_TEXT_CHARS_PER_PAGE = 40
USER_AGENT = "coeos-brain/1.0"
OCR_PROMPT = ("Extrais le texte visible de cette image. "
              "Reponds avec le texte, sans ajouter de commentaire.")

_MIME_BY_SUFFIX = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}

_SUFFIX_BY_CONTENT_TYPE = {
    "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "text/markdown": ".md",
    "text/plain": ".txt",
    "text/html": ".html",
}

_REFUSED_HOSTS = {"localhost"}


class ConversionError(Exception):
    """Document ou URL qui ne peut pas etre converti. Le message est court et lisible."""


@dataclass
class Converted:
    title: str                           # titre lisible (sans extension)
    markdown: str                        # corps Markdown, sans frontmatter
    original_name: str | None = None     # rempli par convert_url : nom de fichier a archiver
    original_bytes: bytes | None = None  # rempli par convert_url : contenu telecharge


def run_tool(args: list[str]) -> str:
    """Lance un outil externe et rend sa sortie standard. Erreurs en ConversionError."""
    try:
        result = subprocess.run(args, capture_output=True, text=True, check=True,
                                encoding="utf-8", errors="replace")
    except FileNotFoundError as e:
        raise ConversionError(f"outil absent : {args[0]}") from e
    except subprocess.CalledProcessError as e:
        raise ConversionError(f"{args[0]} a echoue (code {e.returncode})") from e
    return result.stdout


def pdf_page_count(path: Path) -> int:
    out = run_tool(["pdfinfo", str(path)])
    match = re.search(r"^Pages:\s*(\d+)", out, re.MULTILINE)
    return int(match.group(1)) if match else 1


def ocr_image(path: Path) -> str:
    """Texte d'une image via l'API vision configuree (config.ocr())."""
    ocr = config.ocr()
    if not ocr["model"]:
        raise ConversionError("OCR non configure : choisir un modele d OCR dans l administration (Cles et modeles)")
    mime = _MIME_BY_SUFFIX.get(path.suffix.lower(), "image/png")
    data_url = f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode("ascii")
    body = {
        "model": ocr["model"],
        "max_tokens": OCR_MAX_TOKENS,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": OCR_PROMPT},
            {"type": "image_url", "image_url": {"url": data_url}},
        ]}],
    }
    headers = {"Content-Type": "application/json"}
    if ocr["key"]:
        headers["Authorization"] = f"Bearer {ocr['key']}"
    request = urllib.request.Request(
        ocr["url"] + "/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=OCR_TIMEOUT) as response:
            raw = response.read()
    except (urllib.error.URLError, TimeoutError) as e:
        raise ConversionError(f"OCR indisponible : {e}") from e
    try:
        answer = json.loads(raw.decode("utf-8"))
        content = answer["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as e:
        raise ConversionError("reponse OCR illisible") from e
    return (content or "").strip()


def _page_number(path: Path) -> int:
    match = re.search(r"-(\d+)\.png$", path.name)
    return int(match.group(1)) if match else 0


def ocr_pdf(path: Path) -> str:
    """OCR page par page : chaque page sous le titre '## Page N'."""
    with tempfile.TemporaryDirectory() as tmp:
        prefix = str(Path(tmp) / "page")
        run_tool(["pdftoppm", "-png", "-r", str(OCR_DPI), str(path), prefix])
        pages = sorted(Path(tmp).glob("page-*.png"), key=_page_number)
        parts = [f"## Page {_page_number(page)}\n\n{ocr_image(page)}"
                 for page in pages]
    return "\n\n".join(parts).strip()


def parse_pdf(path: Path) -> str:
    text = run_tool(["pdftotext", "-layout", str(path), "-"]).strip()
    pages = pdf_page_count(path)
    if len(text) >= pages * MIN_TEXT_CHARS_PER_PAGE:
        return text
    return ocr_pdf(path)


def parse_pandoc(path: Path) -> str:
    fmt = path.suffix.lower().lstrip(".")
    return run_tool(["pandoc", "--from", fmt, "--to", "markdown", str(path)])


def html_to_markdown(html: str, url: str | None = None) -> tuple[str, str]:
    """Rend (titre, markdown). Titre vide si la page n'en declare pas."""
    import trafilatura  # importe ici : les tests stdlib n'ont pas besoin de la dependance

    markdown = trafilatura.extract(
        html, url=url, output_format="markdown",
        include_links=True, include_tables=True)
    if not (markdown or "").strip():
        raise ConversionError("page sans contenu lisible")
    meta = trafilatura.extract_metadata(html)
    title = ((getattr(meta, "title", None) or "") if meta else "").strip()
    return title, markdown.strip()


def convert_file(path: Path) -> Converted:
    suffix = path.suffix.lower()
    title = path.stem
    if suffix in config.PDF_SUFFIXES:
        markdown = parse_pdf(path)
    elif suffix in config.PANDOC_SUFFIXES:
        markdown = parse_pandoc(path)
    elif suffix in config.IMAGE_SUFFIXES:
        markdown = ocr_image(path)
    elif suffix in config.TEXT_SUFFIXES:
        markdown = path.read_text(encoding="utf-8", errors="replace")
    elif suffix in config.HTML_SUFFIXES:
        html_title, markdown = html_to_markdown(
            path.read_text(encoding="utf-8", errors="replace"))
        title = html_title or title
    else:
        raise ConversionError(f"type non pris en charge : {suffix or '(aucun)'}")
    return Converted(title=title, markdown=markdown)


def check_url(url: str) -> None:
    """Leve ConversionError si l'URL est refusee (schema, hote, adresse locale)."""
    try:
        parts = urlsplit(url)
    except ValueError as e:
        raise ConversionError("URL mal formee") from e
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise ConversionError(f"schema non autorise : {scheme or 'aucun'}")
    host = (parts.hostname or "").rstrip(".").lower()
    if not host:
        raise ConversionError("hote manquant dans l'URL")
    if host in _REFUSED_HOSTS:
        raise ConversionError(f"hote refuse : {host}")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        if ip.version == 6 and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        if ip.is_loopback or ip.is_link_local or ip.is_unspecified:
            raise ConversionError(f"adresse refusee : {host}")
        return
    if "." not in host:
        raise ConversionError(f"hote sans point refuse : {host}")


def _decode(content: bytes, charset: str) -> str:
    try:
        return content.decode(charset, errors="replace")
    except LookupError:
        return content.decode("utf-8", errors="replace")


def _download(url: str) -> tuple[bytes, str, str]:
    """Rend (contenu, type MIME sans parametres, charset)."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT) as response:
            content = response.read(config.MAX_DOWNLOAD_BYTES + 1)
            raw_type = response.headers.get("Content-Type") or ""
            charset = response.headers.get_content_charset() or "utf-8"
    except (urllib.error.URLError, TimeoutError) as e:
        raise ConversionError(f"telechargement impossible : {e}") from e
    if len(content) > config.MAX_DOWNLOAD_BYTES:
        raise ConversionError("fichier trop volumineux pour le telechargement")
    ctype = raw_type.split(";")[0].strip().lower()
    return content, ctype, charset


def convert_url(url: str) -> Converted:
    check_url(url)
    import youtube  # importe ici : youtube.py importe ce module

    video = youtube.video_id(url)
    if video:
        # Video YouTube : sa transcription fait la note, la page n est pas telechargee.
        return youtube.convert(video)
    content, ctype, charset = _download(url)
    parts = urlsplit(url)
    segment = unquote(parts.path.rstrip("/").rsplit("/", 1)[-1])
    if Path(segment).name in ("", ".", ".."):
        segment = ""
    url_suffix = Path(segment).suffix.lower()
    suffix = _SUFFIX_BY_CONTENT_TYPE.get(ctype) or url_suffix

    if suffix in config.HTML_SUFFIXES:
        title, markdown = html_to_markdown(_decode(content, charset), url)
        return Converted(
            title=title or (parts.hostname or "page"),
            markdown=markdown,
            original_name="page.html",
            original_bytes=content,
        )

    if suffix not in config.ALLOWED_SUFFIXES:
        raise ConversionError(f"type non pris en charge : {ctype or suffix or 'inconnu'}")

    name = segment or f"document{suffix}"
    if Path(name).suffix.lower() != suffix:
        # URL sans extension (/download?id=3) : l original archive garde son type.
        name = f"{Path(name).stem or 'document'}{suffix}"
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp) / f"document{suffix}"
        tmp_path.write_bytes(content)
        converted = convert_file(tmp_path)
    return Converted(
        title=Path(name).stem or "document",
        markdown=converted.markdown,
        original_name=name,
        original_bytes=content,
    )
