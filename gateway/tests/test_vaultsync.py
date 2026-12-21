"""Tests de la synchronisation du vault (vaultsync.py) avec de VRAIS depots git.

La forge est un depot nu dans un dossier temporaire ; le vault et un second clone en
sont des clones. Aucun reseau : remote_url pointe sur un chemin local. config.VAULT_DIR
est remplace avant tout appel git, et chaque cas le verifie.
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

GATEWAY_DIR = Path(__file__).resolve().parent.parent
if str(GATEWAY_DIR) not in sys.path:
    sys.path.insert(0, str(GATEWAY_DIR))

import config  # noqa: E402
import vaultsync  # noqa: E402

SECRET = "S3CRET-pw"


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    """git du test, lance uniquement dans un dossier temporaire."""
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
        cwd=str(cwd), check=True, capture_output=True, text=True)


def _patch(test, target, attr, **kwargs):
    patcher = mock.patch.object(target, attr, **kwargs)
    mocked = patcher.start()
    test.addCleanup(patcher.stop)
    return mocked


def _config_values(values: dict):
    return mock.patch.object(config, "get",
                             side_effect=lambda key, default="": values.get(key, default))


# ---------------------------------------------------------------- configuration

class ConfigTests(unittest.TestCase):
    def test_adresse_et_identifiants_complets(self):
        values = {"FORGE_URL": "http://forge.test/", "BRAIN_USER": "camille",
                  "BRAIN_PASSWORD": SECRET, "VAULT_REPO": "vault-x"}
        with _config_values(values):
            self.assertEqual(vaultsync.remote_url(), "http://forge.test/camille/vault-x.git")
            self.assertEqual(vaultsync.credentials(), ("camille", SECRET))

    def test_valeurs_par_defaut(self):
        with _config_values({"BRAIN_USER": "camille"}):
            self.assertEqual(vaultsync.remote_url(),
                             "http://forgejo:3000/camille/shared-memory.git")

    def test_sans_utilisateur(self):
        with _config_values({"FORGE_URL": "http://forge.test", "BRAIN_PASSWORD": SECRET}):
            self.assertIsNone(vaultsync.remote_url())
            self.assertIsNone(vaultsync.credentials())

    def test_sans_mot_de_passe(self):
        with _config_values({"BRAIN_USER": "camille"}):
            self.assertIsNotNone(vaultsync.remote_url())
            self.assertIsNone(vaultsync.credentials())


# ---------------------------------------------------------------- git(), sans depot

class GitTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        _patch(self, config, "VAULT_DIR", new=self.root)
        self.run = _patch(self, vaultsync.subprocess, "run",
                          return_value=subprocess.CompletedProcess([], 0, "", ""))

    def test_auth_le_mot_de_passe_est_dans_l_environnement_seulement(self):
        _patch(self, vaultsync, "credentials", return_value=("camille", SECRET))
        vaultsync.git("fetch", "http://forge.test/x.git", auth=True)
        cmd = self.run.call_args.args[0]
        env = self.run.call_args.kwargs["env"]
        self.assertNotIn(SECRET, " ".join(cmd))
        self.assertIn("credential.helper=", cmd)
        self.assertEqual(env["VAULT_GIT_USER"], "camille")
        self.assertEqual(env["VAULT_GIT_PASSWORD"], SECRET)
        self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")
        self.assertEqual(self.run.call_args.kwargs["cwd"], str(self.root))

    def test_auth_sans_identifiants_pas_de_helper(self):
        _patch(self, vaultsync, "credentials", return_value=None)
        vaultsync.git("fetch", "http://forge.test/x.git", auth=True)
        cmd = self.run.call_args.args[0]
        env = self.run.call_args.kwargs["env"]
        self.assertFalse(any(arg.startswith("credential.helper") for arg in cmd))
        self.assertNotIn("VAULT_GIT_PASSWORD", env)

    def test_sans_auth_ni_helper_ni_variables(self):
        _patch(self, vaultsync, "credentials", return_value=("camille", SECRET))
        vaultsync.git("status")
        cmd = self.run.call_args.args[0]
        env = self.run.call_args.kwargs["env"]
        self.assertFalse(any(arg.startswith("credential.helper") for arg in cmd))
        self.assertNotIn("VAULT_GIT_USER", env)
        self.assertNotIn("VAULT_GIT_PASSWORD", env)
        self.assertEqual(env["LC_ALL"], "C")
        self.assertEqual(env["GIT_OPTIONAL_LOCKS"], "0")

    def test_delai_depasse(self):
        self.run.side_effect = subprocess.TimeoutExpired(["git", "fetch"], 1)
        with self.assertRaisesRegex(vaultsync.SyncError, r"^git fetch : delai depasse$"):
            vaultsync.git("fetch")

    def test_git_introuvable(self):
        self.run.side_effect = FileNotFoundError("git")
        with self.assertRaisesRegex(vaultsync.SyncError, r"^git introuvable$"):
            vaultsync.git("status")

    def test_tail_masque_le_mot_de_passe_et_coupe(self):
        self.assertEqual(vaultsync._tail("a\nfatal: refus S3CRET-pw\n\n", SECRET),
                         "fatal: refus ***")
        self.assertEqual(len(vaultsync._tail("x" * 300)), 200)
        self.assertEqual(vaultsync._tail(""), "")


# ---------------------------------------------------------------- vrais depots

class VaultTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.forge = self.base / "forge.git"
        self.vault = self.base / "vault"
        self.autre = self.base / "autre"

        _git(self.base, "init", "--bare", "-b", "main", str(self.forge))
        _git(self.base, "init", "-b", "main", str(self.vault))
        _git(self.vault, "remote", "add", "origin", str(self.forge))
        self._write(self.vault, ".gitignore", "daily/\nknowledge/\n")
        self._write(self.vault, "README.md", "# vault\n")
        _git(self.vault, "add", ".gitignore", "README.md")
        _git(self.vault, "commit", "-q", "-m", "init")
        _git(self.vault, "push", "-q", "origin", "main")

        self.vault_dir = _patch(self, config, "VAULT_DIR", new=self.vault)
        self.remote = _patch(self, vaultsync, "remote_url", return_value=str(self.forge))
        _patch(self, vaultsync, "credentials", return_value=None)
        vaultsync._reset()
        self.addCleanup(vaultsync._reset)
        # Garde-fou : aucun appel git ne doit viser autre chose que le dossier temporaire.
        self.assertTrue(str(config.VAULT_DIR).startswith(str(self.base)))

    @staticmethod
    def _write(root: Path, rel: str, text: str) -> None:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def _forge_files(self) -> set[str]:
        out = _git(self.forge, "ls-tree", "-r", "--name-only", "main").stdout
        return set(out.split())

    def _head(self) -> str:
        return _git(self.vault, "rev-parse", "HEAD").stdout.strip()

    def _origin(self) -> str:
        return _git(self.vault, "rev-parse", "refs/remotes/origin/main").stdout.strip()


class StageTests(VaultTestCase):
    def test_fichier_neuf_dans_sources(self):
        self._write(self.vault, "sources/a.md", "a")
        self.assertIn("sources/a.md", vaultsync.stage())

    def test_daily_ignore_est_pris(self):
        self._write(self.vault, "daily/x.md", "x")
        self.assertEqual(vaultsync.git("check-ignore", "-q", "daily/x.md").returncode, 0)
        self.assertIn("daily/x.md", vaultsync.stage())

    def test_originals_tmp_jamais_pris(self):
        self._write(self.vault, "originals/.tmp/part.bin", "partiel")
        self._write(self.vault, "originals/perso/ok.pdf", "pdf")
        paths = vaultsync.stage()
        self.assertIn("originals/perso/ok.pdf", paths)
        self.assertFalse([p for p in paths if p.startswith("originals/.tmp")])

    def test_hors_dirs_jamais_pris(self):
        self._write(self.vault, "notes.md", "hors")
        self.assertEqual(vaultsync.stage(), [])

    def test_suppression_d_un_fichier_suivi_prise(self):
        self._write(self.vault, "sources/gone.md", "bye")
        vaultsync.sync_once()
        (self.vault / "sources" / "gone.md").unlink()
        self.assertIn("sources/gone.md", vaultsync.stage())

    def test_dossier_absent_sans_erreur_et_rien_a_faire(self):
        self.assertEqual(vaultsync.stage(), [])
        self._write(self.vault, "sources/a.md", "a")
        self.assertEqual(vaultsync.stage(), ["sources/a.md"])


class CommitTests(VaultTestCase):
    def _commit_message(self) -> str:
        return _git(self.vault, "log", "-1", "--format=%B").stdout.rstrip("\n")

    def test_message_singulier(self):
        self._write(self.vault, "sources/a.md", "a")
        vaultsync.commit(vaultsync.stage())
        self.assertEqual(self._commit_message().splitlines()[0], "vault: 1 fichier")

    def test_message_pluriel(self):
        self._write(self.vault, "sources/a.md", "a")
        self._write(self.vault, "daily/b.md", "b")
        vaultsync.commit(vaultsync.stage())
        message = self._commit_message().splitlines()
        self.assertEqual(message[0], "vault: 2 fichiers")
        self.assertEqual(message[1], "")
        self.assertEqual(message[2:], ["daily/b.md", "sources/a.md"])

    def test_message_plus_de_vingt_chemins(self):
        for i in range(25):
            self._write(self.vault, f"sources/n{i:02d}.md", str(i))
        vaultsync.commit(vaultsync.stage())
        message = self._commit_message().splitlines()
        self.assertEqual(message[0], "vault: 25 fichiers")
        self.assertEqual(len([m for m in message[2:] if m.startswith("sources/")]), 20)
        self.assertEqual(message[-1], "...")

    def test_fichier_hors_dirs_dans_l_index_non_commite(self):
        self._write(self.vault, "notes.md", "hors")
        _git(self.vault, "add", "notes.md")
        self._write(self.vault, "sources/a.md", "a")
        paths = vaultsync.stage()
        commit_hash = vaultsync.commit(paths)
        self.assertEqual(commit_hash, self._head())
        shown = _git(self.vault, "show", "--name-only", "--format=", "HEAD").stdout.split()
        self.assertIn("sources/a.md", shown)
        self.assertNotIn("notes.md", shown)
        still_staged = _git(self.vault, "diff", "--cached", "--name-only").stdout.split()
        self.assertIn("notes.md", still_staged)


class PendingTests(VaultTestCase):
    def test_branche_et_depot(self):
        self.assertEqual(vaultsync.branch(), "main")
        self.assertTrue(vaultsync.is_repo())
        self.assertFalse(vaultsync.pending())

    def test_pending_apres_commit_local(self):
        self._write(self.vault, "sources/a.md", "a")
        vaultsync.commit(vaultsync.stage())
        self.assertTrue(vaultsync.pending())


class SyncTests(VaultTestCase):
    def test_premier_envoi(self):
        self._write(self.vault, "sources/n.md", "n")
        state = vaultsync.sync_once()
        self.assertEqual(state["state"], "ok")
        self.assertIsNone(state["error"])
        self.assertIsNotNone(state["committed_at"])
        self.assertIsNotNone(state["pushed_at"])
        self.assertIn("sources/n.md", self._forge_files())
        self.assertEqual(self._origin(), self._head())

    def test_deuxieme_passe_sans_changement(self):
        self._write(self.vault, "sources/n.md", "n")
        first = vaultsync.sync_once()
        head = self._head()
        second = vaultsync.sync_once()
        self.assertEqual(self._head(), head)
        self.assertEqual(second["pushed_at"], first["pushed_at"])
        self.assertEqual(second["committed_at"], first["committed_at"])
        self.assertEqual(second["state"], "ok")

    def test_suppression_propagee(self):
        self._write(self.vault, "sources/n.md", "n")
        vaultsync.sync_once()
        (self.vault / "sources" / "n.md").unlink()
        state = vaultsync.sync_once()
        self.assertEqual(state["state"], "ok")
        self.assertNotIn("sources/n.md", self._forge_files())

    def test_forge_injoignable_puis_reprise(self):
        self._write(self.vault, "sources/n.md", "n")
        self.remote.return_value = str(self.base / "absent.git")
        state = vaultsync.sync_once()
        self.assertEqual(state["state"], "error")
        self.assertTrue(state["error"].startswith("forge injoignable ("))
        self.assertIsNotNone(state["committed_at"])
        self.assertIsNone(state["pushed_at"])
        self.assertNotEqual(self._head(), self._origin())

        self.remote.return_value = str(self.forge)
        state = vaultsync.sync_once()
        self.assertEqual(state["state"], "ok")
        self.assertIsNone(state["error"])
        self.assertIn("sources/n.md", self._forge_files())
        self.assertEqual(self._origin(), self._head())

    def test_forge_avancee_par_un_autre_clone(self):
        _git(self.base, "clone", "-q", str(self.forge), str(self.autre))
        self._write(self.autre, "sources/autre.md", "autre")
        _git(self.autre, "add", "sources/autre.md")
        _git(self.autre, "commit", "-q", "-m", "autre")
        _git(self.autre, "push", "-q", "origin", "main")

        self._write(self.vault, "sources/local.md", "local")
        state = vaultsync.sync_once()
        self.assertEqual(state["state"], "ok")
        files = self._forge_files()
        self.assertIn("sources/autre.md", files)
        self.assertIn("sources/local.md", files)
        self.assertEqual(self._origin(), self._head())

    def test_conflit_suspendu_sans_rebase_en_cours(self):
        self._write(self.vault, "sources/note.md", "v1\n")
        vaultsync.sync_once()
        _git(self.base, "clone", "-q", str(self.forge), str(self.autre))
        self._write(self.autre, "sources/note.md", "v2 autre\n")
        _git(self.autre, "commit", "-q", "-am", "autre")
        _git(self.autre, "push", "-q", "origin", "main")

        self._write(self.vault, "sources/note.md", "v2 local\n")
        state = vaultsync.sync_once()
        self.assertEqual(state["state"], "error")
        self.assertEqual(state["error"],
                         "vault : la forge a change les memes fichiers, envoi suspendu")
        self.assertFalse((self.vault / ".git" / "rebase-merge").exists())
        self.assertFalse((self.vault / ".git" / "rebase-apply").exists())
        self.assertEqual((self.vault / "sources" / "note.md").read_text(encoding="utf-8"),
                         "v2 local\n")

    def test_recalage_refuse_sans_conflit_message_exact(self):
        # La forge a avance et un fichier suivi hors des dossiers du vault est modifie
        # sur place : git refuse le rebase, ce n est PAS un conflit de contenu.
        self._write(self.vault, "sources/a.md", "a\n")
        vaultsync.sync_once()
        _git(self.base, "clone", "-q", str(self.forge), str(self.autre))
        self._write(self.autre, "sources/b.md", "b\n")
        _git(self.autre, "add", "sources/b.md")
        _git(self.autre, "commit", "-q", "-m", "autre")
        _git(self.autre, "push", "-q", "origin", "main")

        self._write(self.vault, "README.md", "modifie a la main\n")
        self._write(self.vault, "sources/c.md", "c\n")
        state = vaultsync.sync_once()
        self.assertEqual(state["state"], "error")
        self.assertTrue(state["error"].startswith("vault : recalage sur la forge impossible ("),
                        state["error"])
        self.assertFalse((self.vault / ".git" / "rebase-merge").exists())
        self.assertEqual((self.vault / "README.md").read_text(encoding="utf-8"),
                         "modifie a la main\n")

        # Le fichier remis en etat, la passe suivante recale et envoie tout.
        _git(self.vault, "checkout", "--", "README.md")
        state = vaultsync.sync_once()
        self.assertEqual(state["state"], "ok")
        files = _git(self.forge, "ls-tree", "-r", "--name-only", "main").stdout.split()
        self.assertIn("sources/b.md", files)
        self.assertIn("sources/c.md", files)

    def test_reprise_apres_rebase_interrompu(self):
        self._write(self.vault, "sources/note.md", "v1\n")
        vaultsync.sync_once()
        _git(self.base, "clone", "-q", str(self.forge), str(self.autre))
        self._write(self.autre, "sources/note.md", "v2 autre\n")
        _git(self.autre, "commit", "-q", "-am", "autre")
        _git(self.autre, "push", "-q", "origin", "main")
        self._write(self.vault, "sources/note.md", "v2 local\n")
        _git(self.vault, "commit", "-q", "-am", "local")
        _git(self.vault, "fetch", "-q", "origin")
        # Un rebase laisse en plan, comme apres un arret du conteneur en pleine passe.
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "rebase",
                        "origin/main"], cwd=str(self.vault), capture_output=True)
        self.assertTrue((self.vault / ".git" / "rebase-merge").exists())

        vaultsync.recover()
        self.assertFalse((self.vault / ".git" / "rebase-merge").exists())
        self.assertEqual(vaultsync.branch(), "main")
        self.assertEqual((self.vault / "sources" / "note.md").read_text(encoding="utf-8"),
                         "v2 local\n")

    def test_verrou_d_index_perime_retire_recent_garde(self):
        import os
        import time
        lock = self.vault / ".git" / "index.lock"
        lock.write_text("")
        vaultsync.recover()
        self.assertTrue(lock.exists(), "un verrou recent appartient a un git en cours")
        vieux = time.time() - vaultsync.STALE_LOCK_SECONDS - 60
        os.utime(lock, (vieux, vieux))
        self._write(self.vault, "sources/n.md", "n\n")
        state = vaultsync.sync_once()
        self.assertFalse(lock.exists())
        self.assertEqual(state["state"], "ok")

    def test_dossier_hors_depot_etat_off(self):
        plain = self.base / "plain"
        plain.mkdir()
        with mock.patch.object(config, "VAULT_DIR", new=plain):
            state = vaultsync.sync_once()
        self.assertEqual(state["state"], "off")
        self.assertIsNone(state["error"])
        self.remote.assert_not_called()

    def test_identifiants_absents_avec_http_sans_appel_reseau(self):
        self.remote.return_value = "http://forge.test/camille/shared-memory.git"
        self._write(self.vault, "sources/n.md", "n")
        real_run = subprocess.run
        with mock.patch.object(vaultsync.subprocess, "run", wraps=real_run) as run:
            state = vaultsync.sync_once()
        self.assertEqual(state["state"], "error")
        self.assertEqual(state["error"],
                         "identifiants de la forge absents (BRAIN_PASSWORD)")
        for call in run.call_args_list:
            self.assertNotIn("fetch", call.args[0])
            self.assertNotIn("push", call.args[0])

    def test_forge_non_configuree(self):
        self.remote.return_value = None
        self._write(self.vault, "sources/n.md", "n")
        state = vaultsync.sync_once()
        self.assertEqual(state["error"], "forge non configuree (BRAIN_USER)")

    def test_mot_de_passe_absent_des_messages(self):
        _patch(self, vaultsync, "credentials", return_value=("camille", SECRET))
        real_run = subprocess.run

        def fake_run(cmd, **kwargs):
            if "fetch" in cmd:
                self.assertNotIn(SECRET, " ".join(cmd))
                return subprocess.CompletedProcess(
                    cmd, 128, "", f"fatal: refus avec {SECRET}\n")
            return real_run(cmd, **kwargs)

        self._write(self.vault, "sources/n.md", "n")
        self.remote.return_value = str(self.forge)
        with mock.patch.object(vaultsync.subprocess, "run", side_effect=fake_run):
            state = vaultsync.sync_once()
        self.assertEqual(state["state"], "error")
        self.assertTrue(state["error"].startswith("forge injoignable ("))
        self.assertNotIn(SECRET, state["error"])
        self.assertIn("***", state["error"])


class RunForeverTests(unittest.TestCase):
    def setUp(self):
        vaultsync._reset()
        self.addCleanup(vaultsync._reset)

    def test_avertissement_une_seule_fois_tant_que_le_message_reste(self):
        stop = threading.Event()
        erreur = {"state": "error", "error": "forge injoignable (x)",
                  "committed_at": None, "pushed_at": None}
        calls = []

        def fake_sync():
            calls.append(1)
            if len(calls) == 3:
                stop.set()
            return 0, erreur

        with mock.patch.object(vaultsync, "_sync", side_effect=fake_sync), \
                mock.patch.object(vaultsync, "INTERVAL", 0), \
                self.assertLogs("gateway.vaultsync", level="WARNING") as logs:
            vaultsync.run_forever(stop)
        self.assertEqual(len(calls), 3)
        self.assertEqual(len(logs.output), 1)

    def test_start_lance_un_thread_nomme(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with mock.patch.object(config, "VAULT_DIR", new=Path(tmp.name)):
            stop, thread = vaultsync.start()
            try:
                self.assertEqual(thread.name, "vaultsync")
                self.assertTrue(thread.daemon)
                self.assertTrue(thread.is_alive())
            finally:
                stop.set()
                thread.join(timeout=10)
        self.assertFalse(thread.is_alive())

    def test_etat_initial(self):
        self.assertEqual(vaultsync.status(),
                         {"state": "off", "error": None,
                          "committed_at": None, "pushed_at": None})


if __name__ == "__main__":
    unittest.main()
