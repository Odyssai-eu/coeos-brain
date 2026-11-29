"""Tests du client du poste : hook de capture et installeur de Claude Code.

Les scripts sont lances comme de vrais processus, avec COEOS_HOME,
CLAUDE_CONFIG_DIR et HOME pointes sur un dossier temporaire : rien ne touche le
vrai dossier personnel. Le faux serveur ecoute sur 127.0.0.1 uniquement.
"""
from __future__ import annotations

import ast
import glob
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

GATEWAY_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = GATEWAY_DIR / "static"
CAPTURE = STATIC_DIR / "capture.py"
INSTALLER = STATIC_DIR / "install_claude_code.py"

SESSION = "abcdef0123456789"
TOKEN_TEST = "s3cret-token-42"
STDLIB_AUTORISEE = {
    "__future__", "argparse", "copy", "datetime", "json", "os", "shutil",
    "stat", "subprocess", "sys", "tempfile", "urllib",
}


def _texte(res) -> str:
    return (res.stdout + res.stderr).decode("utf-8", errors="replace")


def _mode(chemin: Path) -> int:
    return stat.S_IMODE(chemin.stat().st_mode)


def _port_ferme() -> str:
    """Adresse d'un port que plus personne n'ecoute : connexion refusee."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return f"http://127.0.0.1:{port}"


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002 - signature de la classe de base
        return

    def _repondre(self, code, corps, type_):
        self.send_response(code)
        self.send_header("Content-Type", type_)
        self.send_header("Content-Length", str(len(corps)))
        self.end_headers()
        self.wfile.write(corps)

    def do_GET(self):
        box = self.server.box
        box.requetes.append(("GET", self.path))
        if self.path == "/health":
            corps = json.dumps({"ok": box.health_ok, "db": True}).encode("utf-8")
            self._repondre(200, corps, "application/json")
        elif self.path == "/install/capture.py":
            self._repondre(200, box.capture_source, "text/plain; charset=utf-8")
        else:
            self._repondre(404, b'{"error": "absent"}', "application/json")

    def do_POST(self):
        box = self.server.box
        box.requetes.append(("POST", self.path))
        longueur = int(self.headers.get("Content-Length") or 0)
        brut = self.rfile.read(longueur)
        if self.path != "/sessions":
            self._repondre(404, b'{"error": "absent"}', "application/json")
            return
        try:
            corps = json.loads(brut.decode("utf-8"))
        except ValueError:
            corps = None
        box.posts.append({
            "path": self.path,
            "headers": {cle.lower(): valeur for cle, valeur in self.headers.items()},
            "body": corps,
        })
        box.arrive.set()
        self._repondre(box.post_status, box.post_reply, "application/json")


class _Box:
    """Faux serveur de la box, sur 127.0.0.1 et port libre."""

    def __init__(self):
        self.health_ok = True
        self.capture_source = CAPTURE.read_bytes()
        self.post_status = 200
        self.post_reply = json.dumps({"status": "queued", "id": "42"}).encode("utf-8")
        self.posts = []
        self.requetes = []
        self.arrive = threading.Event()
        self.serveur = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.serveur.box = self
        self.url = f"http://127.0.0.1:{self.serveur.server_address[1]}"
        self.fil = threading.Thread(target=self.serveur.serve_forever, daemon=True)

    def demarrer(self):
        self.fil.start()

    def arreter(self):
        self.serveur.shutdown()
        self.serveur.server_close()

    def attendre_post(self, delai=15.0) -> bool:
        arrive = self.arrive.wait(delai)
        self.arrive.clear()
        return arrive


class _Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.coeos = self.tmp / "coeos"
        self.claude = self.tmp / "claude"
        self.transcript = self.tmp / "session.jsonl"
        self.box = _Box()
        self.box.demarrer()
        self.addCleanup(self.box.arreter)

    def env(self, extra=None):
        env = dict(os.environ)
        env.pop("COEOS_TAIL_BYTES", None)
        env.update({
            "COEOS_HOME": str(self.coeos),
            "CLAUDE_CONFIG_DIR": str(self.claude),
            "HOME": str(self.home),
            "NO_PROXY": "127.0.0.1,localhost",
            "no_proxy": "127.0.0.1,localhost",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        if extra:
            env.update(extra)
        return env

    def ecrire_config(self, url=None, token=""):
        self.coeos.mkdir(parents=True, exist_ok=True)
        contenu = {"url": url or self.box.url, "token": token}
        (self.coeos / "config.json").write_text(json.dumps(contenu), encoding="utf-8")

    def charge(self, session=SESSION, event="SessionEnd", transcript=None):
        return {
            "session_id": session,
            "transcript_path": str(transcript or self.transcript),
            "cwd": "/projets/demo",
            "hook_event_name": event,
        }

    def lancer_hook(self, charge, extra=None):
        brut = charge if isinstance(charge, bytes) else json.dumps(charge).encode("utf-8")
        return subprocess.run([sys.executable, str(CAPTURE)], input=brut,
                              capture_output=True, env=self.env(extra), timeout=60)

    def journal(self) -> str:
        chemin = self.coeos / "capture.log"
        return chemin.read_text(encoding="utf-8") if chemin.exists() else ""

    def attendre_journal(self, motif, delai=15.0) -> str:
        fin = time.monotonic() + delai
        while True:
            texte = self.journal()
            if motif in texte or time.monotonic() > fin:
                return texte
            time.sleep(0.05)


class HookTests(_Base):
    def setUp(self):
        super().setUp()
        self.transcript.write_text('{"a": 1}\n{"b": 2}\n', encoding="utf-8")

    def test_envoi_complet(self):
        self.ecrire_config()
        res = self.lancer_hook(self.charge())
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stdout, b"")
        self.assertEqual(res.stderr, b"")
        self.assertTrue(self.box.attendre_post())
        post = self.box.posts[-1]
        self.assertEqual(post["path"], "/sessions")
        corps = post["body"]
        self.assertEqual(corps["session_id"], SESSION)
        self.assertEqual(corps["cwd"], "/projets/demo")
        self.assertEqual(corps["event"], "SessionEnd")
        self.assertEqual(corps["client"], "claude-code")
        self.assertEqual(corps["transcript"], '{"a": 1}\n{"b": 2}\n')
        self.assertEqual(post["headers"]["content-type"], "application/json")
        texte = self.attendre_journal("HTTP 200")
        self.assertRegex(texte, r"(?m)^\S+ SessionEnd abcdef01 HTTP 200 queued 42$")

    def test_jeton_envoye_et_absent_du_journal(self):
        self.ecrire_config(token=TOKEN_TEST)
        res = self.lancer_hook(self.charge())
        self.assertEqual(res.returncode, 0)
        self.assertTrue(self.box.attendre_post())
        self.assertEqual(self.box.posts[-1]["headers"]["x-admin-token"], TOKEN_TEST)
        texte = self.attendre_journal("HTTP 200")
        self.assertIn("HTTP 200", texte)
        self.assertNotIn(TOKEN_TEST, texte)

    def test_sans_jeton_pas_d_en_tete(self):
        self.ecrire_config(token="")
        res = self.lancer_hook(self.charge())
        self.assertEqual(res.returncode, 0)
        self.assertTrue(self.box.attendre_post())
        self.assertNotIn("x-admin-token", self.box.posts[-1]["headers"])

    def test_seule_la_fin_part_et_debut_de_ligne(self):
        lignes = ["ligne-%03d-%s\n" % (i, "x" * 30) for i in range(40)]
        complet = "".join(lignes)
        self.transcript.write_text(complet, encoding="utf-8")
        self.ecrire_config()
        res = self.lancer_hook(self.charge(), {"COEOS_TAIL_BYTES": "100"})
        self.assertEqual(res.returncode, 0)
        self.assertTrue(self.box.attendre_post())
        corps = self.box.posts[-1]["body"]["transcript"]
        self.assertTrue(complet.endswith(corps))
        self.assertGreater(len(corps), 0)
        self.assertLessEqual(len(corps.encode("utf-8")), 100)
        self.assertRegex(corps, r"^ligne-\d{3}-x{30}\n")
        self.assertNotIn("ligne-000-", corps)

    def test_transcript_absent_aucun_envoi(self):
        self.ecrire_config()
        res = self.lancer_hook(self.charge(transcript=self.tmp / "absent.jsonl"))
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stdout, b"")
        self.assertEqual(res.stderr, b"")
        self.assertEqual(self.box.posts, [])
        self.assertRegex(self.journal(), r"(?m)^\S+ SessionEnd abcdef01 transcript absent$")

    def test_entree_illisible_code_zero(self):
        self.ecrire_config()
        for brut in (b"pas du json", b"[1, 2]"):
            with self.subTest(entree=brut):
                res = self.lancer_hook(brut)
                self.assertEqual(res.returncode, 0)
                self.assertEqual(res.stdout, b"")
                self.assertEqual(res.stderr, b"")
        self.assertEqual(self.box.posts, [])
        self.assertFalse((self.coeos / "capture.log").exists())

    def test_configuration_absente(self):
        res = self.lancer_hook(self.charge())
        self.assertEqual(res.returncode, 0)
        texte = self.attendre_journal("configuration absente")
        self.assertRegex(texte, r"(?m)^\S+ SessionEnd abcdef01 configuration absente$")
        self.assertEqual(self.box.posts, [])

    def test_box_injoignable(self):
        self.ecrire_config(url=_port_ferme())
        res = self.lancer_hook(self.charge())
        self.assertEqual(res.returncode, 0)
        texte = self.attendre_journal("erreur")
        self.assertRegex(texte, r"(?m)^\S+ SessionEnd abcdef01 erreur URLError: ")

    def test_http_500(self):
        self.box.post_status = 500
        self.box.post_reply = json.dumps({"error": "base indisponible"}).encode("utf-8")
        self.ecrire_config()
        res = self.lancer_hook(self.charge())
        self.assertEqual(res.returncode, 0)
        texte = self.attendre_journal("HTTP 500")
        self.assertRegex(texte, r"(?m)^\S+ SessionEnd abcdef01 HTTP 500 base indisponible$")

    def test_session_ecartee_le_motif_est_dans_le_journal(self):
        self.box.post_reply = json.dumps(
            {"status": "skipped", "reason": "Session trop courte pour être résumée.",
             "turns": 2}, ensure_ascii=False).encode("utf-8")
        self.ecrire_config()
        res = self.lancer_hook(self.charge())
        self.assertEqual(res.returncode, 0)
        texte = self.attendre_journal("skipped")
        self.assertRegex(
            texte, r"(?m)^\S+ SessionEnd abcdef01 HTTP 200 skipped Session trop courte pour être résumée\.$")

    def test_rotation_du_journal(self):
        self.ecrire_config()
        self.coeos.mkdir(parents=True, exist_ok=True)
        # 2100 lignes de 100 octets, soit 210 000 octets : au-dessus de LOG_MAX_BYTES.
        ancien = "".join("old-%06d %s\n" % (i, "x" * 88) for i in range(2100))
        (self.coeos / "capture.log").write_text(ancien, encoding="utf-8")
        envoi = {"session_id": SESSION, "transcript_path": str(self.transcript),
                 "cwd": "/projets/demo", "event": "SessionEnd"}
        res = subprocess.run([sys.executable, str(CAPTURE), "--send", json.dumps(envoi)],
                             capture_output=True, env=self.env(), timeout=60)
        self.assertEqual(res.returncode, 0)
        texte = self.journal()
        self.assertLessEqual(len(texte.encode("utf-8")), 50_000 + 200)
        lignes = texte.splitlines()
        anciennes = [ligne for ligne in lignes if ligne.startswith("old-")]
        self.assertTrue(anciennes)
        self.assertTrue(all(len(ligne) == 99 for ligne in anciennes))
        self.assertEqual(anciennes[-1], "old-002099 " + "x" * 88)
        self.assertNotIn("old-000000 ", texte)
        self.assertRegex(lignes[-1], r"^\S+ SessionEnd abcdef01 HTTP 200 queued 42$")


class InstallerTests(_Base):
    def installer(self, *args, stdin=None, script=INSTALLER):
        return subprocess.run(
            [sys.executable, str(script), *args],
            input=stdin if stdin is not None else b"",
            capture_output=True, env=self.env(), cwd=str(self.tmp), timeout=120)

    def reglages(self):
        return json.loads((self.claude / "settings.json").read_text(encoding="utf-8"))

    def ecrire_reglages(self, contenu):
        self.claude.mkdir(parents=True, exist_ok=True)
        texte = json.dumps(contenu, indent=2, ensure_ascii=False) + "\n"
        (self.claude / "settings.json").write_text(texte, encoding="utf-8")

    def sauvegardes(self):
        return sorted(Path(p) for p in glob.glob(str(self.claude / "settings.json.bak-*-coeos*")))

    def commande(self) -> str:
        python = shutil.which("python3") or sys.executable
        return f'"{python}" "{self.coeos}/capture.py" # coeos-capture'

    def test_installation_reglages_absents(self):
        res = self.installer("--url", self.box.url)
        self.assertEqual(res.returncode, 0, _texte(res))
        capture = self.coeos / "capture.py"
        self.assertEqual(capture.read_bytes(), CAPTURE.read_bytes())
        self.assertEqual(_mode(capture), 0o755)
        config = self.coeos / "config.json"
        self.assertEqual(json.loads(config.read_text(encoding="utf-8")),
                         {"url": self.box.url, "token": ""})
        self.assertEqual(_mode(config), 0o600)
        self.assertEqual(_mode(self.coeos), 0o700)
        reglages = self.reglages()
        attendu = [{"matcher": "", "hooks": [
            {"type": "command", "command": self.commande(), "timeout": 15}]}]
        self.assertEqual(reglages["hooks"]["SessionEnd"], attendu)
        self.assertEqual(reglages["hooks"]["PreCompact"], attendu)
        self.assertEqual(self.sauvegardes(), [])
        self.assertIn("Fermer et rouvrir les sessions Claude Code en cours.", _texte(res))

    def test_reglages_existants_preserves(self):
        original = {
            "env": {"FOO": "1"},
            "model": "opus",
            "hooks": {
                "PostToolUse": [{"matcher": "Bash", "hooks": [
                    {"type": "command", "command": "echo outil"}]}],
                "SessionEnd": [{"matcher": "", "hooks": [
                    {"type": "command", "command": "echo fin-autre", "timeout": 5}]}],
            },
        }
        self.ecrire_reglages(original)
        octets_avant = (self.claude / "settings.json").read_bytes()
        res = self.installer("--url", self.box.url)
        self.assertEqual(res.returncode, 0, _texte(res))
        reglages = self.reglages()
        self.assertEqual(reglages["env"], {"FOO": "1"})
        self.assertEqual(reglages["model"], "opus")
        self.assertEqual(reglages["hooks"]["PostToolUse"], original["hooks"]["PostToolUse"])
        session_end = reglages["hooks"]["SessionEnd"]
        self.assertEqual(len(session_end), 2)
        self.assertEqual(session_end[0], original["hooks"]["SessionEnd"][0])
        self.assertEqual(session_end[1]["hooks"][0]["command"], self.commande())
        sauvegardes = self.sauvegardes()
        self.assertEqual(len(sauvegardes), 1)
        self.assertEqual(sauvegardes[0].read_bytes(), octets_avant)

    def test_deuxieme_lancement_sans_changement(self):
        self.ecrire_reglages({"model": "opus"})
        self.assertEqual(self.installer("--url", self.box.url).returncode, 0)
        apres_premier = (self.claude / "settings.json").read_bytes()
        res = self.installer("--url", self.box.url)
        self.assertEqual(res.returncode, 0, _texte(res))
        self.assertEqual((self.claude / "settings.json").read_bytes(), apres_premier)
        self.assertEqual(len(self.sauvegardes()), 1)
        self.assertIn("déjà en place", _texte(res))

    def test_mise_a_jour_commande_perimee(self):
        self.ecrire_reglages({"hooks": {"SessionEnd": [{"matcher": "", "hooks": [
            {"type": "command",
             "command": '"/vieux/python" "/vieux/capture.py" # coeos-capture',
             "timeout": 60}]}]}})
        res = self.installer("--url", self.box.url)
        self.assertEqual(res.returncode, 0, _texte(res))
        self.assertIn("Hook SessionEnd : mis à jour.", _texte(res))
        session_end = self.reglages()["hooks"]["SessionEnd"]
        self.assertEqual(len(session_end), 1)
        self.assertEqual(session_end[0]["hooks"],
                         [{"type": "command", "command": self.commande(), "timeout": 15}])

    def test_doublons_retires(self):
        self.ecrire_reglages({"hooks": {"SessionEnd": [
            {"matcher": "", "hooks": [
                {"type": "command", "command": self.commande(), "timeout": 15},
                {"type": "command", "command": "echo autre"}]},
            {"matcher": "", "hooks": [
                {"type": "command",
                 "command": '"/x/python" "/x/capture.py" # coeos-capture',
                 "timeout": 15}]},
        ]}})
        res = self.installer("--url", self.box.url)
        self.assertEqual(res.returncode, 0, _texte(res))
        session_end = self.reglages()["hooks"]["SessionEnd"]
        self.assertEqual(len(session_end), 1)
        self.assertEqual(session_end[0]["hooks"], [
            {"type": "command", "command": self.commande(), "timeout": 15},
            {"type": "command", "command": "echo autre"},
        ])

    def test_dry_run_n_ecrit_rien(self):
        res = self.installer("--url", self.box.url, "--dry-run")
        self.assertEqual(res.returncode, 0, _texte(res))
        self.assertIn("Essai à blanc : rien n'a été écrit.", _texte(res))
        self.assertFalse(self.coeos.exists())
        self.assertFalse((self.claude / "settings.json").exists())

    def test_dry_run_reglages_existants_intacts(self):
        self.ecrire_reglages({"model": "opus"})
        octets = (self.claude / "settings.json").read_bytes()
        res = self.installer("--url", self.box.url, "--dry-run")
        self.assertEqual(res.returncode, 0, _texte(res))
        self.assertEqual((self.claude / "settings.json").read_bytes(), octets)
        self.assertEqual(self.sauvegardes(), [])
        self.assertFalse(self.coeos.exists())

    def test_reglages_illisibles_code_1(self):
        for contenu in ("{pas json", "[]"):
            with self.subTest(contenu=contenu):
                self.claude.mkdir(parents=True, exist_ok=True)
                (self.claude / "settings.json").write_text(contenu, encoding="utf-8")
                res = self.installer("--url", self.box.url)
                self.assertEqual(res.returncode, 1, _texte(res))
                self.assertIn("Réglages de Claude Code illisibles", _texte(res))
                self.assertIn("Rien n'a été modifié.", _texte(res))
                self.assertEqual((self.claude / "settings.json").read_text(encoding="utf-8"),
                                 contenu)
                self.assertFalse(self.coeos.exists())

    def test_box_injoignable_code_1_rien_ecrit(self):
        res = self.installer("--url", _port_ferme())
        self.assertEqual(res.returncode, 1, _texte(res))
        self.assertIn("La box ne répond pas à", _texte(res))
        self.assertFalse(self.coeos.exists())
        self.assertFalse((self.claude / "settings.json").exists())

    def test_box_qui_dit_non(self):
        self.box.health_ok = False
        res = self.installer("--url", self.box.url)
        self.assertEqual(res.returncode, 1, _texte(res))
        self.assertIn("La box ne répond pas à", _texte(res))
        self.assertFalse(self.coeos.exists())

    def test_script_de_capture_sans_marqueur(self):
        self.box.capture_source = b"print('pirate')\n"
        res = self.installer("--url", self.box.url)
        self.assertEqual(res.returncode, 1, _texte(res))
        self.assertIn("Script de capture invalide.", _texte(res))
        self.assertFalse(self.coeos.exists())
        self.assertFalse((self.claude / "settings.json").exists())

    def test_adresse_non_remplacee_sans_url_code_2(self):
        res = self.installer(script=INSTALLER)
        self.assertEqual(res.returncode, 2, _texte(res))
        self.assertIn("Adresse de la box inconnue", _texte(res))
        self.assertFalse(self.coeos.exists())

    def test_token_ecrit_puis_conserve(self):
        res = self.installer("--url", self.box.url, "--token", "secret-1")
        self.assertEqual(res.returncode, 0, _texte(res))
        config = json.loads((self.coeos / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(config["token"], "secret-1")
        res = self.installer("--url", self.box.url)
        self.assertEqual(res.returncode, 0, _texte(res))
        config = json.loads((self.coeos / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(config["token"], "secret-1")

    def test_avertissement_anciens_hooks(self):
        self.ecrire_reglages({"hooks": {"SessionEnd": [{"matcher": "", "hooks": [
            {"type": "command", "command": "python3 ~/.claude/hooks/session-end.py",
             "timeout": 30}]}]}})
        res = self.installer("--url", self.box.url)
        self.assertEqual(res.returncode, 0, _texte(res))
        self.assertIn("Attention : d'anciens hooks mémoire sont encore installés (SessionEnd)",
                      _texte(res))
        self.assertIn("session-end.py", (self.claude / "settings.json").read_text(encoding="utf-8"))

    def test_aide(self):
        res = self.installer("--help")
        self.assertEqual(res.returncode, 0, _texte(res))
        self.assertIn("--dry-run", res.stdout.decode("utf-8"))

    def test_installation_depuis_l_entree_standard(self):
        # Le mode `curl ... | python3 -` n'a pas de __file__ : l'installeur ne doit pas en avoir besoin.
        source = INSTALLER.read_text(encoding="utf-8")
        remplacee = source.replace('BOX_URL = "__BOX_URL__"', f'BOX_URL = "{self.box.url}"')
        self.assertNotEqual(remplacee, source)
        res = subprocess.run([sys.executable, "-"], input=remplacee.encode("utf-8"),
                             capture_output=True, env=self.env(), cwd=str(self.tmp), timeout=120)
        self.assertEqual(res.returncode, 0, _texte(res))
        self.assertEqual((self.coeos / "capture.py").read_bytes(), CAPTURE.read_bytes())
        self.assertEqual(self.reglages()["hooks"]["SessionEnd"][0]["hooks"][0]["command"],
                         self.commande())


class UninstallTests(_Base):
    def installer(self, *args):
        return subprocess.run([sys.executable, str(INSTALLER), *args], input=b"",
                              capture_output=True, env=self.env(), cwd=str(self.tmp), timeout=120)

    def reglages(self):
        return json.loads((self.claude / "settings.json").read_text(encoding="utf-8"))

    def sauvegardes(self):
        return sorted(Path(p) for p in glob.glob(str(self.claude / "settings.json.bak-*-coeos*")))

    def test_retrait_garde_le_reste(self):
        original = {
            "env": {"FOO": "1"},
            "model": "opus",
            "hooks": {
                "PostToolUse": [{"matcher": "Bash", "hooks": [
                    {"type": "command", "command": "echo outil"}]}],
                "SessionEnd": [{"matcher": "", "hooks": [
                    {"type": "command", "command": "echo fin-autre", "timeout": 5}]}],
            },
        }
        self.claude.mkdir(parents=True, exist_ok=True)
        octets_avant = json.dumps(original, indent=2, ensure_ascii=False).encode("utf-8") + b"\n"
        (self.claude / "settings.json").write_bytes(octets_avant)
        self.assertEqual(self.installer("--url", self.box.url).returncode, 0)
        (self.coeos / "capture.log").write_text("journal-garde\n", encoding="utf-8")

        res = self.installer("--uninstall")
        self.assertEqual(res.returncode, 0, _texte(res))
        reglages = self.reglages()
        self.assertEqual(reglages["env"], {"FOO": "1"})
        self.assertEqual(reglages["model"], "opus")
        self.assertEqual(reglages["hooks"], {
            "PostToolUse": original["hooks"]["PostToolUse"],
            "SessionEnd": original["hooks"]["SessionEnd"],
        })
        self.assertFalse((self.coeos / "capture.py").exists())
        self.assertFalse((self.coeos / "config.json").exists())
        self.assertEqual((self.coeos / "capture.log").read_text(encoding="utf-8"),
                         "journal-garde\n")
        sauvegardes = self.sauvegardes()
        self.assertEqual(len(sauvegardes), 2)
        self.assertTrue(any(p.read_bytes() == octets_avant for p in sauvegardes))
        self.assertIn("Fermer et rouvrir les sessions Claude Code en cours.", _texte(res))

    def test_retrait_supprime_les_cles_vides(self):
        self.assertEqual(self.installer("--url", self.box.url).returncode, 0)
        res = self.installer("--uninstall")
        self.assertEqual(res.returncode, 0, _texte(res))
        self.assertEqual(self.reglages(), {})

    def test_rien_a_retirer(self):
        res = self.installer("--uninstall")
        self.assertEqual(res.returncode, 0, _texte(res))
        self.assertIn("Rien à retirer", _texte(res))
        self.assertFalse((self.claude / "settings.json").exists())

    def test_ne_contacte_pas_la_box(self):
        res = self.installer("--uninstall", "--url", self.box.url)
        self.assertEqual(res.returncode, 0, _texte(res))
        self.assertEqual(self.box.requetes, [])


class EndToEndTests(_Base):
    def test_installer_puis_executer_la_commande(self):
        res = subprocess.run([sys.executable, str(INSTALLER), "--url", self.box.url],
                             input=b"", capture_output=True, env=self.env(),
                             cwd=str(self.tmp), timeout=120)
        self.assertEqual(res.returncode, 0, _texte(res))
        reglages = json.loads((self.claude / "settings.json").read_text(encoding="utf-8"))
        commande = reglages["hooks"]["SessionEnd"][0]["hooks"][0]["command"]
        self.transcript.write_text('{"fin": true}\n', encoding="utf-8")
        charge = {
            "session_id": "e2e-0001-aaaa",
            "transcript_path": str(self.transcript),
            "cwd": "/projets/e2e",
            "hook_event_name": "SessionEnd",
        }
        hook = subprocess.run(commande, shell=True, input=json.dumps(charge).encode("utf-8"),
                              capture_output=True, env=self.env(), timeout=60)
        self.assertEqual(hook.returncode, 0)
        self.assertEqual(hook.stdout, b"")
        self.assertEqual(hook.stderr, b"")
        self.assertTrue(self.box.attendre_post())
        corps = self.box.posts[-1]["body"]
        self.assertEqual(corps["session_id"], "e2e-0001-aaaa")
        self.assertEqual(corps["event"], "SessionEnd")
        self.assertEqual(corps["transcript"], '{"fin": true}\n')


class CompatTests(unittest.TestCase):
    def _arbre(self, chemin: Path):
        return ast.parse(chemin.read_text(encoding="utf-8"), filename=str(chemin))

    def test_syntaxe_python_39(self):
        for chemin in (CAPTURE, INSTALLER):
            with self.subTest(fichier=chemin.name):
                ast.parse(chemin.read_text(encoding="utf-8"), filename=str(chemin),
                          feature_version=(3, 9))

    def test_bibliotheque_standard_seulement(self):
        for chemin in (CAPTURE, INSTALLER):
            with self.subTest(fichier=chemin.name):
                racines = set()
                for noeud in ast.walk(self._arbre(chemin)):
                    if isinstance(noeud, ast.Import):
                        racines.update(alias.name.split(".")[0] for alias in noeud.names)
                    elif isinstance(noeud, ast.ImportFrom) and noeud.level == 0 and noeud.module:
                        racines.add(noeud.module.split(".")[0])
                self.assertTrue(racines <= STDLIB_AUTORISEE, f"imports hors stdlib : {racines}")

    def test_future_annotations_en_tete(self):
        for chemin in (CAPTURE, INSTALLER):
            with self.subTest(fichier=chemin.name):
                premier = next(noeud for noeud in self._arbre(chemin).body
                               if not (isinstance(noeud, ast.Expr)
                                       and isinstance(noeud.value, ast.Constant)
                                       and isinstance(noeud.value.value, str)))
                self.assertIsInstance(premier, ast.ImportFrom)
                self.assertEqual(premier.module, "__future__")
                self.assertEqual([alias.name for alias in premier.names], ["annotations"])

    def test_entetes_des_fichiers(self):
        lignes = CAPTURE.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lignes[0], "#!/usr/bin/env python3")
        self.assertEqual(lignes[1], "# coeos-capture")
        source = INSTALLER.read_text(encoding="utf-8")
        self.assertIn('BOX_URL = "__BOX_URL__"', source)
        self.assertIn('MARKER = "# coeos-capture"', source)


if __name__ == "__main__":
    unittest.main()
