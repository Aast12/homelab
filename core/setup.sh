#!/usr/bin/env bash
# Starts the Pi's services: checks core/.env, creates the data folders that live
# outside the repo, brings up Compose, and optionally publishes the NetBird address.
set -euo pipefail
cd "$(dirname "$0")"

[[ -f .env ]] || { echo "setup.sh: copy core/.env.example to core/.env and fill it in" >&2; exit 1; }
get() { grep -E "^$1=" .env | tail -1 | cut -d= -f2-; }

for key in $(grep -oE '^[A-Z0-9_]+=' .env.example | tr -d =); do
  [[ -n $(get "$key") ]] || { echo "setup.sh: set $key in core/.env" >&2; exit 1; }
done

publication=$(env -u PUBLISH_NETBIRD_DNS docker compose --env-file .env config --environment |
  sed -n '/^PUBLISH_NETBIRD_DNS=/p')
case "$publication" in
  ''|PUBLISH_NETBIRD_DNS=true) publish_dns=true ;;
  PUBLISH_NETBIRD_DNS=false) publish_dns=false ;;
  *) echo "setup.sh: PUBLISH_NETBIRD_DNS must be true or false" >&2; exit 1 ;;
esac

data=$(get DATA_DIR)
sudo mkdir -p "$data/traefik/letsencrypt" "$data/homeassistant" "$data/glance"
# Glance mounts this file; until the cluster CA is in it, Docker must not make it a folder
# (an earlier `docker compose up` may already have made one: remove it while empty)
[[ -d $data/glance/k3s-ca.crt ]] && sudo rmdir "$data/glance/k3s-ca.crt"
[[ -f $data/glance/k3s-ca.crt ]] || sudo touch "$data/glance/k3s-ca.crt"
docker compose build --pull   # images built here start from the newest base image
docker compose up -d

if [[ $publish_dns == false ]]; then
  echo "setup.sh: public DNS publication disabled"
  exit 0
fi
netbird_ip=$(ip -4 -o addr show dev wt0 2>/dev/null | awk '{print $4}' | cut -d/ -f1)
if [[ -n $netbird_ip ]]; then
  DOMAIN=$(get DOMAIN) CF_DNS_API_TOKEN=$(get CF_DNS_API_TOKEN) NETBIRD_IP=$netbird_ip \
    python3 public-dns.py
else
  echo "setup.sh: NetBird is not up (no wt0 address); public DNS records left as they are"
fi
