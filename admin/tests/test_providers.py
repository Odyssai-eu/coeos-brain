"""Tests de admin/providers.py : aucun reseau reel, aucun docker, aucun ssh.

Lancer : cd admin && uv run --python 3.11 python -m unittest tests.test_providers -v
"""
from __future__ import annotations

import copy
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

ADMIN_DIR = Path(__file__).resolve().parent.parent
if str(ADMIN_DIR) not in sys.path:
    sys.path.insert(0, str(ADMIN_DIR))
import providers  # noqa: E402

OR_KEY = "sk-or-v1-abcdefghijkl"
OR_URL = providers.OPENROUTER_URL
LOCAL_URL = "http://127.0.0.1:11434/v1"


# Donnees de test

def sample() -> dict:
    """Reglages valides : OpenRouter pour llm et ocr, un serveur local sans cle pour embedding."""
    return {
        "providers": [
            {"id": "openrouter", "name": "OpenRouter", "url": OR_URL, "key": OR_KEY},
            {"id": "local", "name": "Local", "url": LOCAL_URL, "key": ""},
        ],
        "roles": {
            "llm": {"provider": "openrouter", "model": "qwen/qwen3-30b-a3b-instruct-2507"},
            "embedding": {"provider": "local", "model": "bge-m3", "dim": 1024},
            "ocr": {"provider": "openrouter", "model": ""},
        },
    }


def incoming(providers_list, roles=None) -> dict:
    return {"providers": providers_list, "roles": roles if roles is not None else {}}


PROVIDER = {"id": "openrouter", "name": "OpenRouter", "url": OR_URL, "key": OR_KEY}


