"""Makes Windmill ready for the Nubank import; safe to run again.

Creates the homelab workspace and the banks folder, keeps the folder's
variables equal to the nubank-import Secret, and publishes f/banks/nubank.
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request

API = "http://windmill-app:8000/api"
WORKSPACE = "homelab"
SCRIPT = "f/banks/nubank"
VARIABLES = {"sure_api_key": "SURE_API_KEY", "nubank_debit": "NUBANK_DEBIT", "nubank_credit": "NUBANK_CREDIT"}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def call(method: str, path: str, body: dict | None = None) -> tuple[int, str]:
    req = urllib.request.Request(
        API + path, method=method, data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": "Bearer " + os.environ["SUPERADMIN_SECRET"], "Content-Type": "application/json"})
    try:
        with urllib.request.build_opener(NoRedirect).open(req, timeout=30) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def must(method: str, path: str, body: dict | None = None) -> str:
    status, text = call(method, path, body)
    if status >= 300:
        sys.exit(f"{method} {path}: HTTP {status} {text[:200]}")
    return text


def account(env: str, *fields: str) -> None:
    try:
        data = json.loads(os.environ[env])
    except ValueError:
        data = None
    if not isinstance(data, dict) or not all(isinstance(data.get(f), str) and data[f].strip() for f in fields):
        sys.exit(f"{env} must be a JSON object with {', '.join(fields)}")


if not os.environ["SURE_API_KEY"].strip():
    sys.exit("SURE_API_KEY is empty")
account("NUBANK_DEBIT", "statement_ref", "sure_account_id")
account("NUBANK_CREDIT", "statement_ref", "sure_account_id", "primary_holder")

deadline = time.monotonic() + 900
while True:
    try:
        if call("GET", "/users/whoami")[0] == 200:
            break
    except OSError:
        pass
    if time.monotonic() > deadline:
        sys.exit("Windmill did not accept the superadmin secret in time")
    time.sleep(5)

if must("POST", "/workspaces/exists", {"id": WORKSPACE}) != "true":
    must("POST", "/workspaces/create", {"id": WORKSPACE, "name": "Homelab"})
w = f"/w/{WORKSPACE}"

if must("GET", f"{w}/folders/exists/banks") != "true":
    must("POST", f"{w}/folders/create", {"name": "banks"})

for name, env in VARIABLES.items():
    if must("GET", f"{w}/variables/exists/f/banks/{name}") == "true":
        must("POST", f"{w}/variables/update/f/banks/{name}", {"value": os.environ[env], "is_secret": True})
    else:
        must("POST", f"{w}/variables/create",
             {"path": f"f/banks/{name}", "value": os.environ[env], "is_secret": True,
              "description": "From the nubank-import Secret; k8s/lab.sh apply windmill refreshes it"})
    print(f"f/banks/{name} set from {env}")

wanted = {
    "summary": "Import a Nubank statement into Sure",
    "description": "Validate a statement PDF and import its transactions and closing valuation.",
    "content": open("/script/nubank.py").read(),
    "visible_to_runner_only": True,
}
status, text = call("GET", f"{w}/scripts/get/p/{SCRIPT}")
if status not in (200, 404):
    sys.exit(f"GET {w}/scripts/get/p/{SCRIPT}: HTTP {status} {text[:200]}")
current = json.loads(text) if status == 200 else {}
if all(current.get(k) == v for k, v in wanted.items()):
    print(f"{SCRIPT} is up to date")
else:
    must("POST", f"{w}/scripts/create", {
        **wanted, "path": SCRIPT, "language": "python3", **({"parent_hash": current["hash"]} if current else {})})
    print(f"{SCRIPT} published")
