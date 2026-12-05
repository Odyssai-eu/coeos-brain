"""Métadonnées d'un CD audio : album, artiste, titres, pochette.

Tout part du sommaire (ni le son ni le disque ne sont lus ici). MusicBrainz
reconnaît le disque par son identifiant ; la Cover Art Archive donne la
pochette. Seule la bibliothèque standard sert ; l'appelant garde le résultat.
"""
import base64
import hashlib
import http.client
import json
import re
import urllib.error
import urllib.request

USER_AGENT = "cd-player/1.0 (audio CD web player)"
MB_URL = "https://musicbrainz.org/ws/2/discid/{id}?toc={toc}&inc=artist-credits+recordings&fmt=json"
COVER_URL = "https://coverartarchive.org/release/{mbid}/front-500"
TIMEOUT = 10
PREGAP = 150         # secteurs avant la première piste (le sommaire ne les compte pas)

_YEAR = re.compile(r"[0-9]{4}")


class MetaError(Exception):
    """Le service n'a pas répondu : à retenter plus tard."""


def disc_id(tracks: list[dict]) -> str:
    """Identifiant MusicBrainz du disque, en base64 adapté aux URL."""
    first = tracks[0]["number"]
    last = tracks[-1]["number"]
    leadout = tracks[-1]["begin"] + tracks[-1]["sectors"] + PREGAP
    # Champ 0 : fin du disque ; champ N : début de la piste N, 0 si absente.
    fields = [0] * 100
    fields[0] = leadout
    for t in tracks:
        if 1 <= t["number"] <= 99:
            fields[t["number"]] = t["begin"] + PREGAP
    key = "%02X%02X" % (first, last) + "".join("%08X" % f for f in fields)
    digest = hashlib.sha1(key.encode("ascii")).digest()
    return (base64.b64encode(digest).decode("ascii")
            .replace("+", ".").replace("/", "_").replace("=", "-"))


def toc_query(tracks: list[dict]) -> str:
    """Paramètre `toc` : premier, dernier, fin du disque, puis début de chaque piste."""
    leadout = tracks[-1]["begin"] + tracks[-1]["sectors"] + PREGAP
    parts = [tracks[0]["number"], tracks[-1]["number"], leadout]
    parts += [t["begin"] + PREGAP for t in tracks]
    return "+".join(str(p) for p in parts)


def fetch(url: str, timeout: int = TIMEOUT) -> tuple[int, bytes]:
    """GET avec notre User-Agent. Un code HTTP d'erreur n'est pas une exception."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, b""
    except urllib.error.URLError as exc:
        raise MetaError("le service ne répond pas : " + str(exc.reason)) from exc
    except (TimeoutError, OSError, http.client.HTTPException) as exc:
        raise MetaError("le service ne répond pas : " + str(exc)) from exc


def _medium(release: dict, did: str, count: int) -> dict | None:
    """Le support du disque : celui qui porte notre id, sinon celui du même nombre de pistes."""
    media = release.get("media", [])
    for m in media:
        if any(d.get("id") == did for d in m.get("discs", [])):
            return m
    for m in media:
        if len(m.get("tracks", [])) == count:
            return m
    return None


def _year(date: str) -> str:
    """Les quatre premiers caractères du champ date, s'ils forment une année."""
    head = date[:4]
    return head if _YEAR.fullmatch(head) else ""


def _parse_releases(releases: list, did: str, count: int) -> dict | None:
    """Cas A : une ou plusieurs éditions MusicBrainz du disque."""
    usable = []
    for release in releases:
        medium = _medium(release, did, count)
        if medium is not None:
            usable.append((release, medium))
    if not usable:
        return None

    release, medium = usable[0]
    tracks = sorted(medium.get("tracks", []), key=lambda t: t.get("position", 0))
    titles = [t.get("title") for t in tracks]
    if len(titles) != count or not all(titles):
        titles = []
    artist = "".join(
        a.get("name", "") + a.get("joinphrase", "")
        for a in release.get("artist-credit", [])
    )

    cover_release = None
    for rel, _ in usable:
        if (rel.get("cover-art-archive") or {}).get("front"):
            cover_release = rel.get("id")
            break

    return {
        "album": release.get("title") or "",
        "artist": artist,
        "year": _year(release.get("date") or ""),
        "titles": titles,
        "cover_release": cover_release,
    }


def parse(body: dict, did: str, count: int) -> dict | None:
    """Réponse MusicBrainz décodée -> album, artiste, année, titres, pochette. None si inutilisable."""
    releases = body.get("releases")
    if isinstance(releases, list) and releases:
        return _parse_releases(releases, did, count)

    # Cas B : « CD stub », une fiche sans édition, seulement un titre.
    if "releases" not in body and "title" in body:
        tracks = body.get("tracks", [])
        titles = [t.get("title") for t in tracks]
        if len(titles) != count or not all(titles):
            titles = []
        return {
            "album": body["title"] or "",
            "artist": body.get("artist") or "",
            "year": "",
            "titles": titles,
            "cover_release": None,
        }
    return None


def _absent() -> dict:
    return {"found": False, "album": "", "artist": "", "year": "", "titles": [], "cover_release": None}


def lookup(tracks: list[dict], fetch=fetch) -> dict:
    """Interroge MusicBrainz pour ce sommaire. Lève MetaError si le service est en panne."""
    did = disc_id(tracks)
    status, raw = fetch(MB_URL.format(id=did, toc=toc_query(tracks)))
    if status == 404:
        return _absent()
    if status != 200:
        raise MetaError("MusicBrainz a répondu %d" % status)
    try:
        body = json.loads(raw)
    except ValueError:
        body = None
    parsed = parse(body, did, len(tracks)) if isinstance(body, dict) else None
    if parsed is None:
        return _absent()
    return {**parsed, "found": True}


def cover(mbid: str, fetch=fetch) -> bytes | None:
    """Pochette 500 px de la release, ou None. Ne lève jamais."""
    try:
        status, body = fetch(COVER_URL.format(mbid=mbid))
    except MetaError:
        return None
    if status == 200 and body:
        return body
    return None
