# Run the fixed backup command assigned to this SSH key on the control plane.
set +x
set -euo pipefail
umask 077
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
curl -fsS -H "Authorization: Bearer $WM_TOKEN" \
  "$BASE_INTERNAL_URL/api/w/$WM_WORKSPACE/variables/get_value/f/ops/sure_backup_ssh" |
  jq -er 'fromjson' > "$tmp/config"
jq -er .private_key "$tmp/config" > "$tmp/key"
jq -er .known_hosts "$tmp/config" > "$tmp/known_hosts"
host=$(jq -er .host "$tmp/config")
user=$(jq -er .user "$tmp/config")
ssh -nT -F /dev/null -o BatchMode=yes -o IdentitiesOnly=yes -o ConnectTimeout=15 \
  -o StrictHostKeyChecking=yes -o UserKnownHostsFile="$tmp/known_hosts" \
  -i "$tmp/key" -l "$user" -- "$host" sure-backup
