"""Tests de admin/update.py : aucun git, aucun docker, aucun reseau reels.

Lancer : cd admin && uv run --python 3.11 python -m unittest tests.test_update -v
"""
from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ADMIN_DIR = Path(__file__).resolve().parent.parent
if str(ADMIN_DIR) not in sys.path:
    sys.path.insert(0, str(ADMIN_DIR))
import update  # noqa: E402

PIPELINE = update.LIGHTRAG_URL + "/documents/pipeline_status"
LIGHTRAG_HEALTH = update.LIGHTRAG_URL + "/health"
GATEWAY_HEALTH = update.GATEWAY_URL + "/health"
ADMIN_PING = update.ADMIN_URL + "/api/ping"


# Doubles de test

class FakeClock:
    """Remplace time.monotonic et time.sleep : le sommeil avance l'horloge."""

    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class FakeRun:
    """Remplace update.run : enregistre les appels, rend la reponse du gestionnaire."""

    def __init__(self, handler=None):
        self.calls = []
        self.handler = handler or (lambda args, kwargs: "")

    def __call__(self, args, **kwargs):
        self.calls.append((list(args), kwargs))
        return self.handler(list(args), kwargs)

    def commands(self):
        return [args for args, _ in self.calls]


class FakeHttp:
    """Remplace update.http_json. Reponses par URL ; une valeur callable est appelee."""

    def __init__(self):
        self.calls = []
        self.answers = {
            PIPELINE: {"busy": False},
            GATEWAY_HEALTH: {"ok": True, "db": True,
                             "queue": {"queued": 0, "processing": 0}},
            ADMIN_PING: {"ok": True},
            LIGHTRAG_HEALTH: {"status": "healthy"},
        }

    def __call__(self, url, headers=None, timeout=10):
        self.calls.append((url, headers))
        answer = self.answers.get(url)
        if callable(answer):
            answer = answer()
        return answer


def sequence(*values):
    """Callable qui rend les valeurs une a une, puis garde la derniere."""
    items = list(values)

    def answer():
        return items.pop(0) if len(items) > 1 else items[0]
    return answer


def git_subcommands(run: FakeRun) -> list[str]:
    return [" ".join(args[5:]) for args, _ in run.calls if args[0] == "git"]


def compose_calls(run: FakeRun) -> list[tuple[list[str], dict]]:
    return [(args, kwargs) for args, kwargs in run.calls
            if args[:3] == ["docker", "compose", "-p"] and "up" in args]


class TmpCase(unittest.TestCase):
    """Dossier temporaire pour root, et run remplace par un FakeRun."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.run = FakeRun()
        self.patch(update, "run", self.run)

    def patch(self, obj, name, new):
        patcher = mock.patch.object(obj, name, new)
        patcher.start()
        self.addCleanup(patcher.stop)
        return new


class UpdateCase(TmpCase):
    """Ajoute l'horloge factice et http_json factice (etat sain par defaut)."""

    def setUp(self):
        super().setUp()
        self.clock = FakeClock()
        self.patch(update.time, "sleep", self.clock.sleep)
        self.patch(update.time, "monotonic", self.clock.monotonic)
        self.http = self.patch(update, "http_json", FakeHttp())


# Fonctions pures

class ParseVersionTests(unittest.TestCase):
    def test_valid_tags(self):
        self.assertEqual(update.parse_version("v1.2.3"), (1, 2, 3))
        self.assertEqual(update.parse_version("v0.0.0"), (0, 0, 0))
        self.assertEqual(update.parse_version("v10.20.30"), (10, 20, 30))

    def test_invalid_tags(self):
        for tag in ["1.2.3", "v1.2", "v1.2.3-rc1", "vx", "", "v1.2.3.4",
                    "v1.2.3\n", " v1.2.3", "V1.2.3"]:
            with self.subTest(tag=tag):
                self.assertIsNone(update.parse_version(tag))


