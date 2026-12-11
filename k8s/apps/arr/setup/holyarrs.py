#!/usr/bin/env python3
"""Sets up the media stack through the apps' own APIs: Jellyfin's first run
and libraries, Prowlarr's login and FlareSolverr, qBittorrent's and NZBGet's
settings, and HolyArrs's folders, downloaders, Prowlarr source and Jellyfin
server. A second run changes nothing.
"""

import base64
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

USER = os.environ.get("ADMIN_USER", "")
PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
PROWLARR_KEY = os.environ.get("PROWLARR_API_KEY", "")
HOLYARRS_KEY = os.environ.get("HOLYARRS_API_KEY", "")

HOLYARRS = os.environ.get("HOLYARRS_URL", "http://holyarrs")
CALLBACK = os.environ.get("HOLYARRS_CALLBACK_URL", "http://holyarrs")
PROWLARR = os.environ.get("PROWLARR_URL", "http://prowlarr")
JELLYFIN = os.environ.get("JELLYFIN_URL", "http://jellyfin")
FLARESOLVERR = os.environ.get("FLARESOLVERR_URL", "http://flaresolverr:8191")
USENET = {name: os.environ.get(f"USENET_{name}", "") for name in
          ("HOST", "PORT", "SSL", "USER", "PASSWORD", "CONNECTIONS")}

MAX_BODY = 4_000_000
WAIT = int(os.environ.get("WAIT_SECONDS", "600"))
FOLDERS = (("movie", "/data/media/movies"), ("show", "/data/media/tv"), ("music", "/data/media/music"))
CATEGORIES = {"category_movies": "holyarrs-movies", "category_shows": "holyarrs-tv",
              "category_music": "holyarrs-music"}
QBIT = {"name": "qBittorrent", "kind": "qbittorrent", "url": os.environ.get("QBITTORRENT_URL", "http://downloads:8080"),
        "path": "/data/torrents"}
NZB = {"name": "NZBGet", "kind": "nzbget", "url": os.environ.get("NZBGET_URL", "http://downloads:6789"),
       "path": "/data/usenet"}
DOWNLOADERS = (QBIT, NZB)
OLD_CATEGORIES = ("tv", "movies", "music")
JELLYFIN_LIBRARIES = (("Movies", "movies", "/data/media/movies"), ("Shows", "tvshows", "/data/media/tv"),
                      ("Music", "music", "/data/media/music"))
OLD_APPS = ("Sonarr", "Radarr", "Lidarr")
OLD_JELLYFIN_KEY = "homelab"
SSL_WORDS = {"yes": "yes", "true": "yes", "1": "yes", "no": "no", "false": "no", "0": "no"}
NZBGET_DEFAULT_LOGIN = ("nzbget", "tegbzn6789")
JELLYFIN_AUTH = 'MediaBrowser Client="HolyArrs setup", Device="holyarrs-setup", DeviceId="holyarrs-setup", Version="1"'

changed = 0
failures = []


SEEN_TOKENS = set()  # Jellyfin API keys read at run time


def redact(text):
    for secret in (PASSWORD, PROWLARR_KEY, HOLYARRS_KEY, USENET["PASSWORD"], *SEEN_TOKENS):
        if secret:
            text = text.replace(secret, "***")
    return text


class Failure(Exception):
    def __init__(self, message, fatal=False):
        super().__init__(redact(message))
        self.fatal = fatal


def log(app, msg):
    print(f"[{app}] {msg}", flush=True)


def note(app, what, did):
    global changed
    if did:
        changed += 1
    log(app, f"{what}: {'set' if did else 'already set'}")


def step(app, fn, *args):
    try:
        fn(*args)
    except Failure as err:
        if err.fatal:
            sys.exit(f"[{app}] {err}")
        failures.append(f"[{app}] {err}")
        log(app, f"FAILED: {err}")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


