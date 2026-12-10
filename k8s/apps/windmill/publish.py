"""Makes Windmill ready for the Sure imports; safe to run again.

Creates the homelab workspace and the finance folder, keeps the folder's
variables equal to the nubank-import Secret, publishes f/finance/nubank and
f/finance/briq, keeps the Secret nubank-upload-token holding a token that can
only run them, and deletes the f/banks script, variables and folder if present.
Nubank comes first and a bad BRIQ stops the job only after it is done.
"""

import base64
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.request
import uuid

API = "http://windmill-app:8000/api"
WORKSPACE = "homelab"
SCRIPTS = {
    "f/finance/nubank": ("nubank.py", "Import a Nubank statement into Sure",
                         "Validate a statement PDF and import its transactions and closing valuation."),
    "f/finance/briq": ("briq.py", "Import a Briq.mx export into Sure",
                       "Validate a transaction CSV and import its rows."),
}
SCOPES = [f"jobs:run:scripts:{path}" for path in SCRIPTS]
SA = "/var/run/secrets/kubernetes.io/serviceaccount"
SECRETS = "https://kubernetes.default.svc/api/v1/namespaces/windmill/secrets"
TOKEN_SECRET = "nubank-upload-token"
VARIABLES = {"sure_api_key": "SURE_API_KEY", "nubank_debit": "NUBANK_DEBIT", "nubank_credit": "NUBANK_CREDIT", "briq": "BRIQ"}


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


def account(env: str, *fields: str) -> None:
    try:
        data = json.loads(os.environ[env])
        if isinstance(data, dict) and all(isinstance(data.get(f), str) and data[f].strip() for f in fields):
            uuid.UUID(data["sure_account_id"])
            return
    except ValueError:
        pass
    sys.exit(f"{env} must be a JSON object with {', '.join(fields)}, and sure_account_id must be a UUID")


def set_variable(name: str) -> None:
    env = VARIABLES[name]
    if must("GET", f"{w}/variables/exists/f/finance/{name}") == "true":
        must("POST", f"{w}/variables/update/f/finance/{name}", {"value": os.environ[env], "is_secret": True})
    else:
        must("POST", f"{w}/variables/create",
             {"path": f"f/finance/{name}", "value": os.environ[env], "is_secret": True,
              "description": "From the nubank-import Secret; k8s/lab.sh apply windmill refreshes it"})
    print(f"f/finance/{name} set from {env}")


def publish(path: str) -> None:
    file, summary, description = SCRIPTS[path]
    wanted = {"summary": summary, "description": description, "content": open(f"/script/{file}").read(),
              "visible_to_runner_only": True}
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


if not os.environ["SURE_API_KEY"].strip():
    sys.exit("SURE_API_KEY is empty")
account("NUBANK_DEBIT", "statement_ref", "sure_account_id")
account("NUBANK_CREDIT", "statement_ref", "sure_account_id", "primary_holder")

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

for name in ("sure_api_key", "nubank_debit", "nubank_credit"):
    set_variable(name)
publish("f/finance/nubank")

status, text = kube("GET", "/" + TOKEN_SECRET)
if status not in (200, 404):
    sys.exit(f"GET secret {TOKEN_SECRET}: HTTP {status} {text[:200]}")
try:
    token = base64.b64decode(json.loads(text).get("data", {}).get("WINDMILL_TOKEN", ""), validate=True).decode() if status == 200 else ""
except ValueError:
    token = ""
if token and can_run_script(token):
    print(f"{TOKEN_SECRET} holds a working token")
else:
    token = must("POST", "/users/tokens/create", {
        "label": "nubank-upload", "workspace_id": WORKSPACE, "scopes": SCOPES, "admin": True})
    secret = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": TOKEN_SECRET}, "stringData": {"WINDMILL_TOKEN": token}}
    status, text = kube("PATCH", "/" + TOKEN_SECRET, secret) if status == 200 else kube("POST", "", secret)
    if status >= 300:
        sys.exit(f"writing secret {TOKEN_SECRET}: HTTP {status} {text[:200]}")
    for old in json.loads(must("GET", "/users/tokens/list")):
        if old.get("label") == "nubank-upload" and not token.startswith(old["token_prefix"]):
            must("DELETE", f"/users/tokens/delete/{old['token_prefix']}")
    print(f"{TOKEN_SECRET} holds a new token")

account("BRIQ", "sure_account_id")
set_variable("briq")
publish("f/finance/briq")

for exists, method, delete in [
    ("scripts/exists/p/f/banks/nubank", "POST", "scripts/delete/p/f/banks/nubank"),
    *[(f"variables/exists/f/banks/{name}", "DELETE", f"variables/delete/f/banks/{name}")
      for name in ("sure_api_key", "nubank_debit", "nubank_credit")],
    ("folders/exists/banks", "DELETE", "folders/delete/banks"),
]:
    if must("GET", f"{w}/{exists}") == "true":
        must(method, f"{w}/{delete}")
        print(f"removed {delete}")
