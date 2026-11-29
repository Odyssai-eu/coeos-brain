"""Refus des requetes qui ne viennent pas du reseau local de la box.

Protege les portes ecrites pour un navigateur ou un harness (/mcp, /clip) contre
le DNS rebinding (un nom de domaine etranger qui pointe vers la box) et contre
les pages web tierces (Origin different de l hote demande). Pur, sans reseau.
"""
from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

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
    if name == "localhost" or "." not in name or name.endswith(".local"):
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
        origin_name = (urlsplit(origin).hostname or "").rstrip(".")
    except ValueError:
        return "origine refusee : %s" % origin
    if not origin_name or origin_name != name:
        return "origine refusee : %s" % origin
    return None
