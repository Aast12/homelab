"""POST /import[?dry_run] with X-Token and a file (raw body or multipart): the Windmill script f/finance/sure_import imports it."""

import base64
import email.parser
import email.policy
import hmac
import json
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAX_BYTES = 25 * 1024 * 1024
WAIT_SECONDS = 600
WINDMILL = "http://windmill-app:8000/api/w/homelab"
SECRETS = "/secrets"
SCRIPT = "f/finance/sure_import"


def secret(name: str) -> str:
    with open(f"{SECRETS}/{name}") as f:
        return f.read()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def windmill(method: str, path: str, deadline: float, body: dict | None = None) -> str:
    req = urllib.request.Request(
        WINDMILL + path, method=method, data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": "Bearer " + secret("WINDMILL_TOKEN"), "Content-Type": "application/json"})
    with urllib.request.build_opener(NoRedirect).open(req, timeout=max(1, min(60, deadline - time.monotonic()))) as r:
        return r.read().decode()


def upload_from_request(ctype: str, body: bytes) -> tuple[str, bytes]:
    """The filename (empty when none is given) and bytes of the file in a request."""
    if not ctype.startswith("multipart/form-data"):
        return "", body
    msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(f"Content-Type: {ctype}\r\n\r\n".encode() + body)
    parts = list(msg.iter_parts())
    part = next((p for p in parts if p.get_filename()), parts[0] if parts else None)
    if part is None:
        raise ValueError("no file in the upload")
    return part.get_filename() or "", part.get_payload(decode=True) or b""


def import_file(filename: str, data: bytes, dry_run: bool, deadline: float) -> tuple[int, str]:
    job = ""
    try:
        job = windmill("POST", f"/jobs/run/p/{SCRIPT}", deadline,
                       {"file": base64.b64encode(data).decode(), "filename": filename, "dry_run": dry_run}).strip()
        while time.monotonic() < deadline:
            done = json.loads(windmill("GET", f"/jobs_u/completed/get_result_maybe/{job}", deadline))
            if done["completed"]:
                break
            time.sleep(1)
        else:
            return 504, f"Still running in Windmill, job {job}"
        if done["success"]:
            return 200, done["result"]
        error = (done["result"] or {}).get("error") or {}
        if error.get("name") == "Refused":
            return 422, f"Not imported: {error.get('message')}"
        reason = error.get("message")
    except (OSError, ValueError, KeyError) as e:
        reason = e
    return 502, f"Import did not finish: {reason}" + (f" (Windmill job {job})" if job else "")


class Handler(BaseHTTPRequestHandler):
    timeout = 60

    def reply(self, status: int, text: str) -> None:
        data = text.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_request(self, code="-", size="-") -> None:
        self.log_message("HTTP %s", code)

    def do_GET(self) -> None:
        self.reply(*(200, "ok") if self.path == "/healthz" else (404, "not found"))

    def do_POST(self) -> None:
        deadline = time.monotonic() + WAIT_SECONDS
        try:
            url = urllib.parse.urlsplit(self.path)
        except ValueError:
            return self.reply(404, "not found")
        if url.path != "/import":
            return self.reply(404, "not found")
        token = secret("UPLOAD_TOKEN")
        if not token or not hmac.compare_digest(self.headers.get("X-Token", "").encode(), token.encode()):
            return self.reply(401, "wrong or missing token")
        try:
            size = int(self.headers.get("Content-Length", ""))
        except ValueError:
            size = 0
        if not 0 < size <= MAX_BYTES:
            return self.reply(413, "send one file of at most 25 MB")
        body = self.rfile.read(size)
        if len(body) != size:
            return self.reply(400, "incomplete upload")
        try:
            filename, data = upload_from_request(self.headers.get("Content-Type", ""), body)
        except ValueError as e:
            return self.reply(422, f"Not imported: {e}")
        dry_run = "dry_run" in urllib.parse.parse_qs(url.query, keep_blank_values=True)
        self.reply(*import_file(filename, data, dry_run, deadline))


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
