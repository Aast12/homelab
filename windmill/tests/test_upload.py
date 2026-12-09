"""The Shortcut upload service against a stand-in for Windmill's job API.

    cd windmill && python -m unittest discover -s tests
"""

import base64
import http.client
import importlib.util
import json
import pathlib
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

spec = importlib.util.spec_from_file_location(
    "nubank_upload", pathlib.Path(__file__).parents[2] / "k8s/apps/windmill/nubank_upload.py")
up = importlib.util.module_from_spec(spec)
spec.loader.exec_module(up)

PDF = b"%PDF-1.4 statement"
ADMIN = "admin-secret"


class FakeWindmill(BaseHTTPRequestHandler):
    result = {"started": True, "success": True, "completed": True, "result": "imported\n"}
    submitted = []

    def reply(self, body: str):
        self.send_response(200)
        self.send_header("Content-Length", str(len(body.encode())))
        self.end_headers()
        self.wfile.write(body.encode())

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeWindmill.submitted.append((self.path, self.headers["Authorization"], body))
        self.reply("job-1")

    def do_GET(self):
        self.reply(json.dumps(FakeWindmill.result))

    def log_message(self, *args):
        pass


class Upload(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.servers = []
        for handler in (FakeWindmill, up.Handler):
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            cls.servers.append(server)
        cls.secrets = tempfile.TemporaryDirectory()
        up.SECRETS = cls.secrets.name
        up.Handler.log_message = lambda *args: None

    @classmethod
    def tearDownClass(cls):
        for server in cls.servers:
            server.shutdown()
        cls.secrets.cleanup()

    def setUp(self):
        FakeWindmill.submitted = []
        FakeWindmill.result = {"started": True, "success": True, "completed": True, "result": "imported\n"}
        self.token("s3cret")
        up.WAIT_SECONDS = 600
        up.WINDMILL = f"http://127.0.0.1:{self.servers[0].server_port}/api/w/homelab"

    def token(self, value):
        (pathlib.Path(self.secrets.name) / "UPLOAD_TOKEN").write_text(value)
        (pathlib.Path(self.secrets.name) / "SUPERADMIN_SECRET").write_text(ADMIN)

    def post(self, body=PDF, path="/import", headers=None, length=None):
        headers = {"X-Token": "s3cret", "Content-Type": "application/pdf", **(headers or {})}
        conn = http.client.HTTPConnection("127.0.0.1", self.servers[1].server_port)
        conn.putrequest("POST", path)
        for name, value in headers.items():
            conn.putheader(name, value)
        if length is not None:
            conn.putheader("Content-Length", length)
            conn.endheaders()
        else:
            conn.putheader("Content-Length", str(len(body)))
            conn.endheaders(body)
        response = conn.getresponse()
        return response.status, response.read().decode()

    def test_raw_pdf_is_imported_and_answered_as_text(self):
        self.assertEqual(self.post(), (200, "imported\n"))
        path, auth, body = FakeWindmill.submitted[0]
        self.assertEqual((path, auth), ("/api/w/homelab/jobs/run/p/f/banks/nubank", "Bearer " + ADMIN))
        self.assertEqual(body, {"pdf": base64.b64encode(PDF).decode(), "dry_run": False})

    def test_multipart_pdf_part_is_found(self):
        form = (b'--b\r\nContent-Disposition: form-data; name="note"\r\n\r\nhi\r\n'
                b'--b\r\nContent-Disposition: form-data; name="file"; filename="s.pdf"\r\n'
                b'Content-Type: application/pdf\r\n\r\n' + PDF + b'\r\n--b--\r\n')
        status, _ = self.post(form, headers={"Content-Type": "multipart/form-data; boundary=b"})
        self.assertEqual(status, 200)
        self.assertEqual(FakeWindmill.submitted[0][2]["pdf"], base64.b64encode(PDF).decode())

    def test_dry_run_in_the_path(self):
        self.post(path="/import?dry_run")
        self.assertTrue(FakeWindmill.submitted[0][2]["dry_run"])

    def test_wrong_missing_and_empty_tokens_are_refused_before_windmill(self):
        for headers in ({"X-Token": "wrong"}, {"X-Token": ""}, {"X-Token": "s3cret "}):
            self.assertEqual(self.post(headers=headers)[0], 401)
        self.token("")
        self.assertEqual(self.post(headers={"X-Token": ""})[0], 401)
        self.assertEqual(FakeWindmill.submitted, [])

    def test_bad_sizes(self):
        for length in ("0", "abc", "-5", str(up.MAX_BYTES + 1)):
            self.assertEqual(self.post(length=length)[0], 413)

    def test_not_a_pdf(self):
        self.assertEqual(self.post(b"hello")[0], 422)
        form = b'--b\r\nContent-Disposition: form-data; name="f"\r\n\r\nhello\r\n--b--\r\n'
        self.assertEqual(self.post(form, headers={"Content-Type": "multipart/form-data; boundary=b"})[0], 422)
        self.assertEqual(self.post(b"x", headers={"Content-Type": "multipart/form-data"})[0], 422)
        self.assertEqual(FakeWindmill.submitted, [])

    def test_failed_jobs(self):
        fail = lambda name: {"completed": True, "success": False,
                             "result": {"error": {"name": name, "message": "why"}}}
        FakeWindmill.result = fail("StatementError")
        self.assertEqual(self.post(), (422, "Not imported: why"))
        FakeWindmill.result = fail("RuntimeError")
        self.assertEqual(self.post(), (502, "Import did not finish: why"))
        FakeWindmill.result = {"completed": True, "success": False, "result": None}
        self.assertEqual(self.post()[0], 502)

    def test_job_that_does_not_finish_and_windmill_down(self):
        FakeWindmill.result = {"completed": False}
        up.WAIT_SECONDS = 0
        self.assertEqual(self.post(), (504, "Still running in Windmill, job job-1"))
        up.WINDMILL = "http://127.0.0.1:1/api/w/homelab"
        self.assertEqual(self.post()[0], 502)


if __name__ == "__main__":
    unittest.main()
