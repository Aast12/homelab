"""The HolyArrs setup job against a stand-in for HolyArrs, Jellyfin and Prowlarr.

    cd windmill && python -m unittest discover -s tests
"""

import contextlib
import importlib.util
import io
import json
import os
import pathlib
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

SCRIPT = pathlib.Path(__file__).parents[2] / "k8s/apps/arr/setup/holyarrs.py"
KEY = "hak_" + "A" * 43
PASSWORD = "pass word"


class Fake:
    def __init__(self):
        self.reset()

    def reset(self):
        self.folders, self.downloaders, self.servers, self.bridges, self.jf_keys = [], [], [], [], []
        self.calls = []
        self.tests_ok = {"qbittorrent": True, "nzbget": True, "jellyfin": True}
        self.override = {}
        self.check_heals = True
        self.link_heals = True


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, body=None, raw=None, headers=None):
        data = raw if raw is not None else (b"" if body is None else json.dumps(body).encode())
        self.send_response(status)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def handle_any(self):
        fake = self.server.fake
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length)) if length else None
        path, method = self.path.split("?")[0], self.command
        fake.calls.append((method, self.path, self.headers.get("X-Api-Key"), body))
        if path in fake.override:
            return self.reply(**fake.override[path])
        if path.startswith("/jellyfin/"):
            return self.jellyfin(fake, method, path, body)
        if not path.startswith("/api/v1/"):
            return self.reply(200, raw=b"ok")
        if self.headers.get("X-Api-Key") != KEY:
            return self.reply(401, {"error": "unknown key"})
        route = path[len("/api/v1"):]
        if route == "/library-folders":
            if method == "GET":
                return self.reply(200, {"library_folders": fake.folders})
            fake.folders.append({"id": len(fake.folders) + 1, **body})
            return self.reply(201, fake.folders[-1])
        if route == "/downloaders":
            if method == "GET":
                return self.reply(200, {"downloaders": fake.downloaders})
            fake.downloaders.append({"id": len(fake.downloaders) + 1, **body})
            return self.reply(201, fake.downloaders[-1])
        if route.startswith("/downloaders/"):
            row = next(d for d in fake.downloaders if f"/{d['id']}" == route[len("/downloaders"):].split("/test")[0])
            if route.endswith("/test"):
                return self.reply(200, {"ok": fake.tests_ok[row["kind"]]})
            row.update(body)
            return self.reply(200, row)
        if route == "/bridges":
            if method == "GET":
                return self.reply(200, {"bridges": fake.bridges})
            old = next((b for b in fake.bridges if b["url"] == body["url"]), None)
            if old is not None:
                if not body.get("new_keys"):
                    return self.reply(409, {"error": "HolyArrs already has an arr key for this.", "need": "keys"})
                if fake.link_heals:
                    old.update(callback_url=body["callback_url"], last_error=None)
                return self.reply(201, old)
            fake.bridges.append({"id": len(fake.bridges) + 1, "kind": body["kind"], "url": body["url"],
                                 "callback_url": body["callback_url"], "last_error": None})
            return self.reply(201, fake.bridges[-1])
        if route.startswith("/bridges/") and route.endswith("/check"):
            row = next(b for b in fake.bridges if f"/{b['id']}" == route[len("/bridges"):].split("/check")[0])
            if fake.check_heals:
                row["last_error"] = None
            return self.reply(200, {"bridge": row})
        if route == "/media-servers":
            if method == "GET":
                return self.reply(200, {"media_servers": fake.servers})
            fake.servers.append({"id": len(fake.servers) + 1, "allow_local_network": True, **body})
            return self.reply(201, fake.servers[-1])
        if route.startswith("/media-servers/"):
            row = fake.servers[0]
            if route.endswith("/test"):
                return self.reply(200, {"ok": fake.tests_ok["jellyfin"]})
            row.update(body)
            return self.reply(200, row)
        self.reply(404, {"error": "no such route"})

    def jellyfin(self, fake, method, path, body):
        route = path[len("/jellyfin"):]
        if route == "/Users/AuthenticateByName":
            if body != {"Username": "admin", "Pw": PASSWORD}:
                return self.reply(401)
            return self.reply(200, {"AccessToken": "session"})
        if "Token=" not in (self.headers.get("Authorization") or ""):
            return self.reply(401)
        if route == "/Auth/Keys" and method == "GET":
            return self.reply(200, {"Items": fake.jf_keys})
        if route == "/Auth/Keys" and method == "POST":
            fake.jf_keys.append({"AppName": "HolyArrs", "AccessToken": "jf-key"})
            return self.reply(204)
        self.reply(404)

    do_GET = do_POST = do_PUT = do_DELETE = handle_any


