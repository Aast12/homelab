"""POST /import[?dry_run] with X-Token and a Nubank statement PDF or a Briq.mx CSV (raw body or multipart): imports it through Windmill."""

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
CSV_MAX_BYTES = 1024 * 1024
WAIT_SECONDS = 600
WINDMILL = "http://windmill-app:8000/api/w/homelab"
SECRETS = "/secrets"
SCRIPTS = {"pdf": "f/finance/nubank", "csv": "f/finance/briq"}
CSV_HEADER = b"Fecha,Descripcion,Cantidad,Saldo"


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


def kind_of(data: bytes) -> str | None:
    if data.startswith(b"%PDF"):
        return "pdf"
    first_line = data.removeprefix(b"\xef\xbb\xbf").split(b"\n", 1)[0].removesuffix(b"\r")
    return "csv" if first_line == CSV_HEADER else None


def upload_from_request(ctype: str, body: bytes) -> tuple[str, bytes]:
    if ctype.startswith("multipart/form-data"):
        msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
            f"Content-Type: {ctype}\r\n\r\n".encode() + body)
        for part in msg.iter_parts():
            data = part.get_payload(decode=True) or b""
            if kind := kind_of(data):
                return kind, data
        raise ValueError("no PDF or Briq.mx CSV in the upload")
    if not (kind := kind_of(body)):
        raise ValueError("the upload is neither a PDF nor a Briq.mx CSV")
    return kind, body


def import_file(kind: str, data: bytes, dry_run: bool, deadline: float) -> tuple[int, str]:
    job = ""
    try:
        job = windmill("POST", f"/jobs/run/p/{SCRIPTS[kind]}", deadline,
                       {kind: base64.b64encode(data).decode(), "dry_run": dry_run}).strip()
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
        if error.get("name") == "StatementError":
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
            return self.reply(413, "send one PDF or CSV of at most 25 MB")
        body = self.rfile.read(size)
        if len(body) != size:
            return self.reply(400, "incomplete upload")
        try:
            kind, data = upload_from_request(self.headers.get("Content-Type", ""), body)
        except ValueError as e:
            return self.reply(422, f"Not imported: {e}")
        if kind == "csv" and len(data) > CSV_MAX_BYTES:
            return self.reply(413, "send a CSV of at most 1 MiB")
        dry_run = "dry_run" in urllib.parse.parse_qs(url.query, keep_blank_values=True)
        self.reply(*import_file(kind, data, dry_run, deadline))


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
