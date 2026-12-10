import json
import pathlib
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(pathlib.Path(__file__).parents[1]))

settings = {k: "fixture" for k in ("ADMIN_USER", "ADMIN_PASSWORD", "SONARR_API_KEY",
                                    "RADARR_API_KEY", "LIDARR_API_KEY", "PROWLARR_API_KEY")}
with patch.dict(sys.modules, {"wmill": Mock(get_variable=Mock(return_value=json.dumps(settings)))}):
    from f.media import configure


class MediaAddresses(unittest.TestCase):
    def test_worker_and_saved_download_client_use_their_own_namespace(self):
        self.assertEqual(configure.servarr("sonarr").base, "http://sonarr.media/api/v3")
        with patch.object(configure, "provider", return_value=False) as provider, patch.object(configure, "note"):
            configure.download_clients("sonarr")
        destinations = [(call.args[3], call.args[4]["host"], call.args[4]["port"])
                        for call in provider.call_args_list]
        self.assertEqual(destinations, [("qBittorrent", "downloads", 8080), ("NZBGet", "downloads", 6789)])

    def test_explicit_url_keeps_host_port_and_path_for_both_callers(self):
        url = "https://custom.example:9443/sonarr"
        with patch.dict(configure.E, SONARR_URL=url):
            self.assertEqual(configure.servarr("sonarr").base, url + "/api/v3")
            self.assertEqual(configure.service_url("sonarr"), url)
