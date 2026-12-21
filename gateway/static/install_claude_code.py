#!/usr/bin/env python3
# Installeur du client coeos-brain pour Claude Code, servi par la box.
"""Installe ou retire le hook de capture de coeos-brain dans Claude Code.

Usage : curl -fsS http://memory.local/install/claude-code | python3 -
Options : --url, --token, --uninstall, --dry-run.
Ne touche qu'aux reglages de Claude Code et au dossier client. La box n'est
interrogee que pour l'installation (verification, puis telechargement du hook).
"""
from __future__ import annotations

import argparse
import copy
import datetime
import json
import os
import shutil
import stat
import sys
import tempfile
import urllib.request

BOX_URL = "__BOX_URL__"
MARKER = "# coeos-capture"
EVENTS = ("SessionEnd", "PreCompact")
HOOK_TIMEOUT = 15
LEGACY = ("hooks/session-end.py", "hooks/pre-compact.py")
PLACEHOLDER = "__BOX" + "_URL__"
LIBELLES = {
    "ajoute": "ajouté",
    "maj": "mis à jour",
    "en place": "déjà en place",
}


class _Illisible(Exception):
    """Reglages de Claude Code absents d'une forme exploitable."""


def _dossier_client():
    return os.environ.get("COEOS_HOME") or os.path.join(os.path.expanduser("~"), ".coeos")


def _chemin_reglages():
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    return os.path.join(base, "settings.json")


def _msg_illisible(chemin):
    return f"Réglages de Claude Code illisibles : {chemin}. Rien n'a été modifié."


def _erreur(message, code):
    print(message, file=sys.stderr)
    return code


def _lire_url(url, timeout):
    with urllib.request.urlopen(url, timeout=timeout) as reponse:
        return reponse.read()


def _lire_reglages(chemin):
    if not os.path.exists(chemin):
        return {}
    try:
        with open(chemin, encoding="utf-8") as fichier:
            reglages = json.load(fichier)
    except (OSError, ValueError):
        raise _Illisible()
    if not isinstance(reglages, dict):
        raise _Illisible()
    hooks = reglages.get("hooks", {})
    if not isinstance(hooks, dict) or not all(isinstance(v, list) for v in hooks.values()):
        raise _Illisible()
    return reglages


def _est_notre_hook(hook):
    return isinstance(hook, dict) and MARKER in str(hook.get("command", ""))


def _tous_les_hooks(reglages):
    hooks = reglages.get("hooks")
    if not isinstance(hooks, dict):
        return
    for evenement, groupes in hooks.items():
        if not isinstance(groupes, list):
            continue
        for groupe in groupes:
            if not isinstance(groupe, dict) or not isinstance(groupe.get("hooks"), list):
                continue
            for hook in groupe["hooks"]:
                if isinstance(hook, dict):
                    yield evenement, hook


def _evenements_legacy(reglages):
    trouves = []
    for evenement, hook in _tous_les_hooks(reglages):
        commande = str(hook.get("command", ""))
        if any(texte in commande for texte in LEGACY) and evenement not in trouves:
            trouves.append(evenement)
    return trouves


def _rapporter_legacy(evenements):
    if evenements:
        liste = ", ".join(evenements)
        print(f"Attention : d'anciens hooks mémoire sont encore installés ({liste}) ; "
              "les sessions seraient résumées deux fois.")


def _poser_hook(reglages, evenement, commande):
    """Ajoute ou met a jour notre hook pour un evenement ; renvoie le statut."""
    hooks = reglages.setdefault("hooks", {})
    groupes = hooks.get(evenement, [])
    nouveaux = []
    statut = None
    doublons = 0
    for groupe in groupes:
        if not isinstance(groupe, dict) or not isinstance(groupe.get("hooks"), list):
            nouveaux.append(groupe)
            continue
        restants = []
        retires = 0
        for hook in groupe["hooks"]:
            if not _est_notre_hook(hook):
                restants.append(hook)
            elif statut is None:
                if hook.get("command") != commande or hook.get("timeout") != HOOK_TIMEOUT:
                    hook["command"] = commande
                    hook["timeout"] = HOOK_TIMEOUT
                    statut = "maj"
                else:
                    statut = "en place"
                restants.append(hook)
            else:
                doublons += 1
                retires += 1
        if retires and not restants:
            continue
        groupe["hooks"] = restants
        nouveaux.append(groupe)
    if statut is None:
        nouveaux.append({
            "matcher": "",
            "hooks": [{"type": "command", "command": commande, "timeout": HOOK_TIMEOUT}],
        })
        statut = "ajoute"
    elif doublons and statut == "en place":
        statut = "maj"
    hooks[evenement] = nouveaux
    return statut