class Client:
    def __init__(self, base, headers=None, strict=False):
        self.base = base.rstrip("/")
        self.headers = headers or {}
        self.strict = strict

    def call(self, method, path, body=None, form=None, text=False, timeout=30):
        headers = dict(self.headers)
        data = None
        if form is not None:
            data = urllib.parse.urlencode(form).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with OPENER.open(req, timeout=timeout) as resp:
                raw = resp.read(MAX_BODY + 1)
                cookies = [c.split(";")[0] for c in resp.headers.get_all("Set-Cookie") or []]
        except urllib.error.HTTPError as err:
            detail = err.read(300).decode(errors="replace").strip()
            err.close()
            raise Failure(f"{method} {path}: HTTP {err.code} {detail}".strip(),
                          fatal=err.code in (401, 403) and self.strict) from None
        except (urllib.error.URLError, OSError) as err:
            raise Failure(f"{method} {path}: {err}") from None
        if len(raw) > MAX_BODY:
            raise Failure(f"{method} {path}: the answer is larger than {MAX_BODY} bytes")
        if cookies:
            self.headers["Cookie"] = "; ".join(cookies)
        if text:
            return raw.decode(errors="replace")
        if not raw.strip():
            return None
        try:
            return json.loads(raw)
        except ValueError:
            raise Failure(f"{method} {path}: the answer is not JSON") from None

    def get(self, path, **kw):
        return self.call("GET", path, **kw)

    def post(self, path, body=None, **kw):
        return self.call("POST", path, body, **kw)

    def put(self, path, body=None):
        return self.call("PUT", path, body)

    def delete(self, path):
        return self.call("DELETE", path)


def rows(answer, key):
    found = answer.get(key) if isinstance(answer, dict) else None
    if not isinstance(found, list) or not all(isinstance(r, dict) for r in found):
        raise Failure(f"unexpected answer: no list of {key}")
    return found


def listing(answer, what):
    if not isinstance(answer, list) or not all(isinstance(r, dict) for r in answer):
        raise Failure(f"unexpected answer: no list of {what}")
    return answer


def record(answer, what):
    if not isinstance(answer, dict) or not isinstance(answer.get("id"), int):
        raise Failure(f"unexpected answer when saving {what}")
    return answer


def same_url(a, b):
    return isinstance(a, str) and a.strip().rstrip("/").lower() == b.strip().rstrip("/").lower()


def wait_for(app, url):
    deadline = time.time() + WAIT
    while True:
        try:
            with OPENER.open(url, timeout=10):
                return
        except urllib.error.HTTPError as err:
            if err.code not in (502, 503, 504):
                return
        except (urllib.error.URLError, OSError):
            pass
        if time.time() > deadline:
            sys.exit(f"[{app}] not answering at {url} after {WAIT}s")
        log(app, "waiting to come up...")
        time.sleep(5)


def tested(api, path):
    try:
        answer = api.post(path)
    except Failure:
        return False
    return not (isinstance(answer, dict) and answer.get("ok") is False)


def settled(api, path):
    for attempt in range(10):
        if tested(api, path):
            return True
        time.sleep(3)
    return False


def library_folders(ha):
    have = rows(ha.get("/library-folders"), "library_folders")
    for kind, path in FOLDERS:
        step("holyarrs", library_folder, ha, have, kind, path)


def library_folder(ha, have, kind, path):
    row = next((r for r in have if str(r.get("path", "")).rstrip("/") == path), None)
    if row is not None and row.get("kind") != kind:
        raise Failure(f"{path} is a {row.get('kind')!r} folder in HolyArrs, it should be {kind!r}")
    if row is None:
        record(ha.post("/library-folders", {"path": path, "kind": kind}), f"folder {path}")
    note("holyarrs", f"library folder {path}", row is None)


def downloader(ha, spec):
    have = rows(ha.get("/downloaders"), "downloaders")
    row = next((r for r in have if same_url(r.get("url"), spec["url"]) or r.get("name") == spec["name"]), None)
    pair = [{"theirs": spec["path"], "ours": spec["path"]}]
    want = {"kind": spec["kind"], "url": spec["url"], "username": USER, "allow_local_network": True,
            "category": "holyarrs", **CATEGORIES, "path_map": pair}
    label = f"downloader {spec['name']}"
    if row is None:
        row = record(ha.post("/downloaders", {**want, "name": spec["name"], "secret": PASSWORD}), label)
        did = True
    else:
        record(row, label)
        if row.get("kind") != spec["kind"]:
            raise Failure(f"{row.get('name')!r} is a {row.get('kind')!r} downloader in HolyArrs, it should be {spec['kind']!r}")
        have_pair = sorted((p.get("theirs"), p.get("ours")) for p in row.get("path_map") or [] if isinstance(p, dict))
        drift = (not same_url(row.get("url"), spec["url"]) or have_pair != [(spec["path"], spec["path"])] or
                 any(row.get(k) != v for k, v in want.items() if k not in ("url", "path_map")))
        did = drift or not tested(ha, f"/downloaders/{row['id']}/test")
        if did:
            ha.put(f"/downloaders/{row['id']}", {**want, "name": row["name"], "secret": PASSWORD})
    note("holyarrs", label, did)
    if did and not settled(ha, f"/downloaders/{row['id']}/test"):
        raise Failure(f"{spec['name']} refuses the ADMIN_USER sign-in")


