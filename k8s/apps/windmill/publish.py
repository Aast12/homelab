"""Makes Windmill ready for the Sure imports; safe to run again.

Creates the homelab workspace and the finance folder, copies every value of the mounted source Secrets but the
upload token into a secret variable of the folder, publishes every module of f/finance with the ones it imports
first, keeps the Secret holding a token that can only run the entry script f/finance/sure_import, and deletes
last what does not belong: finance scripts that are not published, and the f/banks script, variables and folder.
"""

import ast
import base64
import graphlib
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.request

API = "http://windmill-app:8000/api"
WORKSPACE = "homelab"
SOURCES = "/sources"
MODULES = "/script"
ENTRY = "f/finance/sure_import"
ENTRY_FILE = ENTRY.rsplit("/", 1)[1]
SCOPES = [f"jobs:run:scripts:{ENTRY}"]
SA = "/var/run/secrets/kubernetes.io/serviceaccount"
SECRETS = "https://kubernetes.default.svc/api/v1/namespaces/windmill/secrets"
TOKEN_SECRET = "sure-upload-token"
TOKEN_KEY = "WINDMILL_TOKEN"
TOKEN_LABEL = "sure-upload"
TOKEN_LABELS = ("nubank-upload", TOKEN_LABEL)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def http(url: str, method: str, body: dict | None, token: str, context: ssl.SSLContext | None = None) -> tuple[int, str]:
    req = urllib.request.Request(
        url, method=method, data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": "Bearer " + token,
                 "Content-Type": "application/merge-patch+json" if method == "PATCH" else "application/json"})
    try:
        with urllib.request.build_opener(NoRedirect, urllib.request.HTTPSHandler(context=context)).open(req, timeout=30) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def call(method: str, path: str, body: dict | None = None, token: str | None = None) -> tuple[int, str]:
    return http(API + path, method, body, token or os.environ["SUPERADMIN_SECRET"])


def must(method: str, path: str, body: dict | None = None) -> str:
    status, text = call(method, path, body)
    if status >= 300:
        sys.exit(f"{method} {path}: HTTP {status} {text[:200]}")
    return text


def kube(method: str, path: str, body: dict | None = None) -> tuple[int, str]:
    return http(SECRETS + path, method, body, open(f"{SA}/token").read(), ssl.create_default_context(cafile=f"{SA}/ca.crt"))


def can_run_script(token: str) -> bool:
    status, text = call("GET", f"/tokens/introspect?workspace={WORKSPACE}", token=token)
    info = json.loads(text) if status == 200 else {}
    return (info.get("scopes"), info.get("workspace_id"), info.get("workspace", {}).get("is_admin")) == (SCOPES, WORKSPACE, True)


def set_variable(name: str, value: str) -> None:
    if must("GET", f"{w}/variables/exists/f/finance/{name}") == "true":
        must("POST", f"{w}/variables/update/f/finance/{name}", {"value": value, "is_secret": True})
    else:
        must("POST", f"{w}/variables/create",
             {"path": f"f/finance/{name}", "value": value, "is_secret": True,
              "description": "From a source Secret; k8s/lab.sh apply windmill refreshes it"})
    print(f"f/finance/{name} set")


def imports(code: str) -> list[str]:
    """The f/finance modules a module imports, each by its full module path."""
    names = []
    for node in ast.walk(ast.parse(code)):
        if isinstance(node, ast.ImportFrom):
            names.append(node.module or "")
        elif isinstance(node, ast.Import):
            names += [a.name for a in node.names]
    return sorted({n.split(".")[2] for n in names if n.startswith("f.finance.")})


def publish(path: str, code: str) -> None:
    doc = ast.get_docstring(ast.parse(code)) or path
    wanted = {"summary": doc.splitlines()[0].rstrip("."), "description": doc, "content": code, "visible_to_runner_only": True}
    status, text = call("GET", f"{w}/scripts/get/p/{path}")
    if status not in (200, 404):
        sys.exit(f"GET {w}/scripts/get/p/{path}: HTTP {status} {text[:200]}")
    current = json.loads(text) if status == 200 else {}
    if all(current.get(k) == v for k, v in wanted.items()):
        print(f"{path} is up to date")
    else:
        must("POST", f"{w}/scripts/create", {
            **wanted, "path": path, "language": "python3", **({"parent_hash": current["hash"]} if current else {})})
        print(f"{path} published")


def read(directory: str, name: str) -> str:
    with open(f"{directory}/{name}") as f:
        return f.read()


