"""The publish job against a recording stand-in for Windmill and the Kubernetes API.

    cd windmill && python -m unittest discover -s tests
"""

import ast
import base64
import contextlib
import importlib.util
import inspect
import io
import json
import os
import pathlib
import re
import runpy
import tempfile
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

ROOT = pathlib.Path(__file__).parents[2]
PUBLISH = ROOT / "k8s/apps/windmill/publish.py"
SERVICE = ROOT / "k8s/apps/windmill/sure_upload.py"
FINANCE = ROOT / "windmill/f/finance"
SOURCES = {"UPLOAD_TOKEN": "upload-secret", "SURE_API_KEY": "key", "NUBANK_DEBIT": '{"statement_ref": "1"}',
           "NUBANK_CREDIT": '{"statement_ref": "2"}', "BRIQ": '{"sure_account_id": "x"}'}
ENTRY = "f/finance/sure_import"
LEFTOVERS = ("workspaces/exists", "folders/exists/finance", "scripts/exists/p/f/banks/nubank",
             "variables/exists/f/banks/", "folders/exists/banks", "scripts/exists/p/f/media/configure",
             "variables/exists/f/media/", "folders/exists/media")
real_open, real_listdir = open, os.listdir


class Reply:
    def __init__(self, text):
        self.status, self.text = 200, text

    def read(self):
        return self.text.encode()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class Stack:
    """An install that still has the f/banks and f/media leftovers; records every request as (method, path, body).

    `scripts` are the f/finance scripts Windmill already has, `tokens` its tokens as (label, prefix), and
    `kept_token` the token the Secret already holds, if any, and `published` how the modules already stand
    in Windmill: None (not there), "same" or "older"."""

    def __init__(self, sources=None, scripts=("f/finance/stale",), tokens=(), kept_token=None, published=None):
        self.requests, self.scripts, self.tokens, self.kept_token, self.published = [], scripts, tokens, kept_token, published
        self.dir = tempfile.TemporaryDirectory()
        for name, value in (sources or SOURCES).items():
            (pathlib.Path(self.dir.name) / name).write_text(value)

    def answer(self, method, path):
        if path.startswith("https://kubernetes"):
            if method != "GET":
                return 201, "{}"
            data = {"WINDMILL_TOKEN": base64.b64encode(self.kept_token.encode()).decode()} if self.kept_token else None
            return (200, json.dumps({"data": data})) if data else (404, "{}")
        if path == "/users/whoami":
            return 200, json.dumps({"email": "me@example.com"})
        if path.endswith("/users/list"):
            return 200, json.dumps([{"email": "me@example.com", "is_admin": True, "username": "me"}])
        if path == "/users/tokens/create":
            return 200, "new-token"
        if path == "/users/tokens/list":
            return 200, json.dumps([{"label": label, "token_prefix": prefix} for label, prefix in self.tokens])
        if path.startswith("/tokens/introspect"):
            return 200, json.dumps({"scopes": [f"jobs:run:scripts:{ENTRY}"], "workspace_id": "homelab", "workspace": {"is_admin": True}})
        if path.endswith("/scripts/list?path_start=f/finance/&include_without_main=true"):
            return 200, json.dumps([{"path": p} for p in self.scripts])
        if "/scripts/get/p/f/finance/" in path and self.published:
            code = modules()[path.rsplit("/", 1)[1]]
            doc = ast.get_docstring(ast.parse(code))
            return 200, json.dumps({"hash": "h1", "summary": doc.splitlines()[0].rstrip("."), "description": doc,
                                    "content": code if self.published == "same" else "old", "visible_to_runner_only": True})
        if "/scripts/get/" in path:
            return 404, ""
        if "exists" in path:
            return 200, "true" if any(e in path for e in LEFTOVERS) else "false"
        return 200, "ok"

    def open(self, req, timeout=None):
        path = req.full_url.removeprefix("http://windmill-app:8000/api")
        self.requests.append((req.get_method(), path, json.loads(req.data) if req.data else None))
        status, text = self.answer(req.get_method(), path)
        if status >= 300:
            raise urllib.error.HTTPError(req.full_url, status, "", {}, io.BytesIO(text.encode()))
        return Reply(text)

    def run(self):
        """The job's exit: None when it ends normally, else the message it exits with."""
        def where(name):
            name = str(name)
            if name.startswith("/sources"):
                return self.dir.name + name.removeprefix("/sources")
            return str(FINANCE) + name.removeprefix("/script") if name.startswith("/script") else name

        def read_file(name, *args, **kwargs):
            if str(name).startswith("/var/run/secrets"):
                return io.StringIO("file text")
            return real_open(where(name), *args, **kwargs)

        with patch.dict(os.environ, {"SUPERADMIN_SECRET": "s"}, clear=True), \
                patch.object(urllib.request.OpenerDirector, "open", self.open), \
                patch("builtins.open", read_file), patch("os.listdir", lambda name: real_listdir(where(name))), \
                patch("ssl.create_default_context"), contextlib.redirect_stdout(io.StringIO()):
            try:
                runpy.run_path(str(PUBLISH))
            except SystemExit as stop:
                return stop.code
            finally:
                self.dir.cleanup()
        return None

    def deletes(self):
        return [(m, p) for m, p, _ in self.requests if m == "DELETE" or "/delete/" in p]

    def bodies(self, suffix):
        return [b for _, p, b in self.requests if p.endswith(suffix)]


