"""One place for the settings of the memory stack.

With Kimi Code, the non-secret settings live in `$KIMI_CODE_HOME/memory.json`
(default: `~/.kimi-code/memory.json`). The legacy Coeos Memory extension file
remains a fallback during migration. Environment variables always win.

Order, first match wins:
  1. environment variable (MEMORY_DIR, MEMORY_DECISION_URL,
     MEMORY_DECISION_MODEL, MEMORY_DECISION_API_KEY, MEMORY_CAPTURE_MODEL,
     MEMORY_CAPTURE_URL, MEMORY_CAPTURE_API_KEY, MEMORY_COMPILE_URL,
     MEMORY_COMPILE_MODEL, MEMORY_COMPILE_API_KEY, MEMORY_AUTO_COMPILE,
     MEMORY_LIGHTRAG_URL, MEMORY_LIGHTRAG_API_KEY, MEMORY_RAG_SOURCES)
  2. the Kimi memory settings file (`MEMORY_SETTINGS_FILE` can point elsewhere)
  3. the legacy Claude extension's settings file
  4. for the decision endpoint only: ~/.config/ox/config.json {"base_url"},
     the OdyssAI-X address already configured on this machine (+ /v1)

API keys are not written to memory.json. A process that needs one receives it
through its environment (MEMORY_*_API_KEY, or OPENROUTER_API_KEY for the
decision endpoint).

Standard library only, Python 3.9+.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

EXTENSION_ID = "local.mcpb.odyssai.coeos-memory"
EXTENSION_SETTINGS = (
    Path.home() / "Library" / "Application Support" / "Claude"
    / "Claude Extensions Settings" / f"{EXTENSION_ID}.json"
)
OX_CONFIG = Path.home() / ".config" / "ox" / "config.json"
DEFAULT_DECISION_MODEL = "d3-mini"
DEFAULT_CAPTURE_MODEL = "claude-haiku-5-5"


def _json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _clean(value) -> str:
    """Empty for an unset value, including a placeholder the app left as is."""
    value = str(value or "").strip()
    return "" if value.startswith("${") else value


def kimi_home() -> Path:
    return Path(os.environ.get("KIMI_CODE_HOME") or Path.home() / ".kimi-code").expanduser()


def kimi_settings_path() -> Path:
    chosen = _clean(os.environ.get("MEMORY_SETTINGS_FILE"))
    return Path(chosen).expanduser() if chosen else kimi_home() / "memory.json"


def kimi_config() -> dict:
    data = _json(kimi_settings_path())
    nested = data.get("memory")
    if isinstance(nested, dict):
        return nested
    return data


def extension_config() -> dict:
    config = _json(EXTENSION_SETTINGS).get("userConfig")
    return config if isinstance(config, dict) else {}


def file_config() -> dict:
    """Legacy extension values first, Kimi values over them."""
    return {**extension_config(), **kimi_config()}


def decision() -> dict:
    """{'url', 'model', 'api_key'}; an empty url means: no decision model.

    `url` is the API base, the part before /systemone:
      http://192.168.86.39:8000/v1     OdyssAI-X on the local network (d3-mini)
      https://openrouter.ai/api/v1     OpenRouter (~typesafe/jev-latest, needs a key)
      https://api.subq.ai/v1           another provider of the same protocol
    """
    config = file_config()
    ox_root = _clean(_json(OX_CONFIG).get("base_url")).rstrip("/")
    url = (
        _clean(os.environ.get("MEMORY_DECISION_URL"))
        or _clean(config.get("decision_endpoint"))
        or (ox_root + "/v1" if ox_root else "")
    ).rstrip("/")
    model = (
        _clean(os.environ.get("MEMORY_DECISION_MODEL"))
        or _clean(config.get("decision_model"))
        or DEFAULT_DECISION_MODEL
    )
    api_key = _clean(os.environ.get("MEMORY_DECISION_API_KEY"))
    if not api_key and "openrouter.ai" in url:
        api_key = _clean(os.environ.get("OPENROUTER_API_KEY"))
    return {"url": url, "model": model, "api_key": api_key}


def capture_model() -> str:
    """The model that writes the daily log entries (flush).

    Always named here or in a settings file. A silently inherited model caused
    the empty captures of 2026-11-11.
    """
    return (
        _clean(os.environ.get("MEMORY_CAPTURE_MODEL"))
        or _clean(file_config().get("capture_model"))
        or DEFAULT_CAPTURE_MODEL
    )


def capture() -> dict:
    """{'url', 'model', 'api_key'} for the capture; an empty url means legacy SDK.

    `url` is the base of an OpenAI-compatible API, the part before
    /chat/completions (http://192.168.86.39:8000/v1 for OdyssAI-X). Set, the
    capture is one HTTP call to that server with `model`. Left empty, the
    legacy Claude Agent SDK path is used by scripts that still support it.
    Either way the model is the one named in capture_model(), never a default
    picked by someone else.
    """
    config = file_config()
    url = (
        _clean(os.environ.get("MEMORY_CAPTURE_URL"))
        or _clean(config.get("capture_endpoint"))
    ).rstrip("/")
    return {
        "url": url,
        "model": capture_model(),
        "api_key": _clean(os.environ.get("MEMORY_CAPTURE_API_KEY")),
    }


def compile() -> dict:
    """{'url', 'model', 'api_key'} for the compilation of the wiki.

    Same shape as capture(), with no default: the compilation runs on the
    OpenAI-compatible server and the model that were named on purpose
    (MEMORY_COMPILE_URL, MEMORY_COMPILE_MODEL), or it does not run.
    """
    config = file_config()
    return {
        "url": (_clean(os.environ.get("MEMORY_COMPILE_URL")) or _clean(config.get("compile_endpoint"))).rstrip("/"),
        "model": _clean(os.environ.get("MEMORY_COMPILE_MODEL")) or _clean(config.get("compile_model")),
        "api_key": _clean(os.environ.get("MEMORY_COMPILE_API_KEY")),
    }


def auto_compile() -> bool:
    """True when a capture may start the compilation of the wiki on its own.

    Off unless MEMORY_AUTO_COMPILE=1 (or `auto_compile` in the settings file).
    When on, each capture starts scripts/compile.py, which only takes the days
    that are over and exits at once when none is due.
    """
    value = _clean(os.environ.get("MEMORY_AUTO_COMPILE")) or _clean(file_config().get("auto_compile"))
    return value.lower() in ("1", "true", "yes", "on")


def memory_dir() -> Path:
    """The folder that holds daily/, knowledge/ and scripts/."""
    chosen = _clean(os.environ.get("MEMORY_DIR")) or _clean(file_config().get("memory_dir"))
    return Path(chosen).expanduser() if chosen else Path(__file__).resolve().parent.parent


def lightrag() -> dict:
    """{'url', 'api_key'}; an empty url means: nothing is sent to a RAG.

    `url` is the address of one LightRAG instance, port included
    (http://192.168.86.39:8767). There is no fallback: the memory only goes
    to a RAG that was named on purpose.
    """
    config = file_config()
    url = (
        _clean(os.environ.get("MEMORY_LIGHTRAG_URL"))
        or _clean(config.get("lightrag_url"))
    ).rstrip("/")
    return {"url": url, "api_key": _clean(os.environ.get("MEMORY_LIGHTRAG_API_KEY"))}


DEFAULT_RAG_SOURCES = (
    "{memory}/knowledge/**/*.md",          # the wiki articles
    "~/Claude/code/x-sessions/*.md",       # cross-project session reports
    "~/Claude/code/*/doc/sessions/*.md",   # session docs of each repository
    "~/Claude/code/*/docs/sessions/*.md",
)


def rag_sources() -> list[str]:
    """Glob patterns of the files kept in the RAG (comma-separated when set)."""
    raw = _clean(os.environ.get("MEMORY_RAG_SOURCES")) or _clean(file_config().get("rag_sources"))
    patterns = [x.strip() for x in raw.split(",") if x.strip()] if raw else list(DEFAULT_RAG_SOURCES)
    return [x.replace("{memory}", str(memory_dir())) for x in patterns]