def bridge_ok(row):
    return not row.get("last_error") and same_url(row.get("callback_url"), CALLBACK)


def prowlarr(ha):
    def find():
        have = rows(ha.get("/bridges"), "bridges")
        return next((r for r in have if r.get("kind") == "prowlarr" and same_url(r.get("url"), PROWLARR)), None)

    def link():
        record(ha.post("/bridges", {"kind": "prowlarr", "url": PROWLARR, "key": PROWLARR_KEY,
                                    "callback_url": CALLBACK, "new_keys": True}), "the Prowlarr link")

    row = find()
    ok = row is not None and bridge_ok(row)
    if row is None:
        link()
    elif not ok:
        ha.post(f"/bridges/{record(row, 'the Prowlarr link')['id']}/check")
        row = find()
        if row is None or not bridge_ok(row):
            link()
            row = find()
            if row is None or not bridge_ok(row):
                raise Failure("the Prowlarr link is still not working after it was made again")
    note("holyarrs", "Prowlarr as search Source", not ok)


def jellyfin_client():
    wait_for("jellyfin", JELLYFIN)
    jf = Client(JELLYFIN, {"Authorization": JELLYFIN_AUTH})
    info = jf.get("/System/Info/Public")
    if not isinstance(info, dict):
        raise Failure("unexpected answer: Jellyfin's public info")
    first = not info.get("StartupWizardCompleted")
    if first:
        jf.post("/Startup/Configuration", {"UICulture": "en-US", "MetadataCountryCode": "US",
                                           "PreferredMetadataLanguage": "en"})
        jf.get("/Startup/User")
        jf.post("/Startup/User", {"Name": USER, "Password": PASSWORD})
        jf.post("/Startup/RemoteAccess", {"EnableRemoteAccess": True, "EnableAutomaticPortMapping": False})
        jf.post("/Startup/Complete")
    note("jellyfin", "first-run admin", first)
    try:
        session = jf.post("/Users/AuthenticateByName", {"Username": USER, "Pw": PASSWORD})
    except Failure as err:
        raise Failure(f"{err}: Jellyfin keeps the admin password it was first made with; set ADMIN_PASSWORD"
                      f" there under Dashboard > Users, or put the Jellyfin password in secrets.env") from None
    token = session.get("AccessToken") if isinstance(session, dict) else None
    if not isinstance(token, str) or not token:
        raise Failure("Jellyfin did not give a sign-in token")
    jf.headers["Authorization"] = f'{JELLYFIN_AUTH}, Token="{token}"'
    return jf


def jellyfin_libraries(jf):
    have = {f.get("Name") for f in listing(jf.get("/Library/VirtualFolders"), "libraries")}
    for name, kind, path in JELLYFIN_LIBRARIES:
        if name not in have:
            query = urllib.parse.urlencode({"name": name, "collectionType": kind, "paths": path,
                                            "refreshLibrary": "true"})
            jf.post("/Library/VirtualFolders?" + query, {"LibraryOptions": {}})
        note("jellyfin", f"library {name} -> {path}", name not in have)