def modules():
    return {p.stem: p.read_text() for p in FINANCE.glob("*.py")}


def import_paths(code):
    """Every module path the code imports, with its relative level."""
    for node in ast.walk(ast.parse(code)):
        if isinstance(node, ast.ImportFrom):
            yield node.module or "", node.level
        elif isinstance(node, ast.Import):
            yield from ((a.name, 0) for a in node.names)


def imports(code):
    return {path.split(".")[2] for path, _ in import_paths(code) if path.startswith("f.finance.")}


class Scripts(unittest.TestCase):
    def test_every_module_of_the_folder_is_published_after_the_modules_it_imports(self):
        stack = Stack()
        self.assertIsNone(stack.run())
        order = [b["path"].removeprefix("f/finance/") for b in stack.bodies("/scripts/create")]
        self.assertEqual(sorted(order), sorted(modules()))
        for name, code in modules().items():
            for dependency in imports(code):
                self.assertLess(order.index(dependency), order.index(name), f"{dependency} before {name}")
        self.assertEqual(order[-1], "sure_import")

    def test_each_script_is_its_file_with_the_docstring_as_summary_and_description(self):
        stack = Stack()
        stack.run()
        created = {b["path"]: b for b in stack.bodies("/scripts/create")}
        for name, code in modules().items():
            body, doc = created[f"f/finance/{name}"], ast.get_docstring(ast.parse(code))
            self.assertEqual((body["content"], body["description"], body["summary"], body["language"], body["visible_to_runner_only"]),
                             (code, doc, doc.splitlines()[0].rstrip("."), "python3", True))

    def test_a_script_that_is_up_to_date_is_not_published_again_and_a_changed_one_is_a_new_version(self):
        same = Stack(published="same")
        same.run()
        self.assertEqual(same.bodies("/scripts/create"), [])
        older = Stack(published="older")
        older.run()
        self.assertEqual({b["parent_hash"] for b in older.bodies("/scripts/create")}, {"h1"})
        self.assertEqual(len(older.bodies("/scripts/create")), len(modules()))


