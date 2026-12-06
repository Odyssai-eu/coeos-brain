"""Tests de gateway/actu.py : flux RSS et Atom, reponse du modele, reglages, routes.

Aucune base ni reseau : la base et le modele sont remplaces.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

GATEWAY_DIR = Path(__file__).resolve().parent.parent
if str(GATEWAY_DIR) not in sys.path:
    sys.path.insert(0, str(GATEWAY_DIR))

import actu  # noqa: E402
import config  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

RSS = b"""<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
<channel><title>Le Journal</title>
<item><title>Premier &amp; titre</title><link>https://ex.fr/a</link>
<pubDate>Sat, 05 Dec 2026 10:00:00 +0100</pubDate>
<description>&lt;p&gt;Un &lt;b&gt;extrait&lt;/b&gt;&lt;/p&gt;</description></item>
<item><title>Sans lien</title></item>
<item><title>Second</title><guid>https://ex.fr/b</guid></item>
</channel></rss>"""

ATOM = b"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>Blog</title>
<entry><title>Entry one</title><link rel="alternate" href="https://blog.io/1"/>
<link rel="self" href="https://blog.io/1.atom"/>
<updated>2026-12-04T08:30:00Z</updated><summary>Short text</summary></entry>
</feed>"""


class FeedTests(unittest.TestCase):
    def test_rss(self):
        source, items = actu.parse_feed(RSS)
        self.assertEqual(source, "Le Journal")
        self.assertEqual([i["url"] for i in items], ["https://ex.fr/a", "https://ex.fr/b"])
        self.assertEqual(items[0]["title"], "Premier & titre")
        self.assertEqual(items[0]["excerpt"], "Un extrait")
        self.assertEqual(items[0]["published"], datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc))
        self.assertIsNone(items[1]["published"])

    def test_atom(self):
        source, items = actu.parse_feed(ATOM)
        self.assertEqual(source, "Blog")
        self.assertEqual(items[0]["url"], "https://blog.io/1")
        self.assertEqual(items[0]["excerpt"], "Short text")
        self.assertEqual(items[0]["published"].day, 4)

    def test_page_html_refusee(self):
        with self.assertRaises(ValueError):
            actu.parse_feed(b"<html><body>pas un flux</body></html>")
        with self.assertRaises(ValueError):
            actu.parse_feed(b"pas du xml")


class AnswerTests(unittest.TestCase):
    def test_titre_puis_resume(self):
        title, summary = actu.parse_answer("**Titre : Le vote**\n\nLe texte est adopté.\nIl entre en vigueur.")
        self.assertEqual(title, "Le vote")
        self.assertEqual(summary, "Le texte est adopté. Il entre en vigueur.")

    def test_reflexion_retiree_en_amont_et_resume_seul(self):
        self.assertEqual(actu.parse_answer("Un seul paragraphe."), (None, "Un seul paragraphe."))
        self.assertEqual(actu.parse_answer("   "), (None, None))

    def test_prefixe_resume_retire(self):
        self.assertEqual(actu.parse_answer("Titre\n\nRésumé : Les faits.")[1], "Les faits.")


