"""Serveur MCP en HTTP (Streamable HTTP, mode sans session, reponses JSON).

Route POST /mcp : une requete JSON-RPC ou un lot. Pas de SSE, pas de session.
Quatre outils : memory_search, memory_read, memory_capture (memory, synchrone,
dans un thread) et memory_ingest (intake, asynchrone).
Quand codegraph.enabled() est vrai, deux outils de graphe de code s ajoutent
(graph_explain, graph_path). Quand la rubrique actualites est allumee, deux
outils s ajoutent aussi (news_sources, news_add).
La description de memory_search et les instructions annoncent les sujets du wiki.
"""
from __future__ import annotations

import logging

import actu
import codegraph
import config
import intake
import memory
from hostcheck import host_refusal
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

VERSION = "1.0.0"
PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
SERVER_NAME = "coeos-memory"
# Le second temps compte autant que le premier : Claude Desktop et Cowork n ont
# pas de hooks, une conversation n entre dans la memoire que par memory_capture.
INSTRUCTIONS = ("Mémoire et documents de l'utilisateur : chercher avec memory_search "
                "avant de répondre sur ses projets ou ses documents. Enregistrer avec "
                "memory_capture, sans attendre qu'on le demande, ce que la conversation "
                "a produit de durable : une décision et sa raison, une leçon, un fait.")
SUBJECTS_INTRO = " Le wiki tient déjà une fiche sur ces sujets : "
SUBJECTS_OUTRO = ". Chercher dès que la conversation touche l'un d'eux."
MAX_LIMIT = 10

log = logging.getLogger("gateway.mcp")
router = APIRouter()

TOOLS = [
    {
        "name": "memory_search",
        "description": (
            "Cherche dans la mémoire partagée de l'utilisateur : le wiki et le journal "
            "(mots-clés) et les documents importés (LightRAG). À appeler avant de répondre "
            "à une question sur ses projets, son infrastructure, une décision passée ou un "
            "document. Renvoie les notes les plus proches avec un résumé, puis les passages "
            "des documents ; lire ensuite la note utile avec memory_read. Poser la question "
            "en langage naturel, en français ou en anglais."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "La question, ou des mots-clés."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "memory_read",
        "description": (
            "Renvoie une note de la mémoire en entier. `path` est le chemin donné par "
            "memory_search, par exemple sources/perso/2026-11/x.md."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Chemin relatif au vault, avec .md."},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "memory_capture",
        "description": (
            "Ajoute une entrée à la mémoire partagée. À appeler quand la conversation a produit "
            "quelque chose de durable : une décision et sa raison, une leçon, un piège, un fait "
            "sur un projet ou sur l'infrastructure. Écrire une entrée autonome et concise, avec "
            "les rubriques utiles parmi **Context:**, **Decisions Made:**, **Lessons Learned:**, "
            "**Action Items:**. Ne jamais y mettre de mot de passe, de clé ou de jeton. Une "
            "entrée identique à une entrée récente est refusée."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "content": {"type": "string", "description": "L'entrée, en markdown."},
                "source": {
                    "type": "string",
                    "description": "D'où vient l'entrée : chat, cowork ou code.",
                    "default": "chat",
                },
            },
            "required": ["content"],
            "additionalProperties": False,
        },
    },
    {
        "name": "memory_ingest",
        "description": (
            "Ajoute un document à la mémoire : une page web ou un document en ligne (url : PDF, "
            "DOCX, PPTX, image, HTML), une vidéo YouTube (url : sa transcription est tirée des "
            "sous-titres) ou un texte (text). Le document est converti en note "
            "Markdown dans le vault puis indexé. Pour un fichier local, l'envoyer par POST /inbox "
            "de la box (champ file). À n'appeler que sur demande de l'utilisateur."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Adresse http(s) du document."},
                "text": {"type": "string", "description": "Texte brut ou Markdown à ajouter."},
                "title": {"type": "string", "description": "Titre facultatif."},
            },
            "required": [],
            "additionalProperties": False,
        },
    },
]
TOOL_NAMES = tuple(tool["name"] for tool in TOOLS)


# ------------------------------------------------------------ sujets du wiki