class Variables(unittest.TestCase):
    def test_every_key_of_the_source_secrets_but_the_upload_token_becomes_a_secret_variable(self):
        stack = Stack()
        self.assertIsNone(stack.run())
        created = {b["path"]: b for b in stack.bodies("/variables/create")}
        self.assertEqual(sorted(created), [f"f/finance/{n}" for n in ("briq", "nubank_credit", "nubank_debit", "sure_api_key")])
        for key, value in SOURCES.items():
            if key != "UPLOAD_TOKEN":
                self.assertEqual((created[f"f/finance/{key.lower()}"]["value"], created[f"f/finance/{key.lower()}"]["is_secret"]), (value, True))
        self.assertNotIn("upload-secret", json.dumps(stack.requests))

    def test_a_new_key_needs_no_change_in_the_job(self):
        stack = Stack({**SOURCES, "ACME": "acme value"})
        self.assertIsNone(stack.run())
        self.assertIn(("f/finance/acme", "acme value"), [(b["path"], b["value"]) for b in stack.bodies("/variables/create")])

    def test_variables_that_exist_are_updated(self):
        stack = Stack()
        with patch.object(stack, "answer", lambda m, p: (200, "true") if "variables/exists/f/finance/" in p else Stack.answer(stack, m, p)):
            self.assertIsNone(stack.run())
        self.assertEqual(len(stack.bodies("/variables/create")), 0)
        self.assertEqual(sorted(p for _, p, _ in stack.requests if "/variables/update/" in p),
                         [f"/w/homelab/variables/update/f/finance/{n}" for n in ("briq", "nubank_credit", "nubank_debit", "sure_api_key")])

    def test_a_wrong_value_never_stops_the_job_because_each_source_checks_its_own_at_run_time(self):
        for bad in ("", "not json", "[]", "{}", '{"sure_account_id": 5}'):
            with self.subTest(bad=bad):
                stack = Stack({**SOURCES, "BRIQ": bad})
                self.assertIsNone(stack.run())
                self.assertEqual(len(stack.bodies("/scripts/create")), len(modules()))
                self.assertEqual(len(stack.bodies("/users/tokens/create")), 1)
                self.assertIn(("f/finance/briq", bad), [(b["path"], b["value"]) for b in stack.bodies("/variables/create")])
                self.assertEqual(stack.deletes()[-1], ("DELETE", "/w/homelab/folders/delete/media"))


class Token(unittest.TestCase):
    def test_the_token_can_only_run_the_entry_script_and_is_kept_in_its_secret(self):
        stack = Stack()
        stack.run()
        self.assertEqual(stack.bodies("/users/tokens/create"), [{
            "label": "sure-upload", "workspace_id": "homelab", "scopes": [f"jobs:run:scripts:{ENTRY}"], "admin": True}])
        _, path, body = next(r for r in stack.requests if r[0] == "POST" and r[1].startswith("https://kubernetes"))
        self.assertTrue(path.endswith("/namespaces/windmill/secrets"))
        self.assertEqual((body["metadata"]["name"], body["stringData"]), ("sure-upload-token", {"WINDMILL_TOKEN": "new-token"}))

    def test_a_token_that_still_works_is_kept_and_no_second_one_is_made(self):
        stack = Stack(kept_token="kept-token")
        stack.run()
        self.assertEqual(stack.bodies("/users/tokens/create"), [])
        self.assertEqual([r for r in stack.requests if r[0] in ("POST", "PATCH") and r[1].startswith("https://kubernetes")], [])

    def test_old_tokens_of_the_upload_service_are_deleted_and_the_current_one_and_others_are_kept(self):
        tokens = (("nubank-upload", "old-a"), ("sure-upload", "old-b"), ("sure-upload", "new-tok"), ("something-else", "other"))
        for kept in (None, "new-token"):
            with self.subTest(kept=kept):
                stack = Stack(tokens=tokens, kept_token=kept)
                stack.run()
                self.assertEqual([p for m, p in stack.deletes() if "/tokens/" in p],
                                 ["/users/tokens/delete/old-a", "/users/tokens/delete/old-b"])


