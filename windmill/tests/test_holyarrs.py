"""The HolyArrs setup job against a stand-in for HolyArrs, Jellyfin and Prowlarr.

    python3 -m unittest discover -s k8s/apps/arr/setup

Run from the repository root.
"""

import base64
import contextlib
import importlib.util
import io
import json
import os
import pathlib
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

SCRIPT = pathlib.Path(__file__).parents[2] / "k8s/apps/arr/setup/holyarrs.py"
KEY = "hak_" + "A" * 43
PASSWORD = "pass word"
PROWLARR_KEY = "p" * 32
NZBGET_DEFAULT = ("nzbget", "tegbzn6789")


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
        self.wizard_done = False
        self.jf_user = None
        self.libraries = []
        self.host = {"id": 1, "authenticationMethod": "none", "username": "", "apiKey": "x"}
        self.tags, self.proxies, self.apps, self.proxy_kind = [], [], [], True
        self.prefs = {"save_path": "/downloads", "temp_path_enabled": True, "auto_tmm_enabled": False,
                      "torrent_changed_tmm_enabled": False, "save_path_changed_tmm_enabled": False,
                      "category_changed_tmm_enabled": False}
        self.categories = {"tv": {"savePath": "/data/torrents/tv"}}
        self.torrents = []
        self.qbit_login = ("admin", PASSWORD)
        self.nzb_login = NZBGET_DEFAULT
        self.nzb_conf = {"ControlUsername": "nzbget", "ControlPassword": "tegbzn6789", "DestDir": "/downloads",
                         "InterDir": "/downloads/inter", "Category1.Name": "Movies", "Category2.Name": "Series",
                         "Category3.Name": "Music", "Category4.Name": "Software"}
        self.nzb_restart_fails = False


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
        raw = self.rfile.read(length) if length else b""
        if "x-www-form-urlencoded" in (self.headers.get("Content-Type") or ""):
            body = {k: v[0] for k, v in urllib.parse.parse_qs(raw.decode()).items()}
        else:
            body = json.loads(raw) if raw else None
        path, method = self.path.split("?")[0], self.command
        query = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).items()}
        fake.calls.append((method, self.path, self.headers.get("X-Api-Key"), body))
        if path in fake.override:
            return self.reply(**fake.override[path])
        if path.startswith("/jellyfin/"):
            return self.jellyfin(fake, method, path, body, query)
        if path.startswith("/prowlarr/"):
            return self.prowlarr(fake, method, path[len("/prowlarr"):], body)
        if path.startswith("/qbit/api/"):
            return self.qbit(fake, method, path[len("/qbit"):], body, query)
        if path == "/nzbget/jsonrpc":
            return self.nzbget(fake, body)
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
                signed_in = fake.nzb_login == ("admin", PASSWORD) if row["kind"] == "nzbget" else True
                return self.reply(200, {"ok": fake.tests_ok[row["kind"]] and signed_in})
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

    def jellyfin(self, fake, method, path, body, query):
        route = path[len("/jellyfin"):]
        if route == "/System/Info/Public":
            return self.reply(200, {"StartupWizardCompleted": fake.wizard_done})
        if route.startswith("/Startup/"):
            if fake.wizard_done:
                return self.reply(401)
            if route == "/Startup/User" and method == "POST":
                fake.jf_user = body
            if route == "/Startup/Complete":
                fake.wizard_done = True
            return self.reply(204 if method == "POST" else 200, {} if method == "GET" else None)
        if route == "/Users/AuthenticateByName":
            user = fake.jf_user or {"Name": "admin", "Password": PASSWORD}
            if not fake.wizard_done or body != {"Username": user["Name"], "Pw": user["Password"]}:
                return self.reply(401)
            return self.reply(200, {"AccessToken": "session"})
        if "Token=" not in (self.headers.get("Authorization") or ""):
            return self.reply(401)
        if route == "/Library/VirtualFolders" and method == "GET":
            return self.reply(200, fake.libraries)
        if route == "/Library/VirtualFolders" and method == "POST":
            fake.libraries.append({"Name": query["name"], "CollectionType": query["collectionType"],
                                   "Locations": [query["paths"]]})
            return self.reply(204)
        if route == "/Auth/Keys" and method == "GET":
            return self.reply(200, {"Items": fake.jf_keys})
        if route == "/Auth/Keys" and method == "POST":
            fake.jf_keys.append({"AppName": "HolyArrs", "AccessToken": "jf-key"})
            return self.reply(204)
        if route.startswith("/Auth/Keys/") and method == "DELETE":
            gone = urllib.parse.unquote(route[len("/Auth/Keys/"):])
            fake.jf_keys[:] = [k for k in fake.jf_keys if k["AccessToken"] != gone]
            return self.reply(204)
        self.reply(404)

    def prowlarr(self, fake, method, route, body):
        if route == "/login":
            ok = fake.host["authenticationMethod"] == "forms" and body == {
                "username": "admin", "password": fake.host.get("password", PASSWORD)}
            return self.reply(302, headers={"Location": "/" if ok else "/login?loginFailed=true"})
        if self.headers.get("X-Api-Key") != PROWLARR_KEY:
            return self.reply(401)
        if route == "/api/v1/config/host":
            return self.reply(200, fake.host)
        if route == "/api/v1/config/host/1" and method == "PUT":
            fake.host.update(body)
            return self.reply(200, fake.host)
        if route == "/api/v1/tag":
            if method == "POST":
                fake.tags.append({"id": len(fake.tags) + 1, **body})
                return self.reply(201, fake.tags[-1])
            return self.reply(200, fake.tags)
        if route == "/api/v1/indexerProxy/schema":
            kinds = [{"implementation": "Http"}] + ([{"implementation": "FlareSolverr", "fields": [
                {"name": "host", "value": "http://localhost:8191/"}, {"name": "requestTimeout", "value": 60},
                {"name": "other", "value": "kept"}]}] if fake.proxy_kind else [])
            return self.reply(200, kinds)
        if route == "/api/v1/indexerProxy":
            if method == "POST":
                fake.proxies.append({"id": len(fake.proxies) + 1, **body})
                return self.reply(201, fake.proxies[-1])
            return self.reply(200, fake.proxies)
        if route.startswith("/api/v1/indexerProxy/") and method == "PUT":
            fake.proxies[0].update(body)
            return self.reply(200, fake.proxies[0])
        if route == "/api/v1/applications":
            return self.reply(200, fake.apps)
        if route.startswith("/api/v1/applications/") and method == "DELETE":
            gone = int(route.rsplit("/", 1)[1])
            fake.apps[:] = [a for a in fake.apps if a["id"] != gone]
            return self.reply(200, {})
        self.reply(404)

    def qbit(self, fake, method, route, body, query):
        if route == "/api/v2/auth/login":
            if (body["username"], body["password"]) != fake.qbit_login:
                return self.reply(200, raw=b"Fails.")
            return self.reply(200, raw=b"Ok.", headers={"Set-Cookie": "SID=abc; HttpOnly; path=/"})
        if "SID=abc" not in (self.headers.get("Cookie") or ""):
            return self.reply(403)
        if route == "/api/v2/app/preferences":
            return self.reply(200, fake.prefs)
        if route == "/api/v2/app/setPreferences":
            fake.prefs.update(json.loads(body["json"]))
            return self.reply(200, raw=b"")
        if route == "/api/v2/torrents/categories":
            return self.reply(200, fake.categories)
        if route in ("/api/v2/torrents/createCategory", "/api/v2/torrents/editCategory"):
            fake.categories[body["category"]] = {"savePath": body["savePath"]}
            return self.reply(200, raw=b"")
        if route == "/api/v2/torrents/removeCategories":
            fake.categories.pop(body["categories"], None)
            return self.reply(200, raw=b"")
        if route == "/api/v2/torrents/info":
            return self.reply(200, [t for t in fake.torrents if t["category"] == query["category"]])
        self.reply(404)

    def nzbget(self, fake, body):
        cred = base64.b64decode((self.headers.get("Authorization") or "Basic ").split()[1]).decode()
        if tuple(cred.split(":", 1)) != fake.nzb_login:
            return self.reply(401)
        method = body["method"]
        if method == "version":
            return self.reply(200, {"result": "21.1"})
        if method == "config":
            return self.reply(200, {"result": [{"Name": k, "Value": v} for k, v in fake.nzb_conf.items()]})
        if method == "saveconfig":
            fake.nzb_conf = {o["Name"]: o["Value"] for o in body["params"][0] if o["Value"] != ""}
            return self.reply(200, {"result": True})
        if method == "reload":
            if not fake.nzb_restart_fails:
                fake.nzb_login = (fake.nzb_conf["ControlUsername"], fake.nzb_conf["ControlPassword"])
            return self.reply(200, {"result": True})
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
        self.sleep = lambda seconds: None

    def run_job(self, **env):
        values = {"ADMIN_USER": "admin", "ADMIN_PASSWORD": PASSWORD, "PROWLARR_API_KEY": PROWLARR_KEY,
                  "HOLYARRS_API_KEY": KEY, "HOLYARRS_URL": self.base, "PROWLARR_URL": self.base + "/prowlarr",
                  "JELLYFIN_URL": self.base + "/jellyfin", "QBITTORRENT_URL": self.base + "/qbit",
                  "NZBGET_URL": self.base + "/nzbget", "FLARESOLVERR_URL": self.base + "/flaresolverr",
                  "HOLYARRS_CALLBACK_URL": "http://holyarrs",
                  "WAIT_SECONDS": "1"}
        values.update(env)
        spec = importlib.util.spec_from_file_location("holyarrs_setup", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        out = io.StringIO()
        with patch.dict(os.environ, values), patch("time.sleep", self.sleep), contextlib.redirect_stdout(out):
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
        self.assertEqual([(f["kind"], f["path"]) for f in self.fake.folders],
                         [("movie", "/data/media/movies"), ("show", "/data/media/tv"), ("music", "/data/media/music")])
        qbit, nzbget = self.fake.downloaders
        self.assertEqual((qbit["kind"], qbit["username"], qbit["secret"], qbit["allow_local_network"]),
                         ("qbittorrent", "admin", PASSWORD, True))
        self.assertEqual(qbit["path_map"], [{"theirs": "/data/torrents", "ours": "/data/torrents"}])
        self.assertEqual(nzbget["path_map"], [{"theirs": "/data/usenet", "ours": "/data/usenet"}])
        self.assertEqual(self.fake.bridges[0]["callback_url"], "http://holyarrs")
        self.assertEqual(self.fake.servers[0]["token"], "jf-key")
        self.assertEqual(self.fake.jf_user, {"Name": "admin", "Password": PASSWORD})
        self.assertEqual([(l["Name"], l["CollectionType"], l["Locations"]) for l in self.fake.libraries],
                         [("Movies", "movies", ["/data/media/movies"]), ("Shows", "tvshows", ["/data/media/tv"]),
                          ("Music", "music", ["/data/media/music"])])
        again, code, out = self.run_job()
        self.assertIsNone(code)
        self.assertEqual(again.changed, 0, out)
        self.assertIn("done: 0 changes", out)
        self.assertNotIn(PASSWORD, out)
        self.assertNotIn(KEY, out)
        self.assertEqual((len(self.fake.jf_keys), len(self.fake.libraries), len(self.fake.proxies)), (1, 3, 1))

    def test_the_jellyfin_key_the_old_script_made_is_removed_after_holyarrs_has_its_own(self):
        self.fake.wizard_done = True
        self.fake.jf_user = {"Name": "admin", "Password": PASSWORD}
        self.fake.jf_keys.append({"AppName": "homelab", "AccessToken": "old/key+1"})
        self.fake.jf_keys.append({"AppName": "Homelab", "AccessToken": "other"})
        module, code, out = self.run_job()
        self.assertIsNone(code, out)
        self.assertEqual(sorted(k["AppName"] for k in self.fake.jf_keys), ["HolyArrs", "Homelab"])
        self.assertIn("[jellyfin] API key homelab removed: set", out)
        writes = [(m, p) for m, p, *_ in self.fake.calls if p.startswith("/jellyfin/Auth/Keys") and m != "GET"]
        self.assertEqual(writes, [("POST", "/jellyfin/Auth/Keys?app=HolyArrs"), ("DELETE", "/jellyfin/Auth/Keys/old%2Fkey%2B1")])
        self.assertEqual(self.fake.servers[0]["token"], "jf-key")
        again, code, out = self.run_job()
        self.assertEqual(again.changed, 0, out)

    def test_jellyfin_keys_in_an_error_answer_never_reach_the_log_or_the_exit_message(self):
        self.fake.wizard_done = True
        self.fake.jf_user = {"Name": "admin", "Password": PASSWORD}
        self.fake.jf_keys.append({"AppName": "homelab", "AccessToken": "oldtoken42"})
        self.fake.override["/jellyfin/Auth/Keys/oldtoken42"] = {"status": 500, "raw": b"oldtoken42 jf-key"}
        module, code, out = self.run_job()
        self.assertIn("HTTP 500", code + out)
        for secret in ("oldtoken42", "jf-key"):
            self.assertNotIn(secret, code)
            self.assertNotIn(secret, out)

    def test_the_old_jellyfin_key_is_kept_when_holyarrs_cannot_get_its_own(self):
        self.fake.wizard_done = True
        self.fake.jf_user = {"Name": "admin", "Password": PASSWORD}
        self.fake.jf_keys.append({"AppName": "homelab", "AccessToken": "old"})
        self.fake.override["/jellyfin/Auth/Keys"] = {"status": 200, "body": {"Items": [{"AppName": "homelab", "AccessToken": "old"}]}}
        module, code, out = self.run_job()
        self.assertIn("Jellyfin has no API key named HolyArrs", code)
        self.assertEqual([c for c in self.fake.calls if c[0] == "DELETE" and "/Auth/Keys" in c[1]], [])

    def test_first_run_signs_nzbget_in_before_holyarrs_is_given_its_login(self):
        self.run_job()
        writes = [(m, p) for m, p, *_ in self.fake.calls if m != "GET" and p in ("/nzbget/jsonrpc", "/api/v1/downloaders")]
        self.assertLess(writes.index(("POST", "/nzbget/jsonrpc")), writes.index(("POST", "/api/v1/downloaders")))
        self.assertEqual(self.fake.nzb_login, ("admin", PASSWORD))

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

    def test_a_downloader_that_is_still_restarting_is_tested_again_before_the_job_fails(self):
        self.fake.tests_ok["nzbget"] = False
        slept = []

        def sleep(seconds):
            slept.append(seconds)
            self.fake.tests_ok["nzbget"] = len(slept) >= 3

        self.sleep = sleep
        module, code, out = self.run_job()
        self.assertIsNone(code, out)
        self.assertEqual(len(slept), 3)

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
            self.assertEqual((len(self.fake.downloaders), len(self.fake.bridges), len(self.fake.servers)), (2, 1, 1), out)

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

    def test_jellyfin_first_run_is_not_repeated_and_only_a_missing_library_is_added(self):
        self.fake.wizard_done = True
        self.fake.libraries.append({"Name": "Movies", "CollectionType": "movies", "Locations": ["/data/media/movies"]})
        module, code, out = self.run_job()
        self.assertIsNone(code, out)
        self.assertEqual([l["Name"] for l in self.fake.libraries], ["Movies", "Shows", "Music"])
        self.assertFalse([c for c in self.fake.calls if c[1].startswith("/jellyfin/Startup")])

    def test_a_jellyfin_admin_with_another_password_is_reported_and_the_rest_is_set(self):
        self.fake.wizard_done = True
        self.fake.jf_user = {"Name": "admin", "Password": "made first"}
        module, code, out = self.run_job()
        self.assertIn("[holyarrs] POST /Users/AuthenticateByName: HTTP 401", code)
        self.assertIn("Dashboard > Users", code)
        self.assertEqual(self.fake.libraries + self.fake.servers + self.fake.jf_keys, [])
        self.assertEqual((len(self.fake.downloaders), len(self.fake.bridges), len(self.fake.proxies)), (2, 1, 1))

    def test_jellyfin_answers_in_the_wrong_shape_are_reported(self):
        for answers in ({"/jellyfin/System/Info/Public": {"status": 200, "body": [1]}},
                        {"/jellyfin/Library/VirtualFolders": {"status": 200, "body": {"Name": "Movies"}}},
                        {"/jellyfin/Library/VirtualFolders": {"status": 200, "body": [1]}}):
            self.fake.reset()
            self.fake.override.update(answers)
            module, code, out = self.run_job()
            self.assertIn("[holyarrs] unexpected answer", code, answers)
            self.assertEqual(self.fake.servers, [], answers)

    def test_prowlarr_gets_a_login_and_a_flaresolverr_proxy_with_its_tag(self):
        self.run_job()
        self.assertEqual((self.fake.host["authenticationMethod"], self.fake.host["username"],
                          self.fake.host["password"]), ("forms", "admin", PASSWORD))
        proxy = self.fake.proxies[0]
        fields = {f["name"]: f["value"] for f in proxy["fields"]}
        self.assertEqual((proxy["name"], proxy["tags"], fields["host"], fields["requestTimeout"], fields["other"]),
                         ("FlareSolverr", [1], self.base + "/flaresolverr/", 60, "kept"))
        self.assertEqual(self.fake.tags, [{"id": 1, "label": "flaresolverr"}])

    def test_prowlarr_drift_is_fixed_without_a_second_tag_or_proxy(self):
        self.run_job()
        self.fake.host.update(username="someone")
        self.fake.proxies[0]["tags"] = []
        self.fake.proxies[0]["fields"][0]["value"] = "http://elsewhere/"
        module, code, out = self.run_job()
        self.assertEqual((code, module.changed), (None, 2), out)
        self.assertEqual((len(self.fake.tags), len(self.fake.proxies)), (1, 1))
        self.assertEqual((self.fake.host["username"], self.fake.proxies[0]["tags"]), ("admin", [1]))
        again, code, out = self.run_job()
        self.assertEqual(again.changed, 0, out)

    def test_a_prowlarr_login_that_the_form_refuses_is_written_again(self):
        self.run_job()
        self.fake.host["authenticationMethod"] = "none"
        module, code, out = self.run_job()
        self.assertEqual((code, module.changed, self.fake.host["authenticationMethod"]), (None, 1, "forms"), out)

    def test_a_prowlarr_form_login_with_another_stored_password_is_rewritten(self):
        self.run_job()
        self.fake.host["password"] = "stored before"
        self.fake.calls.clear()
        module, code, out = self.run_job()
        self.assertEqual((code, module.changed), (None, 1), out)
        self.assertEqual(self.fake.host["password"], PASSWORD)
        self.assertIn("[prowlarr] login: set", out)
        again, code, out = self.run_job()
        self.assertEqual(again.changed, 0, out)

    def test_prowlarr_applications_of_the_old_apps_go_and_the_holyarrs_ones_stay(self):
        self.fake.apps[:] = [
            {"id": 1, "name": "Sonarr", "implementation": "Sonarr"},
            {"id": 2, "name": "Radarr", "implementation": "Radarr"},
            {"id": 3, "name": "Lidarr", "implementation": "Lidarr"},
            {"id": 4, "name": "HolyArrs Sonarr", "implementation": "Sonarr"},
            {"id": 5, "name": "HolyArrs Radarr", "implementation": "Radarr"},
            {"id": 6, "name": "HolyArrs Lidarr", "implementation": "Lidarr"},
            {"id": 7, "name": "Sonarr", "implementation": "Radarr"},
            {"id": 8, "name": "sonarr", "implementation": "Sonarr"},
        ]
        module, code, out = self.run_job()
        self.assertIsNone(code, out)
        self.assertEqual([a["id"] for a in self.fake.apps], [4, 5, 6, 7, 8])
        again, code, out = self.run_job()
        self.assertEqual(again.changed, 0, out)
        self.assertEqual(len(self.fake.apps), 5)

    def test_a_prowlarr_application_that_cannot_be_told_apart_is_reported_not_deleted(self):
        self.fake.override["/prowlarr/api/v1/applications"] = {"status": 200, "body": [
            {"name": "Sonarr", "implementation": "Sonarr"}]}
        module, code, out = self.run_job()
        self.assertIn("unexpected answer when saving the Prowlarr application Sonarr", code)
        self.assertNotIn("DELETE", [c[0] for c in self.fake.calls])
        self.fake.override["/prowlarr/api/v1/applications"] = {"status": 200, "body": {"a": 1}}
        module, code, out = self.run_job()
        self.assertIn("no list of applications", code)

    def test_prowlarr_that_refuses_the_key_or_lacks_flaresolverr_is_reported_and_holyarrs_is_still_set(self):
        _, code, out = self.run_job(PROWLARR_API_KEY="q" * 32)
        self.assertIn("[prowlarr] GET /config/host: HTTP 401", code)
        self.assertEqual(len(self.fake.downloaders), 2)
        self.fake.reset()
        self.fake.proxy_kind = False
        _, code, out = self.run_job()
        self.assertIn("[prowlarr] Prowlarr has no FlareSolverr proxy kind", code)
        self.assertEqual(self.fake.proxies, [])
        self.assertEqual(self.fake.host["authenticationMethod"], "forms")

    def test_qbittorrent_settings_and_only_the_unused_old_category_go(self):
        self.fake.categories.update(movies={"savePath": "/data/torrents/movies"}, music={"savePath": "/x"})
        self.fake.torrents.append({"category": "movies"})
        module, code, out = self.run_job()
        self.assertIn("[qbittorrent] old category movies is in use, kept", out)
        self.assertIn("[qbittorrent] unused category music removed: set", out)
        self.assertNotIn("category movies removed", out)
        self.assertEqual(self.fake.prefs["save_path"], "/data/torrents")
        self.assertEqual((self.fake.prefs["temp_path_enabled"], self.fake.prefs["auto_tmm_enabled"],
                          self.fake.prefs["category_changed_tmm_enabled"]), (False, True, True))
        self.assertEqual(self.fake.categories, {
            "movies": {"savePath": "/data/torrents/movies"},
            "holyarrs-movies": {"savePath": "/data/torrents/holyarrs-movies"},
            "holyarrs-tv": {"savePath": "/data/torrents/holyarrs-tv"},
            "holyarrs-music": {"savePath": "/data/torrents/holyarrs-music"}})

    def test_a_qbittorrent_category_with_another_path_is_edited_not_added_again(self):
        self.run_job()
        self.fake.categories["holyarrs-tv"]["savePath"] = "/elsewhere"
        module, code, out = self.run_job()
        self.assertEqual((code, module.changed, len(self.fake.categories)), (None, 1, 3), out)
        self.assertEqual(self.fake.categories["holyarrs-tv"]["savePath"], "/data/torrents/holyarrs-tv")

    def test_a_qbittorrent_that_refuses_the_login_is_reported_and_the_rest_is_set(self):
        self.fake.qbit_login = ("admin", PASSWORD + "-wrong")
        module, code, out = self.run_job()
        self.assertIn("[qbittorrent] login refused", code)
        self.assertEqual(self.fake.prefs["save_path"], "/downloads")
        self.assertEqual(self.fake.nzb_login, ("admin", PASSWORD))
        self.assertEqual(len(self.fake.servers), 1)
        self.fake.reset()
        self.fake.override["/qbit/api/v2/auth/login"] = {"status": 401}
        _, code, out = self.run_job()
        self.assertIn("downloads Pod running", code)

    def test_qbittorrent_answers_in_the_wrong_shape_are_reported(self):
        for route in ("/qbit/api/v2/app/preferences", "/qbit/api/v2/torrents/categories"):
            self.fake.reset()
            self.fake.override[route] = {"status": 200, "body": [1]}
            _, code, out = self.run_job()
            self.assertIn("[qbittorrent] unexpected answer", code, route)
            self.assertEqual(len(self.fake.servers), 1)
        self.fake.reset()
        self.fake.categories["tv"] = {"savePath": "x"}
        self.fake.override["/qbit/api/v2/torrents/info"] = {"status": 200, "body": {"a": 1}}
        _, code, out = self.run_job()
        self.assertIn("unexpected answer: qBittorrent's torrent list", code)
        self.assertIn("tv", self.fake.categories)

    def test_nzbget_keeps_its_login_folders_and_categories(self):
        self.run_job()
        conf = self.fake.nzb_conf
        self.assertEqual((conf["ControlUsername"], conf["ControlPassword"]), ("admin", PASSWORD))
        self.assertEqual((conf["DestDir"], conf["InterDir"]), ("/data/usenet/completed", "/data/usenet/intermediate"))
        self.assertEqual([conf.get(f"Category{i}.Name") for i in range(1, 5)],
                         ["holyarrs-movies", "holyarrs-tv", "holyarrs-music", None])
        self.assertNotIn("Server1.Host", conf)

    def test_nzbget_gets_the_usenet_server_from_the_optional_keys(self):
        module, code, out = self.run_job(USENET_HOST="news.example", USENET_USER="u", USENET_PASSWORD="s3 cret",
                                         USENET_PORT="119", USENET_SSL="no", USENET_CONNECTIONS="4")
        conf = self.fake.nzb_conf
        self.assertEqual((conf["Server1.Host"], conf["Server1.Name"], conf["Server1.Port"], conf["Server1.Encryption"],
                          conf["Server1.Username"], conf["Server1.Password"], conf["Server1.Connections"],
                          conf["Server1.Active"]), ("news.example", "news.example", "119", "no", "u", "s3 cret", "4", "yes"))
        self.assertNotIn("s3 cret", out)
        self.assertEqual(conf["Server1.Encryption"], "no")
        again, code, out = self.run_job(USENET_HOST="news.example", USENET_USER="u", USENET_PASSWORD="s3 cret",
                                        USENET_PORT="119", USENET_SSL="no", USENET_CONNECTIONS="4")
        self.assertEqual(again.changed, 0, out)
        self.fake.reset()
        self.run_job(USENET_HOST="news.example")
        self.assertEqual((self.fake.nzb_conf["Server1.Port"], self.fake.nzb_conf["Server1.Encryption"],
                          self.fake.nzb_conf["Server1.Connections"]), ("563", "yes", "8"))

    def test_usenet_ssl_accepts_yes_no_true_false_1_0_in_any_case(self):
        for word, stored in (("yes", "yes"), ("YES", "yes"), ("true", "yes"), ("True", "yes"), ("1", "yes"),
                             ("no", "no"), ("No", "no"), ("false", "no"), ("FALSE", "no"), ("0", "no")):
            self.fake.reset()
            module, code, out = self.run_job(USENET_HOST="news.example", USENET_SSL=word)
            self.assertIsNone(code, word)
            self.assertEqual(self.fake.nzb_conf["Server1.Encryption"], stored, word)

    def test_secrets_in_an_error_answer_never_reach_the_log_or_the_exit_message(self):
        everything = " ".join([PASSWORD, PROWLARR_KEY, KEY, "s3 cret"])
        for route in ("/api/v1/library-folders", "/prowlarr/api/v1/config/host"):
            self.fake.reset()
            self.fake.override[route] = {"status": 500, "raw": everything.encode()}
            module, code, out = self.run_job(USENET_HOST="news.example", USENET_USER="u", USENET_PASSWORD="s3 cret")
            self.assertIn("HTTP 500", code, route)
            for secret in (PASSWORD, PROWLARR_KEY, KEY, "s3 cret"):
                self.assertNotIn(secret, code, route)
                self.assertNotIn(secret, out, route)

    def test_hostile_usenet_values_never_reach_the_network(self):
        for env in ({"USENET_HOST": "news\nServer2.Host=evil"}, {"USENET_HOST": "h", "USENET_PORT": "0"},
                    {"USENET_HOST": "h", "USENET_PORT": "65536"}, {"USENET_HOST": "h", "USENET_PORT": "56a"},
                    {"USENET_HOST": "h", "USENET_PORT": "\u0663"}, {"USENET_HOST": "h", "USENET_PORT": " 563"},
                    {"USENET_HOST": "h", "USENET_CONNECTIONS": "1000"}, {"USENET_HOST": "h", "USENET_SSL": "maybe"},
                    {"USENET_HOST": "h", "USENET_SSL": "2"}, {"USENET_HOST": "h", "USENET_SSL": " yes"},
                    {"USENET_HOST": "h", "USENET_SSL": "yes\n"}, {"USENET_HOST": "h", "USENET_PASSWORD": "a\rb"},
                    {"USENET_USER": "a\nb"}):
            self.fake.calls.clear()
            _, code, _ = self.run_job(**env)
            self.assertIn("USENET_", code, env)
            self.assertEqual(self.fake.calls, [], env)

    def test_nzbget_with_a_login_neither_known_is_reported_and_holyarrs_is_told(self):
        self.fake.nzb_login = ("someone", "else")
        module, code, out = self.run_job()
        self.assertIn("[nzbget] login failed with ADMIN_USER and with the image's default", code)
        self.assertIn("NZBGet refuses the ADMIN_USER sign-in", code)
        self.assertEqual(len(self.fake.servers), 1)

    def test_nzbget_that_never_comes_back_after_its_settings_is_reported(self):
        self.fake.nzb_restart_fails = True
        ticks = iter(range(0, 10_000, 50))
        with patch("time.sleep"), patch("time.time", lambda: next(ticks)):
            module, code, out = self.run_job()
        self.assertIn("[nzbget] did not come back", code)

    def test_nzbget_answers_in_the_wrong_shape_are_reported(self):
        for answer in ({"status": 200, "raw": b"<html>"}, {"status": 200, "body": {"result": {"a": 1}}},
                       {"status": 200, "body": {"result": [{"Value": "x"}]}}, {"status": 200, "body": [1]}):
            self.fake.reset()
            self.fake.override["/nzbget/jsonrpc"] = answer
            _, code, out = self.run_job()
            self.assertIn("[nzbget]", code, answer)
            self.assertEqual(len(self.fake.servers), 1, answer)

    def test_a_service_that_never_answers_stops_the_job(self):
        with patch("time.sleep"):
            _, code, _ = self.run_job(PROWLARR_URL="http://127.0.0.1:1", WAIT_SECONDS="0")
        self.assertIn("[prowlarr] not answering", code)


if __name__ == "__main__":
    unittest.main()