class LatestTagTests(unittest.TestCase):
    def test_numeric_order(self):
        out = ("a\trefs/tags/v0.9.0\n"
               "b\trefs/tags/v0.10.0\n"
               "c\trefs/tags/v0.2.0\n")
        self.assertEqual(update.latest_tag(out), "v0.10.0")

    def test_invalid_tags_are_ignored(self):
        out = ("a\trefs/tags/v0.1.0\n"
               "b\trefs/tags/latest\n"
               "c\trefs/tags/v9.9\n"
               "d\trefs/tags/v9.9.9-rc1\n"
               "e\trefs/tags/v0.1.1\n")
        self.assertEqual(update.latest_tag(out), "v0.1.1")

    def test_empty_or_no_valid_tag(self):
        self.assertIsNone(update.latest_tag(""))
        self.assertIsNone(update.latest_tag("a\trefs/tags/foo\n"))

    def test_non_tag_refs_are_ignored(self):
        self.assertIsNone(update.latest_tag("a\trefs/heads/v9.9.9\n"))


class BaseTagTests(unittest.TestCase):
    def test_exact_tag(self):
        self.assertEqual(update.base_tag("v0.2.0"), "v0.2.0")

    def test_tag_with_distance(self):
        self.assertEqual(update.base_tag("v0.2.0-3-gabc1234"), "v0.2.0")

    def test_no_tag(self):
        self.assertIsNone(update.base_tag("abc1234"))

    def test_invalid_tag(self):
        self.assertIsNone(update.base_tag("foo-1-gabc"))


class IsNewerTests(unittest.TestCase):
    def test_newer_than_distant_describe(self):
        self.assertTrue(update.is_newer("v0.3.0", "v0.2.0-3-gabc1234"))

    def test_same_version_is_not_newer(self):
        self.assertFalse(update.is_newer("v0.2.0", "v0.2.0"))
        self.assertFalse(update.is_newer("v0.2.0", "v0.2.0-3-gabc1234"))

    def test_numeric_comparison(self):
        self.assertTrue(update.is_newer("v0.10.0", "v0.9.0"))

    def test_no_latest(self):
        self.assertFalse(update.is_newer(None, "v0.2.0"))

    def test_no_base_tag_means_newer_when_latest_valid(self):
        self.assertTrue(update.is_newer("v0.1.0", "abc1234"))

    def test_invalid_latest_with_no_base_tag(self):
        self.assertFalse(update.is_newer("bogus", "abc1234"))


# Etat et journal

class StatusTests(TmpCase):
    def test_read_absent_returns_empty(self):
        self.assertEqual(update.read_status(self.root), {})

    def test_write_then_read(self):
        result = update.write_status(self.root, state="idle", current="v1.0.0")
        self.assertEqual(result, {"state": "idle", "current": "v1.0.0"})
        self.assertEqual(update.read_status(self.root), result)

    def test_write_merges_fields(self):
        update.write_status(self.root, state="running", current="v1.0.0")
        result = update.write_status(self.root, state="done", latest="v1.1.0")
        self.assertEqual(result, {"state": "done", "current": "v1.0.0", "latest": "v1.1.0"})

    def test_from_key_is_stored(self):
        update.write_status(self.root, **{"from": "v1.0.0"})
        self.assertEqual(update.read_status(self.root)["from"], "v1.0.0")

    def test_broken_json_reads_as_empty_and_is_overwritten(self):
        (self.root / update.STATUS_NAME).write_text("{pas du json", encoding="utf-8")
        self.assertEqual(update.read_status(self.root), {})
        update.write_status(self.root, state="idle")
        self.assertEqual(update.read_status(self.root), {"state": "idle"})

    def test_non_object_json_reads_as_empty(self):
        (self.root / update.STATUS_NAME).write_text("[1, 2]", encoding="utf-8")
        self.assertEqual(update.read_status(self.root), {})

    def test_write_leaves_no_temporary_file(self):
        update.write_status(self.root, a=1)
        self.assertEqual([p.name for p in self.root.iterdir()], [update.STATUS_NAME])

    def test_failed_replace_leaves_no_temporary_file(self):
        with mock.patch.object(update.os, "replace", side_effect=OSError("disque plein")):
            with self.assertRaises(OSError):
                update.write_status(self.root, a=1)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_mode_is_0644(self):
        update.write_status(self.root, a=1)
        mode = stat.S_IMODE((self.root / update.STATUS_NAME).stat().st_mode)
        self.assertEqual(mode, 0o644)

    def test_owner_of_root_is_applied(self):
        owner = os.stat(self.root)
        with mock.patch.object(update.os, "chown") as chown:
            update.write_status(self.root, a=1)
        chown.assert_called_once_with(self.root / update.STATUS_NAME,
                                      owner.st_uid, owner.st_gid)

    def test_chown_failure_is_ignored(self):
        with mock.patch.object(update.os, "chown", side_effect=PermissionError("non")):
            result = update.write_status(self.root, a=1)
        self.assertEqual(result, {"a": 1})


