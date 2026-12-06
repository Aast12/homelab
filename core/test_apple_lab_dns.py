import pathlib
import plistlib
import subprocess
import sys
import unittest


class ProfileTest(unittest.TestCase):
    def test_only_lab_queries_on_home_wifi(self):
        cmd = [sys.executable, str(pathlib.Path(__file__).with_name('apple-lab-dns.py')),
               'lab.example', '192.0.2.10', 'Example & test']
        payload, = plistlib.loads(subprocess.check_output(cmd))['PayloadContent']
        self.assertEqual(payload['DNSSettings'], {'DNSProtocol': 'HTTPS',
                         'ServerURL': 'https://dns.lab.example:8443/dns-query',
                         'ServerAddresses': ['192.0.2.10'], 'SupplementalMatchDomains': ['lab.example']})
        self.assertEqual(payload['OnDemandRules'], [
            {'Action': 'Connect', 'InterfaceTypeMatch': 'WiFi', 'SSIDMatch': ['Example & test']},
            {'Action': 'Disconnect'}])