def _wiki_subjects() -> str:
    """Sujets du wiki, ou chaine vide : une lecture ratee ne casse jamais la connexion."""
    try:
        import wiki   # import tardif : wiki tire worker et la base
        return wiki.subjects()
    except Exception:
        log.exception("sujets du wiki illisibles")
        return ""


def tools_with(subjects: str) -> list[dict]:
    """TOOLS tel quel sans sujet ; sinon une copie ou memory_search les annonce."""
    if not subjects:
        return TOOLS
    announced = []
    for tool in TOOLS:
        if tool["name"] == "memory_search":
            tool = dict(tool)
            tool["description"] = tool["description"] + SUBJECTS_INTRO + subjects + SUBJECTS_OUTRO
        announced.append(tool)
    return announced


def instructions_with(subjects: str) -> str:
    """Instructions du serveur, suivies des sujets du wiki quand il y en a."""
    if not subjects:
        return INSTRUCTIONS
    return INSTRUCTIONS + SUBJECTS_INTRO + subjects + SUBJECTS_OUTRO


def instructions_with_graph(text: str, graph: str) -> str:
    """Instructions suivies de la phrase du graphe de code, quand elle existe."""
    if not graph:
        return text
    return text + " " + graph


class _BadArgs(Exception):
    """Argument absent ou de mauvais type : message court, rendu en isError."""


# ------------------------------------------------------------------ outils