def _retirer_hooks(reglages):
    """Retire tous nos hooks ; renvoie leur nombre."""
    hooks = reglages.get("hooks")
    if not isinstance(hooks, dict):
        return 0
    total = 0
    for evenement in list(hooks):
        nouveaux = []
        retires_evt = 0
        for groupe in hooks[evenement]:
            if not isinstance(groupe, dict) or not isinstance(groupe.get("hooks"), list):
                nouveaux.append(groupe)
                continue
            restants = [hook for hook in groupe["hooks"] if not _est_notre_hook(hook)]
            retires = len(groupe["hooks"]) - len(restants)
            retires_evt += retires
            if retires and not restants:
                continue
            groupe["hooks"] = restants
            nouveaux.append(groupe)
        if not retires_evt:
            continue
        total += retires_evt
        if nouveaux:
            hooks[evenement] = nouveaux
        else:
            del hooks[evenement]
    if total and not hooks:
        del reglages["hooks"]
    return total


def _commande_hook(dossier):
    python = shutil.which("python3") or sys.executable
    script = os.path.join(dossier, "capture.py")
    return f'"{python}" "{script}" {MARKER}'


def _jeton_existant(chemin):
    try:
        with open(chemin, encoding="utf-8") as fichier:
            config = json.load(fichier)
    except (OSError, ValueError):
        return ""
    jeton = config.get("token") if isinstance(config, dict) else None
    return jeton if isinstance(jeton, str) else ""


