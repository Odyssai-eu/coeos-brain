"""Refus des requetes qui ne viennent pas du reseau local de la box.

Protege les portes ecrites pour un navigateur ou un harness (/mcp, /clip) contre
le DNS rebinding (un nom de domaine etranger qui pointe vers la box) et contre
les pages web tierces (Origin different de l hote demande). L extension
« Memoriser » de Chrome envoie l origine chrome-extension://<id> : aucune page
web ne peut s en donner une, elle est acceptee. Pur, sans reseau.
"""
from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

# Suffixes qui n'existent pas sur l'internet public : seul le DNS du reseau local
# (routeur, mDNS) les resout, un site exterieur ne peut pas les faire pointer vers
# la box. .local (mDNS), .lan et .home (routeurs grand public), .internal (reserve
# par l'ICANN), .home.arpa (RFC 8375), .localdomain.
LOCAL_SUFFIXES = (".local", ".lan", ".home", ".internal", ".home.arpa", ".localdomain")
# Origines des extensions de navigateur (Chrome et ses derives).
EXTENSION_SCHEMES = ("chrome-extension",)

def _host_name(value: str) -> str:
    """Nom d'hote seul, en minuscules, sans port ni point final."""
    text = value.strip()
    if text.startswith("["):
        end = text.find("]")
        name = text[1:end] if end != -1 else text[1:]
    elif text.count(":") == 1:
        name = text.split(":", 1)[0]
    else:
        name = text
    return name.strip().lower().rstrip(".")


def _is_local_name(name: str, allowed: str) -> bool:
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        pass
    if name == "localhost" or "." not in name or name.endswith(LOCAL_SUFFIXES):
        return True
    return bool(allowed) and name == allowed


def host_refusal(host_header: str | None, origin_header: str | None,
                 allowed_host: str = "") -> str | None:
    """Motif de refus (DNS rebinding, pages tierces), ou None si la requete est acceptee."""
    host = (host_header or "").strip()
    name = _host_name(host) if host else ""
    if not name:
        return "en-tete Host manquant"
    allowed = (allowed_host or "").strip().lower().rstrip(".")
    if not _is_local_name(name, allowed):
        return "hote refuse : %s" % name

    origin = (origin_header or "").strip()
    if not origin:
        return None
    if origin.lower() == "null":
        return "origine refusee : %s" % origin
    try:
        parts = urlsplit(origin)
        if parts.scheme.lower() in EXTENSION_SCHEMES and parts.hostname:
            return None
        origin_name = (parts.hostname or "").rstrip(".")
    except ValueError:
        return "origine refusee : %s" % origin
    if not origin_name or origin_name != name:
        return "origine refusee : %s" % origin
    return None