class LogLineTests(TmpCase):
    def test_appends_dated_lines(self):
        update.log_line(self.root, "premiere")
        update.log_line(self.root, "seconde")
        lines = (self.root / update.LOG_NAME).read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)
        self.assertRegex(lines[0], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00 premiere$")
        self.assertTrue(lines[1].endswith(" seconde"))

    def test_never_raises(self):
        update.log_line(self.root / "absent", "texte")


# Commandes

class RunTests(unittest.TestCase):
    """Vraies commandes inoffensives (interpreteur Python courant)."""

    def test_success_returns_stdout(self):
        self.assertEqual(update.run([sys.executable, "-c", "print('bonjour')"]), "bonjour\n")

    def test_failure_uses_stderr(self):
        with self.assertRaises(update.UpdateError) as ctx:
            update.run([sys.executable, "-c",
                        "import sys; sys.stderr.write('boom'); sys.exit(3)"])
        self.assertEqual(str(ctx.exception), f"{sys.executable} : boom")

    def test_failure_falls_back_to_stdout_when_stderr_empty(self):
        with self.assertRaises(update.UpdateError) as ctx:
            update.run([sys.executable, "-c", "print('sortie'); import sys; sys.exit(2)"])
        self.assertEqual(str(ctx.exception), f"{sys.executable} : sortie")

    def test_failure_keeps_last_300_characters(self):
        code = "import sys; sys.stderr.write('x' * 500 + 'FIN'); sys.exit(1)"
        with self.assertRaises(update.UpdateError) as ctx:
            update.run([sys.executable, "-c", code])
        detail = str(ctx.exception)[len(sys.executable) + len(" : "):]
        self.assertEqual(detail, ("x" * 500 + "FIN")[-300:])

    def test_timeout(self):
        with self.assertRaises(update.UpdateError) as ctx:
            update.run([sys.executable, "-c", "import time; time.sleep(10)"], timeout=1)
        self.assertEqual(str(ctx.exception), f"{sys.executable} : delai depasse")

    def test_missing_tool(self):
        with self.assertRaises(update.UpdateError) as ctx:
            update.run(["coeos-outil-inexistant-42"])
        self.assertEqual(str(ctx.exception), "outil absent : coeos-outil-inexistant-42")


class GitEnvTests(TmpCase):
    def test_without_key(self):
        with mock.patch.dict(os.environ, {}):
            os.environ.pop("GIT_SSH_COMMAND", None)
            env = update.git_env(self.root)
        self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")
        self.assertNotIn("GIT_SSH_COMMAND", env)

    def test_with_key(self):
        (self.root / update.KEY_NAME).write_text("cle", encoding="utf-8")
        env = update.git_env(self.root)
        key = self.root / ".deploy-key"
        known_hosts = self.root / ".update-known-hosts"
        self.assertEqual(
            env["GIT_SSH_COMMAND"],
            f"ssh -i {key} -o IdentitiesOnly=yes -o BatchMode=yes "
            f"-o StrictHostKeyChecking=yes -o UserKnownHostsFile={known_hosts}")

    def test_copies_environment(self):
        with mock.patch.dict(os.environ, {"COEOS_TEST_VAR": "1"}):
            self.assertEqual(update.git_env(self.root)["COEOS_TEST_VAR"], "1")


class GitTests(TmpCase):
    def test_arguments_and_output(self):
        self.run.handler = lambda args, kwargs: "  v1.2.0\n"
        out = update.git(self.root, "describe", "--tags", "--always")
        self.assertEqual(out, "v1.2.0")
        args, kwargs = self.run.calls[0]
        self.assertEqual(args, ["git", "-c", "safe.directory=*", "-C", str(self.root),
                                "describe", "--tags", "--always"])
        self.assertEqual(kwargs["timeout"], 120)
        self.assertEqual(kwargs["env"]["GIT_TERMINAL_PROMPT"], "0")

    def test_custom_timeout(self):
        update.git(self.root, "ls-remote", timeout=60)
        self.assertEqual(self.run.calls[0][1]["timeout"], 60)


# Conteneur admin : check

def check_handler(describe, ls_remote="", fail_describe=None, fail_ls=None):
    def handler(args, kwargs):
        sub = " ".join(args[5:])
        if sub.startswith("describe"):
            if fail_describe:
                raise update.UpdateError(fail_describe)
            return describe
        if sub.startswith("ls-remote"):
            if fail_ls:
                raise update.UpdateError(fail_ls)
            return ls_remote
        raise AssertionError(f"commande inattendue : {args}")
    return handler


class CheckTests(UpdateCase):
    def make_clone(self):
        (self.root / ".git").mkdir()

    def test_not_a_git_clone(self):
        state = update.check(self.root)
        self.assertEqual(self.run.calls, [])
        self.assertFalse(state["configured"])
        self.assertFalse(state["available"])
        self.assertEqual(state["error"],
                         "mises à jour non configurées : le dossier n'est pas un clone git")

    def test_up_to_date(self):
        self.make_clone()
        self.run.handler = check_handler("v1.2.0\n", "sha\trefs/tags/v1.2.0\n")
        state = update.check(self.root)
        self.assertTrue(state["configured"])
        self.assertEqual(state["current"], "v1.2.0")
        self.assertEqual(state["latest"], "v1.2.0")
        self.assertFalse(state["available"])
        self.assertIsNone(state["error"])
        self.assertIn("checked_at", state)

    def test_update_available(self):
        self.make_clone()
        self.run.handler = check_handler("v1.2.0-3-gabc1234\n", "sha\trefs/tags/v1.3.0\n")
        state = update.check(self.root)
        self.assertEqual(state["latest"], "v1.3.0")
        self.assertTrue(state["available"])

    def test_network_error_keeps_previous_fields(self):
        update.write_status(self.root, configured=True, current="v1.1.0",
                            latest="v1.2.0", available=True)
        self.make_clone()
        self.run.handler = check_handler("v1.1.0", fail_ls="git : telechargement impossible")
        state = update.check(self.root)
        self.assertEqual(state["current"], "v1.1.0")
        self.assertEqual(state["latest"], "v1.2.0")
        self.assertTrue(state["available"])
        self.assertEqual(state["error"], "git : telechargement impossible")
        self.assertIn("checked_at", state)

    def test_describe_error_is_reported(self):
        self.make_clone()
        self.run.handler = check_handler("", fail_describe="git : pas de depot")
        state = update.check(self.root)
        self.assertEqual(state["error"], "git : pas de depot")
        self.assertNotIn("latest", state)

    def test_running_state_is_untouched(self):
        update.write_status(self.root, state="running", step="reconstruction des services")
        self.make_clone()
        state = update.check(self.root)
        self.assertEqual(self.run.calls, [])
        self.assertEqual(state, {"state": "running", "step": "reconstruction des services"})


# Conteneur admin : host_context

INSPECT = [{
    "Config": {"Image": "coeos-brain-admin:latest",
               "Labels": {"com.docker.compose.project": "coeos-brain"}},
    "Mounts": [{"Source": "/var/lib/docker/volumes/x", "Destination": "/data"},
               {"Source": "/Users/box/coeos-brain", "Destination": "/brain"}],
    "NetworkSettings": {"Networks": {"coeos-brain_default": {"IPAddress": "172.18.0.5"}}},
}]


class HostContextTests(TmpCase):
    def setUp(self):
        super().setUp()
        self.sock = self.root / "docker.sock"
        self.sock.write_text("", encoding="utf-8")
        self.run.handler = lambda args, kwargs: json.dumps(INSPECT)
        self.patch(update.socket, "gethostname", lambda: "abc123")

    def test_reads_context(self):
        ctx = update.host_context(brain_dir=self.root, sock=self.sock)
        self.assertEqual(ctx, {
            "image": "coeos-brain-admin:latest",
            "project": "coeos-brain",
            "host_dir": "/Users/box/coeos-brain",
            "network": "coeos-brain_default",
            "uid": os.stat(self.root).st_uid,
            "gid": os.stat(self.root).st_gid,
            "docker_gid": os.stat(self.sock).st_gid,
        })
        self.assertEqual(self.run.commands()[0], ["docker", "inspect", "abc123"])

    def test_missing_label_is_named(self):
        broken = copy.deepcopy(INSPECT)
        del broken[0]["Config"]["Labels"]
        self.run.handler = lambda args, kwargs: json.dumps(broken)
        with self.assertRaises(update.UpdateError) as ctx:
            update.host_context(brain_dir=self.root, sock=self.sock)
        self.assertEqual(str(ctx.exception), "contexte du conteneur illisible : project")

    def test_missing_brain_mount_is_named(self):
        broken = copy.deepcopy(INSPECT)
        broken[0]["Mounts"] = [{"Source": "/data", "Destination": "/data"}]
        self.run.handler = lambda args, kwargs: json.dumps(broken)
        with self.assertRaises(update.UpdateError) as ctx:
            update.host_context(brain_dir=self.root, sock=self.sock)
        self.assertEqual(str(ctx.exception), "contexte du conteneur illisible : host_dir")

    def test_missing_docker_socket_is_named(self):
        with self.assertRaises(update.UpdateError) as ctx:
            update.host_context(brain_dir=self.root, sock=self.root / "absent.sock")
        self.assertEqual(str(ctx.exception), "contexte du conteneur illisible : docker_gid")

    def test_unreadable_inspect_output(self):
        self.run.handler = lambda args, kwargs: "pas du json"
        with self.assertRaises(update.UpdateError) as ctx:
            update.host_context(brain_dir=self.root, sock=self.sock)
        self.assertEqual(str(ctx.exception), "contexte du conteneur illisible : docker inspect")


# Conteneur admin : start_apply

class StartApplyTests(UpdateCase):
    def setUp(self):
        super().setUp()
        self.ctx = {"image": "coeos-brain-admin:latest", "project": "coeos-brain",
                    "host_dir": "/Users/box/coeos-brain", "network": "coeos-brain_default",
                    "uid": 501, "gid": 20, "docker_gid": 999}
        self.patch(update, "host_context", lambda: dict(self.ctx))
        self.ps_output = ""
        self.rm_error = False
        self.run_error = None
        self.run.handler = self.docker_handler

    def docker_handler(self, args, kwargs):
        if args[:3] == ["docker", "ps", "-q"]:
            return self.ps_output
        if args[:3] == ["docker", "rm", "-f"]:
            if self.rm_error:
                raise update.UpdateError("docker : No such container")
            return ""
        if args[:2] == ["docker", "run"]:
            if self.run_error:
                raise update.UpdateError(self.run_error)
            return "newcontainer\n"
        raise AssertionError(f"commande inattendue : {args}")

    def test_invalid_tag(self):
        with self.assertRaises(update.UpdateError) as ctx:
            update.start_apply(self.root, "1.2.3")
        self.assertEqual(str(ctx.exception), "version invalide : 1.2.3")
        self.assertEqual(self.run.commands(), [])

    def test_already_running(self):
        self.ps_output = "abc123\n"
        with self.assertRaises(update.UpdateError) as ctx:
            update.start_apply(self.root, "v1.2.0")
        self.assertEqual(str(ctx.exception), "une mise à jour est déjà en cours")
        self.assertEqual([c[:2] for c in self.run.commands()], [["docker", "ps"]])

    def test_launch_arguments_and_state(self):
        update.write_status(self.root, current="v1.1.0")
        state = update.start_apply(self.root, "v1.2.0")
        self.assertEqual([c[:2] for c in self.run.commands()],
                         [["docker", "ps"], ["docker", "rm"], ["docker", "run"]])
        self.assertEqual(self.run.commands()[2], [
            "docker", "run", "-d", "--name", "brain-updater",
            "--user", "501:20",
            "--group-add", "999",
            "--network", "coeos-brain_default",
            "-e", "HOME=/tmp",
            "-v", "/var/run/docker.sock:/var/run/docker.sock",
            "-v", "/etc/passwd:/etc/passwd:ro",
            "-v", "/Users/box/coeos-brain:/Users/box/coeos-brain",
            "-w", "/Users/box/coeos-brain",
            "coeos-brain-admin:latest",
            "python", "/app/update.py", "apply",
            "--tag", "v1.2.0", "--project", "coeos-brain", "--root", "/Users/box/coeos-brain",
        ])
        self.assertEqual(state["state"], "running")
        self.assertEqual(state["from"], "v1.1.0")
        self.assertEqual(state["to"], "v1.2.0")
        self.assertEqual(state["step"], "démarrage")
        self.assertIn("started_at", state)
        self.assertIsNone(state["error"])

    def test_rm_failure_is_ignored(self):
        self.rm_error = True
        state = update.start_apply(self.root, "v1.2.0")
        self.assertEqual(state["state"], "running")
        self.assertIn(["docker", "run"], [c[:2] for c in self.run.commands()])

    def test_launch_failure_marks_failed(self):
        self.run_error = "docker : Cannot start container"
        with self.assertRaises(update.UpdateError) as ctx:
            update.start_apply(self.root, "v1.2.0")
        self.assertEqual(str(ctx.exception), "docker : Cannot start container")
        state = update.read_status(self.root)
        self.assertEqual(state["state"], "failed")
        self.assertEqual(state["error"], "docker : Cannot start container")
        self.assertIn("finished_at", state)


# Conteneur updater : apply

class ApplyTests(UpdateCase):
    def setUp(self):
        super().setUp()
        self.previous = "aaa111"
        self.rev_parse_error = False
        self.fetch_error = None
        self.compose_outcomes = []  # par appel : None = succes, texte ou exception = echec
        self.profiles = ""          # sortie de docker compose config --profiles
        self.services = "admin\ngateway\n"   # services dont un conteneur existe
        self.run.handler = self.handler

    def handler(self, args, kwargs):
        if args[0] == "git":
            sub = " ".join(args[5:])
            if sub == "rev-parse HEAD":
                if self.rev_parse_error:
                    raise update.UpdateError("git : pas de depot")
                return self.previous + "\n"
            if sub.startswith("fetch"):
                if self.fetch_error:
                    raise update.UpdateError(self.fetch_error)
                return ""
            if sub.startswith("checkout"):
                return ""
        if args[:2] == ["docker", "compose"] and args[-2:] == ["config", "--profiles"]:
            return self.profiles
        if args[:3] == ["docker", "ps", "-a"]:
            return self.services
        if args[:3] == ["docker", "compose", "-p"]:
            outcome = self.compose_outcomes.pop(0) if self.compose_outcomes else None
            if isinstance(outcome, BaseException):
                raise outcome
            if outcome is not None:
                raise update.UpdateError(outcome)
            return ""
        raise AssertionError(f"commande inattendue : {args}")

    def test_success(self):
        update.write_status(self.root, current="v1.1.0", latest="v1.2.0", available=True)
        self.assertEqual(update.apply(self.root, "v1.2.0", "coeos-brain"), 0)
        self.assertEqual(git_subcommands(self.run), [
            "rev-parse HEAD",
            "fetch --tags --force origin",
            "checkout --force --detach v1.2.0",
        ])
        self.assertEqual(compose_calls(self.run), [(
            ["docker", "compose", "-p", "coeos-brain", "up", "-d", "--build", "--remove-orphans"],
            {"cwd": self.root, "timeout": update.COMPOSE_TIMEOUT},
        )])
        state = update.read_status(self.root)
        self.assertEqual(state["state"], "done")
        self.assertEqual(state["step"], "terminé")
        self.assertEqual(state["current"], "v1.2.0")
        self.assertEqual(state["message"], "Version v1.2.0 installée.")
        self.assertIsNone(state["error"])
        self.assertFalse(state["available"])
        self.assertIn("finished_at", state)

    def test_success_keeps_available_when_a_newer_tag_exists(self):
        update.write_status(self.root, current="v1.1.0", latest="v1.3.0", available=True)
        update.apply(self.root, "v1.2.0", "coeos-brain")
        self.assertTrue(update.read_status(self.root)["available"])

    def test_busy_box_does_not_start(self):
        self.http.answers[PIPELINE] = {"busy": True}
        self.assertEqual(update.apply(self.root, "v1.2.0", "coeos-brain"), 1)
        self.assertEqual(self.run.commands(), [])
        state = update.read_status(self.root)
        self.assertEqual(state["state"], "failed")
        self.assertEqual(state["message"], "Mise à jour non commencée.")
        self.assertEqual(state["error"], "la box travaille encore : indexation en cours")

    def test_un_module_allume_est_reconstruit_avec_son_profil(self):
        # Allume = son conteneur existe. Le profil local-embedder ne porte pas le
        # nom d un service : il n est pas un module, la mise a jour l ignore.
        self.profiles = "cd\nlocal-embedder\n"
        self.services = "admin\ngateway\ncd\nembedder\n"
        self.assertEqual(update.apply(self.root, "v1.2.0", "coeos-brain"), 0)
        self.assertEqual([args for args, _ in compose_calls(self.run)], [
            ["docker", "compose", "-p", "coeos-brain", "--profile", "cd",
             "up", "-d", "--build", "--remove-orphans"]])

    def test_un_module_eteint_reste_eteint(self):
        self.profiles = "cd\n"
        self.assertEqual(update.apply(self.root, "v1.2.0", "coeos-brain"), 0)
        self.assertEqual([args for args, _ in compose_calls(self.run)], [
            ["docker", "compose", "-p", "coeos-brain", "up", "-d", "--build",
             "--remove-orphans"]])

    def test_compose_failure_rolls_back(self):
        update.write_status(self.root, current="v1.1.0")
        self.compose_outcomes = ["docker : build échoué", None]
        self.assertEqual(update.apply(self.root, "v1.2.0", "coeos-brain"), 1)
        self.assertEqual(git_subcommands(self.run), [
            "rev-parse HEAD",
            "fetch --tags --force origin",
            "checkout --force --detach v1.2.0",
            "checkout --force --detach aaa111",
        ])
        self.assertEqual(len(compose_calls(self.run)), 2)
        state = update.read_status(self.root)
        self.assertEqual(state["state"], "failed")
        self.assertEqual(state["error"], "docker : build échoué")
        self.assertEqual(state["message"], "La version précédente a été rétablie.")
        self.assertEqual(state["current"], "v1.1.0")

    def test_rollback_failure_asks_for_intervention(self):
        self.compose_outcomes = ["docker : build échoué", "docker : rétablissement échoué"]
        self.assertEqual(update.apply(self.root, "v1.2.0", "coeos-brain"), 1)
        state = update.read_status(self.root)
        self.assertEqual(state["error"], "docker : build échoué")
        self.assertEqual(state["message"],
                         "Le retour à la version précédente a échoué : "
                         "docker : rétablissement échoué. Intervention nécessaire.")

    def test_health_failure_rolls_back(self):
        self.http.answers[GATEWAY_HEALTH] = None
        self.http.answers[ADMIN_PING] = None
        self.http.answers[LIGHTRAG_HEALTH] = None
        self.assertEqual(update.apply(self.root, "v1.2.0", "coeos-brain"), 1)
        self.assertIn("checkout --force --detach aaa111", git_subcommands(self.run))
        self.assertEqual(len(compose_calls(self.run)), 2)
        state = update.read_status(self.root)
        self.assertEqual(state["error"], "services non rétablis : gateway, admin, lightrag")
        self.assertEqual(state["message"], "La version précédente a été rétablie.")

    def test_fetch_failure_rolls_back(self):
        self.fetch_error = "git : réseau indisponible"
        self.assertEqual(update.apply(self.root, "v1.2.0", "coeos-brain"), 1)
        self.assertEqual(git_subcommands(self.run), [
            "rev-parse HEAD",
            "fetch --tags --force origin",
            "checkout --force --detach aaa111",
        ])
        self.assertEqual(len(compose_calls(self.run)), 1)
        state = update.read_status(self.root)
        self.assertEqual(state["error"], "git : réseau indisponible")
        self.assertEqual(state["message"], "La version précédente a été rétablie.")

    def test_unknown_previous_commit_means_no_rollback(self):
        self.rev_parse_error = True
        self.assertEqual(update.apply(self.root, "v1.2.0", "coeos-brain"), 1)
        self.assertEqual(git_subcommands(self.run), ["rev-parse HEAD"])
        self.assertEqual(compose_calls(self.run), [])
        state = update.read_status(self.root)
        self.assertEqual(state["error"], "git : pas de depot")
        self.assertEqual(state["message"], "Mise à jour interrompue.")

    def test_unexpected_exception_never_escapes(self):
        self.compose_outcomes = [RuntimeError("bug"), None]
        self.assertEqual(update.apply(self.root, "v1.2.0", "coeos-brain"), 1)
        state = update.read_status(self.root)
        self.assertEqual(state["error"], "erreur inattendue : bug")
        self.assertEqual(state["message"], "La version précédente a été rétablie.")

    def test_log_records_steps(self):
        update.apply(self.root, "v1.2.0", "coeos-brain")
        log = (self.root / update.LOG_NAME).read_text(encoding="utf-8")
        self.assertIn("attente de la fin des traitements en cours", log)
        self.assertIn("reconstruction des services", log)
        self.assertIn("version v1.2.0 installée", log)


# Attente : wait_idle, busy_reason, wait_healthy

class WaitIdleTests(UpdateCase):
    def test_waits_until_free(self):
        self.http.answers[PIPELINE] = sequence({"busy": True}, {"busy": True}, {"busy": False})
        update.wait_idle(self.root, timeout=100, poll=10)
        self.assertEqual(self.clock.sleeps, [10, 10])

    def test_timeout(self):
        self.http.answers[PIPELINE] = {"busy": True}
        with self.assertRaises(update.UpdateError) as ctx:
            update.wait_idle(self.root, timeout=30, poll=10)
        self.assertEqual(str(ctx.exception), "la box travaille encore : indexation en cours")
        self.assertGreaterEqual(self.clock.now, 30)


class BusyReasonTests(UpdateCase):
    def test_lightrag_busy(self):
        self.http.answers[PIPELINE] = {"busy": True}
        self.assertEqual(update.busy_reason(self.root), "indexation en cours")

    def test_queue_not_empty(self):
        self.http.answers[GATEWAY_HEALTH] = {"ok": True, "db": True,
                                             "queue": {"queued": 2, "processing": 1}}
        self.assertEqual(update.busy_reason(self.root), "3 document(s) en cours de traitement")

    def test_idle(self):
        self.assertIsNone(update.busy_reason(self.root))

    def test_everything_unreachable_means_idle(self):
        for url in (PIPELINE, GATEWAY_HEALTH):
            self.http.answers[url] = None
        self.assertIsNone(update.busy_reason(self.root))

    def test_gateway_without_queue_means_idle(self):
        self.http.answers[GATEWAY_HEALTH] = {"ok": True}
        self.assertIsNone(update.busy_reason(self.root))

    def test_api_key_read_from_env(self):
        (self.root / ".env").write_text("AUTRE=1\nLIGHTRAG_API_KEY=secret-42\n", encoding="utf-8")
        update.busy_reason(self.root)
        pipeline_headers = [h for url, h in self.http.calls if url == PIPELINE][0]
        self.assertEqual(pipeline_headers, {"X-API-Key": "secret-42"})

    def test_no_api_key_header_when_empty(self):
        (self.root / ".env").write_text("LIGHTRAG_API_KEY=\n", encoding="utf-8")
        update.busy_reason(self.root)
        pipeline_headers = [h for url, h in self.http.calls if url == PIPELINE][0]
        self.assertEqual(pipeline_headers, {})


class WaitHealthyTests(UpdateCase):
    def test_healthy_returns_at_once(self):
        update.wait_healthy()
        self.assertEqual(self.clock.sleeps, [])

    def test_timeout_lists_services_down(self):
        self.http.answers[ADMIN_PING] = None
        self.http.answers[LIGHTRAG_HEALTH] = None
        with self.assertRaises(update.UpdateError) as ctx:
            update.wait_healthy(timeout=20, poll=5)
        self.assertEqual(str(ctx.exception), "services non rétablis : admin, lightrag")

    def test_gateway_needs_db(self):
        self.http.answers[GATEWAY_HEALTH] = {"ok": True, "db": False}
        with self.assertRaises(update.UpdateError) as ctx:
            update.wait_healthy(timeout=5, poll=5)
        self.assertEqual(str(ctx.exception), "services non rétablis : gateway")

    def test_recovers_after_some_rounds(self):
        self.http.answers[GATEWAY_HEALTH] = sequence(
            None, None, {"ok": True, "db": True})
        update.wait_healthy(timeout=600, poll=5)
        self.assertEqual(self.clock.sleeps, [5, 5])


# Ligne de commande

class MainTests(TmpCase):
    def test_check_prints_json(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = update.main(["check", "--root", str(self.root)])
        self.assertEqual(code, 0)
        data = json.loads(buf.getvalue())
        self.assertFalse(data["configured"])
        self.assertEqual(self.run.calls, [])

    def test_apply_returns_apply_code(self):
        with mock.patch.object(update, "apply", return_value=1) as apply:
            code = update.main(["apply", "--tag", "v1.2.0", "--project", "coeos-brain",
                                "--root", str(self.root)])
        self.assertEqual(code, 1)
        apply.assert_called_once_with(self.root, "v1.2.0", "coeos-brain")


if __name__ == "__main__":
    unittest.main()
