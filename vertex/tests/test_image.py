import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class DockerfileTest(unittest.TestCase):
    def setUp(self):
        self.lines = (ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines()

    def test_every_python_module_is_copied(self):
        copy_lines = [line.split() for line in self.lines
                      if line.strip().startswith("COPY") and line.split()[-1:] == ["/app/"]]
        self.assertTrue(copy_lines, "aucune ligne COPY vers /app/")
        copied = {name for tokens in copy_lines for name in tokens[1:-1]}
        py_files = sorted(p.name for p in ROOT.glob("*.py"))
        self.assertTrue(py_files)
        for name in py_files:
            with self.subTest(module=name):
                self.assertIn(name, copied)

    def test_cryptography_pinned(self):
        text = "\n".join(self.lines)
        self.assertIn("cryptography==50.0.2", text)

    def test_only_port_8092_exposed(self):
        exposes = [line.strip() for line in self.lines if line.strip().startswith("EXPOSE")]
        self.assertEqual(exposes, ["EXPOSE 8092"])


if __name__ == "__main__":
    unittest.main()
