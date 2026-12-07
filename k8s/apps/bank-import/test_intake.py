import base64
import hashlib
import json
import os
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import intake


class BankUpload(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.folder = Path(directory)
        self.enterContext(patch.dict(os.environ, STATEMENTS_DIR=directory, UPLOAD_TOKEN="test",
                                     DEFAULT_BANK="nubank", BANK_SCRIPTS="nubank,second",
                                     UPLOAD_URL="https://bank.example"))
        server = self.enterContext(intake.ThreadingHTTPServer(("127.0.0.1", 0), intake.Handler))
        self.base = f"http://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

    def request(self, path, body=None, token="test", content_type="application/pdf"):
        req = urllib.request.Request(self.base + path, data=body,
                                     headers={"X-Token": token, "Content-Type": content_type})
        try:
            return urllib.request.urlopen(req, timeout=5)
        except urllib.error.HTTPError as error:
            return error

    def test_second_bank_receives_a_file_reference_and_dry_run(self):
        pdf = b"%PDF-1.7 \xff"
        body = (b'--b\r\nContent-Disposition: form-data; name="file"; filename="$var:test"\r\n\r\n'
                + pdf + b"\r\n--b--\r\n")
        def api(path, args=None):
            if args is None:
                return json.dumps({"type": "CompletedJob", "success": True,
                                   "script_path": "f/banks/second",
                                   "result": {"status": 200, "message": "done"}}).encode()
            self.assertTrue(path.startswith("/jobs/run/p/f/banks/second?job_id="))
            self.assertTrue(args["dry_run"])
            self.assertEqual(base64.b64decode(args["filename_b64"]), b"$var:test")
            self.assertEqual(args["digest"], hashlib.sha256(pdf).hexdigest())
            self.assertEqual((self.folder / (args["digest"][:16] + ".pdf")).read_bytes(), pdf)
            return path.split("=")[1].encode()
        with patch.object(intake, "windmill", api):
            with self.request("/import/second?dry_run", body, content_type="multipart/form-data; boundary=b") as r:
                self.assertEqual((r.status, r.read()), (200, b"done"))

    def test_historical_link_requires_upload_token(self):
        with sqlite3.connect(self.folder / "jobs.sqlite") as db:
            db.execute("CREATE TABLE jobs(id TEXT, status INTEGER, message TEXT)")
            db.execute("INSERT INTO jobs VALUES(?,?,?)", ("a"*32, 200, "existing"))
        for token, status in (("", 401), ("test", 200)):
            with self.request("/jobs/" + "a"*32, token=token) as r:
                self.assertEqual(r.status, status)

    def test_unrelated_windmill_results_are_private(self):
        result = json.dumps({"script_path": "f/other/private", "result": "private"}).encode()
        with patch.object(intake, "windmill", return_value=result):
            with self.request("/jobs/" + str(intake.uuid.uuid4())) as r:
                self.assertEqual(r.status, 404)
                self.assertNotIn(b"private", r.read())

    def test_expired_run_returns_only_its_own_archived_attempt(self):
        job = str(intake.uuid.uuid4())
        index = self.folder / ".receipts"
        index.mkdir()
        metadata = self.folder / "fixture.json"
        metadata.write_text(json.dumps({"attempts": [
            {"job_id": job, "status": 422, "message": "rejected"},
            {"job_id": "other", "status": 200, "message": "other result"}]}))
        (index / job).symlink_to(metadata)
        error = urllib.error.HTTPError("fixture", 404, "expired", {}, None)
        with patch.object(intake, "windmill", side_effect=error):
            with self.request("/jobs/" + job) as r:
                self.assertEqual((r.status, r.read()), (422, b"rejected"))
            metadata.write_text(json.dumps({"attempts": [
                {"job_id": job, "status": 502, "message": "private upstream error"}]}))
            with self.request("/jobs/" + job) as r:
                self.assertEqual((r.status, r.read()), (502, intake.IMPORT_FAILED.encode()))

    def test_duplicate_uploads_publish_only_complete_bytes(self):
        pdf = b"%PDF" + bytes(range(256)) * 4096
        with ThreadPoolExecutor(4) as pool:
            refs = list(pool.map(lambda _: intake.archive(pdf, "application/pdf", "", self.folder), range(8)))
        self.assertTrue(all(ref == refs[0] for ref in refs))
        paths = list(self.folder.iterdir())
        self.assertEqual([p.read_bytes() for p in paths], [pdf])