class VerdictTests(unittest.TestCase):
    def test_ecarte_et_doublon(self):
        self.assertEqual(actu.verdict_of("ÉCARTÉ : levée de fonds sans contenu"), "écarté : levée de fonds sans contenu")
        self.assertEqual(actu.verdict_of("**ECARTE**: marketing"), "écarté : marketing")
        self.assertEqual(actu.verdict_of("\nDOUBLON : « Mistral publie Large 3 »"), "doublon : Mistral publie Large 3")
        self.assertIsNone(actu.verdict_of("Mistral publie Large 3\n\nLe modèle..."))

    def test_resume_ou_verdict(self):
        item = {"source": "S", "title": "T", "url": "https://ex.fr/a", "excerpt": "x"}
        with mock.patch.object(actu, "article_text", return_value="texte"), \
             mock.patch.object(actu.sessions, "ask_llm", return_value="DOUBLON : Autre titre") as ask:
            self.assertEqual(actu.summarize(item, {}, "IA", ["Autre titre"]), ("doublon : Autre titre", None, None))
        prompt = ask.call_args.args[0]
        self.assertIn("IA", prompt)
        self.assertIn("- Autre titre", prompt)
        with mock.patch.object(actu, "article_text", return_value="texte"), \
             mock.patch.object(actu.sessions, "ask_llm", return_value="Titre FR\n\nRésumé."):
            self.assertEqual(actu.summarize(item, {}), (None, "Titre FR", "Résumé."))


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)
        (self.root / "runtime").mkdir()
        patcher = mock.patch.object(config, "BRAIN_DIR", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.dir.cleanup)

    def write(self, data):
        (self.root / actu.SETTINGS_NAME).write_text(json.dumps(data), encoding="utf-8")

    def test_absent_eteint(self):
        self.assertEqual(actu.settings(), {"enabled": False, "feeds": [], "provider": "", "model": "",
                                           "interests": ""})

    def test_lu_et_nettoye(self):
        self.write({"enabled": True, "feeds": [" https://a/rss ", "", 3], "provider": "p", "model": "m"})
        self.assertEqual(actu.settings()["feeds"], ["https://a/rss"])
        self.assertTrue(actu.settings()["enabled"])

    def test_modele_regle_sinon_celui_de_la_box(self):
        settings = {"providers": [{"id": "p", "url": "http://x/v1/", "key": "none"}]}
        with mock.patch.object(config, "settings", lambda: settings), \
             mock.patch.object(config, "llm", lambda: {"url": "box", "model": "llm", "key": ""}):
            self.assertEqual(actu.target({"provider": "p", "model": "writer"}),
                             {"url": "http://x/v1", "model": "writer", "key": ""})
            self.assertEqual(actu.target({"provider": "", "model": ""})["model"], "llm")
            self.assertEqual(actu.target({"provider": "inconnu", "model": "w"})["model"], "llm")


class AddItemsTests(unittest.TestCase):
    def test_vieux_ecartes_futur_ramene_et_limite(self):
        now = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
        entries = [{"url": f"https://ex.fr/{i}", "title": str(i), "excerpt": "",
                    "published": now - timedelta(hours=i)} for i in range(30)]
        entries.append({"url": "https://ex.fr/vieux", "title": "v", "excerpt": "",
                        "published": now - timedelta(days=9)})
        entries.append({"url": "https://ex.fr/futur", "title": "f", "excerpt": "",
                        "published": now + timedelta(days=1)})
        conn = mock.MagicMock()
        conn.execute.return_value.rowcount = 1
        pool = mock.MagicMock()
        pool.connection.return_value.__enter__.return_value = conn
        with mock.patch.object(actu.db, "pool", return_value=pool):
            added = actu.add_items("https://ex.fr/rss", "Ex", entries, now)
        self.assertEqual(added, actu.PER_FEED)
        urls = [c.args[1][1] for c in conn.execute.call_args_list]
        self.assertNotIn("https://ex.fr/vieux", urls)
        self.assertIn("https://ex.fr/futur", urls)


class SlotTests(unittest.TestCase):
    def test_midi_et_minuit(self):
        tz = timezone(timedelta(hours=1))
        self.assertEqual(actu.slot(datetime(2026, 12, 7, 0, 5, tzinfo=tz)), datetime(2026, 12, 7, 0, 0, tzinfo=tz))
        self.assertEqual(actu.slot(datetime(2026, 12, 7, 11, 59, tzinfo=tz)).hour, 0)
        self.assertEqual(actu.slot(datetime(2026, 12, 7, 12, 0, tzinfo=tz)).hour, 12)
        self.assertEqual(actu.slot(datetime(2026, 12, 7, 23, 59, tzinfo=tz)).hour, 12)

    def test_seulement_les_dernieres_24_heures(self):
        now = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
        entries = [{"url": "https://ex.fr/hier-soir", "title": "a", "excerpt": "", "published": now - timedelta(hours=20)},
                   {"url": "https://ex.fr/avant-hier", "title": "b", "excerpt": "", "published": now - timedelta(hours=30)}]
        conn = mock.MagicMock()
        conn.execute.return_value.rowcount = 1
        pool = mock.MagicMock()
        pool.connection.return_value.__enter__.return_value = conn
        with mock.patch.object(actu.db, "pool", return_value=pool):
            self.assertEqual(actu.add_items("f", "s", entries, now), 1)


