import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class DockerfileTest(unittest.TestCase):
    def test_every_python_module_is_copied(self):
        lines = (ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines()
        copy_lines = [line.split() for line in lines
                      if line.strip().startswith("COPY") and line.split()[-1:] == ["/app/"]]
        self.assertTrue(copy_lines, "aucune ligne COPY vers /app/")
        copied = {name for tokens in copy_lines for name in tokens[1:-1]}
        py_files = sorted(p.name for p in ROOT.glob("*.py"))
        self.assertTrue(py_files)
        for name in py_files:
            with self.subTest(module=name):
                self.assertIn(name, copied)


if __name__ == "__main__":
    unittest.main()