def jellyfin_key(jf):
    def find():
        keys = rows(jf.get("/Auth/Keys"), "Items")
        return keys, next((k for k in keys if k.get("AppName") == "HolyArrs"), None)

    keys, key = find()
    SEEN_TOKENS.update(k["AccessToken"] for k in keys if isinstance(k.get("AccessToken"), str) and k["AccessToken"])
    made = key is None
    if made:
        jf.post("/Auth/Keys?app=HolyArrs")
        keys, key = find()
        SEEN_TOKENS.update(k["AccessToken"] for k in keys if isinstance(k.get("AccessToken"), str) and k["AccessToken"])
    if key is None or not isinstance(key.get("AccessToken"), str) or not key["AccessToken"]:
        raise Failure("Jellyfin has no API key named HolyArrs")
    note("jellyfin", "API key HolyArrs", made)
    for old in keys:
        if old.get("AppName") == OLD_JELLYFIN_KEY and isinstance(old.get("AccessToken"), str) and old["AccessToken"]:
            jf.delete("/Auth/Keys/" + urllib.parse.quote(old["AccessToken"], safe=""))
            note("jellyfin", f"API key {OLD_JELLYFIN_KEY} removed", True)
    return key["AccessToken"]


def media_server(ha):
    jf = jellyfin_client()
    jellyfin_libraries(jf)
    token = jellyfin_key(jf)
    have = rows(ha.get("/media-servers"), "media_servers")
    row = next((r for r in have if r.get("kind") == "jellyfin" and
                (same_url(r.get("url"), JELLYFIN) or r.get("name") == "Jellyfin")), None)
    if row is not None:
        record(row, "Jellyfin")
        if same_url(row.get("url"), JELLYFIN) and row.get("allow_local_network") is True and \
                tested(ha, f"/media-servers/{row['id']}/test"):
            note("holyarrs", "Jellyfin media server", False)
            return
    want = {"url": JELLYFIN, "allow_local_network": True, "token": token}
    if row is None:
        record(ha.post("/media-servers", {**want, "name": "Jellyfin", "kind": "jellyfin"}), "Jellyfin")
    else:
        ha.put(f"/media-servers/{row['id']}", {**want, "name": row["name"]})
    note("holyarrs", "Jellyfin media server", True)


def form_login_ok(base, form):
    req = urllib.request.Request(base + "/login", data=urllib.parse.urlencode(form).encode(), method="POST")
    try:
        with OPENER.open(req, timeout=30):
            return False
    except urllib.error.HTTPError as err:
        err.close()
        return err.code in (301, 302, 303) and "loginFailed" not in (err.headers.get("Location") or "")
    except (urllib.error.URLError, OSError):
        return False


def prowlarr_login(api):
    host = api.get("/config/host")
    if not isinstance(host, dict) or not isinstance(host.get("id"), int):
        raise Failure("unexpected answer: Prowlarr's host settings")
    ok = (host.get("authenticationMethod") == "forms" and host.get("username") == USER and
          form_login_ok(PROWLARR, {"username": USER, "password": PASSWORD}))
    if not ok:
        host.update(authenticationMethod="forms", authenticationRequired="enabled", username=USER,
                    password=PASSWORD, passwordConfirmation=PASSWORD)
        api.put(f"/config/host/{host['id']}", host)
    note("prowlarr", "login", not ok)


def flaresolverr_proxy(api):
    wait_for("flaresolverr", FLARESOLVERR)
    tag = next((t for t in listing(api.get("/tag"), "tags") if t.get("label") == "flaresolverr"), None)
    if tag is None:
        tag = record(api.post("/tag", {"label": "flaresolverr"}), "the flaresolverr tag")
    fields = {"host": FLARESOLVERR.rstrip("/") + "/", "requestTimeout": 60}
    proxies = listing(api.get("/indexerProxy"), "indexer proxies")
    row = next((p for p in proxies if p.get("name") == "FlareSolverr"), None)
    if row is not None:
        have = {f.get("name"): f.get("value") for f in row.get("fields") or [] if isinstance(f, dict)}
        if all(have.get(k) == v for k, v in fields.items()) and row.get("tags") == [tag["id"]]:
            return note("prowlarr", "FlareSolverr proxy", False)
        item = row
    else:
        schema = listing(api.get("/indexerProxy/schema"), "indexer proxy kinds")
        item = next((x for x in schema if x.get("implementation") == "FlareSolverr"), None)
        if item is None:
            raise Failure("Prowlarr has no FlareSolverr proxy kind")
    item = {**item, "name": "FlareSolverr", "tags": [tag["id"]]}
    item["fields"] = [{**f, "value": fields.get(f.get("name"), f.get("value"))} for f in item.get("fields") or []]
    if row is None:
        record(api.post("/indexerProxy?forceSave=true", item), "the FlareSolverr proxy")
    else:
        api.put(f"/indexerProxy/{row['id']}?forceSave=true", item)
    note("prowlarr", "FlareSolverr proxy", True)


