#!/usr/bin/env python3
"""Sets up HolyArrs through its JSON API. Run by the holyarrs-setup Job on
every `lab.sh apply arr`.

Each run reads what HolyArrs has and adds or fixes only what is missing or
differs: the library folders, the qBittorrent and NZBGet downloaders, the
Prowlarr search link and the Jellyfin media server. A second run changes
nothing. The owner and the API key are made by HolyArrs itself at start.
"""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

USER = os.environ.get("ADMIN_USER", "")
PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
PROWLARR_KEY = os.environ.get("PROWLARR_API_KEY", "")
HOLYARRS_KEY = os.environ.get("HOLYARRS_API_KEY", "")

HOLYARRS = os.environ.get("HOLYARRS_URL", "http://holyarrs")
CALLBACK = os.environ.get("HOLYARRS_CALLBACK_URL", "http://holyarrs")
PROWLARR = os.environ.get("PROWLARR_URL", "http://prowlarr")
JELLYFIN = os.environ.get("JELLYFIN_URL", "http://jellyfin")

MAX_BODY = 4_000_000
FOLDERS = (("movie", "/data/media/movies"), ("show", "/data/media/tv"), ("music", "/data/media/music"))
CATEGORIES = {"category_movies": "holyarrs-movies", "category_shows": "holyarrs-tv",
              "category_music": "holyarrs-music"}
DOWNLOADERS = (
    {"name": "qBittorrent", "kind": "qbittorrent", "url": os.environ.get("QBITTORRENT_URL", "http://downloads:8080"),
     "path": "/data/torrents"},
    {"name": "NZBGet", "kind": "nzbget", "url": os.environ.get("NZBGET_URL", "http://downloads:6789"),
     "path": "/data/usenet"},
)
JELLYFIN_AUTH = 'MediaBrowser Client="HolyArrs setup", Device="holyarrs-setup", DeviceId="holyarrs-setup", Version="1"'

changed = 0
failures = []


class Failure(Exception):
    def __init__(self, message, fatal=False):
        super().__init__(message)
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
    def __init__(self, base, headers=None):
        self.base = base.rstrip("/")
        self.headers = headers or {}

    def call(self, method, path, body=None):
        headers = dict(self.headers)
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with OPENER.open(req, timeout=30) as resp:
                raw = resp.read(MAX_BODY + 1)
        except urllib.error.HTTPError as err:
            detail = err.read(300).decode(errors="replace").strip()
            err.close()
            raise Failure(f"{method} {path}: HTTP {err.code} {detail}".strip(), fatal=err.code in (401, 403) and
                          headers.get("X-Api-Key") is not None) from None
        except (urllib.error.URLError, OSError) as err:
            raise Failure(f"{method} {path}: {err}") from None
        if len(raw) > MAX_BODY:
            raise Failure(f"{method} {path}: the answer is larger than {MAX_BODY} bytes")
        if not raw.strip():
            return None
        try:
            return json.loads(raw)
        except ValueError:
            raise Failure(f"{method} {path}: the answer is not JSON") from None

    def get(self, path):
        return self.call("GET", path)

    def post(self, path, body=None):
        return self.call("POST", path, body)

    def put(self, path, body=None):
        return self.call("PUT", path, body)


def rows(answer, key):
    found = answer.get(key) if isinstance(answer, dict) else None
    if not isinstance(found, list) or not all(isinstance(r, dict) for r in found):
        raise Failure(f"unexpected answer: no list of {key}")
    return found


def record(answer, what):
    if not isinstance(answer, dict) or not isinstance(answer.get("id"), int):
        raise Failure(f"unexpected answer when saving {what}")
    return answer


def same_url(a, b):
    return isinstance(a, str) and a.strip().rstrip("/").lower() == b.strip().rstrip("/").lower()


def wait_for(app, url, ready=False):
    """Wait until the app answers HTTP (HolyArrs: until it says it is ready)."""
    try:
        wait = int(os.environ.get("WAIT_SECONDS", "600"))
    except ValueError:
        sys.exit("WAIT_SECONDS is not a whole number")
    deadline = time.time() + wait
    while True:
        try:
            with OPENER.open(url, timeout=10):
                return
        except urllib.error.HTTPError as err:
            if not ready or err.code not in (502, 503, 504):
                return
        except (urllib.error.URLError, OSError):
            pass
        if time.time() > deadline:
            sys.exit(f"[{app}] not answering at {url} after {wait}s")
        log(app, "waiting to come up...")
        time.sleep(5)