values = {name.lower(): read(SOURCES, name) for name in sorted(os.listdir(SOURCES))
          if not name.startswith(".") and name != "UPLOAD_TOKEN"}
modules = {name[:-3]: read(MODULES, name) for name in sorted(os.listdir(MODULES)) if name.endswith(".py")}
if ENTRY_FILE not in modules:
    sys.exit(f"the entry script {ENTRY_FILE}.py is missing")

deadline = time.monotonic() + 900
while True:
    try:
        status, text = call("GET", "/users/whoami")
        if status == 200:
            break
    except OSError:
        pass
    if time.monotonic() > deadline:
        sys.exit("Windmill did not accept the superadmin secret in time")
    time.sleep(5)

if must("POST", "/workspaces/exists", {"id": WORKSPACE}) != "true":
    must("POST", "/workspaces/create", {"id": WORKSPACE, "name": "Homelab"})
w = f"/w/{WORKSPACE}"

# the upload token acts as this user, so a workspace someone created in the UI must gain it as admin
email = json.loads(text)["email"]
member = next((u for u in json.loads(must("GET", f"{w}/users/list")) if u["email"] == email), None)
if member is None:
    must("POST", f"{w}/workspaces/add_user", {"email": email, "is_admin": True})
    print(f"{email} added to {WORKSPACE} as admin")
elif not member["is_admin"]:
    must("POST", f"{w}/users/update/{member['username']}", {"is_admin": True})
    print(f"{email} made admin of {WORKSPACE}")

if must("GET", f"{w}/folders/exists/finance") != "true":
    must("POST", f"{w}/folders/create", {"name": "finance"})

for name, value in values.items():
    set_variable(name, value)
published = [name for name in graphlib.TopologicalSorter({n: imports(c) for n, c in modules.items()}).static_order()
             if name in modules]
for name in published:
    publish(f"f/finance/{name}", modules[name])

status, text = kube("GET", "/" + TOKEN_SECRET)
if status not in (200, 404):
    sys.exit(f"GET secret {TOKEN_SECRET}: HTTP {status} {text[:200]}")
try:
    token = base64.b64decode(json.loads(text).get("data", {}).get(TOKEN_KEY, ""), validate=True).decode() if status == 200 else ""
except ValueError:
    token = ""
if token and can_run_script(token):
    print(f"{TOKEN_SECRET} holds a working token")
else:
    token = must("POST", "/users/tokens/create", {
        "label": TOKEN_LABEL, "workspace_id": WORKSPACE, "scopes": SCOPES, "admin": True})
    secret = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": TOKEN_SECRET}, "stringData": {TOKEN_KEY: token}}
    status, text = kube("PATCH", "/" + TOKEN_SECRET, secret) if status == 200 else kube("POST", "", secret)
    if status >= 300:
        sys.exit(f"writing secret {TOKEN_SECRET}: HTTP {status} {text[:200]}")
    print(f"{TOKEN_SECRET} holds a new token")
for old in json.loads(must("GET", "/users/tokens/list")):
    if old.get("label") in TOKEN_LABELS and not token.startswith(old["token_prefix"]):
        must("DELETE", f"/users/tokens/delete/{old['token_prefix']}")
        print(f"removed the old token {old['label']}")

for script in json.loads(must("GET", f"{w}/scripts/list?path_start=f/finance/&include_without_main=true")):
    if script["path"] not in {f"f/finance/{name}" for name in published}:
        must("POST", f"{w}/scripts/delete/p/{script['path']}")
        print(f"removed {script['path']}")
for exists, method, delete in [
    ("scripts/exists/p/f/banks/nubank", "POST", "scripts/delete/p/f/banks/nubank"),
    *[(f"variables/exists/f/banks/{name}", "DELETE", f"variables/delete/f/banks/{name}")
      for name in ("sure_api_key", "nubank_debit", "nubank_credit")],
    ("folders/exists/banks", "DELETE", "folders/delete/banks"),
    ("scripts/exists/p/f/media/configure", "POST", "scripts/delete/p/f/media/configure"),
    *[(f"variables/exists/f/media/{name}", "DELETE", f"variables/delete/f/media/{name}")
      for name in ("settings", "jellyfin_api_key")],
    ("folders/exists/media", "DELETE", "folders/delete/media"),
]:
    if must("GET", f"{w}/{exists}") == "true":
        must(method, f"{w}/{delete}")
        print(f"removed {delete}")