def old_prowlarr_apps(api):
    for app in listing(api.get("/applications"), "applications"):
        if app.get("name") in OLD_APPS and app.get("implementation") == app["name"]:
            record(app, f"the Prowlarr application {app['name']}")
            api.delete(f"/applications/{app['id']}")
            note("prowlarr", f"application {app['name']} removed", True)


def prowlarr_setup():
    wait_for("prowlarr", PROWLARR)
    api = Client(PROWLARR + "/api/v1", {"X-Api-Key": PROWLARR_KEY})
    for fn in (prowlarr_login, flaresolverr_proxy, old_prowlarr_apps):
        step("prowlarr", fn, api)


def qbittorrent():
    q = Client(QBIT["url"])
    try:
        refused = q.post("/api/v2/auth/login", form={"username": USER, "password": PASSWORD}, text=True).strip() == "Fails."
    except Failure as err:
        raise Failure(f"{err}: is the downloads Pod running with the current secrets.env?") from None
    if refused:
        raise Failure("login refused: is the downloads Pod running with the current secrets.env?")
    prefs = q.get("/api/v2/app/preferences")
    if not isinstance(prefs, dict):
        raise Failure("unexpected answer: qBittorrent's preferences")
    want = {"save_path": QBIT["path"], "temp_path_enabled": False, "auto_tmm_enabled": True,
            "torrent_changed_tmm_enabled": True, "save_path_changed_tmm_enabled": True,
            "category_changed_tmm_enabled": True}

    def norm(v):
        return v.rstrip("/") if isinstance(v, str) else v

    diff = {k: v for k, v in want.items() if norm(prefs.get(k)) != norm(v)}
    if diff:
        q.post("/api/v2/app/setPreferences", form={"json": json.dumps(diff)}, text=True)
    note("qbittorrent", f"downloads to {want['save_path']}", bool(diff))
    cats = q.get("/api/v2/torrents/categories")
    if not isinstance(cats, dict):
        raise Failure("unexpected answer: qBittorrent's categories")
    for name in CATEGORIES.values():
        path = f"{want['save_path']}/{name}"
        cur = cats.get(name)
        saved = isinstance(cur, dict) and str(cur.get("savePath", "")).rstrip("/") == path
        if cur is None:
            q.post("/api/v2/torrents/createCategory", form={"category": name, "savePath": path}, text=True)
        elif not saved:
            q.post("/api/v2/torrents/editCategory", form={"category": name, "savePath": path}, text=True)
        note("qbittorrent", f"category {name} -> {path}", not saved)
    for name in OLD_CATEGORIES:
        if name in cats:
            used = q.get("/api/v2/torrents/info?" + urllib.parse.urlencode({"category": name}))
            if not isinstance(used, list):
                raise Failure("unexpected answer: qBittorrent's torrent list")
            if used:
                log("qbittorrent", f"old category {name} is in use, kept")
            else:
                q.post("/api/v2/torrents/removeCategories", form={"categories": name}, text=True)
                note("qbittorrent", f"unused category {name} removed", True)


def nzbget_rpc(method, params, login):
    cred = base64.b64encode(f"{login[0]}:{login[1]}".encode()).decode()
    api = Client(NZB["url"], {"Authorization": f"Basic {cred}"})
    try:
        answer = api.post("/jsonrpc", {"method": method, "params": params}, timeout=60)
    except Failure as err:
        raise Failure(f"NZBGet {method}: {err}") from None
    if not isinstance(answer, dict) or "result" not in answer:
        raise Failure(f"NZBGet {method}: unexpected answer")
    return answer["result"]