def tested(api, path):
    try:
        answer = api.post(path)
    except Failure:
        return False
    return not (isinstance(answer, dict) and answer.get("ok") is False)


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
    if did and not tested(ha, f"/downloaders/{row['id']}/test"):
        raise Failure(f"{spec['name']} refuses the ADMIN_USER sign-in: it is still on its first-start login until the Windmill media setup has run")


def prowlarr(ha):
    wait_for("prowlarr", PROWLARR)
    have = rows(ha.get("/bridges"), "bridges")
    row = next((r for r in have if r.get("kind") == "prowlarr" and same_url(r.get("url"), PROWLARR)), None)
    ok = row is not None and not row.get("last_error") and same_url(row.get("callback_url"), CALLBACK)
    if not ok:
        record(ha.post("/bridges", {"kind": "prowlarr", "url": PROWLARR, "key": PROWLARR_KEY,
                                    "callback_url": CALLBACK}), "the Prowlarr link")
    note("holyarrs", "Prowlarr as search Source", not ok)


def jellyfin_key():
    jf = Client(JELLYFIN, {"Authorization": JELLYFIN_AUTH})
    session = jf.post("/Users/AuthenticateByName", {"Username": USER, "Pw": PASSWORD})
    token = session.get("AccessToken") if isinstance(session, dict) else None
    if not isinstance(token, str) or not token:
        raise Failure("Jellyfin did not give a sign-in token")
    jf.headers["Authorization"] = f'{JELLYFIN_AUTH}, Token="{token}"'

    def find():
        keys = rows(jf.get("/Auth/Keys"), "Items")
        return next((k for k in keys if k.get("AppName") == "HolyArrs"), None)

    key = find()
    if key is None:
        jf.post("/Auth/Keys?app=HolyArrs")
        key = find()
    if key is None or not isinstance(key.get("AccessToken"), str) or not key["AccessToken"]:
        raise Failure("Jellyfin has no API key named HolyArrs")
    return key["AccessToken"]


def media_server(ha):
    wait_for("jellyfin", JELLYFIN)
    have = rows(ha.get("/media-servers"), "media_servers")
    row = next((r for r in have if r.get("kind") == "jellyfin" and
                (same_url(r.get("url"), JELLYFIN) or r.get("name") == "Jellyfin")), None)
    if row is not None:
        record(row, "Jellyfin")
        if same_url(row.get("url"), JELLYFIN) and row.get("allow_local_network") is True and \
                tested(ha, f"/media-servers/{row['id']}/test"):
            return note("holyarrs", "Jellyfin media server", False)
    want = {"url": JELLYFIN, "allow_local_network": True, "token": jellyfin_key()}
    if row is None:
        record(ha.post("/media-servers", {**want, "name": "Jellyfin", "kind": "jellyfin"}), "Jellyfin")
    else:
        ha.put(f"/media-servers/{row['id']}", {**want, "name": row["name"]})
    note("holyarrs", "Jellyfin media server", True)


def main():
    if not USER or not PASSWORD or not PROWLARR_KEY:
        sys.exit("ADMIN_USER, ADMIN_PASSWORD and PROWLARR_API_KEY must be set")
    if not re.fullmatch(r"hak_[A-Za-z0-9_-]{43}", HOLYARRS_KEY):
        sys.exit("HOLYARRS_API_KEY must be 'hak_' and 43 characters of A-Z a-z 0-9 - _")
    wait_for("holyarrs", HOLYARRS + "/readyz", ready=True)
    ha = Client(HOLYARRS + "/api/v1", {"X-Api-Key": HOLYARRS_KEY})
    step("holyarrs", library_folders, ha)
    for spec in DOWNLOADERS:
        wait_for(spec["name"].lower(), spec["url"])
        step("holyarrs", downloader, ha, spec)
    step("holyarrs", prowlarr, ha)
    step("holyarrs", media_server, ha)
    print(f"done: {changed} change{'' if changed == 1 else 's'}", flush=True)
    if failures:
        sys.exit("not set up:\n  " + "\n  ".join(failures))


if __name__ == "__main__":
    main()