class RouteTests(unittest.TestCase):
    def client(self):
        app = FastAPI()
        app.include_router(actu.router)
        return TestClient(app)

    def row(self, **kw):
        base = {"id": uuid.uuid4(), "url": "https://ex.fr/a", "source": "Ex", "title": "Original",
                "title_fr": "Traduit", "excerpt": "extrait", "summary": "Résumé.", "attempts": 1,
                "published_at": datetime(2026, 12, 6, tzinfo=timezone.utc), "kept_doc": None}
        base.update(kw)
        return base

    def setUp(self):
        patcher = mock.patch.object(actu, "last_run", return_value=(None, {}))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_eteint_sans_article(self):
        with mock.patch.object(actu, "settings", return_value={"enabled": False, "feeds": ["f"],
                                                                "provider": "", "model": ""}):
            data = self.client().get("/actu").json()
        self.assertFalse(data["enabled"])
        self.assertEqual(data["items"], [])

    def test_liste(self):
        rows = [self.row(), self.row(summary=None, attempts=0, title_fr=None)]
        with mock.patch.object(actu, "settings", return_value={"enabled": True, "feeds": ["f"],
                                                                "provider": "", "model": ""}), \
             mock.patch.object(actu, "items", return_value=rows), \
             mock.patch.object(actu, "filtered", return_value=4):
            data = self.client().get("/actu").json()
        self.assertEqual(data["items"][0]["title"], "Traduit")
        self.assertEqual(data["items"][0]["excerpt"], "")
        self.assertTrue(data["items"][1]["waiting"])
        self.assertEqual(data["items"][1]["title"], "Original")
        self.assertEqual(data["filtered"], 4)

    def test_garder_depose_l_adresse(self):
        row = self.row()
        depose = mock.AsyncMock(return_value={"id": str(uuid.uuid4()), "status": "queued"})
        with mock.patch.object(actu, "get_item", return_value=row), \
             mock.patch.object(actu, "mark_kept") as marque, \
             mock.patch.object(actu.intake, "from_url", depose), \
             mock.patch.object(config, "get", lambda k, d="": d):
            r = self.client().post(f"/actu/{row['id']}/keep", headers={"host": "memory.local"})
        self.assertEqual(r.status_code, 200)
        depose.assert_awaited_once_with("https://ex.fr/a", "Traduit", config.DEFAULT_SPACE)
        marque.assert_called_once()

    def test_effacer(self):
        with mock.patch.object(actu, "dismiss", return_value=True) as efface, \
             mock.patch.object(config, "get", lambda k, d="": d):
            r = self.client().post("/actu/abc/dismiss", headers={"host": "memory.local"})
        self.assertEqual(r.status_code, 200)
        efface.assert_called_once_with("abc")
        with mock.patch.object(actu, "dismiss", return_value=False), \
             mock.patch.object(config, "get", lambda k, d="": d):
            self.assertEqual(self.client().post("/actu/abc/dismiss", headers={"host": "memory.local"}).status_code, 404)

    def test_garder_inconnu(self):
        with mock.patch.object(actu, "get_item", return_value=None), \
             mock.patch.object(config, "get", lambda k, d="": d):
            r = self.client().post("/actu/x/keep", headers={"host": "memory.local"})
        self.assertEqual(r.status_code, 404)

    def test_garder_depuis_un_site_etranger_refuse(self):
        with mock.patch.object(config, "get", lambda k, d="": d):
            r = self.client().post("/actu/x/keep", headers={"host": "evil.example.com"})
        self.assertEqual(r.status_code, 403)


if __name__ == "__main__":
    unittest.main()
