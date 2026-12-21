"""Admin UI du brain box — FastAPI + page statique, sans build.

Pilote l'hôte via des montages (docker.sock, bus D-Bus système,
/etc/NetworkManager, dossier du compose dans /brain). Auth : token
admin dans /brain/.admin-token (créé au premier démarrage, jamais
affiché par l'API : l'utilisateur le saisit une fois dans l'UI).

Conventions reprises de coeos-rag : aucune adresse en dur, jamais de
fork du serveur managé, écritures idempotentes.
"""
from __future__ import annotations

import io
import json
import logging
import os
import secrets
import shutil
import subprocess
import threading
import time
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path

import actu
import codegraph
import hotspot
import providers
import update
import vertex
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

BRAIN_DIR = Path("/brain")
ENV_FILE = BRAIN_DIR / ".env"
TOKEN_FILE = BRAIN_DIR / ".admin-token"
# A cote de ce fichier : /app/static dans l image, admin/static dans le depot.
STATIC_DIR = Path(__file__).resolve().parent / "static"
SERVICES = {"forgejo": "brain-forgejo", "lightrag": "brain-lightrag",
            "admin": "brain-admin", "gateway": "brain-gateway",
            "postgres": "brain-postgres"}

UPDATE_CHECK_EVERY = 6 * 3600   # secondes entre deux lectures des versions publiees
UPDATE_FIRST_CHECK = 20

log = logging.getLogger("admin")


def _update_watch(stop: threading.Event) -> None:
    """Lit regulierement la derniere version publiee ; ne leve jamais."""
    delay = UPDATE_FIRST_CHECK
    while not stop.wait(delay):
        try:
            update.check(BRAIN_DIR)
        except Exception:
            log.exception("verification des mises a jour en erreur")
        delay = UPDATE_CHECK_EVERY


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        providers.ensure(BRAIN_DIR)   # premiere ecriture des reglages, depuis le .env
    except Exception:
        log.exception("reglages illisibles au demarrage")
    stop = threading.Event()
    threading.Thread(target=_update_watch, args=(stop,), daemon=True,
                     name="update-watch").start()
    # Sans profil « coeos-hotspot » dans NetworkManager, ce veilleur ne fait rien.
    threading.Thread(target=hotspot.watch, args=(stop,), daemon=True,
                     name="hotspot-watch").start()
    try:
        yield
    finally:
        stop.set()


app = FastAPI(title="brain-admin", docs_url=None, redoc_url=None,
              lifespan=lifespan)


def nmcli(*args: str, timeout: int = 60) -> str:
    try:
        r = subprocess.run(["nmcli", *args], capture_output=True, text=True,
                           timeout=timeout)
    except subprocess.TimeoutExpired:
        raise HTTPException(504, "nmcli timeout")
    if r.returncode != 0:
        raise HTTPException(502, f"nmcli: {r.stderr.strip()[:300]}")
    return r.stdout


# Eteindre et redemarrer l hote : logind, par le bus D-Bus systeme deja monte pour nmcli.
# Le conteneur tourne en root, que logind autorise sans demander de mot de passe.
POWER = {"poweroff": "PowerOff", "reboot": "Reboot"}
POWER_CAN = {"poweroff": "CanPowerOff", "reboot": "CanReboot"}
POWER_DELAY = 2   # secondes : la page recoit sa reponse avant que la box ne s arrete


def logind(method: str, *args: str) -> str:
    r = subprocess.run(["busctl", "--system", "call", "org.freedesktop.login1",
                        "/org/freedesktop/login1", "org.freedesktop.login1.Manager", method, *args],
                       capture_output=True, text=True, timeout=20)
    if r.returncode != 0:
        raise HTTPException(502, f"logind : {r.stderr.strip()[:300]}")
    return r.stdout.strip()


def docker(*args: str) -> str:
    r = subprocess.run(["docker", *args], capture_output=True, text=True,
                       timeout=60)
    if r.returncode != 0:
        raise HTTPException(502, f"docker: {r.stderr.strip()[:300]}")
    return r.stdout


