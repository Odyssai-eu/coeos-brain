"""Video YouTube convertie en note : le texte est la transcription (sous-titres).

Les sous-titres sont lus par youtube_transcript_api, le titre et la chaine par l'API
oEmbed publique. youtube_transcript_api et requests ne sont importes qu'a l'interieur
de fetch_transcript, pour que les tests tournent sans eux.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request

from convert import USER_AGENT, Converted, ConversionError

TIMEOUT = 30                # secondes, pour chaque requete vers YouTube
PARAGRAPH_SECONDS = 60.0
HOSTS = frozenset({"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com",
                   "youtu.be", "youtube-nocookie.com", "www.youtube-nocookie.com"})

SANS_SOUS_TITRES = "Vidéo sans sous-titres : rien à transcrire."
INTROUVABLE = "Vidéo introuvable ou illisible (privée, retirée ou en direct)."
AGE = "Vidéo soumise à une limite d'âge : YouTube exige un compte connecté."
BLOQUE = "YouTube refuse pour le moment les demandes de la box : relancer plus tard."
INJOIGNABLE = "YouTube injoignable : relancer plus tard."
ILLISIBLE = "Sous-titres illisibles : YouTube a peut-être changé. Relancer plus tard ou mettre la box à jour."

# Nom de classe de l'exception levee par la bibliotheque -> message lisible.
_ERREURS = {
    "TranscriptsDisabled": SANS_SOUS_TITRES,
    "NoTranscriptFound": SANS_SOUS_TITRES,
    "VideoUnavailable": INTROUVABLE,
    "InvalidVideoId": INTROUVABLE,
    "VideoUnplayable": INTROUVABLE,
    "AgeRestricted": AGE,
    "RequestBlocked": BLOQUE,
    "IpBlocked": BLOQUE,
    "RequestException": INJOIGNABLE,
}

_PREFIXES_CHEMIN = ("/shorts/", "/embed/", "/live/", "/v/")


def video_id(url: object) -> str | None:
    """Identifiant de la video designee par l'adresse, sinon None. Ne leve jamais."""
    if not isinstance(url, str):
        return None
    try:
        parts = urllib.parse.urlsplit(url)
        scheme = parts.scheme.lower()
        host = (parts.hostname or "").rstrip(".")
    except ValueError:
        return None
    if scheme not in ("http", "https") or host not in HOSTS:
        return None
    path = parts.path
    if host == "youtu.be":
        candidate = path.lstrip("/").split("/", 1)[0]
    elif path.rstrip("/") == "/watch":
        candidate = next((v for k, v in urllib.parse.parse_qsl(parts.query) if k == "v"), "")
    else:
        prefix = next((p for p in _PREFIXES_CHEMIN if path.startswith(p)), None)
        if prefix is None:
            return None
        candidate = path[len(prefix):].split("/", 1)[0]
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", candidate):
        return candidate
    return None


def watch_url(vid: str, seconds: int | None = None) -> str:
    """Adresse de la video, avec le repere de temps si seconds est fourni."""
    url = f"https://www.youtube.com/watch?v={vid}"
    if seconds is not None:
        url += f"&t={int(seconds)}s"
    return url


