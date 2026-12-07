#!/usr/bin/env bash
# Installed on the k3s control plane as the backup SSH key's only command.
set -euo pipefail
claim=${1:-sure-backups}
case "$claim" in sure-backups|sure-backups-offnode) ;; *) exit 2 ;; esac
k() { kubectl --kubeconfig=/etc/rancher/k3s/k3s.yaml -n finance "$@"; }

# Local PVCs may be on different nodes. Run Sure's own backup utility where
# the PDFs are mounted, then stream its bundle into the off-node backup claim.
pod=$(k create -o jsonpath='{.metadata.name}' -f - <<YAML
apiVersion: v1
kind: Pod
metadata: {generateName: sure-backup-writer-}
spec:
  restartPolicy: Never
  activeDeadlineSeconds: 7200
  automountServiceAccountToken: false
  affinity:
    podAntiAffinity:
      requiredDuringSchedulingIgnoredDuringExecution:
        - topologyKey: kubernetes.io/hostname
          labelSelector:
            matchExpressions:
              - {key: app.kubernetes.io/name, operator: In, values: [sure-postgres, sure-web]}
  containers:
    - name: writer
      image: postgres:17
      command: [sleep, "7200"]
      volumeMounts: [{name: backups, mountPath: /backups}]
  volumes:
    - name: backups
      persistentVolumeClaim: {claimName: $claim}
YAML
)
stage="/backups/.$pod"
cleanup() {
  k exec "$pod" -- rm -rf -- "$stage" >/dev/null 2>&1 || :
  k delete pod "$pod" --wait=false >/dev/null
}
trap cleanup EXIT
k wait --for=condition=Ready "pod/$pod" --timeout=5m
k exec "$pod" -- mkdir -m 700 -- "$stage"
k exec deploy/sure-web -c web -- sh -ec '
  tmp=$(mktemp -d)
  trap '\''rm -rf "$tmp"'\'' EXIT
  export BACKUP_DIR_IN_CONTAINER="$tmp" POSTGRES_HOST="$DB_HOST"
  /rails/bin/sure-backup create >&2
  set -- "$tmp"/*/*/manifest.json
  test "$#" = 1 && test -f "$1" || exit 1
  tar -C "$(dirname "$1")" -cf - .
' | k exec -i "$pod" -- tar -C "$stage" -xf -

k exec -i "$pod" -- bash -s -- "$stage" "$pod" <<'VERIFY'
set -euo pipefail
export LC_ALL=C
cd "$1"
test -s db.dump && test -s storage.tar.gz
sha256sum --check --status SHA256SUMS
# A concurrent purge between the database dump and the storage tar can leave
# both individually valid but a referenced original missing.
tar -tzf storage.tar.gz | sort -u > archived
pg_restore --data-only --table=active_storage_blobs --file=- db.dump |
  awk -F '\t' '
    /^COPY .*active_storage_blobs / {
      header = $0
      sub(/^.*\(/, "", header); sub(/\) FROM stdin;.*/, "", header)
      n = split(header, cols, ", ")
      for (i=1; i<=n; i++) if (cols[i]=="key") key=i
      inside=1; next
    }
    /^\\\.$/ {inside=0; next}
    inside && key {k=$key; print "./" substr(k,1,2) "/" substr(k,3,2) "/" k}
    END {if (!key) exit 1}
  ' | sort -u > expected
comm -23 expected archived > missing
if test -s missing; then echo "Backup is missing referenced uploads" >&2; exit 1; fi
rm archived expected missing
dest="/backups/bundle-$(date -u +%Y%m%dT%H%M%SZ)-${2##*-}"
mv -T "$1" "$dest"
find /backups -maxdepth 1 -type d -name 'bundle-*' -mtime +14 -exec rm -rf -- {} +
basename "$dest"
VERIFY
