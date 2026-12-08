"""Authentification Vertex : compte de service Google -> jeton d'accès.

Le compte est un fichier JSON déposé sur la box (VERTEX_KEY). Un JWT signé
RS256 est échangé contre un jeton d'accès chez Google. Seules la bibliothèque
standard et cryptography servent ici. Aucune clé ni jeton ne sort dans un
message ou un journal.
"""
import base64
import http.client
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

KEY_PATH = os.environ.get("VERTEX_KEY", "/config/vertex.json")
TOKEN_URI = "https://oauth2.googleapis.com/token"   # constante : ne JAMAIS utiliser le token_uri du fichier
SCOPE = "https://www.googleapis.com/auth/cloud-platform"
LIFETIME = 3600        # durée demandée du jeton, secondes
MARGIN = 300           # on renouvelle 5 min avant l'expiration
TIMEOUT = 20
GRANT = "urn:ietf:params:oauth:grant-type:jwt-bearer"
CHAMPS = ("project_id", "client_email", "private_key")


class AuthError(Exception):
    """Pas de jeton : message court, en français, sans secret."""


def _b64(raw: bytes) -> str:
    """Base64 adapté aux URL, sans remplissage."""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _json(obj: dict) -> bytes:
    return json.dumps(obj, separators=(",", ":")).encode("utf-8")


def load_account(path) -> dict:
    """Lit le fichier de compte de service. Lève AuthError si absent ou illisible."""
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except FileNotFoundError:
        raise AuthError("Aucun compte Vertex déposé.") from None
    except OSError:
        raise AuthError("Fichier de compte Vertex illisible.") from None
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    if not isinstance(data, dict) or data.get("type") != "service_account":
        raise AuthError("Fichier de compte Vertex illisible.")
    for champ in CHAMPS:
        valeur = data.get(champ)
        if not isinstance(valeur, str) or not valeur.strip():
            raise AuthError("Fichier de compte Vertex illisible.")
    kid = data.get("private_key_id") or ""
    if not isinstance(kid, str):
        raise AuthError("Fichier de compte Vertex illisible.")
    return {
        "project_id": data["project_id"],
        "client_email": data["client_email"],
        "private_key": data["private_key"],
        "private_key_id": kid,
    }


def assertion(account: dict, now: int) -> str:
    """JWT signé RS256 qui demande un jeton pour ce compte."""
    entete = {"alg": "RS256", "typ": "JWT"}
    if account.get("private_key_id"):
        entete["kid"] = account["private_key_id"]
    charge = {
        "iss": account["client_email"],
        "scope": SCOPE,
        "aud": TOKEN_URI,
        "iat": now,
        "exp": now + LIFETIME,
    }
    donnees = _b64(_json(entete)) + "." + _b64(_json(charge))
    try:
        cle = serialization.load_pem_private_key(account["private_key"].encode("utf-8"), password=None)
        if not isinstance(cle, rsa.RSAPrivateKey):
            raise ValueError("clé non RSA")
        signature = cle.sign(donnees.encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise AuthError("Clé privée du compte Vertex illisible.") from None
    return donnees + "." + _b64(signature)


def post_form(url: str, fields: dict, timeout: int = TIMEOUT) -> tuple[int, bytes]:
    """POST de formulaire. Un code HTTP d'erreur est rendu, pas levé."""
    data = urllib.parse.urlencode(fields).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except urllib.error.URLError as exc:
        raise AuthError("Google ne répond pas : " + str(exc.reason)) from None
    except (TimeoutError, OSError, http.client.HTTPException) as exc:
        raise AuthError("Google ne répond pas : " + str(exc)) from None


def _description(code: int, corps: bytes) -> str:
    """Raison donnée par Google, coupée ; sinon le code HTTP."""
    try:
        data = json.loads(corps)
    except ValueError:
        data = None
    if isinstance(data, dict):
        for champ in ("error_description", "error"):
            texte = data.get(champ)
            if isinstance(texte, str) and texte:
                return texte[:200]
    return f"code {code}"


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


class Tokens:
    """Jeton d'accès gardé en mémoire ; le compte est relu quand le fichier change."""

    def __init__(self, path=KEY_PATH, post=post_form, clock=time.time):
        self.path = path
        self.post = post
        self.clock = clock
        self._lock = threading.Lock()
        self._lu = None        # (st_mtime_ns, compte) du dernier fichier lu
        self._token = None     # (jeton, expiration) en secondes d'horloge

    def _compte(self) -> dict:
        """Compte du fichier. Un fichier changé remplace le compte et oublie le jeton."""
        try:
            mtime = os.stat(self.path).st_mtime_ns
        except OSError:
            mtime = None
        if self._lu is None or mtime is None or mtime != self._lu[0]:
            compte = load_account(self.path)   # lève AuthError si absent ou illisible
            self._token = None
            self._lu = (mtime, compte)
        return self._lu[1]

    def _echange(self, compte: dict, now: float) -> str:
        """Échange le JWT contre un jeton d'accès chez Google."""
        jwt = assertion(compte, int(now))
        code, corps = self.post(TOKEN_URI, {"grant_type": GRANT, "assertion": jwt})
        if code != 200:
            raise AuthError("Google a refusé le compte Vertex : " + _description(code, corps))
        try:
            data = json.loads(corps)
        except ValueError:
            data = None
        jeton = data.get("access_token") if isinstance(data, dict) else None
        if not isinstance(jeton, str) or not jeton:
            raise AuthError("Google n'a pas donné de jeton pour le compte Vertex.")
        duree = data.get("expires_in")
        if not _is_number(duree):
            duree = LIFETIME
        self._token = (jeton, now + duree)
        return jeton

    def get(self) -> tuple[str, str]:
        """Jeton d'accès et identifiant du projet. Renouvelé MARGIN secondes avant l'expiration."""
        with self._lock:
            compte = self._compte()
            now = self.clock()
            if self._token is None or now >= self._token[1] - MARGIN:
                self._echange(compte, now)
            return self._token[0], compte["project_id"]

    def invalidate(self) -> None:
        """Oublie le jeton en mémoire ; le prochain get en demande un nouveau."""
        with self._lock:
            self._token = None

    def account(self) -> dict:
        """Projet et compte de service lus du fichier, sans appel réseau."""
        with self._lock:
            compte = self._compte()
            return {"project": compte["project_id"], "account": compte["client_email"]}
