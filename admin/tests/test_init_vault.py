"""Le vault d une box neuve est cree par l installation (scripts/init-vault.sh)."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "init-vault.sh"


class InitVaultTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.env = {"PATH": os.environ["PATH"], "HOME": str(self.root),
                    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
        self.forge = self.root / "forge.git"
        self.git("init", "-q", "--bare", "-b", "main", str(self.forge))
        self.vault = self.root / "vault"

    def git(self, *args, cwd=None):
        proc = subprocess.run(["git", *args], cwd=cwd, env=self.env,
                              capture_output=True, text=True, check=True)
        return proc.stdout.strip()

    def run_script(self, *args):
        return subprocess.run(["bash", str(SCRIPT), *args], env=self.env,
                              capture_output=True, text=True)

    def init(self, vault=None, forge=None):
        return self.run_script(str(vault or self.vault), str(forge or self.forge))

    def test_forge_vide_premier_commit_envoye(self):
        out = self.init()
        self.assertEqual(out.returncode, 0, out.stderr)
        head = self.git("rev-parse", "HEAD", cwd=self.vault)
        self.assertEqual(self.git("rev-parse", "refs/heads/main", cwd=self.forge), head)
        self.assertEqual(self.git("rev-parse", "refs/remotes/origin/main", cwd=self.vault), head)
        self.assertEqual(self.git("rev-parse", "--abbrev-ref", "HEAD", cwd=self.vault), "main")
        self.assertTrue((self.vault / "README.md").is_file())
        self.assertEqual(self.git("status", "--short", cwd=self.vault), "")

    def test_rejouable_sans_nouveau_commit(self):
        self.init()
        head = self.git("rev-parse", "HEAD", cwd=self.vault)
        out = self.init()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("déjà là", out.stdout)
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=self.vault), head)
        self.assertEqual(self.git("rev-list", "--count", "HEAD", cwd=self.vault), "1")

    def test_forge_deja_remplie_le_vault_en_est_le_clone(self):
        self.init()
        (self.vault / "daily").mkdir()
        (self.vault / "daily" / "2026-12-04.md").write_text("journal\n")
        self.git("add", "-A", cwd=self.vault)
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "contenu",
                 cwd=self.vault)
        self.git("push", "-q", str(self.forge), "HEAD:refs/heads/main", cwd=self.vault)
        head = self.git("rev-parse", "HEAD", cwd=self.vault)

        autre = self.root / "vault-retrouve"
        out = self.init(vault=autre)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=autre), head)
        self.assertEqual(self.git("rev-parse", "refs/remotes/origin/main", cwd=autre), head)
        self.assertEqual((autre / "daily" / "2026-12-04.md").read_text(), "journal\n")
        self.assertEqual(self.git("rev-parse", "refs/heads/main", cwd=self.forge), head)

    def test_dossier_non_vide_sans_git_jamais_touche(self):
        self.vault.mkdir()
        (self.vault / "note.md").write_text("a moi\n")
        out = self.init()
        self.assertEqual(out.returncode, 1)
        self.assertIn("Rien n'a été touché", out.stderr)
        self.assertEqual(sorted(p.name for p in self.vault.iterdir()), ["note.md"])
        self.assertEqual((self.vault / "note.md").read_text(), "a moi\n")

    def test_forge_injoignable_dossier_rendu_vide(self):
        out = self.init(forge=self.root / "absente.git")
        self.assertEqual(out.returncode, 1)
        self.assertIn("ne répond pas", out.stderr)
        self.assertEqual(list(self.vault.iterdir()), [])
        # La forge revenue, la relance passe.
        self.assertEqual(self.init().returncode, 0)

    def test_dossier_non_inscriptible(self):
        if os.geteuid() == 0:
            self.skipTest("root ecrit partout")
        self.vault.mkdir()
        self.vault.chmod(0o555)
        self.addCleanup(self.vault.chmod, 0o755)
        out = self.init()
        self.assertEqual(out.returncode, 1)
        self.assertIn("non inscriptible", out.stderr)
        self.assertIn("chown", out.stderr)

    def test_sans_arguments(self):
        out = self.run_script()
        self.assertEqual(out.returncode, 2)
        self.assertIn("usage", out.stderr)


if __name__ == "__main__":
    unittest.main()
