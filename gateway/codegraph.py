"""Graphe de code des depots de la forge, interroge par les agents.

Reglages dans runtime/codegraph.json, ecrits par l administration :
  {"enabled": true, "forge": "https://…", "token": "…", "repos": ["Proprietaire/Depot"]}

Quand le reglage est actif, un fil de fond regarde toutes les TICK secondes les
branches de chaque depot (git ls-remote). Pour chaque branche dont le commit a
change, il clone la branche (un seul commit), lance graphify en mode AST (sans
LLM) et range graph.json et meta.json sous GRAPH_DIR. Deux fonctions de lecture
seule, explain et path, repondent a partir de ce graphe et donnent toujours le
commit auquel il correspond.

Bibliotheque standard seulement ; graphify tourne en sous-processus, ce module
ne l importe pas.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import uuid
from collections import deque
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import config
from fastapi import APIRouter

log = logging.getLogger("gateway.codegraph")
router = APIRouter()

SETTINGS_NAME = "runtime/codegraph.json"
GRAPH_DIR = Path(os.environ.get("GRAPH_DIR", "/graphs"))
TICK = 60
MAX_REPOS = 30
MAX_BRANCHES = 40
MAX_GRAPH_BYTES = 100 * 1024 * 1024
CACHE_MAX = 6                 # graphes gardes en memoire
EXPLAIN_LINES = 60            # lignes de liens dans une reponse explain
OTHER_MATCHES = 8             # autres correspondances montrees par explain
# Chaque composante commence par une lettre, un chiffre, _ ou - (pas de point initial,
# donc ni « . », ni « .. », ni « .tmp »).
REPO_RE = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*/[A-Za-z0-9_-][A-Za-z0-9_.-]*")
COMMIT_RE = re.compile(r"[0-9a-f]{40}")
REMOTE_HEADS = "refs/heads/"

TOOL_NAMES = ("graph_explain", "graph_path")
TOOLS = [
    {
        "name": "graph_explain",
        "description": (
            "Lecture seule. Répond à partir du graphe de code construit depuis la forge : "
            "où vit un symbole, une fonction, un fichier ou un identifiant de nœud, et ce "
            "qui l'entoure (appels, imports, contenus). La première ligne donne le commit "
            "du graphe : la comparer à son propre HEAD avant de citer un numéro de ligne. "
            "Un dépôt ou une branche inconnus sont signalés clairement."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "depot": {"type": "string",
                          "description": "Propriétaire/Dépôt, par exemple Odyssai-eu/Coeos-superagent."},
                "nom": {"type": "string",
                        "description": "Symbole, nom de fichier ou identifiant de nœud, "
                                       "par exemple preset() ou generate-presets.mjs."},
                "branche": {"type": "string",
                            "description": "Branche du graphe. Absente : la branche par défaut du dépôt."},
            },
            "required": ["depot", "nom"],
            "additionalProperties": False,
        },
    },
    {
        "name": "graph_path",
        "description": (
            "Lecture seule. Donne le plus court chemin entre deux symboles ou fichiers du "
            "graphe de code (liens des appels, imports et contenus, sens réel de chaque "
            "lien). Répond à partir du graphe construit depuis la forge, et commence par le "
            "commit du graphe : le comparer à son propre HEAD avant de citer une ligne. Un "
            "dépôt ou une branche inconnus sont signalés clairement."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "depot": {"type": "string",
                          "description": "Propriétaire/Dépôt, par exemple Odyssai-eu/Coeos-superagent."},
                "a": {"type": "string", "description": "Premier symbole, fichier ou identifiant de nœud."},
                "b": {"type": "string", "description": "Second symbole, fichier ou identifiant de nœud."},
                "branche": {"type": "string",
                            "description": "Branche du graphe. Absente : la branche par défaut du dépôt."},
            },
            "required": ["depot", "a", "b"],
            "additionalProperties": False,
        },
    },
]

_FAILED: dict[tuple[str, str], str] = {}     # (depot, branche) -> sha dont la construction a echoue
_LAST_ERROR: dict = {}                       # derniere erreur journalisee, par depot ou branche
_CACHE: dict = {}                            # (chemin, mtime_ns) -> graphe indexe
_CACHE_LOCK = threading.Lock()


class GraphError(Exception):
    """Echec d une lecture ou d une construction. Le message est montre tel quel a l agent."""


# ---------------------------------------------------------------- reglages
def settings() -> dict:
    """Reglages du graphe de code ; eteint et vide s ils manquent ou sont illisibles."""
    off = {"enabled": False, "forge": "", "token": "", "repos": []}
    try:
        data = json.loads((config.BRAIN_DIR / SETTINGS_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return off
    if not isinstance(data, dict):
        return off
    return {
        "enabled": data.get("enabled") is True,
        "forge": _text(data.get("forge")).rstrip("/"),
        "token": _text(data.get("token")),
        "repos": _repos(data.get("repos")),
    }


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _repos(value) -> list[str]:
    """Depots valides, sans doublon (sans tenir compte de la casse), dans l ordre des reglages."""
    if not isinstance(value, list):
        return []
    seen: set[str] = set()
    kept: list[str] = []
    for item in value:
        name = _text(item)
        if not REPO_RE.fullmatch(name) or ".." in name:
            continue
        if name.lower() in seen:
            continue
        seen.add(name.lower())
        kept.append(name)
    return kept[:MAX_REPOS]


def _on(conf: dict) -> bool:
    return bool(conf["enabled"] and conf["forge"] and conf["repos"])


def enabled() -> bool:
    return _on(settings())


def instructions() -> str:
    """Consigne ajoutee au serveur MCP quand le graphe est actif ; sinon rien."""
    conf = settings()
    if not _on(conf):
        return ""
    return ("Graphe de code des dépôts " + ", ".join(conf["repos"])
            + " : graph_explain (où vit un symbole ou un fichier et ce qui l'entoure) et "
            "graph_path (le lien entre deux symboles), en lecture seule. Chaque réponse donne "
            "le commit du graphe : le comparer au sien avant de citer une ligne.")


# ---------------------------------------------------------------- git et graphify
def _basic(token: str) -> str:
    return base64.b64encode(f"token:{token}".encode("utf-8")).decode("ascii")


def _git_env(token: str) -> dict[str, str]:
    """Environnement de git. Le jeton passe par un en-tete HTTP, jamais par la ligne de commande."""
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    if token:
        env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.extraHeader",
                   GIT_CONFIG_VALUE_0=f"Authorization: Basic {_basic(token)}")
    return env


def _minimal_env() -> dict[str, str]:
    """Environnement de graphify : aucune cle d API ni jeton n y passe."""
    return {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", "/tmp"),
            "LANG": os.environ.get("LANG", "C.UTF-8")}


def _redact(text: str, token: str) -> str:
    if token:
        text = text.replace(_basic(token), "***").replace(token, "***")
    return text


def _tail(text: str | None, token: str) -> str:
    """Derniere ligne non vide d une sortie, jeton masque, 300 caracteres au plus."""
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    return _redact(lines[-1] if lines else "", token)[:300]


def _fail(what: str, proc: subprocess.CompletedProcess, token: str) -> GraphError:
    detail = _tail(proc.stderr, token) or _tail(proc.stdout, token) or f"code {proc.returncode}"
    return GraphError(f"{what} : {detail}")


def _name(cmd: list[str]) -> str:
    return "graphify" if "graphify" in cmd else "git"


def _run(cmd: list[str], *, cwd: str | None = None, env: dict | None = None,
         timeout: int = 120) -> subprocess.CompletedProcess:
    """Lance git ou graphify. Delai depasse ou outil absent deviennent GraphError."""
    try:
        return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True,
                              errors="replace", timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        raise GraphError(f"{_name(cmd)} : délai dépassé") from None
    except OSError:
        raise GraphError(f"{_name(cmd)} introuvable") from None


def _url(conf: dict, repo: str) -> str:
    return f"{conf['forge']}/{repo}.git"


def _heads(repo: str, conf: dict) -> tuple[str, dict[str, str]]:
    """(branche par defaut, {branche: commit}) du depot sur la forge."""
    cmd = ["git", "ls-remote", "--symref", _url(conf, repo), "HEAD", "refs/heads/*"]
    proc = _run(cmd, env=_git_env(conf["token"]), timeout=120)
    if proc.returncode != 0:
        raise _fail("dépôt illisible sur la forge", proc, conf["token"])
    default = ""
    branches: dict[str, str] = {}
    for line in (proc.stdout or "").splitlines():
        left, _, ref = line.partition("\t")
        if left.startswith("ref:") and ref == "HEAD":
            default = left[len("ref:"):].strip().removeprefix(REMOTE_HEADS)
        elif ref.startswith(REMOTE_HEADS) and left.strip():
            branches[ref[len(REMOTE_HEADS):]] = left.strip()
    return default, branches


def _build(repo: str, branch: str, conf: dict) -> dict:
    """Construit le graphe d une branche ; rend son meta. Echec : GraphError, rien de garde."""
    work = GRAPH_DIR / ".tmp" / uuid.uuid4().hex
    try:
        return _build_in(work, repo, branch, conf)
    except GraphError:
        raise
    except Exception as exc:
        raise GraphError(_redact(f"construction impossible : {exc}", conf["token"])[:300]) from None
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _build_in(work: Path, repo: str, branch: str, conf: dict) -> dict:
    token = conf["token"]
    env = _git_env(token)
    src = work / "src"
    work.mkdir(parents=True)
    proc = _run(["git", "clone", "--quiet", "--depth", "1", "--single-branch",
                 "--branch", branch, _url(conf, repo), str(src)], env=env, timeout=600)
    if proc.returncode != 0:
        raise _fail("clonage impossible", proc, token)
    proc = _run(["git", "-C", str(src), "rev-parse", "HEAD"], env=env, timeout=60)
    commit = (proc.stdout or "").strip()
    if proc.returncode != 0 or not COMMIT_RE.fullmatch(commit):
        raise _fail("commit illisible", proc, token)
    proc = _run([sys.executable, "-m", "graphify", "update", "."], cwd=str(src),
                env=_minimal_env(), timeout=900)
    if proc.returncode != 0:
        raise _fail("graphify a échoué", proc, token)
    produced = src / "graphify-out" / "graph.json"
    if not produced.is_file():
        raise GraphError("graphify n'a produit aucun graphe")
    if produced.stat().st_size > MAX_GRAPH_BYTES:
        raise GraphError("graphe trop volumineux")
    nodes, edges = _count(produced)
    target = _branch_dir(repo, branch)
    target.mkdir(parents=True, exist_ok=True)
    os.replace(produced, target / "graph.json")
    meta = {"branch": branch, "commit": commit, "built_at": _now(), "nodes": nodes, "edges": edges}
    _write_json(target / "meta.json", meta)
    return meta


def _count(fichier: Path) -> tuple[int, int]:
    """Nombre de noeuds et de liens d un graph.json (liens sous « links », sinon « edges »)."""
    try:
        data = json.loads(fichier.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise GraphError("graphe illisible") from None
    if not isinstance(data, dict) or not isinstance(data.get("nodes"), list):
        raise GraphError("graphe illisible")
    return len(data["nodes"]), len(_links_of(data))


def _links_of(data: dict) -> list:
    links = data.get("links")
    if links is None:
        links = data.get("edges")
    return links if isinstance(links, list) else []


# ---------------------------------------------------------------- stockage
def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _read_json(fichier: Path) -> dict | None:
    try:
        data = json.loads(fichier.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write_json(fichier: Path, data: dict) -> None:
    """Ecriture atomique : fichier temporaire puis remplacement."""
    fichier.parent.mkdir(parents=True, exist_ok=True)
    tmp = fichier.with_name(fichier.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, fichier)


def _repo_dir(repo: str) -> Path:
    owner, name = repo.split("/", 1)
    return GRAPH_DIR / owner / name


def _branch_dir(repo: str, branch: str) -> Path:
    return _repo_dir(repo) / "branches" / quote(branch, safe="")


def _errors_of(rec: dict) -> dict:
    value = rec.get("branch_errors")
    return value if isinstance(value, dict) else {}


def _branches(rdir: Path, rec: dict) -> list[tuple[str, dict]]:
    """(branche, meta) pour chaque branche connue ; meta vide si rien n est construit.
    La branche par defaut vient en premier, les autres par ordre alphabetique."""
    found: dict[str, dict] = {}
    bdir = rdir / "branches"
    if bdir.is_dir():
        for folder in bdir.iterdir():
            meta = _read_json(folder / "meta.json")
            if meta and isinstance(meta.get("branch"), str):
                found[meta["branch"]] = meta
    for name in _errors_of(rec):
        found.setdefault(name, {})
    default = str(rec.get("default") or "")
    names = sorted(found, key=lambda b: (b != default, b))
    return [(name, found[name]) for name in names]


# ---------------------------------------------------------------- synchronisation
def _note(key, text: str, quoi: str) -> None:
    """Journalise une erreur seulement quand son texte change."""
    if _LAST_ERROR.get(key) != text:
        log.warning("codegraph : %s : %s", quoi, text)
        _LAST_ERROR[key] = text


def _remove_dirs(parent: Path, keep: set[str]) -> int:
    if not parent.is_dir():
        return 0
    removed = 0
    for folder in parent.iterdir():
        if folder.name not in keep:
            shutil.rmtree(folder, ignore_errors=True)
            removed += 1
    return removed


def _prune(wanted: set[str]) -> int:
    """Retire les depots qui ne sont plus dans les reglages (et les dossiers proprietaires vides)."""
    if not GRAPH_DIR.is_dir():
        return 0
    removed = 0
    for owner in GRAPH_DIR.iterdir():
        if owner.name.startswith(".") or not owner.is_dir():
            continue
        for depot in owner.iterdir():
            if depot.is_dir() and f"{owner.name}/{depot.name}" not in wanted:
                shutil.rmtree(depot, ignore_errors=True)
                removed += 1
        if not any(owner.iterdir()):
            owner.rmdir()
    return removed


def _sync_repo(repo: str, conf: dict, counts: dict) -> None:
    rdir = _repo_dir(repo)
    rec = _read_json(rdir / "repo.json") or {}
    try:
        default, heads = _heads(repo, conf)
    except GraphError as exc:
        counts["errors"] += 1
        _note(repo, str(exc), repo)
        _write_json(rdir / "repo.json", {"default": str(rec.get("default") or ""),
                                         "checked_at": _now(), "error": str(exc),
                                         "branch_errors": _errors_of(rec)})
        return
    _LAST_ERROR.pop(repo, None)
    names = sorted(heads, key=lambda b: (b != default, b))[:MAX_BRANCHES]
    old_errors = _errors_of(rec)
    kept: dict[str, str] = {}
    for branch in names:
        sha = heads[branch]
        bdir = _branch_dir(repo, branch)
        meta = _read_json(bdir / "meta.json") or {}
        if meta.get("commit") == sha and (bdir / "graph.json").is_file():
            continue
        if _FAILED.get((repo, branch)) == sha:
            kept[branch] = str(old_errors.get(branch) or "construction precedente en echec")
            continue
        try:
            meta = _build(repo, branch, conf)
        except GraphError as exc:
            _FAILED[(repo, branch)] = sha
            kept[branch] = str(exc)
            counts["errors"] += 1
            _note((repo, branch), str(exc), f"{repo} {branch}")
            continue
        _FAILED.pop((repo, branch), None)
        _LAST_ERROR.pop((repo, branch), None)
        counts["built"] += 1
        log.info("codegraph : %s, branche %s, commit %s (%d noeuds, %d liens)",
                 repo, branch, meta["commit"][:10], meta["nodes"], meta["edges"])
    counts["removed"] += _remove_dirs(rdir / "branches", {quote(b, safe="") for b in names})
    _write_json(rdir / "repo.json", {"default": default, "checked_at": _now(), "error": "",
                                     "branch_errors": kept})


def sync_once() -> dict:
    """Une passe sur tous les depots des reglages ; rend {"built", "removed", "errors"}."""
    conf = settings()
    wanted = set(conf["repos"])
    counts = {"built": 0, "removed": 0, "errors": 0}
    for repo in conf["repos"]:
        _sync_repo(repo, conf, counts)
    for key in [k for k in _FAILED if k[0] not in wanted]:
        del _FAILED[key]
    counts["removed"] += _prune(wanted)
    return counts


def status() -> dict:
    conf = settings()
    repos = []
    for depot in conf["repos"]:
        rdir = _repo_dir(depot)
        rec = _read_json(rdir / "repo.json") or {}
        errors = _errors_of(rec)
        branches = [{
            "branch": name,
            "commit": str(meta.get("commit") or ""),
            "built_at": str(meta.get("built_at") or ""),
            "nodes": int(meta.get("nodes") or 0),
            "edges": int(meta.get("edges") or 0),
            "error": str(errors.get(name) or ""),
        } for name, meta in _branches(rdir, rec)]
        repos.append({
            "repo": depot,
            "default": str(rec.get("default") or ""),
            "checked_at": str(rec.get("checked_at") or ""),
            "error": str(rec.get("error") or ""),
            "branches": branches,
        })
    return {"enabled": _on(conf), "repos": repos}


def run_forever(stop: threading.Event) -> None:
    shutil.rmtree(GRAPH_DIR / ".tmp", ignore_errors=True)
    while not stop.is_set():
        if enabled():
            try:
                sync_once()
            except Exception:
                log.exception("codegraph : passe interrompue")
        stop.wait(TICK)


def start() -> tuple[threading.Event, threading.Thread]:
    stop = threading.Event()
    thread = threading.Thread(target=run_forever, args=(stop,), name="codegraph", daemon=True)
    thread.start()
    return stop, thread


# ---------------------------------------------------------------- lecture du graphe
def _load(fichier: Path) -> dict:
    """Graphe indexe, garde en memoire ; relu quand le fichier change (mtime)."""
    try:
        key = (str(fichier), fichier.stat().st_mtime_ns)
    except OSError:
        raise GraphError("graphe introuvable") from None
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
    if cached is not None:
        return cached
    try:
        data = json.loads(fichier.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise GraphError("graphe illisible") from None
    graph = _index(data if isinstance(data, dict) else {})
    with _CACHE_LOCK:
        _CACHE[key] = graph
        while len(_CACHE) > CACHE_MAX:
            del _CACHE[next(iter(_CACHE))]
    return graph


def _index(data: dict) -> dict:
    """{"nodes": {id: noeud}, "out": {id: [(relation, cible)]}, "in": {id: [(relation, source)]}}.
    Un lien dont une extremite n est pas un noeud est ignore."""
    nodes: dict[str, dict] = {}
    for node in data.get("nodes") or []:
        if isinstance(node, dict) and "id" in node:
            nodes[str(node["id"])] = node
    out: dict[str, list] = {}
    inn: dict[str, list] = {}
    for link in _links_of(data):
        if not isinstance(link, dict):
            continue
        src, dst = str(link.get("source")), str(link.get("target"))
        if src not in nodes or dst not in nodes:
            continue
        rel = str(link.get("relation") or "lien")
        out.setdefault(src, []).append((rel, dst))
        inn.setdefault(dst, []).append((rel, src))
    return {"nodes": nodes, "out": out, "in": inn}


def _match_repo(depot: str, repos: list[str]) -> str | None:
    wanted = _text(depot).lower()
    for repo in repos:
        if repo.lower() == wanted:
            return repo
    return None


def _resolve(depot: str, branche: str) -> tuple[str, str, dict, dict]:
    """(depot tel qu il est dans les reglages, branche, meta, graphe). Leve GraphError."""
    conf = settings()
    if not _on(conf):
        raise GraphError("Le graphe de code est éteint sur cette box.")
    repo = _match_repo(depot, conf["repos"])
    if repo is None:
        raise GraphError(f"Dépôt inconnu : {_text(depot)}. Dépôts suivis : {', '.join(conf['repos'])}.")
    rdir = _repo_dir(repo)
    rec = _read_json(rdir / "repo.json") or {}
    branches = _branches(rdir, rec)
    if not any(meta for _name, meta in branches):
        detail = str(rec.get("error") or "aucune branche construite pour l'instant")
        raise GraphError(f"Le graphe de {repo} n'est pas encore construit "
                         f"(première synchronisation en cours ou en erreur : {detail}).")
    names = [name for name, _meta in branches]
    target = _text(branche) or str(rec.get("default") or "")
    if target not in names:
        raise GraphError(f"Branche inconnue pour {repo} : {target or '(aucune)'}. "
                         f"Branches suivies : {', '.join(names)}.")
    meta = dict(branches)[target]
    fichier = _branch_dir(repo, target) / "graph.json"
    if not meta or not fichier.is_file():
        detail = str(_errors_of(rec).get(target) or "pas encore construit")
        raise GraphError(f"Le graphe de {repo} sur la branche {target} n'est pas encore construit ({detail}).")
    return repo, target, meta, _load(fichier)


def _sans_parentheses(texte: str) -> str:
    return texte[:-2] if texte.endswith("()") else texte


def _rank(nid: str, node: dict, term: str, base: str) -> int | None:
    """Rang de correspondance d un noeud (0 meilleur), None si rien ne correspond."""
    label = str(node.get("label") or "").strip().lower()
    where = str(node.get("source_file") or "").strip().lower()
    name = where.rsplit("/", 1)[-1]
    if nid.lower() == term or label == term or (base and _sans_parentheses(label) == base):
        return 0
    if where == term or (name == term and label == name):
        return 1
    if label.startswith(term):
        return 2
    if term in label or term in where:
        return 3
    return None


def _degree(graph: dict, nid: str) -> int:
    return len(graph["out"].get(nid, [])) + len(graph["in"].get(nid, []))


def _find(graph: dict, nom: str) -> list[str]:
    """Identifiants des noeuds qui correspondent a « nom », le meilleur en premier."""
    term = _text(nom).lower()
    if not term:
        return []
    base = _sans_parentheses(term)
    tiers: list[list[str]] = [[], [], [], []]
    for nid, node in graph["nodes"].items():
        rang = _rank(nid, node, term, base)
        if rang is not None:
            tiers[rang].append(nid)
    best: list[str] = []
    for tier in tiers:
        tier.sort(key=lambda i: (-_degree(graph, i), i))
        best.extend(tier)
    return best


def _where(node: dict) -> str:
    fichier = str(node.get("source_file") or "")
    loc = str(node.get("source_location") or "")
    if fichier and loc:
        return f"{fichier}:{loc}"
    return fichier


def _describe(graph: dict, nid: str) -> str:
    node = graph["nodes"][nid]
    label = str(node.get("label") or nid)
    where = _where(node)
    return f"{label} ({where})" if where else label


def _header(repo: str, branch: str, meta: dict) -> str:
    commit = str(meta.get("commit") or "")[:10]
    built = str(meta.get("built_at") or "").replace("T", " ")[:16]
    return f"Dépôt {repo}, branche {branch}, commit {commit} (graphe construit le {built})."


def _link_lines(graph: dict, nid: str) -> list[str]:
    lines = []
    for rel, other in sorted(graph["out"].get(nid, [])):
        lines.append(f"  → {rel} : {_describe(graph, other)}")
    for rel, other in sorted(graph["in"].get(nid, [])):
        lines.append(f"  ← {rel} : {_describe(graph, other)}")
    return lines


def explain(depot: str, nom: str, branche: str = "") -> str:
    if not _text(nom):
        raise GraphError("Il faut un nom : symbole, fichier ou identifiant de nœud.")
    repo, branch, meta, graph = _resolve(depot, branche)
    head = _header(repo, branch, meta)
    matches = _find(graph, nom)
    if not matches:
        return f"{head}\n\nAucun nœud ne correspond à « {_text(nom)} » dans ce graphe."
    best = matches[0]
    node = graph["nodes"][best]
    lines = [head, "",
             f"Nœud : {node.get('label') or best}",
             f"Type : {node.get('file_type') or 'inconnu'}",
             f"Emplacement : {_where(node) or 'non précisé'}", ""]
    links = _link_lines(graph, best)
    if links:
        lines.append("Liens :")
        lines.extend(links[:EXPLAIN_LINES])
        if len(links) > EXPLAIN_LINES:
            lines.append(f"  ({len(links) - EXPLAIN_LINES} lien(s) de plus non affiché(s))")
    else:
        lines.append("Aucun lien dans ce graphe.")
    others = matches[1:1 + OTHER_MATCHES]
    if others:
        lines.extend(["", "Autres correspondances :"])
        lines.extend("  " + _describe(graph, other) for other in others)
    return "\n".join(lines)


def _neighbours(graph: dict, nid: str):
    """Voisins d un noeud, le lien etant pris dans les deux sens.
    Yield (voisin, relation, vrai si le lien va de nid vers le voisin)."""
    for rel, other in graph["out"].get(nid, []):
        yield other, rel, True
    for rel, other in graph["in"].get(nid, []):
        yield other, rel, False


def _shortest(graph: dict, src: str, dst: str) -> tuple[list[str], list[tuple[str, bool]]] | None:
    """Plus court chemin (noeuds, liens) du point de vue du parcours, ou None."""
    prev: dict[str, tuple[str, str, bool] | None] = {src: None}
    queue = deque([src])
    while queue:
        cur = queue.popleft()
        for other, rel, forward in _neighbours(graph, cur):
            if other in prev:
                continue
            prev[other] = (cur, rel, forward)
            if other == dst:
                chain = []
                node = dst
                while node != src:
                    before, link_rel, link_fwd = prev[node]
                    chain.append((before, link_rel, link_fwd, node))
                    node = before
                chain.reverse()
                nodes = [src] + [step[3] for step in chain]
                edges = [(step[1], step[2]) for step in chain]
                return nodes, edges
            queue.append(other)
    return None


def path(depot: str, a: str, b: str, branche: str = "") -> str:
    if not _text(a) or not _text(b):
        raise GraphError("Il faut deux noms : un symbole, un fichier ou un identifiant de nœud pour chaque extrémité.")
    repo, branch, meta, graph = _resolve(depot, branche)
    head = _header(repo, branch, meta)
    found_a, found_b = _find(graph, a), _find(graph, b)
    missing = [nom for nom, found in ((_text(a), found_a), (_text(b), found_b)) if not found]
    if missing:
        return head + "\n\n" + "\n".join(
            f"Aucun nœud ne correspond à « {nom} » dans ce graphe." for nom in missing)
    src, dst = found_a[0], found_b[0]
    if src == dst:
        return (f"{head}\n\n« {_text(a)} » et « {_text(b)} » désignent le même nœud : "
                f"{_describe(graph, src)}.")
    steps = _shortest(graph, src, dst)
    if steps is None:
        return f"{head}\n\nAucun chemin entre {_text(a)} et {_text(b)} dans ce graphe."
    nodes, edges = steps
    count = len(edges)
    lines = [head, "", f"Chemin le plus court ({count} lien{'s' if count > 1 else ''}) :"]
    for i, nid in enumerate(nodes):
        lines.append("  " + _describe(graph, nid))
        if i < len(edges):
            rel, forward = edges[i]
            lines.append(f"  —{rel}→" if forward else f"  ←{rel}—")
    return "\n".join(lines)


# ---------------------------------------------------------------- routes
@router.get("/graph/status")
def get_status() -> dict:
    return status()