class Redirector(BaseHTTPRequestHandler):
    seen = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        Redirector.seen.append(dict(self.headers))
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    do_POST = do_GET


def serve(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class HolyArrsSetup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = serve(Handler)
        cls.server.fake = Fake()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.fake = self.server.fake
        self.fake.reset()

    def run_job(self, **env):
        values = {"ADMIN_USER": "admin", "ADMIN_PASSWORD": PASSWORD, "PROWLARR_API_KEY": "p" * 32,
                  "HOLYARRS_API_KEY": KEY, "HOLYARRS_URL": self.base, "PROWLARR_URL": self.base + "/prowlarr",
                  "JELLYFIN_URL": self.base + "/jellyfin", "QBITTORRENT_URL": self.base + "/qbit",
                  "NZBGET_URL": self.base + "/nzbget", "HOLYARRS_CALLBACK_URL": "http://holyarrs",
                  "WAIT_SECONDS": "1"}
        values.update(env)
        spec = importlib.util.spec_from_file_location("holyarrs_setup", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        out = io.StringIO()
        with patch.dict(os.environ, values), contextlib.redirect_stdout(out):
            spec.loader.exec_module(module)
            try:
                module.main()
                code = None
            except SystemExit as err:
                code = err.code
        return module, code, out.getvalue()

    def test_first_run_sets_everything_and_the_second_changes_nothing(self):
        module, code, out = self.run_job()
        self.assertIsNone(code)
        self.assertEqual(module.changed, 7, out)
        self.assertEqual([(f["kind"], f["path"]) for f in self.fake.folders],
                         [("movie", "/data/media/movies"), ("show", "/data/media/tv"), ("music", "/data/media/music")])
        qbit, nzbget = self.fake.downloaders
        self.assertEqual((qbit["kind"], qbit["username"], qbit["secret"], qbit["allow_local_network"]),
                         ("qbittorrent", "admin", PASSWORD, True))
        self.assertEqual(qbit["path_map"], [{"theirs": "/data/torrents", "ours": "/data/torrents"}])
        self.assertEqual(nzbget["path_map"], [{"theirs": "/data/usenet", "ours": "/data/usenet"}])
        self.assertEqual(self.fake.bridges[0]["callback_url"], "http://holyarrs")
        self.assertEqual(self.fake.servers[0]["token"], "jf-key")
        again, code, out = self.run_job()
        self.assertIsNone(code)
        self.assertEqual(again.changed, 0, out)
        self.assertNotIn(PASSWORD, out)
        self.assertNotIn(KEY, out)
        self.assertEqual(len(self.fake.jf_keys), 1)

    def test_drift_is_fixed_and_a_known_item_is_not_added_again(self):
        self.run_job()
        qbit = self.fake.downloaders[0]
        qbit.update(name="my qbit", url=f"HTTP://127.0.0.1:{self.server.server_port}/qbit/",
                    allow_local_network=False, category_shows="other", username="someone",
                    path_map=[{"theirs": "/elsewhere", "ours": "/elsewhere"}])
        self.fake.servers[0]["allow_local_network"] = False
        module, code, out = self.run_job()
        self.assertIsNone(code)
        self.assertEqual(module.changed, 2, out)
        self.assertEqual(len(self.fake.downloaders), 2)
        self.assertEqual(self.fake.downloaders[0]["name"], "my qbit")
        self.assertTrue(self.fake.downloaders[0]["allow_local_network"])
        self.assertEqual(self.fake.downloaders[0]["category_shows"], "holyarrs-tv")
        self.assertEqual(self.fake.downloaders[0]["username"], "admin")
        self.assertEqual(self.fake.downloaders[0]["path_map"], [{"theirs": "/data/torrents", "ours": "/data/torrents"}])
        self.assertTrue(self.fake.servers[0]["allow_local_network"])

    def bridge_writes(self):
        return [(m, p) for m, p, *_ in self.fake.calls if "/bridges" in p and m != "GET"]

    def test_a_prowlarr_link_with_an_error_is_checked_and_not_added_again(self):
        self.run_job()
        self.fake.bridges[0]["last_error"] = "refused"
        self.fake.calls.clear()
        module, code, out = self.run_job()
        self.assertEqual((code, module.changed, len(self.fake.bridges)), (None, 1, 1), out)
        self.assertIsNone(self.fake.bridges[0]["last_error"])
        self.assertEqual(self.bridge_writes(), [("POST", "/api/v1/bridges/1/check")])
        again, code, out = self.run_job()
        self.assertEqual(again.changed, 0, out)

    def test_a_prowlarr_link_that_stays_broken_is_made_again_in_place(self):
        self.run_job()
        self.fake.bridges[0]["last_error"] = "refused"
        self.fake.check_heals = False
        self.fake.calls.clear()
        module, code, out = self.run_job()
        self.assertEqual((code, module.changed, len(self.fake.bridges)), (None, 1, 1), out)
        self.assertEqual(self.bridge_writes(), [("POST", "/api/v1/bridges/1/check"), ("POST", "/api/v1/bridges")])
        self.assertEqual(self.fake.bridges[0]["id"], 1)
        self.assertIsNone(self.fake.bridges[0]["last_error"])

    def test_a_prowlarr_link_with_another_callback_is_repaired_without_a_second_row(self):
        self.run_job()
        self.fake.bridges[0]["callback_url"] = "http://elsewhere"
        module, code, out = self.run_job()
        self.assertEqual((code, module.changed, len(self.fake.bridges)), (None, 1, 1), out)
        self.assertEqual(self.fake.bridges[0]["callback_url"], "http://holyarrs")
        again, code, out = self.run_job()
        self.assertEqual(again.changed, 0, out)

    def test_a_prowlarr_link_that_cannot_be_repaired_fails_the_job(self):
        self.run_job()
        self.fake.bridges[0]["last_error"] = "refused"
        self.fake.check_heals = self.fake.link_heals = False
        module, code, out = self.run_job()
        self.assertIn("still not working", code)
        self.assertEqual(len(self.fake.bridges), 1)
        self.assertEqual(len(self.fake.servers), 1)

    def test_a_stored_sign_in_that_stopped_working_is_written_again(self):
        self.run_job()
        self.fake.tests_ok["jellyfin"] = False
        self.fake.jf_keys[0]["AccessToken"] = "rotated"
        module, code, out = self.run_job()
        self.assertEqual((module.changed, self.fake.servers[0]["token"]), (1, "rotated"), out)

    def test_a_downloader_that_refuses_the_login_fails_the_job_but_the_rest_is_set(self):
        self.fake.tests_ok["nzbget"] = False
        module, code, out = self.run_job()
        self.assertIn("NZBGet refuses the ADMIN_USER sign-in", code)
        self.assertEqual(len(self.fake.bridges) + len(self.fake.servers), 2)

    def test_a_folder_of_the_wrong_kind_is_reported_and_the_others_are_added(self):
        self.fake.folders.append({"id": 1, "kind": "music", "path": "/data/media/movies/"})
        module, code, out = self.run_job()
        self.assertIn("'music' folder in HolyArrs, it should be 'movie'", code)
        self.assertEqual(len(self.fake.folders), 3)
        self.assertEqual(len(self.fake.downloaders), 2)

    def test_a_downloader_of_another_kind_at_the_address_is_reported(self):
        self.fake.downloaders.append({"id": 1, "kind": "sabnzbd", "name": "x", "url": self.base + "/qbit"})
        module, code, out = self.run_job()
        self.assertIn("is a 'sabnzbd' downloader in HolyArrs, it should be 'qbittorrent'", code)

    def test_a_wrong_api_key_stops_the_job_at_once(self):
        _, code, out = self.run_job(HOLYARRS_API_KEY="hak_" + "B" * 43)
        self.assertIn("HTTP 401", code)
        self.assertEqual(self.fake.folders, [])

    def test_a_malformed_key_never_reaches_the_network(self):
        for key in ("", "hak_short", "hak_" + "A" * 44, KEY + "\n"):
            self.fake.calls.clear()
            _, code, _ = self.run_job(HOLYARRS_API_KEY=key)
            self.assertIn("HOLYARRS_API_KEY must be", code, key)
            self.assertEqual(self.fake.calls, [])

    def test_a_missing_setting_never_reaches_the_network(self):
        for name in ("ADMIN_USER", "ADMIN_PASSWORD", "PROWLARR_API_KEY"):
            self.fake.calls.clear()
            _, code, _ = self.run_job(**{name: ""})
            self.assertIn("must be set", code)
            self.assertEqual(self.fake.calls, [])

    def test_answers_in_the_wrong_shape_are_reported_not_trusted(self):
        for answer in ({"raw": b"<html>"}, {"body": {"library_folders": {"a": 1}}}, {"body": {"library_folders": [1]}},
                       {"body": []}):
            self.fake.reset()
            self.fake.override["/api/v1/library-folders"] = dict(status=200, **answer)
            module, code, out = self.run_job()
            self.assertIn("[holyarrs]", code, answer)
            self.assertEqual(module.changed, 4, out)

    def test_a_saved_item_without_an_id_is_reported(self):
        self.fake.override["/api/v1/bridges"] = {"status": 200, "body": {"bridges": []}}
        module, code, out = self.run_job()
        self.assertIn("unexpected answer when saving the Prowlarr link", code)
        self.assertEqual(len(self.fake.servers), 1)

    def test_an_oversized_answer_is_refused(self):
        self.fake.override["/api/v1/library-folders"] = {"status": 200, "raw": b"[" + b" " * 4_000_001 + b"]"}
        _, code, out = self.run_job()
        self.assertIn("larger than", code)

    def test_a_redirect_is_never_followed_with_the_key(self):
        other = serve(Redirector)
        Redirector.seen.clear()
        self.addCleanup(other.server_close)
        self.addCleanup(other.shutdown)
        target = f"http://127.0.0.1:{other.server_port}/stolen"
        self.fake.override["/api/v1/library-folders"] = {"status": 302, "headers": {"Location": target}}
        _, code, out = self.run_job()
        self.assertIn("HTTP 302", code)
        self.assertEqual(Redirector.seen, [])

    def test_jellyfin_answers_that_cannot_give_a_key_are_reported(self):
        for answers in ({"/jellyfin/Users/AuthenticateByName": {"status": 200, "body": {}}},
                        {"/jellyfin/Users/AuthenticateByName": {"status": 200, "body": [1]}},
                        {"/jellyfin/Users/AuthenticateByName": {"status": 401}},
                        {"/jellyfin/Auth/Keys": {"status": 200, "body": {"Items": [{"AppName": "HolyArrs"}]}}},
                        {"/jellyfin/Auth/Keys": {"status": 200, "body": {"Items": "none"}}}):
            self.fake.reset()
            self.fake.override.update(answers)
            module, code, out = self.run_job()
            self.assertIn("[holyarrs]", code, answers)
            self.assertEqual(self.fake.servers, [], answers)
            self.assertEqual(len(self.fake.downloaders), 2)

    def test_a_service_that_never_answers_stops_the_job(self):
        with patch("time.sleep"):
            _, code, _ = self.run_job(PROWLARR_URL="http://127.0.0.1:1", WAIT_SECONDS="0")
        self.assertIn("[prowlarr] not answering", code)


if __name__ == "__main__":
    unittest.main()