def read_env() -> dict[str, str]:
    env: dict[str, str] = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            if "=" in line and not line.startswith("#"):
                k, _, v = line.partition("=")
                env[k.strip()] = v.strip()
    return env


def admin_token() -> str:
    # Créé par scripts/setup.sh côté hôte (reste lisible par l'utilisateur) ;
    # le conteneur ne le crée jamais : une création ici serait root-owned.
    if not TOKEN_FILE.exists():
        raise HTTPException(503, "token non initialisé : lancez scripts/setup.sh")
    return TOKEN_FILE.read_text().strip()


@app.middleware("http")
async def check_token(request: Request, call_next):
    if request.url.path.startswith("/api/") and request.url.path != "/api/ping":
        open_mode = read_env().get("ADMIN_OPEN", "") == "true"
        if not open_mode and request.headers.get("X-Admin-Token", "") != admin_token():
            return JSONResponse({"error": "unauthorized"}, status_code=401)
    return await call_next(request)


BOOT_ID = Path("/proc/sys/kernel/random/boot_id")


def boot_id() -> str:
    """Identifiant du demarrage de l hote (le meme dans le conteneur) : il change a chaque redemarrage."""
    try:
        return BOOT_ID.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


@app.get("/api/ping")
def ping() -> dict:
    return {"ok": True, "auth": "open" if read_env().get("ADMIN_OPEN", "") == "true" else "token",
            "boot": boot_id()}


# ---------------------------------------------------------------- status
@app.get("/api/status")
def status() -> dict:
    env = read_env()
    mem = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        k, _, v = line.partition(":")
        if k in ("MemTotal", "MemAvailable"):
            mem[k] = v.strip()
    df = shutil.disk_usage("/brain")
    ps = docker("ps", "--format", "{{.Names}}|{{.Status}}|{{.Ports}}")
    containers = [dict(zip(("name", "status", "ports"), l.split("|")))
                  for l in ps.splitlines() if l]
    # Etat de l envoi du vault vers la forge, tenu par la gateway ; None si elle
    # ne repond pas.
    gateway = update.http_json(update.GATEWAY_URL + "/health", timeout=5) or {}
    vault = gateway.get("vault") if isinstance(gateway.get("vault"), dict) else None
    return {"host": os.uname().nodename, "mem": mem,
            "disk": {"total": df.total, "used": df.used, "free": df.free},
            "brain_host": env.get("BRAIN_HOST", ""), "containers": containers,
            "vault": vault, "vault_repo": env.get("VAULT_REPO", "shared-memory"),
            "brain_user": env.get("BRAIN_USER", "")}


# ---------------------------------------------------------------- wifi
# La carte qui rejoint le wifi de la maison est celle que le hotspot ne prend
# pas : aucun nom de carte en dur.
def _hotspot(call):
    try:
        return call()
    except hotspot.HotspotError as exc:
        raise HTTPException(502, str(exc))


def _wifi_client() -> str | None:
    """Carte wifi qui sert de client ; None si la box n en a pas."""
    prof = hotspot.profile()
    return hotspot.client_interface(_hotspot(hotspot.devices),
                                    prof["interface"] if prof else None)


