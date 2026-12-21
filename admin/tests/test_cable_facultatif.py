"""Le cable devient facultatif au demarrage (scripts/cable-facultatif.sh).

netplan et id sont remplaces par des doublures posees en tete du PATH : le
script ne touche a rien de la machine qui lance les tests.
"""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "cable-facultatif.sh"

# Doublure de netplan : repond a « get » depuis des fichiers, note « set » et
# « generate » dans appels.log.
FAUX_NETPLAN = """#!/usr/bin/env bash
echo "$*" >> "$FAUX/appels.log"
case "$1" in
  get)
    if [ "$2" = ethernets ]; then cat "$FAUX/ethernets"
    else cat "$FAUX/$2" 2>/dev/null || echo null; fi ;;
esac
"""


class CableFacultatifTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.faux = Path(self.tmp.name)
        self.pose("netplan", FAUX_NETPLAN)
        self.pose("id", "#!/usr/bin/env bash\necho ${FAUX_UID:-0}\n")
        self.env = {"PATH": f"{self.faux}:{os.environ['PATH']}", "FAUX": str(self.faux)}

    def pose(self, nom, texte):
        chemin = self.faux / nom
        chemin.write_text(texte)
        chemin.chmod(0o755)

    def lance(self, **env):
        return subprocess.run(["bash", str(SCRIPT)], env={**self.env, **env},
                              capture_output=True, text=True)

    def appels(self):
        log = self.faux / "appels.log"
        return log.read_text().splitlines() if log.exists() else []

    def test_chaque_carte_filaire_devient_facultative(self):
        (self.faux / "ethernets").write_text(
            "enp4s0f0:\n  dhcp4: true\neno1:\n  dhcp4: true\n")
        out = self.lance()
        self.assertEqual(out.returncode, 0, out.stderr)
        sets = [a for a in self.appels() if a.startswith("set ")]
        self.assertEqual(sets, [
            "set --origin-hint 60-coeos-cable-facultatif ethernets.enp4s0f0.optional=true",
            "set --origin-hint 60-coeos-cable-facultatif ethernets.eno1.optional=true"])
        self.assertEqual(self.appels()[-1], "generate")

    def test_rejouable_une_carte_deja_facultative_n_est_pas_reecrite(self):
        (self.faux / "ethernets").write_text("enp4s0f0:\n  optional: true\n  dhcp4: true\n")
        (self.faux / "ethernets.enp4s0f0.optional").write_text("true\n")
        out = self.lance()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("déjà facultatif", out.stdout)
        self.assertEqual([a for a in self.appels() if a.startswith("set ")], [])

    def test_sans_carte_filaire_rien_n_est_ecrit(self):
        (self.faux / "ethernets").write_text("null\n")
        out = self.lance()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.appels(), ["get ethernets"])

    def test_sans_sudo_le_script_refuse(self):
        out = self.lance(FAUX_UID="1000")
        self.assertEqual(out.returncode, 1)
        self.assertIn("sudo", out.stderr)
        self.assertEqual(self.appels(), [])


if __name__ == "__main__":
    unittest.main()