def clock(seconds: float) -> str:
    """Instant lisible : 0:05, 12:34, 1:02:03. Valeurs negatives ramenees a 0."""
    total = max(0, int(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _base(code: str) -> str:
    return code.split("-", 1)[0].lower()


def pick_track(tracks: list) -> object | None:
    """Piste de sous-titres a transcrire : la langue d'origine, sinon fr, en, sinon la premiere."""
    if not tracks:
        return None
    auto = next((t for t in tracks if t.is_generated), None)
    if auto is not None:
        base = _base(auto.language_code)
        manual = next((t for t in tracks
                       if not t.is_generated and _base(t.language_code) == base), None)
        return manual if manual is not None else auto
    for base in ("fr", "en"):
        found = next((t for t in tracks
                      if not t.is_generated and _base(t.language_code) == base), None)
        if found is not None:
            return found
    return tracks[0]


def paragraphs(snippets: list[dict], span: float = PARAGRAPH_SECONDS) -> list[tuple[float, str]]:
    """Decoupe les extraits en paragraphes de span secondes : [(debut, texte), ...]."""
    result: list[tuple[float, str]] = []
    start = 0.0
    words: list[str] = []
    for snippet in snippets:
        text = " ".join(str(snippet["text"]).split())
        if not text:
            continue
        at = float(snippet["start"])
        if words and at - start >= span:
            result.append((start, " ".join(words)))
            words = []
        if not words:
            start = at
        words.append(text)
    if words:
        result.append((start, " ".join(words)))
    return result


def render(vid: str, channel: str, language_code: str, is_generated: bool,
           snippets: list[dict]) -> str:
    """Corps Markdown de la note : entete, transcription avec liens horodates."""
    duration = max((float(s["start"]) + float(s["duration"]) for s in snippets), default=0.0)
    kind = "automatiques" if is_generated else "rédigés"
    info = f"Durée : {clock(duration)}. Sous-titres : {language_code}, {kind}."
    if channel:
        info = f"Chaîne : {channel}. {info}"
    blocks = [f"Vidéo YouTube : {watch_url(vid)}", info, "## Transcription"]
    for at, text in paragraphs(snippets):
        blocks.append(f"[{clock(at)}]({watch_url(vid, int(at))}) {text}")
    return "\n\n".join(blocks) + "\n"


def _clean(value: object) -> str:
    return " ".join(str(value or "").split())


def fetch_meta(vid: str) -> tuple[str, str]:
    """(titre, chaine) via oEmbed. Toute erreur rend ("", ""), jamais fatal."""
    query = urllib.parse.quote(watch_url(vid), safe="")
    request = urllib.request.Request(
        f"https://www.youtube.com/oembed?format=json&url={query}",
        headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            data = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, TimeoutError, ValueError):
        return "", ""
    if not isinstance(data, dict):
        return "", ""
    return _clean(data.get("title")), _clean(data.get("author_name"))


def _message(exc: Exception) -> str:
    for cls in type(exc).__mro__:
        if cls.__name__ in _ERREURS:
            return _ERREURS[cls.__name__]
    return ILLISIBLE


def fetch_transcript(vid: str) -> tuple[str, bool, list[dict]]:
    """(code de langue, piste automatique ?, extraits) de la piste retenue."""
    try:
        import requests
        import youtube_transcript_api as yta
    except ImportError as e:
        raise ConversionError("outil absent : youtube-transcript-api") from e

    class _Session(requests.Session):
        def request(self, method, url, **kwargs):
            kwargs.setdefault("timeout", TIMEOUT)
            return super().request(method, url, **kwargs)

    session = _Session()
    try:
        api = yta.YouTubeTranscriptApi(http_client=session)
        track = pick_track(list(api.list(vid)))
        if track is None:
            raise ConversionError(SANS_SOUS_TITRES)
        snippets = track.fetch().to_raw_data()
        if not snippets:
            raise ConversionError(SANS_SOUS_TITRES)
        return track.language_code, bool(track.is_generated), snippets
    except ConversionError:
        raise
    except Exception as exc:
        raise ConversionError(_message(exc)) from exc
    finally:
        session.close()


def convert(vid: str) -> Converted:
    """Note Markdown de la video, avec la transcription brute archivee en JSON."""
    language_code, is_generated, snippets = fetch_transcript(vid)
    title, channel = fetch_meta(vid)
    title = title or f"Vidéo YouTube {vid}"
    markdown = render(vid, channel, language_code, is_generated, snippets)
    payload = {
        "video_id": vid,
        "url": watch_url(vid),
        "title": title,
        "channel": channel,
        "language": language_code,
        "generated": is_generated,
        "snippets": snippets,
    }
    original_bytes = json.dumps(payload, ensure_ascii=False, indent=1).encode("utf-8")
    return Converted(title=title, markdown=markdown,
                     original_name="transcription.json", original_bytes=original_bytes)
