"""Mises a jour de la box depuis son depot git.

La box execute une version etiquetee (vX.Y.Z) du depot. check() (conteneur admin)
compare la version courante a la plus recente etiquette sur origin. start_apply()
(conteneur admin) lance un conteneur updater jetable qui execute apply() : passage
a la nouvelle etiquette, reconstruction avec docker compose, retour a la version
precedente si un service ne repart pas.

Stdlib seule. Toutes les commandes externes passent par run().
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import socket
import subprocess
import tempfile
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

STATUS_NAME = ".update-status.json"
LOG_NAME = ".update.log"
KEY_NAME = ".deploy-key"            # cle SSH de deploiement, facultative
KNOWN_HOSTS_NAME = ".update-known-hosts"
UPDATER_NAME = "brain-updater"
IDLE_TIMEOUT = 30 * 60              # attente que la box ne travaille plus
IDLE_POLL = 10
COMPOSE_TIMEOUT = 90 * 60           # construction lente sur un vieux processeur
HEALTH_TIMEOUT = 10 * 60
HEALTH_POLL = 5
LIGHTRAG_URL = "http://lightrag:8767"
GATEWAY_URL = "http://gateway:8000"
ADMIN_URL = "http://admin:8080"

NOT_CONFIGURED = "mises à jour non configurées : le dossier n'est pas un clone git"

_VERSION_RE = re.compile(r"v([0-9]+)\.([0-9]+)\.([0-9]+)")
_DESCRIBE_RE = re.compile(r"(v[0-9]+\.[0-9]+\.[0-9]+)(?:-[0-9]+-g[0-9a-f]+)?")


class UpdateError(Exception):
    """Echec a montrer a l'utilisateur : message court, en francais."""


# Fonctions pures

def parse_version(tag: str) -> tuple[int, int, int] | None:
    """'v1.2.3' -> (1, 2, 3). Tout autre texte -> None."""
    match = _VERSION_RE.fullmatch(tag)
    if match is None:
        return None
    return (int(match[1]), int(match[2]), int(match[3]))


def latest_tag(ls_remote: str) -> str | None:
    """Etiquette valide la plus haute parmi les lignes de 'git ls-remote --tags --refs'."""
    best_name = None
    best_version = None
    for line in ls_remote.splitlines():
        if "\t" not in line:
            continue
        ref = line.split("\t", 1)[1].strip()
        if not ref.startswith("refs/tags/"):
            continue
        name = ref[len("refs/tags/"):]
        version = parse_version(name)
        if version is None:
            continue
        if best_version is None or version > best_version:
            best_name, best_version = name, version
    return best_name


def base_tag(describe: str) -> str | None:
    """Etiquette de 'git describe --tags --always' ('v0.2.0-3-gabc' -> 'v0.2.0')."""
    match = _DESCRIBE_RE.fullmatch(describe.strip())
    return match[1] if match else None


def is_newer(latest: str | None, describe: str) -> bool:
    """Vrai si 'latest' est valide et plus haut que la version courante."""
    if latest is None or parse_version(latest) is None:
        return False
    base = base_tag(describe)
    if base is None:
        return True
    return parse_version(latest) > parse_version(base)


# Etat et journal

