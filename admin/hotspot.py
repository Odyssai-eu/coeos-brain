"""Hotspot de premiere connexion de la box.

La box a deux cartes wifi. Quand elle n'a ni cable ni wifi, elle allume un point
d'acces wifi "coeos-hotspot" (profil NetworkManager en mode AP) sur une des deux
cartes, et l'eteint des qu'elle retrouve le reseau. L'existence du profil
NetworkManager EST le reglage : aucun fichier de reglages, le mot de passe ne vit
que dans le profil.

Stdlib seule. Toutes les commandes passent par nmcli, via run().
"""
from __future__ import annotations

import logging
import subprocess
import threading
from typing import Callable

SSID = "coeos-hotspot"
CON = "coeos-hotspot"          # nom du profil NetworkManager
CHECK_EVERY = 15               # secondes entre deux regards du veilleur
UP_AFTER = 3                   # regards hors reseau de suite avant d'allumer
DOWN_AFTER = 2                 # regards en reseau de suite avant d'eteindre
log = logging.getLogger("admin.hotspot")

# Sans ce reglage, NetworkManager annonce aussi le WPA3 (SAE) sur un profil
# wpa-psk : les appareils Apple le choisissent, la carte ne le tient pas, et ils
# refusent le mot de passe pourtant juste. "pmf disable" laisse le WPA2 seul.
WPA2_SEUL = ("wifi-sec.pmf", "disable")

DEVICE_FIELDS = ("GENERAL.DEVICE,GENERAL.TYPE,GENERAL.STATE,GENERAL.CONNECTION,"
                 "WIRED-PROPERTIES.CARRIER,IP4.ADDRESS")


class HotspotError(Exception):
    """Echec a montrer a l'utilisateur : message court, en francais."""


Run = Callable[..., tuple[int, str, str]]