@app.get("/api/wifi/status")
def wifi_status() -> dict:
    client = _wifi_client()
    out = nmcli("-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "dev")
    wifi = [l.split(":") for l in out.splitlines() if ":wifi:" in l]
    dev = next((d for d in wifi if d[0] == client), None)
    conns = nmcli("-t", "-f", "NAME,TYPE", "con", "show")
    saved = [l.split(":")[0] for l in conns.splitlines()
             if l.endswith(":802-11-wireless") and l.split(":")[0] != hotspot.CON]
    return {"device": dev[0] if dev else None,
            "state": dev[2] if dev else "absent",
            "connected": dev[3] if dev and dev[2] == "connected" else None,
            "saved_connections": saved}


@app.get("/api/wifi/scan")
def wifi_scan() -> list[dict]:
    client = _wifi_client()
    if not client:
        return []
    out = nmcli("-t", "-f", "SSID,SIGNAL,SECURITY", "dev", "wifi", "list",
                "ifname", client, "--rescan", "auto", timeout=90)
    seen, nets = {hotspot.SSID}, []
    for line in out.splitlines():
        parts = line.rsplit(":", 2)
        if len(parts) != 3 or not parts[0] or parts[0] in seen:
            continue
        seen.add(parts[0])
        nets.append({"ssid": parts[0], "signal": parts[1],
                     "security": parts[2] or "open"})
    nets.sort(key=lambda n: -int(n["signal"]) if n["signal"].isdigit() else 0)
    return nets


@app.post("/api/wifi/connect")
async def wifi_connect(request: Request) -> dict:
    body = await request.json()
    ssid, password = body.get("ssid", ""), body.get("password", "")
    if not ssid:
        raise HTTPException(400, "ssid requis")
    client = _wifi_client()
    if not client:
        raise HTTPException(409, "Aucune carte wifi libre sur cette box.")
    args = ["dev", "wifi", "connect", ssid, "ifname", client]
    if password:
        args += ["password", password]
    out = nmcli(*args, timeout=120)
    return {"result": out.strip()}


@app.post("/api/wifi/disconnect")
def wifi_disconnect() -> dict:
    client = _wifi_client()
    if client:
        nmcli("dev", "disconnect", client)
    return {"ok": True}


@app.delete("/api/wifi/connections/{name}")
def wifi_forget(name: str) -> dict:
    if name == hotspot.CON:
        raise HTTPException(400, "Le hotspot se désactive depuis sa propre carte.")
    nmcli("con", "delete", name)
    return {"ok": True}


# ---------------------------------------------------------------- hotspot
# Une regle : le hotspot s allume quand la box n a ni cable ni wifi, et s eteint
# des qu elle a l un des deux (hotspot.py). Le module est eteint tant que le
# profil NetworkManager n existe pas ; le mot de passe ne vit que dans ce profil.
@app.get("/api/hotspot")
def hotspot_get() -> dict:
    return _hotspot(hotspot.status)


@app.post("/api/hotspot")
async def hotspot_set(request: Request) -> dict:
    body = await request.json()
    password = body.get("password") if isinstance(body, dict) else None
    try:
        hotspot.validate_password(password)
    except hotspot.HotspotError as exc:
        raise HTTPException(400, str(exc))
    return _hotspot(lambda: hotspot.enable(password))


@app.delete("/api/hotspot")
def hotspot_off() -> dict:
    return _hotspot(hotspot.disable)


# ---------------------------------------------------------------- reglages
# Une seule regle : un role (extraction, embeddings, OCR) = un fournisseur + un
# modele. Les reglages vivent dans runtime/settings.json (providers.py) ;
# LightRAG les relit a son demarrage, la gateway a chaque OCR.
def _index_documents() -> int | None:
    """Nombre de documents dans l index LightRAG ; None s il ne repond pas."""
    key = read_env().get("LIGHTRAG_API_KEY", "")
    data = update.http_json(update.LIGHTRAG_URL + "/documents/status_counts",
                            headers={"X-API-Key": key} if key else None, timeout=10)
    try:
        return int(data["status_counts"]["all"])
    except (TypeError, KeyError, ValueError):
        return None


def _config_public(settings: dict) -> dict:
    out = providers.public(settings)
    out["index_documents"] = _index_documents()
    return out


@app.get("/api/config")
def config_get() -> dict:
    return _config_public(providers.load(BRAIN_DIR))


@app.post("/api/config")
async def config_set(request: Request) -> dict:
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, "objet JSON attendu")
    current = providers.load(BRAIN_DIR)
    try:
        new = providers.merge(current, body)
        restart = providers.lightrag_changed(current, new)
    except providers.SettingsError as exc:
        raise HTTPException(400, str(exc))
    if restart:
        reason = update.busy_reason(BRAIN_DIR)
        if reason:
            raise HTTPException(
                409, f"La box travaille encore ({reason}) : réessayer quand elle a fini.")
        if providers.embedding_changed(current, new) and not body.get("confirm_reindex"):
            docs = _index_documents()
            if docs is None or docs > 0:
                raise HTTPException(
                    409, "Changer l'embedding rend l'index actuel illisible : "
                         "il faudra réindexer tous les documents. Confirmer pour continuer.")
    try:
        providers.save(BRAIN_DIR, new)
    except providers.SettingsError as exc:
        raise HTTPException(400, str(exc))
    if restart:
        try:
            docker("restart", SERVICES["lightrag"])
        except HTTPException:
            raise HTTPException(
                502, "Réglages enregistrés, mais LightRAG n'a pas redémarré : "
                     "le redémarrer depuis l'onglet Services pour les appliquer.")
    return {"saved": True, "lightrag_restarted": restart,
            "config": _config_public(new)}