def _ecrire_fichier(chemin, donnees, mode):
    descripteur = os.open(chemin, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(descripteur, "wb") as fichier:
        fichier.write(donnees)
    os.chmod(chemin, mode)


def _sauvegarder(chemin):
    horodatage = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    base = f"{chemin}.bak-{horodatage}-coeos"
    cible = base
    numero = 2
    # Ne jamais ecraser une sauvegarde existante : suffixe si la seconde est deja prise.
    while os.path.exists(cible):
        cible = f"{base}-{numero}"
        numero += 1
    shutil.copy2(chemin, cible)
    return cible


def _ecrire_reglages(chemin, reglages):
    dossier = os.path.dirname(chemin)
    os.makedirs(dossier, exist_ok=True)
    mode = stat.S_IMODE(os.stat(chemin).st_mode) if os.path.exists(chemin) else 0o644
    texte = json.dumps(reglages, indent=2, ensure_ascii=False) + "\n"
    descripteur, temporaire = tempfile.mkstemp(dir=dossier, prefix=".settings.json.", suffix=".tmp")
    try:
        with os.fdopen(descripteur, "w", encoding="utf-8") as fichier:
            fichier.write(texte)
        os.chmod(temporaire, mode)
        os.replace(temporaire, chemin)
    except BaseException:
        try:
            os.remove(temporaire)
        except OSError:
            pass
        raise


def _installer(args, dossier, chemin):
    brut = args.url if args.url is not None else BOX_URL
    if not brut or brut == PLACEHOLDER or not brut.rstrip("/"):
        return _erreur("Adresse de la box inconnue : relancer avec --url http://memory.local", 2)
    url = brut.rstrip("/")

    try:
        sante = json.loads(_lire_url(url + "/health", 10).decode("utf-8", errors="replace"))
    except Exception:
        sante = None
    if not (isinstance(sante, dict) and sante.get("ok") is True):
        return _erreur(f"La box ne répond pas à {url} : vérifier qu'elle est allumée "
                       "et sur le même réseau.", 1)

    try:
        source = _lire_url(url + "/install/capture.py", 30)
    except Exception:
        source = b""
    debut = source.decode("utf-8", errors="replace").splitlines()[:5]
    if not any(MARKER in ligne for ligne in debut):
        return _erreur("Script de capture invalide.", 1)

    try:
        reglages = _lire_reglages(chemin)
    except _Illisible:
        return _erreur(_msg_illisible(chemin), 1)

    capture = os.path.join(dossier, "capture.py")
    config_chemin = os.path.join(dossier, "config.json")
    commande = _commande_hook(dossier)
    nouveau = copy.deepcopy(reglages)
    statuts = {evenement: _poser_hook(nouveau, evenement, commande) for evenement in EVENTS}
    legacy = _evenements_legacy(nouveau)
    modifie = nouveau != reglages

    if args.dry_run:
        for evenement in EVENTS:
            print(f"Hook {evenement} : {LIBELLES[statuts[evenement]]}.")
        if modifie:
            print(f"Serait écrit : {capture}, {config_chemin}, {chemin}")
        else:
            print(f"Serait écrit : {capture}, {config_chemin} (réglages inchangés)")
        _rapporter_legacy(legacy)
        print("Essai à blanc : rien n'a été écrit.")
        return 0

    sauvegarde = None
    try:
        existait = os.path.isdir(dossier)
        os.makedirs(dossier, exist_ok=True)
        if not existait:
            os.chmod(dossier, 0o700)
        _ecrire_fichier(capture, source, 0o755)
        jeton = args.token if args.token is not None else _jeton_existant(config_chemin)
        config = {"url": url, "token": jeton}
        _ecrire_fichier(config_chemin,
                        (json.dumps(config, indent=2, ensure_ascii=False) + "\n").encode("utf-8"),
                        0o600)
        if modifie:
            if os.path.exists(chemin):
                sauvegarde = _sauvegarder(chemin)
            _ecrire_reglages(chemin, nouveau)
    except OSError as erreur:
        return _erreur(f"Écriture impossible : {erreur}", 1)

    print(f"Script de capture écrit : {capture}")
    print(f"Configuration écrite : {config_chemin}")
    for evenement in EVENTS:
        print(f"Hook {evenement} : {LIBELLES[statuts[evenement]]}.")
    if sauvegarde:
        print(f"Sauvegarde des réglages : {sauvegarde}")
    etat = "" if modifie else " (inchangés)"
    print(f"Réglages : {chemin}{etat}")
    _rapporter_legacy(legacy)
    print("Fermer et rouvrir les sessions Claude Code en cours.")
    return 0


def _desinstaller(args, dossier, chemin):
    try:
        reglages = _lire_reglages(chemin)
    except _Illisible:
        return _erreur(_msg_illisible(chemin), 1)
    nouveau = copy.deepcopy(reglages)
    retires = _retirer_hooks(nouveau)
    modifie = nouveau != reglages
    fichiers = [p for p in (os.path.join(dossier, "capture.py"),
                            os.path.join(dossier, "config.json"))
                if os.path.exists(p)]
    if not retires and not fichiers:
        print("Rien à retirer : aucun hook Coeos n'est installé.")
        return 0
    if args.dry_run:
        print(f"Serait retiré : {retires} hook(s) Coeos dans {chemin}.")
        for p in fichiers:
            print(f"Serait supprimé : {p}")
        print("Essai à blanc : rien n'a été écrit.")
        return 0

    sauvegarde = None
    try:
        if modifie:
            sauvegarde = _sauvegarder(chemin)
            _ecrire_reglages(chemin, nouveau)
        for p in fichiers:
            os.remove(p)
    except OSError as erreur:
        return _erreur(f"Écriture impossible : {erreur}", 1)

    print(f"Hooks Coeos retirés : {retires} dans {chemin}.")
    if sauvegarde:
        print(f"Sauvegarde des réglages : {sauvegarde}")
    for p in fichiers:
        print(f"Supprimé : {p}")
    journal = os.path.join(dossier, "capture.log")
    if os.path.exists(journal):
        print(f"Journal conservé : {journal}")
    print("Fermer et rouvrir les sessions Claude Code en cours.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Installe le client coeos-brain dans Claude Code.")
    parser.add_argument("--url", help="adresse de la box, par exemple http://memory.local")
    parser.add_argument("--token", help="jeton de la box, envoyé dans l'en-tête X-Admin-Token")
    parser.add_argument("--uninstall", action="store_true",
                        help="retire les hooks Coeos et les fichiers installés")
    parser.add_argument("--dry-run", action="store_true",
                        help="affiche les changements sans rien écrire")
    args = parser.parse_args(argv)
    dossier = _dossier_client()
    chemin = _chemin_reglages()
    if args.uninstall:
        return _desinstaller(args, dossier, chemin)
    return _installer(args, dossier, chemin)


if __name__ == "__main__":
    sys.exit(main())