def run_nmcli(*args: str, timeout: int = 60) -> tuple[int, str, str]:
    """Lance nmcli ; rend (code, stdout, stderr). Ne leve jamais : un timeout ou un nmcli absent rend (124 ou 127, "", message)."""
    try:
        proc = subprocess.run(["nmcli", *args], capture_output=True, text=True,
                              timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, "", f"nmcli n'a pas répondu en {timeout} s"
    except FileNotFoundError:
        return 127, "", "nmcli est introuvable"
    except OSError as exc:
        return 127, "", f"nmcli ne peut pas être lancé : {exc}"
    return proc.returncode, proc.stdout, proc.stderr


def _echec(err: str, password: str | None = None) -> HotspotError:
    """Message d'erreur tire de stderr. Le mot de passe est masque avant la coupe."""
    texte = err.strip()
    if password:
        texte = texte.replace(password, "***")
    return HotspotError(texte[:200] or "nmcli a échoué")


def _appareil(bloc: dict[str, str], adresses: list[str]) -> dict:
    """Un bloc de `nmcli dev show` mis en dict."""
    try:
        state = int(bloc.get("GENERAL.STATE", "").split()[0])
    except (IndexError, ValueError):
        state = 0
    return {
        "device": bloc["GENERAL.DEVICE"],
        "type": bloc.get("GENERAL.TYPE", ""),
        "state": state,
        "connection": bloc.get("GENERAL.CONNECTION", ""),
        "carrier": bloc.get("WIRED-PROPERTIES.CARRIER"),
        "ipv4": list(adresses),
    }


def devices(run: Run = run_nmcli) -> list[dict]:
    """Etat de chaque appareil NetworkManager, un dict par bloc de `nmcli dev show`."""
    code, out, err = run("-t", "-f", DEVICE_FIELDS, "dev", "show")
    if code != 0:
        raise HotspotError("NetworkManager ne répond pas : " + err.strip()[:200])
    rendus: list[dict] = []
    bloc: dict[str, str] = {}
    adresses: list[str] = []
    # La ligne vide finale ferme le dernier bloc.
    for ligne in out.splitlines() + [""]:
        if not ligne.strip():
            if "GENERAL.DEVICE" in bloc:
                rendus.append(_appareil(bloc, adresses))
            bloc, adresses = {}, []
            continue
        if ":" not in ligne:
            continue
        cle, valeur = ligne.split(":", 1)
        if cle.startswith("IP4.ADDRESS"):
            adresses.append(valeur)
        else:
            bloc[cle] = valeur
    return rendus


def profile(run: Run = run_nmcli) -> dict | None:
    """Profil coeos-hotspot, ou None s'il n'existe pas."""
    code, out, _ = run("-g", "connection.interface-name", "con", "show", CON)
    if code != 0:
        return None
    return {"interface": out.strip()}


def pick_interface(devs: list[dict]) -> str:
    """Carte wifi a donner au hotspot : une wifi libre, de preference une USB (wlx)."""
    wifi = [d for d in devs if d["type"] == "wifi"]
    if len(wifi) < 2:
        raise HotspotError("Le hotspot demande deux cartes wifi : une pour le hotspot, une pour le wifi de la maison.")
    libres = [d for d in wifi if d["state"] != 100]
    if not libres:
        raise HotspotError("Aucune carte wifi libre pour le hotspot.")
    usb = [d for d in libres if d["device"].startswith("wlx")]
    choisie = usb[0] if usb else libres[-1]
    return choisie["device"]


def rebind(iface: str, devs: list[dict], run: Run = run_nmcli) -> str:
    """Carte du profil, encore branchee ou remplacee.

    Le nom d'une cle wifi USB porte son adresse materielle : une cle remplacee
    change de nom, et le profil reste lie a une carte qui n'existe plus. Il passe
    alors sur la carte que pick_interface choisit ; le mot de passe ne bouge pas.
    """
    if any(d["device"] == iface for d in devs):
        return iface
    nouvelle = pick_interface(devs)
    code, _, err = run("con", "modify", CON, "connection.interface-name", nouvelle)
    if code != 0:
        raise _echec(err)
    log.warning("hotspot : carte %s absente, profil passé sur %s", iface or "(aucune)", nouvelle)
    return nouvelle


def client_interface(devs: list[dict], hotspot_if: str | None) -> str | None:
    """Carte wifi du wifi de la maison : jamais celle du hotspot, de preference connectee."""
    autres = [d for d in devs if d["type"] == "wifi" and d["device"] != hotspot_if]
    for d in autres:
        if d["state"] == 100:
            return d["device"]
    return autres[0]["device"] if autres else None


def online(devs: list[dict], hotspot_if: str | None) -> bool:
    """Vrai si une carte ethernet ou wifi (hors hotspot) a une adresse IPv4 utile."""
    for d in devs:
        if d["device"] == hotspot_if or d["type"] not in ("ethernet", "wifi"):
            continue
        if d["type"] == "ethernet" and d["carrier"] == "off":
            continue
        if any(not a.startswith("169.254.") for a in d["ipv4"]):
            return True
    return False


def active(devs: list[dict], hotspot_if: str | None) -> bool:
    """Vrai si le hotspot est allume sur sa carte."""
    return any(d["device"] == hotspot_if and d["state"] == 100 and d["connection"] == CON
               for d in devs)


def validate_password(password) -> str:
    """Mot de passe : 8 a 63 caracteres ASCII imprimables. Rend le mot de passe."""
    if (not isinstance(password, str) or not 8 <= len(password) <= 63
            or any(not 32 <= ord(c) <= 126 for c in password)):
        raise HotspotError("Le mot de passe du hotspot doit faire entre 8 et 63 caractères, sans accent.")
    return password


def status(run: Run = run_nmcli) -> dict:
    """Etat du hotspot. Ne rend jamais le mot de passe."""
    devs = devices(run)
    prof = profile(run)
    iface = prof["interface"] if prof else None
    return {
        "available": sum(1 for d in devs if d["type"] == "wifi") >= 2,
        "enabled": prof is not None,
        "active": active(devs, iface),
        "ssid": SSID,
        "interface": iface,
        "online": online(devs, iface),
    }


def enable(password, run: Run = run_nmcli) -> dict:
    """Cree ou met a jour le profil coeos-hotspot avec ce mot de passe."""
    validate_password(password)
    if profile(run) is not None:
        code, _, err = run("con", "modify", CON, "wifi-sec.psk", password,
                           *WPA2_SEUL)
        if code != 0:
            raise _echec(err, password)
        # Le veilleur le rallumera avec le nouveau mot de passe si la box est hors reseau.
        run("con", "down", CON)
    else:
        iface = pick_interface(devices(run))
        code, _, err = run(
            "con", "add", "type", "wifi", "ifname", iface, "con-name", CON,
            "autoconnect", "no", "ssid", SSID,
            "802-11-wireless.mode", "ap", "802-11-wireless.band", "bg",
            "ipv4.method", "shared", "ipv6.method", "disabled",
            "wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.proto", "rsn",
            "wifi-sec.pairwise", "ccmp", "wifi-sec.group", "ccmp",
            "wifi-sec.psk", password, *WPA2_SEUL)
        if code != 0:
            raise _echec(err, password)
    return status(run)


def disable(run: Run = run_nmcli) -> dict:
    """Coupe et supprime le profil coeos-hotspot. Sans profil, ne fait rien."""
    if profile(run) is not None:
        run("con", "down", CON)
        code, _, err = run("con", "delete", CON)
        if code != 0:
            raise _echec(err)
    return status(run)


def tick(counts: dict, run: Run = run_nmcli) -> str | None:
    """Un regard du veilleur. Rend "up", "down" ou None selon l'action prise."""
    prof = profile(run)
    if prof is None:
        counts["online"] = 0
        counts["offline"] = 0
        return None
    devs = devices(run)
    iface = rebind(prof["interface"], devs, run)
    on = online(devs, iface)
    act = active(devs, iface)
    if on:
        counts["online"] = counts.get("online", 0) + 1
        counts["offline"] = 0
    else:
        counts["offline"] = counts.get("offline", 0) + 1
        counts["online"] = 0
    if act and counts.get("online", 0) >= DOWN_AFTER:
        code, _, err = run("con", "down", CON)
        if code != 0:
            raise _echec(err)
        return "down"
    if not act and counts.get("offline", 0) >= UP_AFTER:
        code, _, err = run("con", "up", CON)
        if code != 0:
            raise _echec(err)
        return "up"
    return None


def watch(stop: threading.Event, run: Run = run_nmcli) -> None:
    """Boucle du veilleur, un regard toutes les CHECK_EVERY secondes, jusqu'a stop."""
    counts = {"online": 0, "offline": 0}
    last_error = None
    while not stop.wait(CHECK_EVERY):
        try:
            action = tick(counts, run)
            if action:   # en warning : seul niveau que le journal du conteneur garde
                log.warning("hotspot %s", action)
            last_error = None
        except Exception as exc:   # ne leve jamais
            if str(exc) != last_error:      # une meme erreur n'est journalisee qu'une fois
                log.warning("hotspot : %s", exc)
            last_error = str(exc)