def _resolve_feed(url: str) -> dict:
    try:
        token = admin_token()
    except HTTPException:
        token = ""
    return actu.gateway_resolve(url, update.GATEWAY_URL, token)


@app.get("/api/actu")
def actu_get() -> dict:
    return actu.load(BRAIN_DIR)


@app.post("/api/actu")
async def actu_set(request: Request) -> dict:
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, "objet JSON attendu")
    try:
        # Une adresse nouvelle est verifiee par la gateway (reseau) : hors de la boucle.
        data = await run_in_threadpool(
            actu.merge, body, providers.load(BRAIN_DIR), actu.load(BRAIN_DIR)["feeds"], _resolve_feed)
        actu.save(BRAIN_DIR, data)
    except actu.ActuError as exc:
        raise HTTPException(400, str(exc))
    return {"saved": True, "actu": data}


@app.post("/api/actu/feeds")
async def actu_add(request: Request) -> dict:
    """Ajoute une source (site ou flux) ; appele par l outil MCP news_add de la gateway."""
    body = await request.json()
    url = body.get("url") if isinstance(body, dict) else None
    if not isinstance(url, str) or not url.strip():
        raise HTTPException(400, "url manquante")
    try:
        return await run_in_threadpool(
            actu.add_feed, BRAIN_DIR, url, providers.load(BRAIN_DIR), _resolve_feed)
    except actu.ActuError as exc:
        raise HTTPException(400, str(exc))


def _graph_status() -> dict | None:
    """Etat du graphe de code tenu par la gateway ; None si elle ne repond pas."""
    try:
        try:
            headers = {"X-Admin-Token": admin_token()}
        except HTTPException:
            headers = {}
        return update.http_json(update.GATEWAY_URL + "/graph/status", headers=headers, timeout=3)
    except Exception:
        return None


@app.get("/api/codegraph")
def codegraph_get() -> dict:
    return {**codegraph.public(codegraph.load(BRAIN_DIR)), "status": _graph_status()}


@app.post("/api/codegraph")
async def codegraph_set(request: Request) -> dict:
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, "objet JSON attendu")
    try:
        data = codegraph.merge(body, codegraph.load(BRAIN_DIR))
        codegraph.save(BRAIN_DIR, data)
    except codegraph.CodegraphError as exc:
        raise HTTPException(400, str(exc))
    return {"saved": True, "codegraph": codegraph.public(data)}


@app.get("/api/providers/{provider_id}/models")
def provider_models(provider_id: str, kind: str = "chat") -> dict:
    settings = providers.load(BRAIN_DIR)
    provider = next((p for p in settings.get("providers", [])
                     if p.get("id") == provider_id), None)
    if provider is None:
        raise HTTPException(404, "fournisseur inconnu")
    try:
        return {"models": providers.list_models(provider, kind)}
    except providers.SettingsError as exc:
        raise HTTPException(502, str(exc))


