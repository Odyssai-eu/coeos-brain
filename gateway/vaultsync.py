"""Synchronisation du vault vers la forge de la box.

Le vault (config.VAULT_DIR) est un clone git d un depot de la forge de la box. Une
boucle regarde toutes les INTERVAL secondes si les dossiers de contenu ont change ;
si oui elle commite puis pousse. L ordinateur de l utilisateur garde un clone du meme
depot, ouvert dans Obsidian. La box ecrit, l ordinateur lit.

Bibliotheque standard seulement. Les valeurs de config sont lues a l appel, jamais a
l import : les tests les remplacent.
"""
from __future__ import annotations

import logging
import os
import subprocess
import threading
import time
from datetime import datetime, timezone

import config

log = logging.getLogger("gateway.vaultsync")

DIRS = ("sources", "originals", "daily", "knowledge")
EXCLUDE = "originals/.tmp"          # fichiers en cours d ecriture, jamais commites
INTERVAL = 30                       # secondes entre deux passes
AUTHOR_NAME = "coeos-brain"
AUTHOR_EMAIL = "coeos-brain@localhost"
# Un verrou d index plus vieux que la plus longue commande git (900 s) est le reste
# d un git tue en plein travail (arret du conteneur), pas un git en cours.
STALE_LOCK_SECONDS = 1200

# Aide d identifiants passee a git. Elle lit VAULT_GIT_USER et VAULT_GIT_PASSWORD dans
# l environnement du processus : le mot de passe ne figure jamais sur la ligne de commande.
_CREDENTIAL_HELPER = (
    r"""!f() { test "$1" = get || exit 0; """
    r"""printf 'username=%s\npassword=%s\n' "$VAULT_GIT_USER" "$VAULT_GIT_PASSWORD"; }; f"""
)

_INITIAL = {"state": "off", "error": None, "committed_at": None, "pushed_at": None}
_STATE: dict = dict(_INITIAL)
_LOCK = threading.Lock()


class SyncError(Exception):
    """Echec d une passe de synchronisation. Le message est montrable a l utilisateur."""


# ---------------------------------------------------------------- configuration

def remote_url() -> str | None:
    forge = config.get("FORGE_URL", "http://forgejo:3000").rstrip("/")
    user = config.get("BRAIN_USER")
    repo = config.get("VAULT_REPO", "shared-memory")
    if not user:
        return None
    return f"{forge}/{user}/{repo}.git"


def credentials() -> tuple[str, str] | None:
    user = config.get("BRAIN_USER")
    password = config.get("BRAIN_PASSWORD")
    if not user or not password:
        return None
    return user, password


def _secret() -> str:
    creds = credentials()
    return creds[1] if creds else ""


def _redact(text: str, secret: str) -> str:
    return text.replace(secret, "***") if secret else text


def _tail(text: str | None, secret: str = "") -> str:
    """Derniere ligne non vide d une sortie de git, mot de passe masque, 200 caracteres max."""
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    last = _redact(lines[-1] if lines else "", secret)
    return last[:200]


# ---------------------------------------------------------------- git

