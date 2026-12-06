"""Print an iOS DNS profile: python3 apple-lab-dns.py DOMAIN PI_IP HOME_SSID."""
import ipaddress
import plistlib
import re
import sys
import uuid


def profile(domain, address, ssid):
    if not ssid or not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", domain):
        raise ValueError("expected a lab domain and a nonempty home Wi-Fi name")
    ip = str(ipaddress.IPv4Address(address))
    identifier = ".".join(reversed(domain.split("."))) + ".home-dns"

    def payload(kind, name):
        return {"PayloadType": kind, "PayloadIdentifier": name, "PayloadVersion": 1,
                "PayloadUUID": str(uuid.uuid5(uuid.NAMESPACE_DNS, name)), "PayloadDisplayName": "Home lab DNS"}

    return {**payload("Configuration", identifier), "PayloadContent": [{
        **payload("com.apple.dnsSettings.managed", identifier + ".resolver"),
        "DNSSettings": {"DNSProtocol": "HTTPS", "ServerURL": f"https://dns.{domain}:8443/dns-query",
                        "ServerAddresses": [ip], "SupplementalMatchDomains": [domain]},
        "OnDemandRules": [{"Action": "Connect", "InterfaceTypeMatch": "WiFi", "SSIDMatch": [ssid]},
                          {"Action": "Disconnect"}],
    }]}


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    plistlib.dump(profile(*sys.argv[1:]), sys.stdout.buffer)