# ---------------------------------------------------------------- compte Vertex
# Vertex est un fournisseur comme un autre : le relais (module « vertex ») tient
# le jeton Google a jour a partir du fichier de compte depose ici (vertex.py).
def _vertex_status() -> dict:
    return vertex.status(BRAIN_DIR, update.http_json)


@app.get("/api/vertex")
def vertex_get() -> dict:
    return _vertex_status()


@app.post("/api/vertex")
async def vertex_set(request: Request) -> dict:
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, vertex.PAS_UN_COMPTE)
    try:
        vertex.deposit(BRAIN_DIR, body)
    except vertex.VertexError as exc:
        raise HTTPException(400, str(exc))
    except providers.SettingsError as exc:
        raise HTTPException(400, str(exc))
    return _vertex_status()


@app.delete("/api/vertex")
def vertex_remove() -> dict:
    try:
        vertex.remove(BRAIN_DIR)
    except vertex.VertexError as exc:
        raise HTTPException(409, str(exc))
    return _vertex_status()


# ---------------------------------------------------------------- bouton du navigateur
# Le favori « Mémoriser » porte un jeton propre : sans lui, une page web
# quelconque pourrait faire écrire dans la mémoire en ouvrant la fenêtre /clip.
CLIP_TOKEN_FILE = BRAIN_DIR / "runtime" / "clip-token"


def _clip_token(renew: bool = False) -> str:
    if not renew:
        try:
            token = CLIP_TOKEN_FILE.read_text(encoding="utf-8").strip()
            if token:
                return token
        except OSError:
            pass
    token = secrets.token_urlsafe(24)
    CLIP_TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = CLIP_TOKEN_FILE.with_name(CLIP_TOKEN_FILE.name + ".tmp")
    tmp.write_text(token + "\n", encoding="utf-8")
    tmp.chmod(0o600)
    try:   # la gateway lit ce fichier sous le compte proprietaire du dossier
        owner = BRAIN_DIR.stat()
        os.chown(tmp, owner.st_uid, owner.st_gid)
    except OSError:
        pass
    os.replace(tmp, CLIP_TOKEN_FILE)
    return token


@app.get("/api/pin")
def pin_get() -> dict:
    return {"token": _clip_token()}


@app.post("/api/pin/reset")
def pin_reset() -> dict:
    return {"token": _clip_token(renew=True)}


# ---------------------------------------------------------------- extension du navigateur
# Telechargees depuis l onglet Raccourcis, hors /api/ : un lien suivi ne porte pas
# le jeton d administration. Rien de secret : l extension lit elle-meme le jeton
# du bouton (/api/pin) au moment d envoyer une page.
EXTENSION_DIR = BRAIN_DIR / "extension"
SAFARI_ZIP = BRAIN_DIR / "safari" / "dist" / "Coeos-Memoriser.zip"
CHROME_FOLDER = "Memoriser-Chrome"


def _host_name(host_header: str) -> str:
    """Nom de la box tel que le navigateur l a demande, sans le port."""
    text = (host_header or "").strip()
    if text.startswith("["):
        end = text.find("]")
        return text[:end + 1] if end != -1 else text
    if text.count(":") == 1:
        text = text.split(":", 1)[0]
    return text