def usenet_values():
    for name, value in USENET.items():
        if re.search(r"[\x00-\x1f\x7f]", value):
            sys.exit(f"USENET_{name} must not contain control characters")
    if not USENET["HOST"]:
        return {}
    if USENET["SSL"] and USENET["SSL"].lower() not in SSL_WORDS:
        sys.exit("USENET_SSL must be yes, no, true, false, 1 or 0")
    for name, top in (("PORT", 65535), ("CONNECTIONS", 999)):
        if USENET[name] and not (USENET[name].isascii() and USENET[name].isdigit() and 1 <= int(USENET[name]) <= top):
            sys.exit(f"USENET_{name} must be a number from 1 to {top}")
    return {"Server1.Active": "yes", "Server1.Name": USENET["HOST"],
            "Server1.Host": USENET["HOST"], "Server1.Port": USENET["PORT"] or "563",
            "Server1.Encryption": SSL_WORDS[USENET["SSL"].lower()] if USENET["SSL"] else "yes", "Server1.Username": USENET["USER"],
            "Server1.Password": USENET["PASSWORD"], "Server1.Connections": USENET["CONNECTIONS"] or "8"}


def nzbget(usenet):
    login = (USER, PASSWORD)
    try:
        nzbget_rpc("version", [], login)
    except Failure:
        login = NZBGET_DEFAULT_LOGIN
        try:
            nzbget_rpc("version", [], login)
        except Failure:
            raise Failure("login failed with ADMIN_USER and with the image's default: changed by hand?") from None
    conf = nzbget_rpc("config", [], login)
    if not isinstance(conf, list) or not all(isinstance(o, dict) and isinstance(o.get("Name"), str) for o in conf):
        raise Failure("unexpected answer: NZBGet's settings")
    conf = {o["Name"]: str(o.get("Value", "")) for o in conf}
    want = {"ControlUsername": USER, "ControlPassword": PASSWORD,
            "DestDir": f"{NZB['path']}/completed", "InterDir": f"{NZB['path']}/intermediate"}
    for i, name in enumerate(CATEGORIES.values(), start=1):
        want[f"Category{i}.Name"] = name
        want[f"Category{i}.DestDir"] = ""
    for i in range(len(CATEGORIES) + 1, 10):
        if conf.get(f"Category{i}.Name"):
            want[f"Category{i}.Name"] = ""
    want.update(usenet)
    diff = {k: v for k, v in want.items() if conf.get(k, "") != v}
    if diff:
        conf.update(diff)
        if nzbget_rpc("saveconfig", [[{"Name": k, "Value": v} for k, v in conf.items()]], login) is not True:
            raise Failure("saveconfig failed")
        nzbget_rpc("reload", [], login)
        deadline = time.time() + 120
        while True:
            try:
                nzbget_rpc("version", [], (USER, PASSWORD))
                break
            except Failure:
                if time.time() > deadline:
                    raise Failure("did not come back after applying its settings") from None
                time.sleep(3)
    note("nzbget", "login, folders, categories" + (" and Usenet server" if usenet else ""), bool(diff))
    if not usenet:
        log("nzbget", "no USENET_HOST in Infisical /usenet: no news server set")


def main():
    if not USER or not PASSWORD or not PROWLARR_KEY:
        sys.exit("ADMIN_USER, ADMIN_PASSWORD and PROWLARR_API_KEY must be set")
    if not re.fullmatch(r"hak_[A-Za-z0-9_-]{43}", HOLYARRS_KEY):
        sys.exit("HOLYARRS_API_KEY must be 'hak_' and 43 characters of A-Z a-z 0-9 - _")
    usenet = usenet_values()
    wait_for("holyarrs", HOLYARRS + "/readyz")
    ha = Client(HOLYARRS + "/api/v1", {"X-Api-Key": HOLYARRS_KEY}, strict=True)
    step("holyarrs", library_folders, ha)
    for spec in DOWNLOADERS:
        wait_for(spec["name"].lower(), spec["url"])
    step("qbittorrent", qbittorrent)
    step("nzbget", nzbget, usenet)
    for spec in DOWNLOADERS:
        step("holyarrs", downloader, ha, spec)
    prowlarr_setup()
    step("holyarrs", prowlarr, ha)
    step("holyarrs", media_server, ha)
    print(f"done: {changed} change{'' if changed == 1 else 's'}", flush=True)
    if failures:
        sys.exit("not set up:\n  " + "\n  ".join(failures))


if __name__ == "__main__":
    main()
