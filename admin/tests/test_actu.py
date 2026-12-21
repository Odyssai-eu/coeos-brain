"""Tests de admin/actu.py : reglages des actualites (runtime/actu.json)."""
from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ADMIN_DIR = Path(__file__).resolve().parent.parent
if str(ADMIN_DIR) not in sys.path:
    sys.path.insert(0, str(ADMIN_DIR))
import actu  # noqa: E402
import app as admin_app  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

SETTINGS = {"providers": [{"id": "coeos-local", "name": "CoeOS", "url": "http://x/v1", "key": "none"}]}


class MergeTests(unittest.TestCase):
    def test_texte_ligne_a_ligne_nettoye_et_dedouble(self):
        data = actu.merge({"enabled": True, "feeds": " https://a.fr/rss \n\nhttps://a.fr/rss\nhttp://b.io/feed"}, SETTINGS)
        self.assertEqual(data["feeds"], ["https://a.fr/rss", "http://b.io/feed"])
        self.assertTrue(data["enabled"])
        self.assertEqual((data["provider"], data["model"]), ("", ""))

    def test_adresse_invalide(self):
        for bad in ("ftp://a.fr/rss", "a.fr/rss", "https://a.fr/r ss"):
            with self.assertRaises(actu.ActuError):
                actu.merge({"feeds": [bad]}, SETTINGS)

    def test_allumer_sans_flux_refuse(self):
        with self.assertRaises(actu.ActuError):
            actu.merge({"enabled": True, "feeds": []}, SETTINGS)
        self.assertFalse(actu.merge({"enabled": False, "feeds": []}, SETTINGS)["enabled"])

    def test_modele(self):
        data = actu.merge({"feeds": [], "provider": "coeos-local", "model": "assistant-writer"}, SETTINGS)
        self.assertEqual(data["model"], "assistant-writer")
        with self.assertRaises(actu.ActuError):
            actu.merge({"feeds": [], "provider": "inconnu", "model": "m"}, SETTINGS)
        with self.assertRaises(actu.ActuError):
            actu.merge({"feeds": [], "provider": "coeos-local", "model": ""}, SETTINGS)
        with self.assertRaises(actu.ActuError):
            actu.merge({"feeds": [], "provider": "coeos-local", "model": "a b"}, SETTINGS)

    def test_centres_d_interet(self):
        self.assertEqual(actu.merge({"feeds": [], "interests": "  Modèles, MLX  "}, SETTINGS)["interests"], "Modèles, MLX")
        with self.assertRaises(actu.ActuError):
            actu.merge({"feeds": [], "interests": "x" * (actu.INTERESTS_MAX + 1)}, SETTINGS)

    def test_trop_de_flux(self):
        with self.assertRaises(actu.ActuError):
            actu.merge({"feeds": [f"https://a.fr/{i}" for i in range(actu.MAX_FEEDS + 1)]}, SETTINGS)


