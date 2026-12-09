"""The Shortcut upload service against a stand-in for Windmill's job API.

    cd windmill && python -m unittest discover -s tests
"""

import base64
import http.client
import importlib.util
import json
import pathlib
import socket
import tempfile
import threading
import unittest
import unittest.mock
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

spec = importlib.util.spec_from_file_location(
    "nubank_upload", pathlib.Path(__file__).parents[2] / "k8s/apps/windmill/nubank_upload.py")
up = importlib.util.module_from_spec(spec)
spec.loader.exec_module(up)

PDF = b"%PDF-1.4 statement"
ADMIN = "admin-secret"
JOB = uuid.uuid4().hex
SUBMIT = "/api/w/homelab/jobs/run/p/f/banks/nubank"
POLL = f"/api/w/homelab/jobs_u/completed/get_result_maybe/{JOB}"
DONE = {"started": True, "success": True, "completed": True, "result": "imported\n"}


class Clock:
    now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FakeWindmill(BaseHTTPRequestHandler):
    """Answers only the exact submit and poll paths; `polls_left` polls say the job still runs."""

    clock = Clock()
    requests = []
    submitted = []
    result = DONE
    polls_left = 0
    submit_seconds = 0
    poll_status = 200
    redirect = False

    def reply(self, body: str, status=200, location=None):
        self.send_response(status)
        self.send_header("Content-Length", str(len(body.encode())))
        if location:
            self.send_header("Location", location)
        self.end_headers()
        self.wfile.write(body.encode())

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeWindmill.requests.append(("POST", self.path, self.headers["Authorization"]))
        if self.path != SUBMIT:
            return self.reply("", 404)
        if FakeWindmill.redirect:
            return self.reply("", 302, "/api/w/homelab/elsewhere")
        FakeWindmill.submitted.append(body)
        FakeWindmill.clock.sleep(FakeWindmill.submit_seconds)
        self.reply(JOB)

    def do_GET(self):
        FakeWindmill.requests.append(("GET", self.path, self.headers["Authorization"]))
        if self.path != POLL:
            return self.reply("", 404)
        if FakeWindmill.poll_status != 200:
            return self.reply("", FakeWindmill.poll_status)
        if FakeWindmill.polls_left > 0:
            FakeWindmill.polls_left -= 1
            return self.reply(json.dumps({"completed": False}))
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
        FakeWindmill.clock.now = 0.0
        FakeWindmill.requests, FakeWindmill.submitted = [], []
        FakeWindmill.result, FakeWindmill.polls_left, FakeWindmill.submit_seconds = DONE, 1, 0
        FakeWindmill.poll_status, FakeWindmill.redirect = 200, False
        self.token("s3cret")
        up.WAIT_SECONDS = 600
        up.WINDMILL = f"http://127.0.0.1:{self.servers[0].server_port}/api/w/homelab"
        patcher = unittest.mock.patch.object(up, "time", FakeWindmill.clock)
        patcher.start()
        self.addCleanup(patcher.stop)

    def token(self, value):
        (pathlib.Path(self.secrets.name) / "UPLOAD_TOKEN").write_text(value)
        (pathlib.Path(self.secrets.name) / "SUPERADMIN_SECRET").write_text(ADMIN)

    def post(self, body=PDF, path="/import", headers=None, length=None):
        headers = {"X-Token": "s3cret", "Content-Type": "application/pdf", **(headers or {})}
        conn = http.client.HTTPConnection("127.0.0.1", self.servers[1].server_port)
        conn.putrequest("POST", path)
        for name, value in headers.items():
            if value is not None:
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
        auth = "Bearer " + ADMIN
        self.assertEqual(FakeWindmill.requests, [("POST", SUBMIT, auth), ("GET", POLL, auth), ("GET", POLL, auth)])
        self.assertEqual(FakeWindmill.submitted, [{"pdf": base64.b64encode(PDF).decode(), "dry_run": False}])

    def test_multipart_pdf_part_is_found(self):
        form = (b'--b\r\nContent-Disposition: form-data; name="note"\r\n\r\nhi\r\n'
                b'--b\r\nContent-Disposition: form-data; name="file"; filename="s.pdf"\r\n'
                b'Content-Type: application/pdf\r\n\r\n' + PDF + b'\r\n--b--\r\n')
        status, _ = self.post(form, headers={"Content-Type": "multipart/form-data; boundary=b"})
        self.assertEqual(status, 200)
        self.assertEqual(FakeWindmill.submitted[0]["pdf"], base64.b64encode(PDF).decode())

    def test_dry_run_is_a_query_key_not_any_text_in_the_path(self):
        for path, dry_run in (("/import?dry_run", True), ("/import?x=1&dry_run=1", True), ("/import?note=dry_run", False)):
            FakeWindmill.submitted = []
            self.post(path=path)
            self.assertEqual(FakeWindmill.submitted[0]["dry_run"], dry_run, path)

    def test_only_the_import_path_is_served(self):
        for path in ("/import-extra", "/import/", "/other"):
            self.assertEqual(self.post(path=path)[0], 404, path)
        self.assertEqual(FakeWindmill.requests, [])

    def test_wrong_missing_and_empty_tokens_are_refused_before_windmill(self):
        for headers in ({"X-Token": "wrong"}, {"X-Token": ""}, {"X-Token": "s3cret "}, {"X-Token": None}):
            self.assertEqual(self.post(headers=headers)[0], 401)
        self.token("")
        self.assertEqual(self.post(headers={"X-Token": ""})[0], 401)
        self.assertEqual(self.post(headers={"X-Token": None})[0], 401)
        self.assertEqual(FakeWindmill.requests, [])

    def test_truncated_body_is_refused_before_windmill(self):
        with socket.create_connection(("127.0.0.1", self.servers[1].server_port)) as conn:
            conn.sendall(b"POST /import HTTP/1.0\r\nX-Token: s3cret\r\nContent-Length: 100\r\n\r\n" + PDF)
            conn.shutdown(socket.SHUT_WR)
            reply = conn.makefile("rb").read()
        self.assertTrue(reply.startswith(b"HTTP/1.0 400 "), reply)
        self.assertEqual(FakeWindmill.requests, [])

    def test_bad_sizes(self):
        for length in ("0", "abc", "-5", str(up.MAX_BYTES + 1)):
            self.assertEqual(self.post(length=length)[0], 413)

    def test_not_a_pdf(self):
        self.assertEqual(self.post(b"hello")[0], 422)
        form = b'--b\r\nContent-Disposition: form-data; name="f"\r\n\r\nhello\r\n--b--\r\n'
        self.assertEqual(self.post(form, headers={"Content-Type": "multipart/form-data; boundary=b"})[0], 422)
        self.assertEqual(self.post(b"x", headers={"Content-Type": "multipart/form-data"})[0], 422)
        self.assertEqual(FakeWindmill.requests, [])

    def test_failed_jobs(self):
        fail = lambda name: {"completed": True, "success": False,
                             "result": {"error": {"name": name, "message": "why"}}}
        FakeWindmill.result = fail("StatementError")
        self.assertEqual(self.post(), (422, "Not imported: why"))
        FakeWindmill.result = fail("RuntimeError")
        self.assertEqual(self.post(), (502, f"Import did not finish: why (Windmill job {JOB})"))
        FakeWindmill.result = {"completed": True, "success": False, "result": None}
        self.assertEqual(self.post()[0], 502)

    def test_a_job_that_never_finishes_is_not_polled_past_the_deadline(self):
        FakeWindmill.polls_left = 10**6
        up.WAIT_SECONDS = 5
        self.assertEqual(self.post(), (504, f"Still running in Windmill, job {JOB}"))
        self.assertEqual(len([r for r in FakeWindmill.requests if r[0] == "GET"]), 5)

    def test_the_deadline_runs_from_the_start_of_the_request(self):
        FakeWindmill.polls_left = 10**6
        FakeWindmill.submit_seconds = 3
        up.WAIT_SECONDS = 5
        self.assertEqual(self.post()[0], 504)
        self.assertEqual(len([r for r in FakeWindmill.requests if r[0] == "GET"]), 2)

    def test_errors_name_the_job_when_there_is_one(self):
        FakeWindmill.poll_status = 500
        status, text = self.post()
        self.assertEqual(status, 502)
        self.assertIn(f"(Windmill job {JOB})", text)
        up.WINDMILL = "http://127.0.0.1:1/api/w/homelab"
        status, text = self.post()
        self.assertEqual(status, 502)
        self.assertNotIn("job", text)

    def test_redirects_from_windmill_are_not_followed(self):
        FakeWindmill.redirect = True
        self.assertEqual(self.post()[0], 502)
        self.assertEqual(FakeWindmill.requests, [("POST", SUBMIT, "Bearer " + ADMIN)])


if __name__ == "__main__":
    unittest.main()
