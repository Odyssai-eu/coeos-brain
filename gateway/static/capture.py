#!/usr/bin/env python3
# coeos-capture
"""Hook Claude Code du client coeos-brain.

Mode hook (sans argument) : lit l'entree standard de Claude Code, verifie que le
fichier de session existe, lance un envoi detache et rend la main tout de suite.
Mode envoi (--send <json>) : lit la fin du fichier de session et la poste a la box.

Le hook ne contient aucune logique : tout le resume se fait sur la box.
Il n'ecrit jamais sur la sortie standard ni sur l'erreur standard, et sort
toujours avec le code 0.
"""
from __future__ import annotations

import datetime
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request

CLIENT = "claude-code"
POST_TIMEOUT = 120
LOG_MAX_BYTES = 200_000
LOG_KEEP_BYTES = 50_000


def _entier_env(nom, defaut):
    # Variable d'environnement de test : permet de regler la taille de la queue.
    try:
        valeur = int(os.environ[nom])
    except (KeyError, ValueError):
        return defaut
    return valeur if valeur > 0 else defaut


TAIL_BYTES = _entier_env("COEOS_TAIL_BYTES", 8 * 1024 * 1024)


def _home():
    return os.environ.get("COEOS_HOME") or os.path.join(os.path.expanduser("~"), ".coeos")


def _court(texte, limite=200):
    # Une seule ligne, au plus `limite` caracteres.
    return " ".join(str(texte).split())[:limite]


def _debut_de_ligne(morceau):
    # Ecarte la premiere ligne du morceau, potentiellement tronquee.
    position = morceau.find(b"\n")
    return morceau[position + 1:] if position >= 0 else b""


def _journal(home, event, session_id, resultat):
    iso = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    evenement = _court(event) if event else "-"
    session = _court(session_id, 8) if session_id else "-"
    ligne = f"{iso} {evenement} {session} {resultat}\n"
    os.makedirs(home, exist_ok=True)
    chemin = os.path.join(home, "capture.log")
    try:
        taille = os.path.getsize(chemin)
    except OSError:
        taille = 0
    if taille > LOG_MAX_BYTES:
        with open(chemin, "rb") as journal:
            journal.seek(taille - LOG_KEEP_BYTES)
            garde = _debut_de_ligne(journal.read(LOG_KEEP_BYTES))
        with open(chemin, "wb") as journal:
            journal.write(garde)
    with open(chemin, "ab") as journal:
        journal.write(ligne.encode("utf-8"))


def _lire_config(home):
    try:
        with open(os.path.join(home, "config.json"), encoding="utf-8") as fichier:
            config = json.load(fichier)
    except (OSError, ValueError):
        return None
    return config if isinstance(config, dict) else None


def _lire_fin(chemin):
    with open(chemin, "rb") as fichier:
        fichier.seek(0, os.SEEK_END)
        taille = fichier.tell()
        if taille > TAIL_BYTES:
            fichier.seek(taille - TAIL_BYTES)
            morceau = _debut_de_ligne(fichier.read(TAIL_BYTES))
        else:
            fichier.seek(0)
            morceau = fichier.read()
    return morceau.decode("utf-8", errors="replace")


def _champ_erreur(erreur):
    try:
        corps = json.loads(erreur.read().decode("utf-8", errors="replace"))
    except Exception:
        corps = None
    if isinstance(corps, dict) and corps.get("error") is not None:
        return _court(corps["error"])
    return _court(erreur.reason)


def _resultat_succes(reponse):
    try:
        corps = json.loads(reponse.read().decode("utf-8", errors="replace"))
    except ValueError:
        corps = None
    if not isinstance(corps, dict):
        corps = {}
    statut = corps.get("status")
    # Session acceptee : son identifiant ; session ecartee : le motif donne par la box.
    identifiant = corps.get("id")
    if identifiant is None:
        identifiant = corps.get("reason")
    if identifiant is None:
        identifiant = reponse.reason
    statut_court = _court(statut) if statut is not None else "-"
    return f"HTTP {reponse.status} {statut_court} {_court(identifiant)}"


def _envoyer(brut):
    home = _home()
    try:
        envoi = json.loads(brut)
    except ValueError:
        return
    if not isinstance(envoi, dict):
        return
    evenement = envoi.get("event")
    session_id = envoi.get("session_id")
    config = _lire_config(home)
    url = config.get("url") if config else None
    if not isinstance(url, str) or not url:
        _journal(home, evenement, session_id, "configuration absente")
        return
    jeton = config.get("token")
    if not isinstance(jeton, str):
        jeton = ""
    resultat = None
    try:
        texte = _lire_fin(envoi.get("transcript_path"))
        corps = json.dumps({
            "session_id": session_id,
            "cwd": envoi.get("cwd"),
            "event": evenement,
            "client": CLIENT,
            "transcript": texte,
        }, ensure_ascii=False).encode("utf-8")
        entetes = {"Content-Type": "application/json"}
        if jeton:
            entetes["X-Admin-Token"] = jeton
        requete = urllib.request.Request(
            url.rstrip("/") + "/sessions", data=corps, headers=entetes, method="POST")
        with urllib.request.urlopen(requete, timeout=POST_TIMEOUT) as reponse:
            resultat = _resultat_succes(reponse)
    except urllib.error.HTTPError as erreur:
        resultat = f"HTTP {erreur.code} {_champ_erreur(erreur)}"
    except Exception as erreur:
        resultat = f"erreur {type(erreur).__name__}: {_court(erreur)}"
    _journal(home, evenement, session_id, resultat)


def _accrocher():
    charge = None
    try:
        charge = json.loads(sys.stdin.read())
    except ValueError:
        return
    if not isinstance(charge, dict):
        return
    home = _home()
    evenement = charge.get("hook_event_name")
    session_id = charge.get("session_id")
    transcript = charge.get("transcript_path")
    if not isinstance(transcript, str) or not os.path.isfile(transcript):
        _journal(home, evenement, session_id, "transcript absent")
        return
    envoi = {
        "session_id": session_id,
        "transcript_path": transcript,
        "cwd": charge.get("cwd"),
        "event": evenement,
    }
    commande = [sys.executable, os.path.abspath(__file__), "--send", json.dumps(envoi)]
    options = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NO_WINDOW
    else:
        options["start_new_session"] = True
    subprocess.Popen(commande, **options)


def main(argv):
    if len(argv) == 3 and argv[1] == "--send":
        _envoyer(argv[2])
    else:
        _accrocher()


if __name__ == "__main__":
    try:
        main(sys.argv)
    except Exception:
        pass
    sys.exit(0)