class TmpCase(unittest.TestCase):
    """Dossier temporaire pour root."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)


# Lecture et migration

class ReadEnvFileTests(TmpCase):
    def test_parses_pairs_and_skips_comments_and_blanks(self):
        path = self.root / ".env"
        path.write_text("# commentaire\n\nA=1\nB=deux\n", encoding="utf-8")
        self.assertEqual(providers.read_env_file(path), {"A": "1", "B": "deux"})

    def test_strips_spaces_around_key_and_value(self):
        path = self.root / ".env"
        path.write_text("  CLE  =   valeur  \n", encoding="utf-8")
        self.assertEqual(providers.read_env_file(path), {"CLE": "valeur"})

    def test_value_keeps_further_equals_signs(self):
        path = self.root / ".env"
        path.write_text("URL=http://h/?a=b\n", encoding="utf-8")
        self.assertEqual(providers.read_env_file(path), {"URL": "http://h/?a=b"})

    def test_missing_file_is_empty(self):
        self.assertEqual(providers.read_env_file(self.root / "absent.env"), {})


class MigrateTests(unittest.TestCase):
    def test_simple_case_uses_openrouter_everywhere(self):
        result = providers.migrate({
            "OPENROUTER_API_KEY": OR_KEY,
            "LLM_MODEL": "qwen/q",
            "EMBEDDING_MODEL": "baai/bge-m3",
            "EMBEDDING_DIM": "1024",
            "OCR_MODEL": "ocr/m",
        })
        self.assertEqual(result, {
            "providers": [{"id": "openrouter", "name": "OpenRouter",
                           "url": OR_URL, "key": OR_KEY}],
            "roles": {
                "llm": {"provider": "openrouter", "model": "qwen/q"},
                "embedding": {"provider": "openrouter", "model": "baai/bge-m3", "dim": 1024},
                "ocr": {"provider": "openrouter", "model": "ocr/m"},
            },
        })

    def test_other_embedding_host_adds_provider(self):
        result = providers.migrate({
            "OPENROUTER_API_KEY": OR_KEY,
            "EMBEDDING_BINDING_HOST": "http://10.0.0.5:11434/v1/",
            "EMBEDDING_MODEL": "nomic",
            "EMBEDDING_DIM": "768",
        })
        self.assertEqual(result["providers"][1], {
            "id": "embeddings", "name": "Embeddings",
            "url": "http://10.0.0.5:11434/v1", "key": OR_KEY})
        self.assertEqual(result["roles"]["embedding"],
                         {"provider": "embeddings", "model": "nomic", "dim": 768})

    def test_embedding_host_equal_to_openrouter_adds_nothing(self):
        result = providers.migrate({"EMBEDDING_BINDING_HOST": OR_URL + "/"})
        self.assertEqual(len(result["providers"]), 1)
        self.assertEqual(result["roles"]["embedding"]["provider"], "openrouter")

    def test_other_ocr_url_adds_provider_with_its_key(self):
        result = providers.migrate({
            "OPENROUTER_API_KEY": OR_KEY,
            "OCR_URL": "https://ocr.example.com/v1/",
            "OCR_API_KEY": "ocr-cle",
            "OCR_MODEL": "lecteur",
        })
        self.assertEqual(result["providers"][1], {
            "id": "ocr", "name": "OCR", "url": "https://ocr.example.com/v1", "key": "ocr-cle"})
        self.assertEqual(result["roles"]["ocr"], {"provider": "ocr", "model": "lecteur"})

    def test_other_ocr_url_without_key_reuses_openrouter_key(self):
        result = providers.migrate({"OPENROUTER_API_KEY": OR_KEY,
                                    "OCR_URL": "https://ocr.example.com/v1"})
        self.assertEqual(result["providers"][1]["key"], OR_KEY)

    def test_ocr_url_equal_to_openrouter_adds_nothing(self):
        result = providers.migrate({"OCR_URL": OR_URL})
        self.assertEqual(len(result["providers"]), 1)
        self.assertEqual(result["roles"]["ocr"]["provider"], "openrouter")

    def test_unreadable_dim_falls_back_to_1024(self):
        self.assertEqual(providers.migrate({"EMBEDDING_DIM": "abc"})
                         ["roles"]["embedding"]["dim"], 1024)

    def test_missing_dim_is_1024(self):
        self.assertEqual(providers.migrate({})["roles"]["embedding"]["dim"], 1024)

    def test_empty_env(self):
        self.assertEqual(providers.migrate({}), {
            "providers": [{"id": "openrouter", "name": "OpenRouter",
                           "url": OR_URL, "key": ""}],
            "roles": {
                "llm": {"provider": "openrouter", "model": ""},
                "embedding": {"provider": "openrouter", "model": "", "dim": 1024},
                "ocr": {"provider": "openrouter", "model": ""},
            },
        })


class LoadTests(TmpCase):
    def write_settings(self, data):
        (self.root / providers.SETTINGS_NAME).parent.mkdir(parents=True, exist_ok=True)
        (self.root / providers.SETTINGS_NAME).write_text(
            json.dumps(data), encoding="utf-8")

    def write_env(self, text):
        (self.root / ".env").write_text(text, encoding="utf-8")

    def test_present_file_wins_over_env(self):
        self.write_settings(sample())
        self.write_env("OPENROUTER_API_KEY=autre\n")
        self.assertEqual(providers.load(self.root), sample())

    def test_absent_file_migrates_and_writes_nothing(self):
        self.write_env(f"OPENROUTER_API_KEY={OR_KEY}\nLLM_MODEL=qwen/q\n")
        result = providers.load(self.root)
        self.assertEqual(result["providers"][0]["key"], OR_KEY)
        self.assertEqual(result["roles"]["llm"]["model"], "qwen/q")
        self.assertFalse((self.root / "runtime").exists())

    def test_broken_json_migrates(self):
        (self.root / providers.SETTINGS_NAME).parent.mkdir(parents=True)
        (self.root / providers.SETTINGS_NAME).write_text("{pas du json", encoding="utf-8")
        self.write_env("LLM_MODEL=depuis-env\n")
        self.assertEqual(providers.load(self.root)["roles"]["llm"]["model"], "depuis-env")

    def test_incomplete_json_migrates(self):
        self.write_settings({"providers": []})
        self.write_env("LLM_MODEL=depuis-env\n")
        self.assertEqual(providers.load(self.root)["roles"]["llm"]["model"], "depuis-env")


class EnsureTests(TmpCase):
    def test_writes_both_files(self):
        (self.root / ".env").write_text(f"OPENROUTER_API_KEY={OR_KEY}\n", encoding="utf-8")
        settings = providers.ensure(self.root)
        self.assertTrue((self.root / providers.SETTINGS_NAME).exists())
        self.assertTrue((self.root / providers.LIGHTRAG_ENV_NAME).exists())
        self.assertEqual(settings["providers"][0]["key"], OR_KEY)

    def test_does_not_rewrite_existing_files(self):
        settings_path = self.root / providers.SETTINGS_NAME
        env_path = self.root / providers.LIGHTRAG_ENV_NAME
        settings_path.parent.mkdir(parents=True)
        settings_path.write_text(json.dumps(sample()), encoding="utf-8")
        env_path.write_text("SENTINELLE\n", encoding="utf-8")
        providers.ensure(self.root)
        self.assertEqual(env_path.read_text(encoding="utf-8"), "SENTINELLE\n")
        self.assertEqual(json.loads(settings_path.read_text(encoding="utf-8")), sample())


# Affichage

class MaskTests(unittest.TestCase):
    def test_empty_key(self):
        self.assertEqual(providers.mask(""), "")

    def test_short_key_is_only_the_mask(self):
        self.assertEqual(providers.mask("abc"), providers.MASK)

    def test_twelve_characters_is_only_the_mask(self):
        self.assertEqual(providers.mask("x" * 12), providers.MASK)

    def test_thirteen_characters_shows_ends(self):
        self.assertEqual(providers.mask("x" * 9 + "y" * 4), "x" * 6 + providers.MASK + "y" * 4)

    def test_long_key_format(self):
        self.assertEqual(providers.mask(OR_KEY), "sk-or-" + providers.MASK + "ijkl")

    def test_mask_character_is_ellipsis(self):
        self.assertEqual(providers.MASK, "\u2026")


class PublicTests(unittest.TestCase):
    def test_keys_are_masked_and_flagged(self):
        result = providers.public(sample())
        self.assertEqual(result["providers"][0]["key"], providers.mask(OR_KEY))
        self.assertTrue(result["providers"][0]["has_key"])
        self.assertEqual(result["providers"][1]["key"], "")
        self.assertFalse(result["providers"][1]["has_key"])

    def test_roles_are_unchanged(self):
        self.assertEqual(providers.public(sample())["roles"], sample()["roles"])

    def test_input_is_left_intact(self):
        settings = sample()
        providers.public(settings)
        self.assertEqual(settings, sample())


# Fusion

class MergeTests(unittest.TestCase):
    def test_masked_key_is_kept(self):
        inc = incoming([
            {"id": "openrouter", "name": "OpenRouter", "url": OR_URL,
             "key": providers.mask(OR_KEY)},
            {"id": "local", "name": "Local", "url": LOCAL_URL},
        ])
        result = providers.merge(sample(), inc)
        self.assertEqual(result["providers"][0]["key"], OR_KEY)

    def test_absent_key_is_kept(self):
        inc = incoming([{"id": "openrouter", "name": "OpenRouter", "url": OR_URL},
                        {"id": "local", "name": "Local", "url": LOCAL_URL}])
        self.assertEqual(providers.merge(sample(), inc)["providers"][0]["key"], OR_KEY)

    def test_key_is_replaced(self):
        inc = incoming([{"id": "openrouter", "name": "OpenRouter", "url": OR_URL,
                         "key": "  sk-or-v1-nouvelle-cle-123  "},
                        {"id": "local", "name": "Local", "url": LOCAL_URL}])
        self.assertEqual(providers.merge(sample(), inc)["providers"][0]["key"],
                         "sk-or-v1-nouvelle-cle-123")

    def test_empty_key_clears(self):
        inc = incoming([{"id": "openrouter", "name": "OpenRouter", "url": OR_URL, "key": ""},
                        {"id": "local", "name": "Local", "url": LOCAL_URL}])
        self.assertEqual(providers.merge(sample(), inc)["providers"][0]["key"], "")

    def test_new_providers_get_unique_generated_ids(self):
        inc = incoming([
            {"id": "openrouter", "name": "OpenRouter", "url": OR_URL, "key": OR_KEY},
            {"id": "local", "name": "Local", "url": LOCAL_URL},
            {"name": "Local Box", "url": "https://box.example.com/v1/", "key": "k1"},
            {"name": "local box!", "url": "https://other.example.com", "key": "k2"},
            {"name": "!!!", "url": "https://autre.example.com"},
        ])
        result = providers.merge(sample(), inc)
        self.assertEqual([p["id"] for p in result["providers"]],
                         ["openrouter", "local", "local-box", "local-box-2", "fournisseur"])
        self.assertEqual(result["providers"][2]["url"], "https://box.example.com/v1")

    def test_generated_id_avoids_id_of_removed_provider(self):
        # 'openrouter' a disparu de la liste mais son id reste pris : le nouveau prend -2.
        inc = incoming([
            {"name": "OpenRouter", "url": OR_URL, "key": "k"},
            {"id": "local", "name": "Local", "url": LOCAL_URL},
        ], roles={"llm": {"provider": "OPENROUTER", "model": "m"}})
        result = providers.merge(sample(), inc)
        self.assertEqual(result["providers"][0]["id"], "openrouter-2")
        self.assertEqual(result["roles"]["llm"]["provider"], "openrouter-2")

    def test_role_can_designate_provider_by_name(self):
        inc = incoming([{"id": "openrouter", "name": "OpenRouter", "url": OR_URL},
                        {"id": "local", "name": "Local", "url": LOCAL_URL}],
                       roles={"llm": {"provider": "OPENROUTER", "model": "m"}})
        self.assertEqual(providers.merge(sample(), inc)["roles"]["llm"]["provider"], "openrouter")

    def test_removed_provider_still_used_is_refused(self):
        inc = incoming([{"id": "openrouter", "name": "OpenRouter", "url": OR_URL}])
        with self.assertRaises(providers.SettingsError) as ctx:
            providers.merge(sample(), inc)
        self.assertEqual(str(ctx.exception), "Fournisseur inconnu pour les embeddings.")

    def test_unknown_provider_for_role_is_refused(self):
        inc = incoming([{"id": "openrouter", "name": "OpenRouter", "url": OR_URL},
                        {"id": "local", "name": "Local", "url": LOCAL_URL}],
                       roles={"llm": {"provider": "fantome", "model": "m"}})
        with self.assertRaises(providers.SettingsError) as ctx:
            providers.merge(sample(), inc)
        self.assertEqual(str(ctx.exception), "Fournisseur inconnu pour l'extraction LightRAG.")

    def test_empty_name_is_refused(self):
        inc = incoming([{"name": "   ", "url": OR_URL}])
        with self.assertRaises(providers.SettingsError) as ctx:
            providers.merge(sample(), inc)
        self.assertEqual(str(ctx.exception), "Un fournisseur doit avoir un nom.")

    def test_name_longer_than_60_is_refused(self):
        inc = incoming([{"name": "x" * 61, "url": OR_URL}])
        with self.assertRaises(providers.SettingsError) as ctx:
            providers.merge(sample(), inc)
        self.assertEqual(str(ctx.exception), "Un fournisseur doit avoir un nom.")

    def test_name_of_60_characters_is_accepted(self):
        inc = incoming([{"id": "openrouter", "name": "x" * 60, "url": OR_URL},
                        {"id": "local", "name": "Local", "url": LOCAL_URL}])
        self.assertEqual(providers.merge(sample(), inc)["providers"][0]["name"], "x" * 60)

    def test_duplicate_names_are_refused(self):
        inc = incoming([{"id": "openrouter", "name": "OpenRouter", "url": OR_URL},
                        {"id": "local", "name": "OPENROUTER", "url": LOCAL_URL}])
        with self.assertRaises(providers.SettingsError) as ctx:
            providers.merge(sample(), inc)
        self.assertEqual(str(ctx.exception), "Deux fournisseurs portent le même nom : OPENROUTER.")

    def test_invalid_url_is_refused(self):
        for url in ["ftp://example.com", "https://", "exemple.com", "   "]:
            with self.subTest(url=url):
                inc = incoming([{"id": "local", "name": "Local", "url": url}])
                with self.assertRaises(providers.SettingsError) as ctx:
                    providers.merge(sample(), inc)
                self.assertEqual(str(ctx.exception),
                                 "Adresse invalide pour Local : "
                                 "elle doit commencer par http:// ou https://.")

    def test_control_character_in_key_is_refused(self):
        inc = incoming([{"id": "openrouter", "name": "OpenRouter", "url": OR_URL,
                         "key": "sk\x07-x"},
                        {"id": "local", "name": "Local", "url": LOCAL_URL}])
        with self.assertRaises(providers.SettingsError) as ctx:
            providers.merge(sample(), inc)
        self.assertEqual(str(ctx.exception),
                         "Caractère interdit dans les réglages de OpenRouter.")

    def test_control_character_in_url_is_refused(self):
        inc = incoming([{"id": "local", "name": "Local", "url": "https://exemple\x01.com"}])
        with self.assertRaises(providers.SettingsError) as ctx:
            providers.merge(sample(), inc)
        self.assertEqual(str(ctx.exception), "Caractère interdit dans les réglages de Local.")

    def test_control_character_in_name_is_refused(self):
        inc = incoming([{"name": "Bad\tName", "url": OR_URL}])
        with self.assertRaises(providers.SettingsError) as ctx:
            providers.merge(sample(), inc)
        self.assertEqual(str(ctx.exception),
                         "Caractère interdit dans les réglages de Bad\tName.")

    def test_llm_model_is_required(self):
        inc = incoming([{"id": "openrouter", "name": "OpenRouter", "url": OR_URL},
                        {"id": "local", "name": "Local", "url": LOCAL_URL}],
                       roles={"llm": {"provider": "openrouter", "model": "  "}})
        with self.assertRaises(providers.SettingsError) as ctx:
            providers.merge(sample(), inc)
        self.assertEqual(str(ctx.exception), "Le modèle est obligatoire pour l'extraction LightRAG.")

    def test_embedding_model_is_required(self):
        inc = incoming([{"id": "openrouter", "name": "OpenRouter", "url": OR_URL},
                        {"id": "local", "name": "Local", "url": LOCAL_URL}],
                       roles={"embedding": {"provider": "local", "model": "", "dim": 1024}})
        with self.assertRaises(providers.SettingsError) as ctx:
            providers.merge(sample(), inc)
        self.assertEqual(str(ctx.exception), "Le modèle est obligatoire pour les embeddings.")

    def test_ocr_model_may_be_empty(self):
        inc = incoming([{"id": "openrouter", "name": "OpenRouter", "url": OR_URL},
                        {"id": "local", "name": "Local", "url": LOCAL_URL}],
                       roles={"ocr": {"provider": "openrouter", "model": ""}})
        self.assertEqual(providers.merge(sample(), inc)["roles"]["ocr"],
                         {"provider": "openrouter", "model": ""})

    def test_model_with_space_is_refused(self):
        inc = incoming([{"id": "openrouter", "name": "OpenRouter", "url": OR_URL},
                        {"id": "local", "name": "Local", "url": LOCAL_URL}],
                       roles={"llm": {"provider": "openrouter", "model": "qwen 3"}})
        with self.assertRaises(providers.SettingsError) as ctx:
            providers.merge(sample(), inc)
        self.assertEqual(str(ctx.exception), "Nom de modèle invalide pour l'extraction LightRAG.")

    def test_model_with_control_character_is_refused(self):
        inc = incoming([{"id": "openrouter", "name": "OpenRouter", "url": OR_URL},
                        {"id": "local", "name": "Local", "url": LOCAL_URL}],
                       roles={"llm": {"provider": "openrouter", "model": "qwen\x01"}})
        with self.assertRaises(providers.SettingsError):
            providers.merge(sample(), inc)

    def test_model_length_limit_is_200(self):
        base = {"id": "openrouter", "name": "OpenRouter", "url": OR_URL}
        local = {"id": "local", "name": "Local", "url": LOCAL_URL}
        ok = incoming([base, local],
                      roles={"llm": {"provider": "openrouter", "model": "a" * 200}})
        self.assertEqual(providers.merge(sample(), ok)["roles"]["llm"]["model"], "a" * 200)
        too_long = incoming([base, local],
                            roles={"llm": {"provider": "openrouter", "model": "a" * 201}})
        with self.assertRaises(providers.SettingsError) as ctx:
            providers.merge(sample(), too_long)
        self.assertEqual(str(ctx.exception), "Nom de modèle invalide pour l'extraction LightRAG.")

    def test_invalid_dimensions_are_refused(self):
        for dim in [0, 65537, "abc", "", True, -3, None, 1.5]:
            with self.subTest(dim=dim):
                inc = incoming([{"id": "openrouter", "name": "OpenRouter", "url": OR_URL},
                                {"id": "local", "name": "Local", "url": LOCAL_URL}],
                               roles={"embedding": {"provider": "local", "model": "m",
                                                    "dim": dim}})
                with self.assertRaises(providers.SettingsError) as ctx:
                    providers.merge(sample(), inc)
                self.assertEqual(str(ctx.exception), "Dimension d'embedding invalide.")

    def test_dimension_given_as_string_is_converted(self):
        inc = incoming([{"id": "openrouter", "name": "OpenRouter", "url": OR_URL},
                        {"id": "local", "name": "Local", "url": LOCAL_URL}],
                       roles={"embedding": {"provider": "local", "model": "m", "dim": "768"}})
        self.assertEqual(providers.merge(sample(), inc)["roles"]["embedding"]["dim"], 768)

    def test_dimension_limits_are_inclusive(self):
        for dim in [1, 65536]:
            with self.subTest(dim=dim):
                inc = incoming([{"id": "openrouter", "name": "OpenRouter", "url": OR_URL},
                                {"id": "local", "name": "Local", "url": LOCAL_URL}],
                               roles={"embedding": {"provider": "local", "model": "m",
                                                    "dim": dim}})
                self.assertEqual(providers.merge(sample(), inc)["roles"]["embedding"]["dim"], dim)

    def test_absent_role_is_taken_from_current(self):
        inc = incoming([{"id": "openrouter", "name": "OpenRouter", "url": OR_URL},
                        {"id": "local", "name": "Local", "url": LOCAL_URL}],
                       roles={"llm": {"provider": "openrouter", "model": "nouveau"}})
        result = providers.merge(sample(), inc)
        self.assertEqual(result["roles"]["embedding"], sample()["roles"]["embedding"])
        self.assertEqual(result["roles"]["ocr"], sample()["roles"]["ocr"])
        self.assertEqual(result["roles"]["llm"]["model"], "nouveau")

    def test_empty_provider_list_is_refused(self):
        for inc in ({"providers": [], "roles": {}}, {"roles": {}}):
            with self.subTest(inc=inc):
                with self.assertRaises(providers.SettingsError) as ctx:
                    providers.merge(sample(), inc)
                self.assertEqual(str(ctx.exception), "Au moins un fournisseur est nécessaire.")

    def test_result_follows_incoming_order(self):
        inc = incoming([{"id": "local", "name": "Local", "url": LOCAL_URL},
                        {"id": "openrouter", "name": "OpenRouter", "url": OR_URL}])
        self.assertEqual([p["id"] for p in providers.merge(sample(), inc)["providers"]],
                         ["local", "openrouter"])

    def test_inputs_are_not_modified(self):
        current = sample()
        inc = incoming([{"id": "openrouter", "name": "OpenRouter", "url": OR_URL + "/",
                         "key": "nouvelle"},
                        {"id": "local", "name": "Local", "url": LOCAL_URL}],
                       roles={"llm": {"provider": "openrouter", "model": "m"}})
        current_before = copy.deepcopy(current)
        inc_before = copy.deepcopy(inc)
        providers.merge(current, inc)
        self.assertEqual(current, current_before)
        self.assertEqual(inc, inc_before)


# Fichier LightRAG

class LightragEnvTests(TmpCase):
    def test_exact_content(self):
        self.assertEqual(providers.lightrag_env(sample()), (
            "LLM_BINDING_HOST='https://openrouter.ai/api/v1'\n"
            "LLM_BINDING_API_KEY='sk-or-v1-abcdefghijkl'\n"
            "LLM_MODEL='qwen/qwen3-30b-a3b-instruct-2507'\n"
            "EMBEDDING_BINDING_HOST='http://127.0.0.1:11434/v1'\n"
            "EMBEDDING_BINDING_API_KEY='none'\n"
            "EMBEDDING_MODEL='bge-m3'\n"
            "EMBEDDING_DIM='1024'\n"))

    def test_empty_key_is_written_as_none(self):
        settings = sample()
        settings["providers"][0]["key"] = ""
        self.assertIn("LLM_BINDING_API_KEY='none'\n", providers.lightrag_env(settings))

    def test_apostrophe_is_escaped(self):
        settings = sample()
        settings["roles"]["llm"]["model"] = "it's"
        self.assertIn("LLM_MODEL='it'\\''s'\n", providers.lightrag_env(settings))

    def test_file_is_read_back_by_sh(self):
        settings = sample()
        settings["roles"]["llm"]["model"] = "it's/a $HOME \"model\""
        settings["providers"][0]["key"] = "k'ey $X"
        path = self.root / "lightrag.env"
        path.write_text(providers.lightrag_env(settings), encoding="utf-8")
        result = subprocess.run(
            ["sh", "-c", '. "$1"; printf "%s\\n%s" "$LLM_MODEL" "$LLM_BINDING_API_KEY"',
             "sh", str(path)],
            capture_output=True, text=True, check=True)
        model, key = result.stdout.split("\n")
        self.assertEqual(model, settings["roles"]["llm"]["model"])
        self.assertEqual(key, "k'ey $X")

    def test_unknown_llm_provider_is_refused(self):
        settings = sample()
        settings["roles"]["llm"]["provider"] = "fantome"
        with self.assertRaises(providers.SettingsError) as ctx:
            providers.lightrag_env(settings)
        self.assertEqual(str(ctx.exception), "Fournisseur inconnu pour l'extraction LightRAG.")

    def test_unknown_embedding_provider_is_refused(self):
        settings = sample()
        settings["roles"]["embedding"]["provider"] = "fantome"
        with self.assertRaises(providers.SettingsError) as ctx:
            providers.lightrag_env(settings)
        self.assertEqual(str(ctx.exception), "Fournisseur inconnu pour les embeddings.")


class ChangeTests(unittest.TestCase):
    def test_lightrag_unchanged(self):
        self.assertFalse(providers.lightrag_changed(sample(), sample()))

    def test_lightrag_changed_by_llm_key(self):
        new = sample()
        new["providers"][0]["key"] = "autre-cle-complete"
        self.assertTrue(providers.lightrag_changed(sample(), new))

    def test_lightrag_changed_when_old_is_broken(self):
        broken = sample()
        broken["roles"]["llm"]["provider"] = "fantome"
        self.assertTrue(providers.lightrag_changed(broken, sample()))

    def test_embedding_changed_by_model(self):
        new = sample()
        new["roles"]["embedding"]["model"] = "autre-modele"
        self.assertTrue(providers.embedding_changed(sample(), new))

    def test_embedding_changed_by_dim(self):
        new = sample()
        new["roles"]["embedding"]["dim"] = 768
        self.assertTrue(providers.embedding_changed(sample(), new))

    def test_embedding_changed_by_provider_url(self):
        new = sample()
        new["providers"][1]["url"] = "http://10.0.0.9:11434/v1"
        self.assertTrue(providers.embedding_changed(sample(), new))

    def test_embedding_not_changed_by_key_alone(self):
        new = sample()
        new["providers"][1]["key"] = "une-cle"
        self.assertFalse(providers.embedding_changed(sample(), new))

    def test_embedding_not_changed_by_provider_name_alone(self):
        new = sample()
        new["providers"][1]["name"] = "Autre nom"
        self.assertFalse(providers.embedding_changed(sample(), new))

    def test_embedding_not_changed_by_llm_model(self):
        new = sample()
        new["roles"]["llm"]["model"] = "autre"
        self.assertFalse(providers.embedding_changed(sample(), new))

    def test_embedding_changed_when_old_is_broken(self):
        broken = sample()
        broken["roles"]["embedding"]["provider"] = "fantome"
        self.assertTrue(providers.embedding_changed(broken, sample()))


class SaveTests(TmpCase):
    def test_writes_both_files(self):
        providers.save(self.root, sample())
        written = json.loads((self.root / providers.SETTINGS_NAME).read_text(encoding="utf-8"))
        self.assertEqual(written, sample())
        self.assertEqual((self.root / providers.LIGHTRAG_ENV_NAME).read_text(encoding="utf-8"),
                         providers.lightrag_env(sample()))

    def test_files_are_mode_0600(self):
        providers.save(self.root, sample())
        for name in (providers.SETTINGS_NAME, providers.LIGHTRAG_ENV_NAME):
            with self.subTest(name=name):
                mode = stat.S_IMODE(os.stat(self.root / name).st_mode)
                self.assertEqual(mode, 0o600)

    def test_no_temporary_file_is_left(self):
        providers.save(self.root, sample())
        self.assertEqual(sorted(p.name for p in (self.root / "runtime").iterdir()),
                         ["lightrag.env", "settings.json"])

    def test_failed_replace_leaves_no_temporary_file(self):
        with mock.patch.object(providers.os, "replace", side_effect=OSError("disque plein")):
            with self.assertRaises(OSError):
                providers.save(self.root, sample())
        self.assertEqual(list((self.root / "runtime").iterdir()), [])

    def test_nothing_is_written_when_lightrag_env_fails(self):
        settings = sample()
        settings["roles"]["llm"]["provider"] = "fantome"
        with self.assertRaises(providers.SettingsError):
            providers.save(self.root, settings)
        self.assertFalse((self.root / providers.SETTINGS_NAME).exists())
        self.assertFalse((self.root / providers.LIGHTRAG_ENV_NAME).exists())

    def test_owner_of_root_is_applied(self):
        owner = os.stat(self.root)
        with mock.patch.object(providers.os, "chown") as chown:
            providers.save(self.root, sample())
        chown.assert_any_call(self.root / providers.SETTINGS_NAME, owner.st_uid, owner.st_gid)
        chown.assert_any_call(self.root / providers.LIGHTRAG_ENV_NAME, owner.st_uid, owner.st_gid)

    def test_chown_failure_is_ignored(self):
        with mock.patch.object(providers.os, "chown", side_effect=PermissionError("non")):
            providers.save(self.root, sample())
        self.assertTrue((self.root / providers.LIGHTRAG_ENV_NAME).exists())


# Modeles

class ModelsUrlsTests(unittest.TestCase):
    def test_chat(self):
        self.assertEqual(providers.models_urls(OR_URL + "/", "chat"), [OR_URL + "/models"])

    def test_embedding_tries_embeddings_path_first(self):
        self.assertEqual(providers.models_urls(OR_URL, "embedding"),
                         [OR_URL + "/embeddings/models", OR_URL + "/models"])

    def test_unknown_kind_is_refused(self):
        with self.assertRaises(providers.SettingsError) as ctx:
            providers.models_urls(OR_URL, "image")
        self.assertEqual(str(ctx.exception), "Type de modèle inconnu.")


class ListModelsTests(unittest.TestCase):
    def test_sorted_without_case_and_deduplicated(self):
        def fetch(url, key):
            return {"data": [{"id": "Zeta"}, {"id": "alpha"}, {"id": "Beta"}, {"id": "alpha"}]}
        self.assertEqual(providers.list_models(PROVIDER, "chat", fetch=fetch),
                         ["alpha", "Beta", "Zeta"])

    def test_bare_list_response_is_accepted(self):
        self.assertEqual(providers.list_models(PROVIDER, "chat",
                                               fetch=lambda url, key: [{"id": "m1"}]),
                         ["m1"])

    def test_embedding_falls_back_to_models(self):
        calls = []

        def fetch(url, key):
            calls.append(url)
            if url.endswith("/embeddings/models"):
                raise OSError("404")
            return {"data": [{"id": "baai/bge-m3"}]}

        result = providers.list_models(PROVIDER, "embedding", fetch=fetch)
        self.assertEqual(calls, [OR_URL + "/embeddings/models", OR_URL + "/models"])
        self.assertEqual(result, ["baai/bge-m3"])

    def test_unusable_answer_falls_back_too(self):
        calls = []

        def fetch(url, key):
            calls.append(url)
            if url.endswith("/embeddings/models"):
                return {"data": []}
            return {"data": [{"id": "m"}]}

        self.assertEqual(providers.list_models(PROVIDER, "embedding", fetch=fetch), ["m"])
        self.assertEqual(len(calls), 2)

    def test_first_usable_answer_wins(self):
        calls = []

        def fetch(url, key):
            calls.append(url)
            return {"data": [{"id": "m"}]}

        providers.list_models(PROVIDER, "embedding", fetch=fetch)
        self.assertEqual(calls, [OR_URL + "/embeddings/models"])

    def test_key_is_passed_to_fetch(self):
        seen = []

        def fetch(url, key):
            seen.append(key)
            return [{"id": "m"}]

        providers.list_models(PROVIDER, "chat", fetch=fetch)
        self.assertEqual(seen, [OR_KEY])

    def test_all_failing_is_refused(self):
        def fetch(url, key):
            if url.endswith("/models"):
                return "texte, pas du JSON de modeles"
            raise OSError("refuse")

        with self.assertRaises(providers.SettingsError) as ctx:
            providers.list_models(PROVIDER, "embedding", fetch=fetch)
        self.assertEqual(str(ctx.exception), "Liste des modèles indisponible chez OpenRouter.")

    def test_unknown_kind_is_refused_without_fetch(self):
        fetch = mock.Mock()
        with self.assertRaises(providers.SettingsError) as ctx:
            providers.list_models(PROVIDER, "image", fetch=fetch)
        self.assertEqual(str(ctx.exception), "Type de modèle inconnu.")
        fetch.assert_not_called()


class HttpGetJsonTests(unittest.TestCase):
    class FakeResponse:
        def __init__(self, body: bytes):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return self.body

    def test_bearer_header_and_decoded_json(self):
        with mock.patch.object(urllib.request, "urlopen",
                               return_value=self.FakeResponse(b'{"data": []}')) as urlopen:
            result = providers.http_get_json("https://exemple.test/models", "sk-test", timeout=5)
        self.assertEqual(result, {"data": []})
        request = urlopen.call_args[0][0]
        self.assertEqual(request.get_header("Authorization"), "Bearer sk-test")
        self.assertEqual(urlopen.call_args[1]["timeout"], 5)

    def test_no_header_without_key(self):
        with mock.patch.object(urllib.request, "urlopen",
                               return_value=self.FakeResponse(b"[]")) as urlopen:
            providers.http_get_json("https://exemple.test/models")
        self.assertFalse(urlopen.call_args[0][0].has_header("Authorization"))

    def test_errors_propagate(self):
        with mock.patch.object(urllib.request, "urlopen", side_effect=OSError("hors ligne")):
            with self.assertRaises(OSError):
                providers.http_get_json("https://exemple.test/models")


if __name__ == "__main__":
    unittest.main()
