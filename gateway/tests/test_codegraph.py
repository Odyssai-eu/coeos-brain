"""Tests de gateway/codegraph.py : reglages, git sans reseau, construction, lecture du graphe.

Aucun reseau, aucun git, aucun graphify : _run est remplace, les graphes sont ecrits
a la main dans un dossier temporaire.
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

GATEWAY_DIR = Path(__file__).resolve().parent.parent
if str(GATEWAY_DIR) not in sys.path:
    sys.path.insert(0, str(GATEWAY_DIR))

import codegraph  # noqa: E402
import config  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

REPO = "Odyssai-eu/Coeos-superagent"
SHA_MAIN = "0123456789abcdef0123456789abcdef01234567"
SHA_INT = "fedcba9876543210fedcba9876543210fedcba98"
SHA_NEW = "1111111111111111111111111111111111111111"
SHA_BAD = "2222222222222222222222222222222222222222"

NODES = [
    {"id": "scripts_generate_presets", "label": "generate-presets.mjs", "file_type": "code",
     "source_file": "scripts/generate-presets.mjs", "source_location": "L1"},
    {"id": "scripts_generate_presets_preset", "label": "preset()", "file_type": "code",
     "source_file": "scripts/generate-presets.mjs", "source_location": "L123"},
    {"id": "scripts_generate_presets_render", "label": "render()", "file_type": "code",
     "source_file": "scripts/generate-presets.mjs", "source_location": "L40"},
    {"id": "gateway_memory_bridge", "label": "memory_bridge.py", "file_type": "code",
     "source_file": "gateway/memory_bridge.py", "source_location": "L1"},
    {"id": "gateway_memory_bridge_call", "label": "call()", "file_type": "code",
     "source_file": "gateway/memory_bridge.py", "source_location": "L9"},
    {"id": "tools_misc_orphan", "label": "orphan()", "file_type": "code",
     "source_file": "tools/misc.py", "source_location": "L3"},
]
LINKS = [
    {"source": "scripts_generate_presets", "target": "scripts_generate_presets_preset",
     "relation": "contains"},
    {"source": "scripts_generate_presets", "target": "scripts_generate_presets_render",
     "relation": "contains"},
    {"source": "scripts_generate_presets_preset", "target": "scripts_generate_presets_render",
     "relation": "calls", "confidence": "EXTRACTED",
     "source_file": "scripts/generate-presets.mjs", "source_location": "L123"},
    {"source": "gateway_memory_bridge", "target": "gateway_memory_bridge_call",
     "relation": "contains"},
    {"source": "scripts_generate_presets_preset", "target": "gateway_memory_bridge_call",
     "relation": "uses"},
]
GRAPH = {"nodes": NODES, "links": LINKS}


def _settings_file(brain: Path, data: dict) -> None:
    (brain / "runtime").mkdir(parents=True, exist_ok=True)
    (brain / codegraph.SETTINGS_NAME).write_text(json.dumps(data), encoding="utf-8")


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.brain = root / "brain"
        self.brain.mkdir()
        self.graphs = root / "graphs"
        for owner, name, value in ((config, "BRAIN_DIR", self.brain),
                                   (codegraph, "GRAPH_DIR", self.graphs)):
            patcher = mock.patch.object(owner, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        codegraph._FAILED.clear()
        codegraph._LAST_ERROR.clear()
        codegraph._CACHE.clear()

    def enable(self, repos=(REPO,), enabled=True):
        _settings_file(self.brain, {"enabled": enabled, "forge": "http://forge.test/",
                                    "token": "", "repos": list(repos)})


def _put_branch(repo: str, branch: str, commit: str, graph: dict = GRAPH,
                built_at: str = "2026-12-06T10:00:00+01:00") -> None:
    target = codegraph._branch_dir(repo, branch)
    target.mkdir(parents=True, exist_ok=True)
    (target / "graph.json").write_text(json.dumps(graph), encoding="utf-8")
    codegraph._write_json(target / "meta.json", {
        "branch": branch, "commit": commit, "built_at": built_at,
        "nodes": len(graph["nodes"]), "edges": len(graph["links"])})


def _put_repo(repo: str, default: str = "main", branch_errors: dict | None = None) -> None:
    codegraph._write_json(codegraph._repo_dir(repo) / "repo.json", {
        "default": default, "checked_at": "2026-12-06T10:00:00+01:00", "error": "",
        "branch_errors": branch_errors or {}})


class SettingsTests(Base):
    def test_missing_file_is_off(self):
        conf = codegraph.settings()
        self.assertEqual(conf, {"enabled": False, "forge": "", "token": "", "repos": []})
        self.assertFalse(codegraph.enabled())
        self.assertEqual(codegraph.instructions(), "")

    def test_repos_filtered_and_deduped(self):
        _settings_file(self.brain, {"enabled": True, "forge": "http://f", "repos": [
            "Odyssai-eu/Coeos", "odyssai-eu/coeos", "bad", "a/../b", "x/y/z",
            "./x", " Foo/bar ", 7, "Foo/Bar"]})
        self.assertEqual(codegraph.settings()["repos"], ["Odyssai-eu/Coeos", "Foo/bar"])

    def test_forge_trailing_slash_removed(self):
        _settings_file(self.brain, {"enabled": True, "forge": " http://forge.test/ ",
                                    "token": " tok ", "repos": [REPO]})
        conf = codegraph.settings()
        self.assertEqual(conf["forge"], "http://forge.test")
        self.assertEqual(conf["token"], "tok")

    def test_enabled_needs_repos_and_forge(self):
        _settings_file(self.brain, {"enabled": True, "forge": "http://f", "repos": []})
        self.assertFalse(codegraph.enabled())
        _settings_file(self.brain, {"enabled": True, "forge": "", "repos": [REPO]})
        self.assertFalse(codegraph.enabled())
        _settings_file(self.brain, {"enabled": "yes", "forge": "http://f", "repos": [REPO]})
        self.assertFalse(codegraph.enabled())
        self.enable()
        self.assertTrue(codegraph.enabled())
        self.assertIn("graph_explain", codegraph.instructions())


class HeadsTests(Base):
    def test_parses_ls_remote(self):
        out = ("ref: refs/heads/main\tHEAD\n"
               f"{SHA_MAIN}\tHEAD\n"
               f"{SHA_MAIN}\trefs/heads/main\n"
               f"{SHA_INT}\trefs/heads/feature/x-y\n")
        conf = {"forge": "http://f", "token": ""}
        with mock.patch.object(codegraph, "_run",
                               return_value=subprocess.CompletedProcess([], 0, out, "")):
            default, heads = codegraph._heads(REPO, conf)
        self.assertEqual(default, "main")
        self.assertEqual(heads, {"main": SHA_MAIN, "feature/x-y": SHA_INT})

    def test_failure_raises_without_token(self):
        token = "s3cr3t-tok"
        proc = subprocess.CompletedProcess([], 128, "",
                                           "fatal: Authentication failed\n"
                                           f"remote: token {token} rejected\n")
        with mock.patch.object(codegraph, "_run", return_value=proc):
            with self.assertRaises(codegraph.GraphError) as ctx:
                codegraph._heads(REPO, {"forge": "http://f", "token": token})
        message = str(ctx.exception)
        self.assertNotIn(token, message)
        self.assertIn("***", message)
        self.assertIn("dépôt illisible sur la forge", message)


class AuthTests(Base):
    def test_header_in_env_and_token_not_in_argv(self):
        token = "s3cr3t-tok"
        with mock.patch.object(codegraph, "_run",
                               return_value=subprocess.CompletedProcess([], 0, "", "")) as run:
            codegraph._heads(REPO, {"forge": "http://f", "token": token})
        cmd = run.call_args.args[0]
        env = run.call_args.kwargs["env"]
        self.assertFalse(any(token in part for part in cmd))
        expected = "Authorization: Basic " + base64.b64encode(f"token:{token}".encode()).decode()
        self.assertEqual(env["GIT_CONFIG_VALUE_0"], expected)
        self.assertEqual(env["GIT_CONFIG_KEY_0"], "http.extraHeader")
        self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")

    def test_no_header_without_token(self):
        env = codegraph._git_env("")
        self.assertNotEqual(env.get("GIT_CONFIG_KEY_0"), "http.extraHeader")


class SyncTests(Base):
    """sync_once avec _heads et _build remplaces : _build ecrit de vrais fichiers."""

    def setUp(self):
        super().setUp()
        self.heads: dict[str, tuple[str, dict]] = {}
        self.broken: set[str] = set()
        self.failing: set[str] = set()
        self.attempts: list[tuple[str, str, str]] = []
        for name, fake in (("_heads", self.fake_heads), ("_build", self.fake_build)):
            patcher = mock.patch.object(codegraph, name, side_effect=fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    def fake_heads(self, repo, conf):
        if repo in self.broken:
            raise codegraph.GraphError("dépôt illisible sur la forge : boom")
        return self.heads[repo]

    def fake_build(self, repo, branch, conf):
        sha = self.heads[repo][1][branch]
        self.attempts.append((repo, branch, sha))
        if sha in self.failing:
            raise codegraph.GraphError("clonage impossible : boom")
        meta = {"branch": branch, "commit": sha, "built_at": "2026-12-06T10:00:00+01:00",
                "nodes": len(NODES), "edges": len(LINKS)}
        target = codegraph._branch_dir(repo, branch)
        target.mkdir(parents=True, exist_ok=True)
        (target / "graph.json").write_text(json.dumps(GRAPH), encoding="utf-8")
        codegraph._write_json(target / "meta.json", meta)
        return meta

    def test_builds_only_when_commit_changes(self):
        self.enable()
        self.heads = {REPO: ("main", {"main": SHA_MAIN})}
        self.assertEqual(codegraph.sync_once()["built"], 1)
        self.assertEqual(codegraph.sync_once()["built"], 0)
        self.assertEqual(len(self.attempts), 1)
        self.heads[REPO] = ("main", {"main": SHA_NEW})
        self.assertEqual(codegraph.sync_once()["built"], 1)
        self.assertEqual(len(self.attempts), 2)

    def test_failed_build_not_retried_for_same_sha(self):
        self.enable()
        self.heads = {REPO: ("main", {"main": SHA_BAD})}
        self.failing = {SHA_BAD}
        counts = codegraph.sync_once()
        self.assertEqual(counts["errors"], 1)
        rec = codegraph._read_json(codegraph._repo_dir(REPO) / "repo.json")
        self.assertIn("boom", rec["branch_errors"]["main"])
        codegraph.sync_once()
        self.assertEqual(len(self.attempts), 1)
        self.heads[REPO] = ("main", {"main": SHA_NEW})
        self.assertEqual(codegraph.sync_once()["built"], 1)
        self.assertEqual(len(self.attempts), 2)
        rec = codegraph._read_json(codegraph._repo_dir(REPO) / "repo.json")
        self.assertEqual(rec["branch_errors"], {})

    def test_branch_deleted_on_forge_is_removed(self):
        self.enable()
        self.heads = {REPO: ("main", {"main": SHA_MAIN, "feat": SHA_INT})}
        codegraph.sync_once()
        feat = codegraph._branch_dir(REPO, "feat")
        self.assertTrue(feat.is_dir())
        self.heads[REPO] = ("main", {"main": SHA_MAIN})
        codegraph.sync_once()
        self.assertFalse(feat.exists())
        self.assertTrue(codegraph._branch_dir(REPO, "main").is_dir())

    def test_repo_removed_from_settings_is_removed(self):
        other = "Foo/Bar"
        self.enable(repos=(REPO, other))
        self.heads = {REPO: ("main", {"main": SHA_MAIN}), other: ("main", {"main": SHA_INT})}
        codegraph.sync_once()
        self.assertTrue(codegraph._repo_dir(other).is_dir())
        self.enable(repos=(REPO,))
        codegraph.sync_once()
        self.assertFalse(codegraph._repo_dir(other).exists())
        self.assertFalse((self.graphs / "Foo").exists())
        self.assertTrue(codegraph._repo_dir(REPO).is_dir())

    def test_ls_remote_failure_isolated_to_its_repo(self):
        other = "Foo/Bar"
        self.enable(repos=(REPO, other))
        self.broken = {REPO}
        self.heads = {other: ("main", {"main": SHA_INT})}
        counts = codegraph.sync_once()
        self.assertEqual(counts["errors"], 1)
        self.assertEqual(counts["built"], 1)
        rec = codegraph._read_json(codegraph._repo_dir(REPO) / "repo.json")
        self.assertIn("dépôt illisible sur la forge", rec["error"])
        self.assertTrue(codegraph._branch_dir(other, "main").is_dir())


class BuildTests(Base):
    def test_build_writes_graph_and_meta_and_cleans_tmp(self):
        seen: list[tuple[list, dict | None, str | None]] = []
        token = "tok-secret-value"

        def fake_run(cmd, *, cwd=None, env=None, timeout=120):
            seen.append((cmd, env, cwd))
            if cmd[:2] == ["git", "clone"]:
                Path(cmd[-1]).mkdir(parents=True)
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if "rev-parse" in cmd:
                return subprocess.CompletedProcess(cmd, 0, SHA_MAIN + "\n", "")
            if "graphify" in cmd:
                out = Path(cwd) / "graphify-out"
                out.mkdir(parents=True)
                (out / "graph.json").write_text(json.dumps(GRAPH), encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 0, "", "")
            raise AssertionError(cmd)

        conf = {"forge": "http://forge.test", "token": token, "enabled": True, "repos": [REPO]}
        extra = {"OPENROUTER_API_KEY": "sk-x", "GITHUB_TOKEN": "gh-y", "LANG": "fr_FR.UTF-8"}
        with mock.patch.object(codegraph, "_run", side_effect=fake_run), \
                mock.patch.dict(os.environ, extra):
            meta = codegraph._build(REPO, "main", conf)

        self.assertEqual(meta["commit"], SHA_MAIN)
        self.assertEqual(meta["nodes"], len(NODES))
        self.assertEqual(meta["edges"], len(LINKS))
        target = codegraph._branch_dir(REPO, "main")
        self.assertTrue((target / "graph.json").is_file())
        self.assertEqual(json.loads((target / "meta.json").read_text())["commit"], SHA_MAIN)
        tmp = self.graphs / ".tmp"
        self.assertTrue(not tmp.exists() or list(tmp.iterdir()) == [])
        for cmd, _env, _cwd in seen:
            self.assertFalse(any(token in part for part in cmd))
        graphify_env = next(env for cmd, env, _ in seen if "graphify" in cmd)
        self.assertEqual(set(graphify_env), {"PATH", "HOME", "LANG"})
        self.assertFalse(any("API_KEY" in k or "TOKEN" in k for k in graphify_env))

    def test_build_failure_is_graph_error_and_cleans_tmp(self):
        def fake_run(cmd, *, cwd=None, env=None, timeout=120):
            if cmd[:2] == ["git", "clone"]:
                Path(cmd[-1]).mkdir(parents=True)
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if "rev-parse" in cmd:
                return subprocess.CompletedProcess(cmd, 0, SHA_MAIN + "\n", "")
            return subprocess.CompletedProcess(cmd, 1, "", "graphify: erreur interne\n")

        conf = {"forge": "http://forge.test", "token": "", "enabled": True, "repos": [REPO]}
        with mock.patch.object(codegraph, "_run", side_effect=fake_run):
            with self.assertRaises(codegraph.GraphError) as ctx:
                codegraph._build(REPO, "main", conf)
        self.assertIn("graphify a échoué : graphify: erreur interne", str(ctx.exception))
        tmp = self.graphs / ".tmp"
        self.assertTrue(not tmp.exists() or list(tmp.iterdir()) == [])
        self.assertFalse(codegraph._branch_dir(REPO, "main").exists())

    def test_count_falls_back_to_edges_key(self):
        path = self.brain / "g.json"
        path.write_text(json.dumps({"nodes": [{"id": "a"}], "edges": [{}, {}]}), encoding="utf-8")
        self.assertEqual(codegraph._count(path), (1, 2))


class ReadTests(Base):
    def setUp(self):
        super().setUp()
        self.enable()
        _put_repo(REPO, default="main")
        _put_branch(REPO, "main", SHA_MAIN)
        _put_branch(REPO, "integration", SHA_INT, built_at="2026-12-07T08:30:00+01:00")

    def test_explain_header_and_symbol(self):
        text = codegraph.explain(REPO, "preset")
        self.assertEqual(text.splitlines()[0],
                         "Dépôt Odyssai-eu/Coeos-superagent, branche main, commit 0123456789 "
                         "(graphe construit le 2026-12-06 10:00).")
        self.assertIn("Nœud : preset()", text)
        self.assertIn("Emplacement : scripts/generate-presets.mjs:L123", text)
        self.assertIn("→ calls : render() (scripts/generate-presets.mjs:L40)", text)
        self.assertIn("→ uses : call() (gateway/memory_bridge.py:L9)", text)
        self.assertIn("← contains : generate-presets.mjs (scripts/generate-presets.mjs:L1)", text)

    def test_explain_with_parentheses_and_node_id(self):
        self.assertIn("Nœud : preset()", codegraph.explain(REPO, "preset()"))
        self.assertIn("Nœud : preset()", codegraph.explain(REPO, "scripts_generate_presets_preset"))

    def test_explain_file_with_dash_and_dot(self):
        text = codegraph.explain(REPO, "generate-presets.mjs")
        self.assertIn("Nœud : generate-presets.mjs", text)
        self.assertIn("Type : code", text)
        self.assertIn("Emplacement : scripts/generate-presets.mjs:L1", text)

    def test_explain_python_file(self):
        self.assertIn("Nœud : memory_bridge.py", codegraph.explain(REPO, "memory_bridge.py"))

    def test_explain_other_matches_section(self):
        text = codegraph.explain(REPO, "call")
        self.assertIn("Nœud : call()", text)

    def test_explain_no_match_is_normal_answer(self):
        text = codegraph.explain(REPO, "zzz-rien")
        self.assertIn("Aucun nœud ne correspond à « zzz-rien » dans ce graphe.", text)
        self.assertEqual(text.splitlines()[0].split(",")[0], "Dépôt Odyssai-eu/Coeos-superagent")

    def test_explain_unknown_repo_lists_known(self):
        with self.assertRaises(codegraph.GraphError) as ctx:
            codegraph.explain("Foo/Bar", "preset")
        self.assertEqual(str(ctx.exception),
                         "Dépôt inconnu : Foo/Bar. Dépôts suivis : Odyssai-eu/Coeos-superagent.")

    def test_explain_unknown_branch_lists_branches(self):
        with self.assertRaises(codegraph.GraphError) as ctx:
            codegraph.explain(REPO, "preset", "develop")
        self.assertEqual(str(ctx.exception),
                         "Branche inconnue pour Odyssai-eu/Coeos-superagent : develop. "
                         "Branches suivies : main, integration.")

    def test_default_branch_used_when_empty_and_branch_selectable(self):
        self.assertIn("branche main, commit 0123456789", codegraph.explain(REPO, "preset", ""))
        self.assertIn("branche integration, commit fedcba9876",
                      codegraph.explain(REPO, "preset", "integration"))

    def test_depot_matched_case_insensitively(self):
        text = codegraph.explain("odyssai-eu/coeos-superagent", "preset")
        self.assertIn("Nœud : preset()", text)

    def test_not_enabled_is_error(self):
        self.enable(enabled=False)
        with self.assertRaises(codegraph.GraphError) as ctx:
            codegraph.explain(REPO, "preset")
        self.assertIn("éteint", str(ctx.exception))

    def test_empty_name_is_error(self):
        with self.assertRaises(codegraph.GraphError):
            codegraph.explain(REPO, "  ")

    def test_repo_known_but_not_built(self):
        self.enable(repos=(REPO, "Foo/Bar"))
        with self.assertRaises(codegraph.GraphError) as ctx:
            codegraph.explain("Foo/Bar", "x")
        self.assertIn("Le graphe de Foo/Bar n'est pas encore construit", str(ctx.exception))

    def test_path_direct_link_direction(self):
        text = codegraph.path(REPO, "preset()", "render()")
        self.assertIn("Chemin le plus court (1 lien) :", text)
        self.assertIn("  —calls→", text)

    def test_path_two_hops_with_reversed_edge(self):
        text = codegraph.path(REPO, "render()", "call()")
        self.assertIn("(2 liens)", text)
        # render est la cible du lien preset -> render : on le lit à rebours.
        self.assertIn("  ←calls—", text)
        self.assertIn("  —uses→", text)
        lines = text.splitlines()
        self.assertLess(lines.index("  render() (scripts/generate-presets.mjs:L40)"),
                        lines.index("  preset() (scripts/generate-presets.mjs:L123)"))

    def test_path_no_path(self):
        text = codegraph.path(REPO, "orphan()", "preset()")
        self.assertIn("Aucun chemin entre orphan() et preset() dans ce graphe.", text)

    def test_path_same_node(self):
        text = codegraph.path(REPO, "preset()", "preset")
        self.assertIn("désignent le même nœud", text)

    def test_path_missing_name(self):
        text = codegraph.path(REPO, "preset()", "nope")
        self.assertIn("Aucun nœud ne correspond à « nope » dans ce graphe.", text)
        self.assertIn("Dépôt Odyssai-eu/Coeos-superagent, branche main", text.splitlines()[0])

    def test_cache_reloads_rewritten_graph_and_is_bounded(self):
        target = codegraph._branch_dir(REPO, "main") / "graph.json"
        graph = codegraph._load(target)
        self.assertEqual(len(graph["nodes"]), len(NODES))
        smaller = {"nodes": [NODES[0]], "links": []}
        target.write_text(json.dumps(smaller), encoding="utf-8")
        st = target.stat()
        os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
        self.assertEqual(len(codegraph._load(target)["nodes"]), 1)
        for i in range(8):
            other = self.brain / f"g{i}.json"
            other.write_text(json.dumps(GRAPH), encoding="utf-8")
            codegraph._load(other)
        self.assertLessEqual(len(codegraph._CACHE), codegraph.CACHE_MAX)


class StatusTests(Base):
    def test_shape_default_first_and_never_synced(self):
        self.enable(repos=(REPO, "Foo/Bar"))
        _put_repo(REPO, default="main", branch_errors={"feature/x": "boom"})
        _put_branch(REPO, "main", SHA_MAIN)
        _put_branch(REPO, "integration", SHA_INT)
        result = codegraph.status()
        self.assertTrue(result["enabled"])
        first, second = result["repos"]
        self.assertEqual(first["repo"], REPO)
        self.assertEqual(first["default"], "main")
        names = [b["branch"] for b in first["branches"]]
        self.assertEqual(names, ["main", "feature/x", "integration"])
        main = first["branches"][0]
        self.assertEqual(main["commit"], SHA_MAIN)
        self.assertEqual((main["nodes"], main["edges"]), (len(NODES), len(LINKS)))
        self.assertEqual(main["error"], "")
        self.assertEqual(first["branches"][1], {"branch": "feature/x", "commit": "",
                                                "built_at": "", "nodes": 0, "edges": 0,
                                                "error": "boom"})
        self.assertEqual(second, {"repo": "Foo/Bar", "default": "", "checked_at": "",
                                  "error": "", "branches": []})

    def test_status_route(self):
        self.enable()
        app = FastAPI()
        app.include_router(codegraph.router)
        response = TestClient(app).get("/graph/status")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["repos"][0]["repo"], REPO)


class ToolsTests(unittest.TestCase):
    def test_tool_definitions(self):
        self.assertEqual(tuple(t["name"] for t in codegraph.TOOLS), codegraph.TOOL_NAMES)
        for tool in codegraph.TOOLS:
            self.assertFalse(tool["inputSchema"]["additionalProperties"])
            self.assertIn("depot", tool["inputSchema"]["required"])


if __name__ == "__main__":
    unittest.main()