def git(*args: str, timeout: int = 120, auth: bool = False) -> subprocess.CompletedProcess:
    """Lance git dans le vault. Sans `check` : l appelant lit returncode."""
    cmd = ["git", "-c", f"user.name={AUTHOR_NAME}", "-c", f"user.email={AUTHOR_EMAIL}",
           "-c", "core.bigFileThreshold=2m", "-c", "commit.gpgsign=false"]
    env = dict(os.environ)
    env.pop("VAULT_GIT_USER", None)
    env.pop("VAULT_GIT_PASSWORD", None)
    env.update(GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
    if auth:
        creds = credentials()
        if creds is not None:
            cmd += ["-c", "credential.helper=", "-c", f"credential.helper={_CREDENTIAL_HELPER}"]
            env["VAULT_GIT_USER"], env["VAULT_GIT_PASSWORD"] = creds
    cmd += list(args)
    try:
        return subprocess.run(cmd, cwd=str(config.VAULT_DIR), capture_output=True,
                              text=True, errors="replace", env=env, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise SyncError(f"git {args[0] if args else ''} : delai depasse") from exc
    except OSError as exc:
        raise SyncError("git introuvable") from exc


def is_repo() -> bool:
    return (config.VAULT_DIR / ".git").exists()


def branch() -> str:
    proc = git("rev-parse", "--abbrev-ref", "HEAD")
    name = proc.stdout.strip()
    if proc.returncode != 0 or not name or name == "HEAD":
        raise SyncError("vault : branche introuvable")
    return name


def recover() -> None:
    """Remet le depot d aplomb apres un arret en plein travail (conteneur coupe pendant
    une passe) : un rebase laisse en cours est abandonne, un verrou d index perime est
    retire. Sans cela la passe suivante echouerait indefiniment."""
    git_dir = config.VAULT_DIR / ".git"
    if (git_dir / "rebase-merge").exists() or (git_dir / "rebase-apply").exists():
        log.warning("vault : rebase interrompu, abandon")
        git("rebase", "--abort")
    lock = git_dir / "index.lock"
    try:
        age = time.time() - lock.stat().st_mtime
    except OSError:
        return
    if age > STALE_LOCK_SECONDS:
        log.warning("vault : verrou d index perime (%d s), retire", age)
        lock.unlink(missing_ok=True)


def _retained() -> list[str]:
    """Dossiers de DIRS qui existent sur disque ou qui ont des fichiers suivis."""
    kept = []
    for folder in DIRS:
        if (config.VAULT_DIR / folder).exists():
            kept.append(folder)
        elif git("ls-files", "--", folder).stdout.strip():
            kept.append(folder)
    return kept


def stage() -> list[str]:
    """Ajoute a l index le contenu des dossiers du vault ; rend les chemins en attente."""
    folders = _retained()
    if not folders:
        return []
    proc = git("add", "-f", "-A", "--", *folders, f":(exclude){EXCLUDE}", timeout=900)
    if proc.returncode != 0:
        raise SyncError(f"vault : ajout impossible ({_tail(proc.stderr)})")
    proc = git("diff", "--cached", "--name-only", "-z", "--", *folders)
    if proc.returncode != 0:
        raise SyncError(f"vault : lecture de l index impossible ({_tail(proc.stderr)})")
    return [path for path in proc.stdout.split("\0") if path]


def commit(paths: list[str]) -> str:
    """Commite seulement le contenu des dossiers du vault touches par `paths`. Rend le hash."""
    if not paths:
        raise ValueError("commit : aucun chemin")
    dirs: list[str] = []
    for path in paths:
        first = path.split("/", 1)[0]
        if first in DIRS and first not in dirs:
            dirs.append(first)
    if not dirs:
        raise ValueError("commit : aucun dossier du vault")
    count = len(paths)
    head = f"vault: {count} fichier" if count == 1 else f"vault: {count} fichiers"
    lines = [head, ""] + paths[:20]
    if count > 20:
        lines.append("...")
    proc = git("commit", "-q", "-m", "\n".join(lines), "--", *dirs, timeout=900)
    if proc.returncode != 0:
        raise SyncError(f"vault : commit impossible ({_tail(proc.stderr)})")
    rev = git("rev-parse", "HEAD")
    if rev.returncode != 0:
        raise SyncError(f"vault : commit impossible ({_tail(rev.stderr)})")
    return rev.stdout.strip()


def pending() -> bool:
    """Vrai si HEAD differe de la reference de la forge connue localement."""
    head = git("rev-parse", "HEAD")
    if head.returncode != 0:
        raise SyncError(f"vault : lecture de HEAD impossible ({_tail(head.stderr)})")
    ref = git("rev-parse", "--verify", "-q", f"refs/remotes/origin/{branch()}")
    if ref.returncode != 0:
        return True
    return head.stdout.strip() != ref.stdout.strip()


def push() -> None:
    url = remote_url()
    if url is None:
        raise SyncError("forge non configuree (BRAIN_USER)")
    if credentials() is None and url.startswith("http"):
        raise SyncError("identifiants de la forge absents (BRAIN_PASSWORD)")
    secret = _secret()
    b = branch()
    ref = f"refs/remotes/origin/{b}"

    fetched = git("fetch", url, f"+refs/heads/{b}:{ref}", auth=True, timeout=300)
    if fetched.returncode != 0:
        raise SyncError(f"forge injoignable ({_tail(fetched.stderr, secret)})")

    if git("merge-base", "--is-ancestor", ref, "HEAD").returncode != 0:
        # La forge a des commits que le vault n a pas : on rejoue les nôtres par-dessus.
        rebased = git("rebase", ref, timeout=300)
        if rebased.returncode != 0:
            git("rebase", "--abort")
            if "CONFLICT" in rebased.stdout + rebased.stderr:
                raise SyncError("vault : la forge a change les memes fichiers, envoi suspendu")
            # Autre cause (fichier modifie hors des dossiers du vault, par exemple) :
            # la passe suivante reessaie, le message dit ce que git a refuse.
            raise SyncError(
                f"vault : recalage sur la forge impossible ({_tail(rebased.stderr)})")

    pushed = git("push", url, f"HEAD:refs/heads/{b}", auth=True, timeout=1800)
    if pushed.returncode != 0:
        raise SyncError(f"envoi refuse par la forge ({_tail(pushed.stderr, secret)})")

    updated = git("update-ref", ref, "HEAD")
    if updated.returncode != 0:
        raise SyncError(f"vault : reference locale non mise a jour ({_tail(updated.stderr)})")


# ---------------------------------------------------------------- etat et passes

def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _record(**changes) -> None:
    with _LOCK:
        _STATE.update(changes)


def _reset() -> None:
    """Remet l etat du module a zero (utilise par les tests)."""
    with _LOCK:
        _STATE.clear()
        _STATE.update(_INITIAL)


def status() -> dict:
    with _LOCK:
        return dict(_STATE)


def _pass() -> int:
    """Une passe complete ; rend le nombre de fichiers commites. Leve en cas d echec."""
    recover()
    paths = stage()
    if paths:
        commit(paths)
        _record(committed_at=_now())
    if pending():
        push()
        _record(pushed_at=_now())
    return len(paths)


def _sync() -> tuple[int, dict]:
    """Une passe, etat mis a jour. Ne leve jamais. Rend (fichiers commites, etat)."""
    sent = 0
    try:
        if not is_repo():
            _record(state="off", error=None)
        else:
            sent = _pass()
            _record(state="ok", error=None)
    except SyncError as exc:
        _record(state="error", error=_redact(str(exc), _secret()))
    except Exception as exc:
        log.exception("vault : passe de synchronisation en echec")
        _record(state="error", error=_redact(str(exc) or type(exc).__name__, _secret()))
    return sent, status()


def sync_once() -> dict:
    return _sync()[1]


def run_forever(stop: threading.Event) -> None:
    last_warning: str | None = None
    while not stop.is_set():
        before = status()["pushed_at"]
        sent, snapshot = _sync()
        if snapshot["state"] == "ok":
            last_warning = None
            if snapshot["pushed_at"] != before:
                log.info("vault : envoi reussi (%d fichier(s))", sent)
        elif snapshot["state"] == "error" and snapshot["error"] != last_warning:
            log.warning("vault : envoi suspendu (%s)", snapshot["error"])
            last_warning = snapshot["error"]
        stop.wait(INTERVAL)


def start() -> tuple[threading.Event, threading.Thread]:
    stop = threading.Event()
    thread = threading.Thread(target=run_forever, args=(stop,), name="vaultsync", daemon=True)
    thread.start()
    return stop, thread