def _result(text: str, is_error: bool) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _error(mid: object, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def _text_arg(args: dict, key: str, required: bool = True, default: str | None = None) -> str | None:
    value = args.get(key)
    if value is None:
        if required:
            raise _BadArgs("%s est obligatoire." % key)
        return default
    if not isinstance(value, str):
        raise _BadArgs("%s doit être une chaîne." % key)
    return value


def _optional_text(args: dict, key: str) -> str | None:
    value = _text_arg(args, key, required=False)
    if value is None:
        return None
    return value.strip() or None


def _limit_arg(args: dict) -> int:
    value = args.get("limit")
    if value is None:
        return 5
    if isinstance(value, bool) or not isinstance(value, int):
        raise _BadArgs("limit doit être un entier.")
    return max(1, min(value, MAX_LIMIT))


def _ingest_message(doc: dict) -> str:
    title = doc.get("title")
    doc_id = doc.get("id")
    if doc.get("duplicate"):
        return "Déjà dans la mémoire : « %s » (id %s, statut %s)." % (
            title, doc_id, doc.get("status"))
    return ("Reçu : « %s » (id %s). Conversion et indexation en cours : le document "
            "sera trouvable par memory_search dans quelques minutes." % (title, doc_id))


async def _ingest(args: dict) -> str:
    url = _optional_text(args, "url")
    text = _optional_text(args, "text")
    title = _optional_text(args, "title")
    if bool(url) == bool(text):
        raise _BadArgs("Donner soit url, soit text.")
    space = config.DEFAULT_SPACE
    if url:
        doc = await intake.from_url(url, title, space)
    else:
        doc = await intake.from_text(text, title, space)
    return _ingest_message(doc)


async def _dispatch(name: str, args: dict) -> str:
    if name == "memory_search":
        query = _text_arg(args, "query")
        return await run_in_threadpool(memory.search, query, _limit_arg(args))
    if name == "memory_read":
        key = "article" if args.get("path") is None and args.get("article") is not None else "path"
        return await run_in_threadpool(memory.read, _text_arg(args, key))
    if name == "memory_capture":
        content = _text_arg(args, "content")
        source = _text_arg(args, "source", required=False, default="chat") or "chat"
        return await run_in_threadpool(memory.capture, content, source)
    if name == "graph_explain":
        return await run_in_threadpool(
            codegraph.explain, _text_arg(args, "depot"), _text_arg(args, "nom"),
            _text_arg(args, "branche", required=False, default=""))
    if name == "graph_path":
        return await run_in_threadpool(
            codegraph.path, _text_arg(args, "depot"), _text_arg(args, "a"),
            _text_arg(args, "b"), _text_arg(args, "branche", required=False, default=""))
    if name == "news_sources":
        return await run_in_threadpool(actu.tool_sources)
    if name == "news_add":
        return await run_in_threadpool(actu.tool_add, _text_arg(args, "url"))
    return await _ingest(args)


async def _tool_accepted(name: object) -> bool:
    """Outil connu : ceux de la memoire, et ceux du graphe ou des actualites quand ils sont actifs."""
    if name in TOOL_NAMES:
        return True
    if name in codegraph.TOOL_NAMES and await run_in_threadpool(codegraph.enabled):
        return True
    return name in actu.TOOL_NAMES and await run_in_threadpool(actu.enabled)


async def call_tool(name: str, args: dict) -> dict:
    """Execute un outil MCP. Ne leve jamais : toute erreur devient isError."""
    if not await _tool_accepted(name):
        return _result("unknown tool: %s" % (name,), True)
    if not isinstance(args, dict):
        return _result("arguments doit être un objet.", True)
    try:
        text = await _dispatch(name, args)
    except (_BadArgs, memory.ToolError, codegraph.GraphError, actu.ActuError) as exc:
        return _result(str(exc), True)
    except HTTPException as exc:
        return _result(str(exc.detail), True)
    except Exception as exc:
        log.exception("outil %s en erreur", name)
        return _result("%s: %s" % (type(exc).__name__, exc), True)
    return _result(text, False)


# ------------------------------------------------------------------ JSON-RPC

async def handle(msg: object) -> dict | None:
    """Reponse JSON-RPC a une requete, ou None quand il n'y a rien a repondre."""
    if not isinstance(msg, dict):
        return _error(None, -32600, "invalid request")
    if "id" not in msg:
        return None
    mid = msg["id"]
    method = msg.get("method")
    if not isinstance(method, str):
        if "result" in msg or "error" in msg:
            return None
        return _error(mid, -32600, "invalid request")

    params = msg.get("params")
    if not isinstance(params, dict):
        params = {}

    if method == "initialize":
        requested = params.get("protocolVersion")
        subjects = await run_in_threadpool(_wiki_subjects)
        graph = await run_in_threadpool(codegraph.instructions)
        news = await run_in_threadpool(actu.instructions)
        result = {
            "protocolVersion": requested if requested in PROTOCOLS else PROTOCOLS[0],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "version": VERSION},
            "instructions": instructions_with_graph(
                instructions_with_graph(instructions_with(subjects), graph), news),
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        subjects = await run_in_threadpool(_wiki_subjects)
        tools = tools_with(subjects)
        if await run_in_threadpool(codegraph.enabled):
            tools = tools + codegraph.TOOLS
        if await run_in_threadpool(actu.enabled):
            tools = tools + actu.TOOLS
        result = {"tools": tools}
    elif method == "tools/call":
        name = params.get("name")
        if not await _tool_accepted(name):
            return _error(mid, -32602, "unknown tool: %s" % (name,))
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        result = await call_tool(name, arguments)
    else:
        return _error(mid, -32601, "method not found: %s" % (method,))
    return {"jsonrpc": "2.0", "id": mid, "result": result}


# ------------------------------------------------------------------ routes

@router.post("/mcp")
async def post_mcp(request: Request):
    refusal = host_refusal(request.headers.get("host"), request.headers.get("origin"),
                           config.get("BRAIN_HOST"))
    if refusal is not None:
        return JSONResponse(status_code=403, content={"error": refusal})
    if "application/json" not in request.headers.get("content-type", "").lower():
        return JSONResponse(status_code=415,
                            content={"error": "Content-Type application/json attendu"})
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse(status_code=400, content=_error(None, -32700, "parse error"))

    if isinstance(body, dict):
        out = await handle(body)
        if out is None:
            return Response(status_code=202)
        return JSONResponse(content=out)
    if isinstance(body, list) and body:
        replies = []
        for item in body:
            reply = await handle(item)
            if reply is not None:
                replies.append(reply)
        if not replies:
            return Response(status_code=202)
        return JSONResponse(content=replies)
    return JSONResponse(status_code=400, content=_error(None, -32600, "invalid request"))


@router.api_route("/mcp", methods=["GET", "DELETE"])
async def refuse_mcp():
    return JSONResponse(status_code=405, content={"error": "POST seulement"},
                        headers={"Allow": "POST"})
