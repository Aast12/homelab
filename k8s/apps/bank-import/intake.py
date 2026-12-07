"""Translate existing PDF uploads and receipt links to Windmill bank jobs."""
import base64
import email.parser
import email.policy
import hashlib
import hmac
import json
import os
import re
import sqlite3
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


IMPORT_FAILED = "Import did not finish. Check the run in Windmill or the private statement archive."


def archive(body, content_type, filename, folder):
    if content_type.startswith("multipart/form-data"):
        msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
            f"Content-Type: {content_type}\r\n\r\n".encode() + body)
        for part in msg.iter_parts():
            payload = part.get_payload(decode=True) or b""
            if payload.startswith(b"%PDF"):
                body = payload
                filename = filename or part.get_filename()
                break
    digest = hashlib.sha256(body).hexdigest()
    path = folder / (digest[:16] + (".pdf" if body.startswith(b"%PDF") else ".bin"))
    # Never expose a partial file to a job or overwrite an existing statement.
    with tempfile.NamedTemporaryFile(dir=folder) as tmp:
        tmp.write(body)
        tmp.flush()
        os.fchmod(tmp.fileno(), 0o640)
        os.fsync(tmp.fileno())
        try:
            os.link(tmp.name, path)
        except FileExistsError:
            if path.read_bytes() != body:
                raise OSError("archive checksum collision")
    directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    return {"digest": digest, "filename_b64": base64.b64encode(
        (filename or "estado-de-cuenta.pdf").encode()).decode()}


def windmill(endpoint, args=None):
    request = urllib.request.Request(os.environ["WM_API"] + endpoint,
        data=json.dumps(args).encode() if args is not None else None,
        headers={"Authorization": "Bearer " + os.environ["WM_RUN_TOKEN"],
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=5) as response:
        return response.read()


class Handler(BaseHTTPRequestHandler):
    def send(self, status, body, content_type="text/plain; charset=utf-8", location=None):
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if location:
            self.send_header("Location", location)
        self.end_headers()
        self.wfile.write(data)

    def log_request(self, code="-", size="-"):
        self.log_message("HTTP %s", code)

    def authorized(self):
        return hmac.compare_digest(self.headers.get("X-Token", "").encode(),
                                   os.environ["UPLOAD_TOKEN"].encode())

    def pending(self, job):
        self.send(202, f"Recibido. Consulta el resultado con tu token: {os.environ['UPLOAD_URL']}/#{job}",
                  location=f"/jobs/{job}")

    def archived_receipt(self, job):
        # Windmill expires completed runs. This link points to the original archive record.
        index = Path(os.environ["STATEMENTS_DIR"]) / ".receipts" / job
        try:
            record = json.loads(index.read_text())
        except FileNotFoundError:
            return self.send(404, "Receipt not found")
        for attempt in reversed(record["attempts"]):
            if attempt.get("job_id") == job:
                if attempt["status"] == 502:
                    return self.send(502, IMPORT_FAILED)
                return self.send(attempt["status"], attempt["message"])
        return self.send(404, "Receipt not found")

    def receipt(self, job, wait=0):
        if len(job) == 32:  # Receipts issued before the Windmill cutover.
            db = Path(os.environ["STATEMENTS_DIR"]) / "jobs.sqlite"
            if db.is_file():
                with closing(sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)) as conn:
                    row = conn.execute("SELECT status, message FROM jobs WHERE id=?", (job,)).fetchone()
                if row:
                    return self.send(*row)
            return self.send(404, "Receipt not found")
        deadline = time.monotonic() + wait
        while True:
            try:
                run = json.loads(windmill("/jobs_u/get/" + job))
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    return self.archived_receipt(job)
                return self.pending(job) if wait else self.send(503, "Windmill unavailable")
            except (OSError, ValueError):
                return self.pending(job) if wait else self.send(503, "Windmill unavailable")
            allowed = os.environ["BANK_SCRIPTS"].split(",")
            if run.get("script_path") not in ["f/banks/" + bank for bank in allowed]:
                return self.send(404, "Receipt not found")
            if run.get("type") == "CompletedJob":
                result = run.get("result")
                if run.get("success") and isinstance(result, dict) and result.get("status") in (200, 422):
                    return self.send(result["status"], result["message"])
                return self.send(502, IMPORT_FAILED)
            if time.monotonic() >= deadline:
                return self.pending(job)
            time.sleep(0.2)

    def do_GET(self):
        if self.path == "/healthz":
            return self.send(200, "ok")
        if self.path == "/":
            return self.send(200, Path(__file__).with_name("upload.html").read_text(), "text/html; charset=utf-8")
        match = re.fullmatch(r"/jobs/([a-f0-9]{32}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})", self.path)
        if not match:
            return self.send(404, "Not found")
        if not self.authorized():
            return self.send(401, "Wrong or missing token")
        self.receipt(match[1])

    def do_POST(self):
        url = urllib.parse.urlsplit(self.path)
        match = re.fullmatch(r"/import(?:/([a-z][a-z0-9_]*))?", url.path)
        if not match:
            return self.send(404, "Not found")
        if not self.authorized():
            return self.send(401, "Wrong or missing token")
        bank = match[1] or os.environ["DEFAULT_BANK"]
        if bank not in os.environ["BANK_SCRIPTS"].split(","):
            return self.send(404, "Unknown bank")
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            size = 0
        if not 0 < size <= 25 * 1024 * 1024:
            return self.send(413, "Send one PDF of at most 25 MB")
        body = self.rfile.read(size)
        if len(body) != size:
            return self.send(400, "Incomplete upload")
        try:
            args = archive(body, self.headers.get("Content-Type", ""),
                           urllib.parse.unquote(self.headers.get("X-Filename", "")),
                           Path(os.environ["STATEMENTS_DIR"]))
        except OSError:
            return self.send(503, "Could not save upload")
        args["dry_run"] = "dry_run" in urllib.parse.parse_qs(url.query, keep_blank_values=True)
        # The caller can still look up a committed run if the enqueue response is lost.
        job = str(uuid.uuid4())
        try:
            accepted = windmill(f"/jobs/run/p/f/banks/{bank}?job_id={job}", args)
            if str(uuid.UUID(accepted.decode().strip())) != job:
                raise ValueError("Unexpected Windmill receipt")
        except urllib.error.HTTPError as exc:
            if 400 <= exc.code < 500:
                return self.send(503, "Windmill refused the upload. Check the bank script and service token.")
            return self.send(503, f"Submission unconfirmed. Check {os.environ['UPLOAD_URL']}/#{job} before retrying.")
        except (OSError, ValueError):
            return self.send(503, f"Submission unconfirmed. Check {os.environ['UPLOAD_URL']}/#{job} before retrying.")
        self.receipt(job, wait=2)


if __name__ == "__main__":
    ThreadingHTTPServer(("", 8080), Handler).serve_forever()