class FileTests(unittest.TestCase):
    def test_ecrit_puis_relu(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            self.assertEqual(actu.load(root), actu.DEFAULT)
            data = actu.merge({"enabled": True, "feeds": ["https://a.fr/rss"]}, SETTINGS)
            actu.save(root, data)
            self.assertEqual(actu.load(root), data)
            self.assertEqual(json.loads((root / actu.SETTINGS_NAME).read_text())["feeds"], ["https://a.fr/rss"])


def flux_de(table: dict):
    """Faux verificateur : rend le flux de la table, note les adresses demandees."""
    vues: list[str] = []

    def resolve(url: str) -> dict:
        vues.append(url)
        if url not in table:
            raise actu.ActuError(f"Aucun flux RSS ou Atom trouvé sur {url}.")
        return {"feed": table[url], "title": "Le Journal", "items": 3}
    resolve.vues = vues
    return resolve


class SiteOuFluxTests(unittest.TestCase):
    def test_adresse_nouvelle_remplacee_par_son_flux(self):
        resolve = flux_de({"https://a.fr": "https://a.fr/rss.xml"})
        data = actu.merge({"feeds": ["https://a.fr"]}, SETTINGS, known=[], resolve=resolve)
        self.assertEqual(data["feeds"], ["https://a.fr/rss.xml"])

    def test_adresse_connue_jamais_reverifiee(self):
        resolve = flux_de({"https://b.io": "https://b.io/feed"})
        data = actu.merge({"feeds": ["https://a.fr/rss", "https://b.io"]}, SETTINGS,
                          known=["https://a.fr/rss"], resolve=resolve)
        self.assertEqual(data["feeds"], ["https://a.fr/rss", "https://b.io/feed"])
        self.assertEqual(resolve.vues, ["https://b.io"])

    def test_site_dont_le_flux_est_deja_suivi(self):
        resolve = flux_de({"https://a.fr": "https://a.fr/rss"})
        data = actu.merge({"feeds": ["https://a.fr/rss", "https://a.fr"]}, SETTINGS,
                          known=["https://a.fr/rss"], resolve=resolve)
        self.assertEqual(data["feeds"], ["https://a.fr/rss"])

    def test_site_sans_flux_refuse_avec_le_message_de_la_box(self):
        with self.assertRaises(actu.ActuError) as ctx:
            actu.merge({"feeds": ["https://sans.fr"]}, SETTINGS, known=[], resolve=flux_de({}))
        self.assertIn("Aucun flux", str(ctx.exception))

    def test_flux_rendu_invalide_refuse(self):
        with self.assertRaises(actu.ActuError):
            actu.merge({"feeds": ["https://a.fr"]}, SETTINGS, known=[], resolve=flux_de({"https://a.fr": "pas une adresse"}))

    def test_trop_de_sources_sans_tout_verifier(self):
        table = {f"https://a.fr/{i}": f"https://a.fr/{i}/rss" for i in range(actu.MAX_FEEDS + 5)}
        resolve = flux_de(table)
        with self.assertRaises(actu.ActuError):
            actu.merge({"feeds": list(table)}, SETTINGS, known=[], resolve=resolve)
        self.assertEqual(len(resolve.vues), actu.MAX_FEEDS + 1)


class AjoutTests(unittest.TestCase):
    def setUp(self):
        self.dossier = tempfile.TemporaryDirectory()
        self.addCleanup(self.dossier.cleanup)
        self.root = Path(self.dossier.name)
        actu.save(self.root, {"enabled": True, "feeds": ["https://a.fr/rss"], "provider": "coeos-local",
                              "model": "assistant-writer", "interests": "Modèles"})

    def test_ajoute_sans_toucher_au_reste(self):
        r = actu.add_feed(self.root, " https://b.io ", SETTINGS, flux_de({"https://b.io": "https://b.io/feed"}))
        self.assertEqual(r, {"added": True, "feed": "https://b.io/feed", "title": "Le Journal", "feeds": 2})
        self.assertEqual(actu.load(self.root), {
            "enabled": True, "feeds": ["https://a.fr/rss", "https://b.io/feed"], "provider": "coeos-local",
            "model": "assistant-writer", "interests": "Modèles"})

    def test_deja_suivie_rien_n_est_ecrit(self):
        avant = (self.root / actu.SETTINGS_NAME).stat().st_mtime_ns
        r = actu.add_feed(self.root, "https://a.fr", SETTINGS, flux_de({"https://a.fr": "https://a.fr/rss"}))
        self.assertEqual((r["added"], r["feed"], r["feeds"]), (False, "https://a.fr/rss", 1))
        self.assertEqual((self.root / actu.SETTINGS_NAME).stat().st_mtime_ns, avant)

    def test_rubrique_eteinte_reste_eteinte(self):
        actu.save(self.root, dict(actu.DEFAULT))
        actu.add_feed(self.root, "https://b.io", SETTINGS, flux_de({"https://b.io": "https://b.io/feed"}))
        self.assertEqual((actu.load(self.root)["enabled"], actu.load(self.root)["feeds"]), (False, ["https://b.io/feed"]))

    def test_trente_au_plus(self):
        actu.save(self.root, {**actu.DEFAULT, "feeds": [f"https://a.fr/{i}" for i in range(actu.MAX_FEEDS)]})
        with self.assertRaises(actu.ActuError):
            actu.add_feed(self.root, "https://b.io", SETTINGS, flux_de({"https://b.io": "https://b.io/feed"}))
        self.assertEqual(len(actu.load(self.root)["feeds"]), actu.MAX_FEEDS)

    def test_site_sans_flux(self):
        with self.assertRaises(actu.ActuError):
            actu.add_feed(self.root, "https://sans.fr", SETTINGS, flux_de({}))
        self.assertEqual(actu.load(self.root)["feeds"], ["https://a.fr/rss"])

    def test_titre_absent_remplace_par_l_hote(self):
        r = actu.add_feed(self.root, "https://b.io", SETTINGS, lambda url: {"feed": "https://b.io/feed", "title": ""})
        self.assertEqual(r["title"], "b.io")


class Reponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class GatewayTests(unittest.TestCase):
    def test_demande_avec_le_jeton(self):
        vues = []

        def urlopen(request, timeout=None):
            vues.append((request.full_url, request.get_method(), request.get_header("X-admin-token"),
                         json.loads(request.data), timeout))
            return Reponse(json.dumps({"feed": "https://a.fr/rss", "title": "A", "items": 2}).encode())
        with mock.patch.object(actu.urllib.request, "urlopen", urlopen):
            self.assertEqual(actu.gateway_resolve("https://a.fr", "http://gateway:8000", "jeton")["feed"], "https://a.fr/rss")
        self.assertEqual(vues, [("http://gateway:8000/actu/resolve", "POST", "jeton", {"url": "https://a.fr"},
                                 actu.RESOLVE_TIMEOUT)])

    def erreur(self, code: int, corps: bytes):
        def urlopen(request, timeout=None):
            raise urllib.error.HTTPError(request.full_url, code, "x", {}, io.BytesIO(corps))
        return mock.patch.object(actu.urllib.request, "urlopen", urlopen)

    def test_refus_de_la_gateway_rendu_tel_quel(self):
        with self.erreur(400, json.dumps({"detail": "Aucun flux RSS ou Atom trouvé sur https://a.fr."}).encode()):
            with self.assertRaises(actu.ActuError) as ctx:
                actu.gateway_resolve("https://a.fr", "http://gateway:8000")
        self.assertIn("Aucun flux", str(ctx.exception))

    def test_gateway_ancienne_ou_en_panne(self):
        for code, corps in ((404, b'{"detail": "Not Found"}'), (500, b"boum"), (400, b"pas du json")):
            with self.erreur(code, corps):
                with self.assertRaises(actu.ActuError) as ctx:
                    actu.gateway_resolve("https://a.fr", "http://gateway:8000")
            self.assertEqual(str(ctx.exception), actu.INDISPONIBLE, code)

    def test_gateway_injoignable_ou_reponse_vide(self):
        def coupe(request, timeout=None):
            raise OSError("refuse")
        with mock.patch.object(actu.urllib.request, "urlopen", coupe):
            with self.assertRaises(actu.ActuError):
                actu.gateway_resolve("https://a.fr", "http://gateway:8000")
        with mock.patch.object(actu.urllib.request, "urlopen", lambda r, timeout=None: Reponse(b"{}")):
            with self.assertRaises(actu.ActuError):
                actu.gateway_resolve("https://a.fr", "http://gateway:8000")


class RoutesTests(unittest.TestCase):
    def setUp(self):
        self.dossier = tempfile.TemporaryDirectory()
        self.addCleanup(self.dossier.cleanup)
        self.root = Path(self.dossier.name)
        (self.root / "runtime").mkdir()
        self.resolve = flux_de({"https://b.io": "https://b.io/feed"})
        self.client = TestClient(admin_app.app)   # sans "with" : aucun veilleur lance
        for cible, valeur in (("BRAIN_DIR", self.root),
                              ("read_env", mock.Mock(return_value={"ADMIN_OPEN": "true"})),
                              ("_resolve_feed", self.resolve)):
            patcher = mock.patch.object(admin_app, cible, valeur)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_la_page_enregistre_un_site_la_box_garde_le_flux(self):
        r = self.client.post("/api/actu", json={"enabled": True, "feeds": "https://b.io\n", "interests": "x"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["actu"]["feeds"], ["https://b.io/feed"])
        # Deuxieme enregistrement : l adresse est connue, plus aucune verification.
        r = self.client.post("/api/actu", json={"enabled": True, "feeds": ["https://b.io/feed"]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.resolve.vues, ["https://b.io"])

    def test_la_page_site_sans_flux(self):
        r = self.client.post("/api/actu", json={"enabled": True, "feeds": ["https://sans.fr"]})
        self.assertEqual(r.status_code, 400)
        self.assertIn("Aucun flux", r.json()["detail"])
        self.assertEqual(actu.load(self.root)["feeds"], [])

    def test_ajout_par_la_gateway(self):
        r = self.client.post("/api/actu/feeds", json={"url": "https://b.io"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json(), {"added": True, "feed": "https://b.io/feed", "title": "Le Journal", "feeds": 1})
        r = self.client.post("/api/actu/feeds", json={"url": "https://b.io"})
        self.assertEqual((r.status_code, r.json()["added"]), (200, False))

    def test_ajout_refuse(self):
        for corps in ({}, {"url": ""}, {"url": 3}, ["https://b.io"]):
            self.assertEqual(self.client.post("/api/actu/feeds", json=corps).status_code, 400, corps)
        r = self.client.post("/api/actu/feeds", json={"url": "https://sans.fr"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("Aucun flux", r.json()["detail"])

class JetonTests(unittest.TestCase):
    def test_la_verification_passe_par_la_gateway_avec_le_jeton(self):
        with tempfile.TemporaryDirectory() as d:
            jeton = Path(d) / ".admin-token"
            jeton.write_text("jeton\n")
            with mock.patch.object(admin_app, "TOKEN_FILE", jeton), \
                    mock.patch.object(actu, "gateway_resolve", return_value={"feed": "https://b.io/feed"}) as appel:
                self.assertEqual(admin_app._resolve_feed("https://b.io"), {"feed": "https://b.io/feed"})
            appel.assert_called_once_with("https://b.io", admin_app.update.GATEWAY_URL, "jeton")

    def test_sans_jeton_la_demande_part_quand_meme(self):
        with mock.patch.object(admin_app, "TOKEN_FILE", Path("/nulle/part")), \
                mock.patch.object(actu, "gateway_resolve", return_value={"feed": "https://b.io/feed"}) as appel:
            admin_app._resolve_feed("https://b.io")
        appel.assert_called_once_with("https://b.io", admin_app.update.GATEWAY_URL, "")


if __name__ == "__main__":
    unittest.main()
