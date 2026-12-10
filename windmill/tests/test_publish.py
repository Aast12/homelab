"""The publish job against a recording stand-in for Windmill and the Kubernetes API.

    cd windmill && python -m unittest discover -s tests
"""

import contextlib
import importlib
import importlib.util
import inspect
import io
import json
import os
import pathlib
import runpy
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

PUBLISH = pathlib.Path(__file__).parents[2] / "k8s/apps/windmill/publish.py"
UPLOAD = PUBLISH.with_name("nubank_upload.py")
ID = "00000000-0000-4000-8000-0000000000aa"
ENV = {"SUPERADMIN_SECRET": "s", "SURE_API_KEY": "key",
       "NUBANK_DEBIT": json.dumps({"statement_ref": "1", "sure_account_id": ID}),
       "NUBANK_CREDIT": json.dumps({"statement_ref": "1", "sure_account_id": ID, "primary_holder": "h"}),
       "BRIQ": json.dumps({"sure_account_id": ID})}
EXISTING = ("workspaces/exists", "folders/exists/finance", "scripts/exists/p/f/banks/nubank",
            "variables/exists/f/banks/", "folders/exists/banks")
real_open = open


def read_file(name, *args, **kwargs):
    """The files only the job's pod has: the scripts and the service account token."""
    if str(name).startswith(("/script/", "/var/run/secrets")):
        return io.StringIO("file text")
    return real_open(name, *args, **kwargs)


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
    """An install that still has the f/banks leftovers; records every request as (method, path, body)."""

    def __init__(self):
        self.requests = []

    def answer(self, method, path):
        if path.startswith("https://kubernetes"):
            return (404, "{}") if method == "GET" else (201, "{}")
        if path == "/users/whoami":
            return 200, json.dumps({"email": "me@example.com"})
        if path.endswith("/users/list"):
            return 200, json.dumps([{"email": "me@example.com", "is_admin": True, "username": "me"}])
        if path == "/users/tokens/create":
            return 200, "new-token"
        if path == "/users/tokens/list":
            return 200, "[]"
        if "/scripts/get/" in path:
            return 404, ""
        if "exists" in path:
            return 200, "true" if any(e in path for e in EXISTING) else "false"
        return 200, "ok"

    def open(self, req, timeout=None):
        path = req.full_url.removeprefix("http://windmill-app:8000/api")
        self.requests.append((req.get_method(), path, json.loads(req.data) if req.data else None))
        status, text = self.answer(req.get_method(), path)
        if status >= 300:
            raise urllib.error.HTTPError(req.full_url, status, "", {}, io.BytesIO(text.encode()))
        return Reply(text)

    def run(self, **env):
        """The job's exit: None when it ends normally, else the message it exits with."""
        with patch.dict(os.environ, {**ENV, **env}, clear=True), \
                patch.object(urllib.request.OpenerDirector, "open", self.open), \
                patch("builtins.open", read_file), patch("ssl.create_default_context"), \
                contextlib.redirect_stdout(io.StringIO()):
            try:
                runpy.run_path(str(PUBLISH))
            except SystemExit as stop:
                return stop.code
        return None

    def deletes(self):
        return [(m, p) for m, p, _ in self.requests if m == "DELETE" or "/delete/" in p]

    def bodies(self, suffix):
        return [b for _, p, b in self.requests if p.endswith(suffix)]


class Publish(unittest.TestCase):
    def test_nubank_then_briq_are_published_and_the_old_folder_is_deleted_last(self):
        stack = Stack()
        self.assertIsNone(stack.run())
        self.assertEqual([b["path"] for b in stack.bodies("/scripts/create")], ["f/finance/nubank", "f/finance/briq"])
        self.assertEqual(stack.bodies("/users/tokens/create")[0]["scopes"], [
            "jobs:run:scripts:f/finance/nubank", "jobs:run:scripts:f/finance/briq"])
        w = "/w/homelab"
        self.assertEqual(stack.deletes(), [
            ("POST", f"{w}/scripts/delete/p/f/banks/nubank"),
            *[("DELETE", f"{w}/variables/delete/f/banks/{n}") for n in ("sure_api_key", "nubank_debit", "nubank_credit")],
            ("DELETE", f"{w}/folders/delete/banks")])
        first = next(i for i, (m, p, _) in enumerate(stack.requests) if (m, p) == stack.deletes()[0])
        self.assertTrue(all("banks" in p for _, p, _ in stack.requests[first - 1:]))
        self.assertEqual([b["path"] for b in stack.bodies("/variables/create")],
                         [f"f/finance/{n}" for n in ("sure_api_key", "nubank_debit", "nubank_credit", "briq")])

    def test_a_bad_briq_leaves_nubank_and_the_token_done_and_fails_the_job(self):
        for value in ("", "not json", "[]", "{}", '{"sure_account_id": ""}', '{"sure_account_id": 5}',
                      '{"sure_account_id": "not-a-uuid"}', json.dumps({"sure_account_id": ID + "0"})):
            with self.subTest(value=value):
                stack = Stack()
                self.assertIn("BRIQ must be a JSON object with sure_account_id", stack.run(BRIQ=value))
                self.assertEqual([b["path"] for b in stack.bodies("/scripts/create")], ["f/finance/nubank"])
                self.assertEqual(len(stack.bodies("/users/tokens/create")), 1)
                self.assertEqual(stack.deletes(), [])
                self.assertFalse([p for _, p, _ in stack.requests if "briq" in p])

    def test_a_bad_nubank_value_stops_the_job_before_any_request(self):
        good = {"statement_ref": "1", "sure_account_id": ID, "primary_holder": "h"}
        for name in ("NUBANK_DEBIT", "NUBANK_CREDIT"):
            for bad in ("", "[]", json.dumps({**good, "sure_account_id": "not-a-uuid"}),
                        json.dumps({**good, "sure_account_id": ID[:-1]}), json.dumps({**good, "statement_ref": " "})):
                with self.subTest(name=name, bad=bad):
                    stack = Stack()
                    self.assertIn(f"{name} must be a JSON object", stack.run(**{name: bad}))
                    self.assertEqual(stack.requests, [])


class Coupling(unittest.TestCase):
    def test_the_upload_service_runs_the_scripts_publish_creates_with_the_argument_each_takes(self):
        stack = Stack()
        stack.run()
        spec = importlib.util.spec_from_file_location("nubank_upload", UPLOAD)
        up = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(up)
        self.assertEqual(sorted(up.SCRIPTS.values()), sorted(b["path"] for b in stack.bodies("/scripts/create")))
        for argument, path in up.SCRIPTS.items():
            main = importlib.import_module(path.replace("/", ".")).main
            self.assertIn(argument, inspect.signature(main).parameters)
            self.assertIn("dry_run", inspect.signature(main).parameters)


if __name__ == "__main__":
    unittest.main()