def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_status(root: Path) -> dict:
    """Etat courant ; dict vide si le fichier est absent ou illisible."""
    try:
        data = json.loads((root / STATUS_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_status(root: Path, **fields) -> dict:
    """Fusionne 'fields' dans l'etat et l'ecrit de facon atomique."""
    state = read_status(root)
    state.update(fields)
    path = root / STATUS_NAME
    fd, tmp = tempfile.mkstemp(dir=root, prefix=".update-status-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    # Le conteneur admin tourne en root, l'updater non : on garde le proprietaire du dossier.
    try:
        owner = os.stat(root)
        os.chown(path, owner.st_uid, owner.st_gid)
    except OSError:
        pass
    return state


def log_line(root: Path, text: str) -> None:
    """Ajoute une ligne horodatee au journal ; ne leve jamais."""
    try:
        with open(root / LOG_NAME, "a", encoding="utf-8") as handle:
            handle.write(f"{now_iso()} {text}\n")
    except OSError:
        pass


# Commandes

def run(args: list[str], *, cwd: Path | None = None, env: dict | None = None,
        timeout: int = 120) -> str:
    """Lance une commande externe et rend sa sortie standard."""
    try:
        result = subprocess.run(args, capture_output=True, text=True,
                                timeout=timeout, cwd=cwd, env=env)
    except subprocess.TimeoutExpired as exc:
        raise UpdateError(f"{args[0]} : delai depasse") from exc
    except FileNotFoundError as exc:
        raise UpdateError(f"outil absent : {args[0]}") from exc
    if result.returncode != 0:
        source = result.stderr if result.stderr.strip() else result.stdout
        detail = source[-300:].strip() or f"code {result.returncode}"
        raise UpdateError(f"{args[0]} : {detail}")
    return result.stdout


def git_env(root: Path) -> dict:
    """Environnement de git : pas de question interactive, cle de deploiement si presente."""
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    key = root / KEY_NAME
    if key.exists():
        known_hosts = root / KNOWN_HOSTS_NAME
        env["GIT_SSH_COMMAND"] = (
            f"ssh -i {key} -o IdentitiesOnly=yes -o BatchMode=yes "
            f"-o StrictHostKeyChecking=yes -o UserKnownHostsFile={known_hosts}")
    return env


def git(root: Path, *args: str, timeout: int = 120) -> str:
    """Lance git sur le depot de la box ; rend la sortie sans espaces en bordure."""
    out = run(["git", "-c", "safe.directory=*", "-C", str(root), *args],
              env=git_env(root), timeout=timeout)
    return out.strip()


# Conteneur admin : verification et lancement

def check(root: Path) -> dict:
    """Compare la version courante a la plus recente etiquette ; ne leve jamais UpdateError."""
    previous = read_status(root)
    if previous.get("state") == "running":
        return previous
    if not (root / ".git").exists():
        return write_status(root, configured=False, available=False, error=NOT_CONFIGURED)
    try:
        current = git(root, "describe", "--tags", "--always")
        latest = latest_tag(git(root, "ls-remote", "--tags", "--refs", "origin", timeout=60))
    except UpdateError as exc:
        return write_status(root, configured=True, checked_at=now_iso(), error=str(exc))
    return write_status(root, configured=True, current=current, latest=latest,
                        available=is_newer(latest, current), checked_at=now_iso(),
                        error=None)


def host_context(brain_dir: Path = Path("/brain"),
                 sock: Path = Path("/var/run/docker.sock")) -> dict:
    """Ce qu'il faut pour lancer l'updater, lu par docker inspect du conteneur courant."""
    raw = run(["docker", "inspect", socket.gethostname()])
    try:
        info = json.loads(raw)[0]
    except (ValueError, IndexError, TypeError) as exc:
        raise UpdateError("contexte du conteneur illisible : docker inspect") from exc

    def field(name, read):
        try:
            return read()
        except (KeyError, IndexError, TypeError, StopIteration, OSError) as exc:
            raise UpdateError(f"contexte du conteneur illisible : {name}") from exc

    return {
        "image": field("image", lambda: info["Config"]["Image"]),
        "project": field("project",
                         lambda: info["Config"]["Labels"]["com.docker.compose.project"]),
        "host_dir": field("host_dir", lambda: next(
            mount["Source"] for mount in info["Mounts"]
            if mount["Destination"] == "/brain")),
        "network": field("network",
                         lambda: next(iter(info["NetworkSettings"]["Networks"]))),
        "uid": field("uid", lambda: os.stat(brain_dir).st_uid),
        "gid": field("gid", lambda: os.stat(brain_dir).st_gid),
        "docker_gid": field("docker_gid", lambda: os.stat(sock).st_gid),
    }


def start_apply(root: Path, tag: str) -> dict:
    """Lance le conteneur updater jetable qui executera apply()."""
    if parse_version(tag) is None:
        raise UpdateError(f"version invalide : {tag}")
    if run(["docker", "ps", "-q", "--filter", "name=^brain-updater$"]).strip():
        raise UpdateError("une mise à jour est déjà en cours")
    try:
        run(["docker", "rm", "-f", UPDATER_NAME])
    except UpdateError:
        pass  # le conteneur n'existe peut-etre pas
    ctx = host_context()
    write_status(root, state="running", step="démarrage", message="",
                 **{"from": read_status(root).get("current")}, to=tag,
                 started_at=now_iso(), finished_at=None, error=None)
    args = [
        "docker", "run", "-d", "--name", UPDATER_NAME,
        "--user", f"{ctx['uid']}:{ctx['gid']}",
        "--group-add", str(ctx["docker_gid"]),
        "--network", ctx["network"],
        "-e", "HOME=/tmp",
        "-v", "/var/run/docker.sock:/var/run/docker.sock",
        # ssh refuse de tourner sous un uid sans entree dans passwd : l updater
        # lit celui de l hote, ou le proprietaire du dossier existe.
        "-v", "/etc/passwd:/etc/passwd:ro",
        "-v", f"{ctx['host_dir']}:{ctx['host_dir']}",
        "-w", ctx["host_dir"],
        ctx["image"],
        "python", "/app/update.py", "apply",
        "--tag", tag, "--project", ctx["project"], "--root", ctx["host_dir"],
    ]
    try:
        run(args)
    except UpdateError as exc:
        write_status(root, state="failed", error=str(exc), finished_at=now_iso())
        raise
    return read_status(root)


# Conteneur updater : application

def apply(root: Path, tag: str, project: str) -> int:
    """Passe a la version 'tag'. Rend 0 si reussi, 1 sinon. Ne leve jamais."""
    try:
        return _apply(root, tag, project)
    except Exception as exc:  # garde-fou : rien ne doit remonter a l'updater
        try:
            _fail(root, _describe(exc), "Mise à jour interrompue.")
        except Exception:
            pass
        return 1


def _apply(root: Path, tag: str, project: str) -> int:
    try:
        _step(root, "attente de la fin des traitements en cours")
        wait_idle(root)
    except Exception as exc:
        _fail(root, _describe(exc), "Mise à jour non commencée.")
        return 1

    previous = None
    try:
        _step(root, f"téléchargement de la version {tag}")
        previous = git(root, "rev-parse", "HEAD")
        git(root, "fetch", "--tags", "--force", "origin", timeout=600)
        git(root, "checkout", "--force", "--detach", tag)
        _step(root, "reconstruction des services")
        _compose(root, project)
        _step(root, "vérification des services")
        wait_healthy()
    except Exception as exc:
        error = _describe(exc)
        if previous is None:
            _fail(root, error, "Mise à jour interrompue.")
            return 1
        return _rollback(root, previous, project, error)

    fields = {"state": "done", "step": "terminé", "current": tag,
              "finished_at": now_iso(), "message": f"Version {tag} installée.",
              "error": None}
    if tag == read_status(root).get("latest"):
        fields["available"] = False
    write_status(root, **fields)
    log_line(root, f"version {tag} installée")
    return 0


def _rollback(root: Path, previous: str, project: str, error: str) -> int:
    _step(root, "retour à la version précédente")
    try:
        git(root, "checkout", "--force", "--detach", previous)
        _compose(root, project)
    except Exception as exc:
        _fail(root, error, "Le retour à la version précédente a échoué : "
                           f"{_describe(exc)}. Intervention nécessaire.")
        return 1
    _fail(root, error, "La version précédente a été rétablie.")
    return 1


def active_modules(root: Path, project: str) -> list[str]:
    """Modules allumes. Une regle : un module est un service dont le profil
    compose porte le meme nom, et il est allume tant que son conteneur existe
    (scripts/module.sh le cree et le supprime). Aucun fichier de reglages."""
    profiles = set(run(["docker", "compose", "-p", project, "config", "--profiles"],
                       cwd=root).split())
    services = set(run(["docker", "ps", "-a",
                        "--filter", f"label=com.docker.compose.project={project}",
                        "--format", '{{.Label "com.docker.compose.service"}}']).split())
    return sorted(profiles & services)


def _compose(root: Path, project: str) -> None:
    profiles = [arg for name in active_modules(root, project)
                for arg in ("--profile", name)]
    run(["docker", "compose", "-p", project, *profiles,
         "up", "-d", "--build", "--remove-orphans"],
        cwd=root, timeout=COMPOSE_TIMEOUT)


def _step(root: Path, text: str) -> None:
    write_status(root, step=text)
    log_line(root, text)


def _fail(root: Path, error: str, message: str) -> None:
    write_status(root, state="failed", error=error, message=message, finished_at=now_iso())
    log_line(root, f"echec : {error}")


def _describe(exc: Exception) -> str:
    if isinstance(exc, UpdateError):
        return str(exc)
    return f"erreur inattendue : {str(exc) or exc.__class__.__name__}"


def wait_idle(root: Path, timeout: int = IDLE_TIMEOUT, poll: int = IDLE_POLL) -> None:
    """Attend que la box ne travaille plus ; UpdateError au-dela de 'timeout' secondes."""
    start = time.monotonic()
    while True:
        reason = busy_reason(root)
        if reason is None:
            return
        if time.monotonic() - start >= timeout:
            raise UpdateError(f"la box travaille encore : {reason}")
        time.sleep(poll)


def busy_reason(root: Path) -> str | None:
    """Raison pour laquelle la box travaille, ou None si elle est libre."""
    key = _env_value(root / ".env", "LIGHTRAG_API_KEY")
    headers = {"X-API-Key": key} if key else {}
    pipeline = http_json(LIGHTRAG_URL + "/documents/pipeline_status", headers=headers, timeout=10)
    if pipeline is not None and pipeline.get("busy") is True:
        return "indexation en cours"
    health = http_json(GATEWAY_URL + "/health", timeout=10)
    queue = health.get("queue") if health else None
    if isinstance(queue, dict):
        total = _count(queue.get("queued")) + _count(queue.get("processing"))
        if total > 0:
            return f"{total} document(s) en cours de traitement"
    return None


def _count(value) -> int:
    return value if isinstance(value, int) else 0


def _env_value(path: Path, key: str) -> str:
    """Valeur de 'key=...' dans un fichier .env ; chaine vide si absente."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return ""
    for line in lines:
        name, sep, value = line.partition("=")
        if sep and name.strip() == key:
            return value.strip().strip("'\"")
    return ""


def wait_healthy(timeout: int = HEALTH_TIMEOUT, poll: int = HEALTH_POLL) -> None:
    """Attend que gateway, admin et lightrag repondent ; UpdateError au-dela de 'timeout'."""
    start = time.monotonic()
    while True:
        down = _services_down()
        if not down:
            return
        if time.monotonic() - start >= timeout:
            raise UpdateError("services non rétablis : " + ", ".join(down))
        time.sleep(poll)


def _services_down() -> list[str]:
    gateway = http_json(GATEWAY_URL + "/health")
    admin = http_json(ADMIN_URL + "/api/ping")
    lightrag = http_json(LIGHTRAG_URL + "/health")
    down = []
    if not (gateway and gateway.get("ok") is True and gateway.get("db") is True):
        down.append("gateway")
    if not (admin and admin.get("ok") is True):
        down.append("admin")
    if lightrag is None:
        down.append("lightrag")
    return down


def http_json(url: str, headers: dict | None = None, timeout: int = 10) -> dict | None:
    """GET qui rend le JSON (objet) de la reponse, ou None sur toute erreur."""
    request = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError, http.client.HTTPException):
        return None
    return data if isinstance(data, dict) else None


# Ligne de commande

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Mises a jour de la box.")
    sub = parser.add_subparsers(dest="command", required=True)
    check_parser = sub.add_parser("check", help="verifie la version disponible")
    check_parser.add_argument("--root", default="/brain")
    apply_parser = sub.add_parser("apply", help="passe a une version (conteneur updater)")
    apply_parser.add_argument("--tag", required=True)
    apply_parser.add_argument("--project", required=True)
    apply_parser.add_argument("--root", required=True)
    args = parser.parse_args(argv)
    if args.command == "check":
        print(json.dumps(check(Path(args.root)), ensure_ascii=False, indent=2))
        return 0
    return apply(Path(args.root), args.tag, args.project)


if __name__ == "__main__":
    raise SystemExit(main())