def chrome_zip(host: str) -> bytes:
    """Le dossier extension/ en zip, son adresse par defaut reglee sur cette box."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(EXTENSION_DIR.rglob("*")):
            if not path.is_file() or path.name.startswith("."):
                continue
            name = f"{CHROME_FOLDER}/{path.relative_to(EXTENSION_DIR).as_posix()}"
            if path.name == "config.js" and host:
                data = ("// Adresse de la box d'ou vient cette extension.\n"
                        f"const DEFAULT_HOST = {json.dumps('http://' + host)};\n").encode()
                archive.writestr(name, data)
            else:
                archive.write(path, name)
    return buffer.getvalue()


@app.get("/extension/chrome.zip")
def extension_chrome(request: Request) -> Response:
    if not (EXTENSION_DIR / "manifest.json").is_file():
        raise HTTPException(404, "extension absente de cette version de la box")
    data = chrome_zip(_host_name(request.headers.get("host", "")))
    return Response(content=data, media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="{CHROME_FOLDER}.zip"',
        "Cache-Control": "no-store"})


@app.get("/extension/safari.zip")
def extension_safari() -> FileResponse:
    if not SAFARI_ZIP.is_file():
        raise HTTPException(404, "app Safari absente de cette version de la box")
    return FileResponse(SAFARI_ZIP, media_type="application/zip",
                        filename="Coeos-Memoriser.zip", headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------- services
@app.post("/api/services/{name}/restart")
def service_restart(name: str) -> dict:
    if name not in SERVICES:
        raise HTTPException(404, "service inconnu")
    docker("restart", SERVICES[name])
    return {"restarted": name}


# ---------------------------------------------------------------- mises a jour
UPDATE_GRACE = 30   # secondes laissees au conteneur de mise a jour pour apparaitre


def _updater_running() -> bool:
    try:
        return bool(update.run(["docker", "ps", "-q", "--filter",
                                f"name=^{update.UPDATER_NAME}$"]).strip())
    except update.UpdateError:
        return True   # docker muet : ne rien conclure


def _update_status() -> dict:
    """Etat des mises a jour ; une mise a jour sans conteneur vivant est close."""
    st = update.read_status(BRAIN_DIR)
    if st.get("state") != "running" or _updater_running():
        return st
    try:
        age = time.time() - (BRAIN_DIR / update.STATUS_NAME).stat().st_mtime
    except OSError:
        age = UPDATE_GRACE + 1
    if age <= UPDATE_GRACE:
        return st
    st = update.read_status(BRAIN_DIR)   # elle a pu se terminer entre-temps
    if st.get("state") != "running":
        return st
    return update.write_status(
        BRAIN_DIR, state="failed", error="La mise à jour s'est interrompue.",
        message="Consulter .update.log dans le dossier de la box.")


@app.post("/api/power/{action}")
async def power(action: str, request: Request) -> dict:
    """Eteint ou redemarre la box. Refuse pendant une mise a jour ; pendant un traitement,
    demande une confirmation (force)."""
    if action not in POWER:
        raise HTTPException(404, "action inconnue")
    try:
        body = await request.json()
    except ValueError:
        body = {}
    force = isinstance(body, dict) and body.get("force") is True
    if _update_status().get("state") == "running":
        raise HTTPException(409, "Une mise à jour est en cours : attendre qu'elle soit finie.")
    if not force:
        reason = update.busy_reason(BRAIN_DIR)
        if reason:
            raise HTTPException(409, f"La box travaille encore ({reason}).")
    if logind(POWER_CAN[action]) != 's "yes"':
        raise HTTPException(502, "Le système refuse cette demande.")
    threading.Timer(POWER_DELAY, logind, args=(POWER[action], "b", "false")).start()
    log.warning("alimentation : %s demande depuis la page", action)
    return {"accepted": True, "action": action}


@app.get("/api/update")
def update_get() -> dict:
    return _update_status()


@app.post("/api/update/check")
def update_check() -> dict:
    return update.check(BRAIN_DIR)


@app.post("/api/update/apply")
def update_apply() -> dict:
    st = _update_status()
    if st.get("state") == "running":
        raise HTTPException(409, "une mise à jour est déjà en cours")
    st = update.check(BRAIN_DIR)
    if st.get("error"):
        raise HTTPException(502, st["error"])
    if not st.get("available") or not st.get("latest"):
        raise HTTPException(409, "aucune mise à jour disponible")
    try:
        return update.start_apply(BRAIN_DIR, st["latest"])
    except update.UpdateError as exc:
        raise HTTPException(502, str(exc))


# ---------------------------------------------------------------- static
@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