class Cleanup(unittest.TestCase):
    def test_what_no_longer_belongs_is_deleted_last_and_what_is_published_is_kept(self):
        stack = Stack(scripts=("f/finance/briq", "f/finance/sure_import", "f/finance/old_importer", "f/finance/stale"))
        self.assertIsNone(stack.run())
        w = "/w/homelab"
        self.assertEqual(stack.deletes(), [
            ("POST", f"{w}/scripts/delete/p/f/finance/old_importer"), ("POST", f"{w}/scripts/delete/p/f/finance/stale"),
            ("POST", f"{w}/scripts/delete/p/f/banks/nubank"),
            *[("DELETE", f"{w}/variables/delete/f/banks/{n}") for n in ("sure_api_key", "nubank_debit", "nubank_credit")],
            ("DELETE", f"{w}/folders/delete/banks"),
            ("POST", f"{w}/scripts/delete/p/f/media/configure"),
            *[("DELETE", f"{w}/variables/delete/f/media/{n}") for n in ("settings", "jellyfin_api_key")],
            ("DELETE", f"{w}/folders/delete/media")])
        first = next(i for i, (m, p, _) in enumerate(stack.requests) if (m, p) == stack.deletes()[0])
        before = [p for _, p, _ in stack.requests[:first]]
        self.assertTrue(any(p.endswith("/scripts/create") for p in before) and any("tokens/create" in p for p in before))
        self.assertFalse([p for _, p, _ in stack.requests[first:] if p.endswith(("/scripts/create", "/variables/create", "tokens/create"))])

    def test_nothing_is_deleted_when_nothing_is_left_over(self):
        stack = Stack(scripts=tuple(f"f/finance/{n}" for n in modules()))
        with patch.object(stack, "answer", lambda m, p: (200, "false") if "exists" in p else Stack.answer(stack, m, p)):
            self.assertIsNone(stack.run())
        self.assertEqual(stack.deletes(), [])


class Coupling(unittest.TestCase):
    def test_the_upload_service_runs_the_script_the_token_is_scoped_to(self):
        spec = importlib.util.spec_from_file_location("service", SERVICE)
        service = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(service)
        self.assertEqual(service.SCRIPT, ENTRY)
        stack = Stack()
        stack.run()
        self.assertIn(ENTRY, [b["path"] for b in stack.bodies("/scripts/create")])
        self.assertEqual(stack.bodies("/users/tokens/create")[0]["scopes"], [f"jobs:run:scripts:{service.SCRIPT}"])

    def test_the_entry_takes_what_the_service_sends(self):
        from f.finance import sure_import
        self.assertEqual(list(inspect.signature(sure_import.main).parameters), ["file", "dry_run"])

    def test_every_import_of_a_finance_module_names_its_full_module_path(self):
        for name, code in modules().items():
            for path, level in import_paths(code):
                if level or path.split(".")[0] == "f":
                    with self.subTest(module=name, path=path):
                        self.assertEqual(level, 0)
                        self.assertRegex(path, r"^f\.finance\.\w+$")
                        self.assertIn(path.split(".")[2], modules())

    def test_only_the_entry_pins_a_library(self):
        for name, code in modules().items():
            self.assertEqual(code.startswith("# requirements:"), name == "sure_import", name)

    def test_every_module_ships_in_the_scripts_config_map(self):
        listed = (ROOT / "windmill/kustomization.yaml").read_text()
        for name in modules():
            self.assertIn(f"f/finance/{name}.py", listed)
        self.assertEqual(len(re.findall(r"f/finance/\w+\.py", listed)), len(modules()))

    def test_the_job_mounts_every_secret_infisical_syncs(self):
        folder = ROOT / "k8s/apps/windmill"
        synced = re.findall(r"targets:\n\s+- \{kind: Secret, name: ([\w-]+),", (folder / "infisical-secret.yaml").read_text())
        mounted = re.findall(r"- secret: \{ name: ([\w-]+) \}", (folder / "publish.yaml").read_text())
        self.assertEqual(sorted(synced), sorted(mounted))
        self.assertEqual(sorted(synced), ["briq-import", "nubank-import"])


if __name__ == "__main__":
    unittest.main()
