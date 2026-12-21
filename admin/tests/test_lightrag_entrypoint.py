"""L index repart de zero quand son embedder change (lightrag/entrypoint.sh)."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ENTRYPOINT = Path(__file__).resolve().parents[2] / "lightrag" / "entrypoint.sh"


class EntrypointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name) / "data"
        self.data.mkdir()

    def run_entrypoint(self, model="baai/bge-m3", dim="1024", config_env=None, data=None):
        env = {"PATH": os.environ["PATH"],
               "WORKING_DIR": str(self.data if data is None else data),
               "CONFIG_ENV": str(config_env or Path(self.tmp.name) / "absent.env")}
        if model is not None:
            env["EMBEDDING_MODEL"] = model
            env["EMBEDDING_DIM"] = dim
        return subprocess.run(["sh", str(ENTRYPOINT), "echo", "lance"], env=env,
                              capture_output=True, text=True, check=True)

    def fill(self):
        (self.data / "vdb_chunks.json").write_text('{"embedding_dim": 1024}')
        (self.data / "kv_store_full_docs.json").write_text("{}")

    def names(self):
        return sorted(p.name for p in self.data.iterdir())

    def test_premier_demarrage_adopte_l_index_en_place(self):
        self.fill()
        out = self.run_entrypoint()
        self.assertEqual(out.stdout.strip(), "lance")
        self.assertEqual((self.data / ".embedder").read_text(), "baai/bge-m3|1024\n")
        self.assertEqual(self.names(),
                         [".embedder", "kv_store_full_docs.json", "vdb_chunks.json"])

    def test_meme_embedder_ne_touche_a_rien(self):
        self.fill()
        self.run_entrypoint()
        out = self.run_entrypoint()
        self.assertNotIn("remis a zero", out.stdout)
        self.assertTrue((self.data / "vdb_chunks.json").exists())

    def test_modele_change_l_index_repart_de_zero(self):
        self.fill()
        self.run_entrypoint()
        out = self.run_entrypoint(model="gemini-embedding-2", dim="3072")
        self.assertIn("index remis a zero : embedder baai/bge-m3|1024 -> gemini-embedding-2|3072",
                      out.stdout)
        self.assertEqual(out.stdout.strip().splitlines()[-1], "lance")
        self.assertEqual(self.names(), [".embedder", "index-precedent"])
        self.assertEqual((self.data / ".embedder").read_text(), "gemini-embedding-2|3072\n")
        kept = sorted(p.name for p in (self.data / "index-precedent").iterdir())
        self.assertEqual(kept, [".embedder", "kv_store_full_docs.json", "vdb_chunks.json"])

    def test_dimension_seule_change_l_index_repart_de_zero(self):
        self.fill()
        self.run_entrypoint()
        self.run_entrypoint(dim="768")
        self.assertEqual(self.names(), [".embedder", "index-precedent"])

    def test_un_seul_ancien_index_est_garde(self):
        self.fill()
        self.run_entrypoint()
        self.run_entrypoint(model="a", dim="8")
        (self.data / "vdb_chunks.json").write_text("deuxieme")
        self.run_entrypoint(model="b", dim="8")
        kept = self.data / "index-precedent"
        self.assertEqual(sorted(p.name for p in kept.iterdir()), [".embedder", "vdb_chunks.json"])
        self.assertEqual((kept / "vdb_chunks.json").read_text(), "deuxieme")
        self.assertEqual((kept / ".embedder").read_text(), "a|8\n")

    def test_reglages_de_l_admin_priment(self):
        self.fill()
        self.run_entrypoint()
        config = Path(self.tmp.name) / "lightrag.env"
        config.write_text("EMBEDDING_MODEL='gemini-embedding-2'\nEMBEDDING_DIM='3072'\n")
        self.run_entrypoint(config_env=config)
        self.assertEqual((self.data / ".embedder").read_text(), "gemini-embedding-2|3072\n")
        self.assertTrue((self.data / "index-precedent").is_dir())

    def test_sans_modele_ni_dossier_rien_ne_se_passe(self):
        self.fill()
        out = self.run_entrypoint(model=None)
        self.assertEqual(out.stdout.strip(), "lance")
        self.assertFalse((self.data / ".embedder").exists())
        out = self.run_entrypoint(data=Path(self.tmp.name) / "absent")
        self.assertEqual(out.stdout.strip(), "lance")


if __name__ == "__main__":
    unittest.main()
