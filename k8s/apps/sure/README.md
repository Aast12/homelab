# Back up and restore Sure

Sure's `sure-full-backup` CronJob runs daily at 03:00 Mexico City time. Sure's backup command captures PostgreSQL and the original uploads. The job checks the uploads against the database dump, sends the bundle to `sure-backup-store` over SFTP, and verifies its SHA-256 before publishing it. The store mounts a local volume on a different node. After each successful run it removes full backups and partial uploads older than 14 days from its own directory.

## Install the backup after merge

Run these commands from the repository root in Bash with `kubectl`, `jq`, and OpenSSH installed. Select the intended Kubernetes context. Wait for the **Sure image** workflow to publish the tag in `images/sure/TAG` for the merged revision. Use a clean checkout of that exact revision.

```bash
set -euo pipefail
umask 077
git fetch origin main
read -rp 'Full merged revision: ' rev
git merge-base --is-ancestor "$rev" origin/main
checkout=$(mktemp -d "$HOME/sure-release.XXXXXXXX")/repo
git worktree add --detach "$checkout" "$rev"
cd "$checkout"
test -z "$(git status --porcelain)"
source_context=$(kubectl config current-context)
echo "$source_context"
k() { kubectl --context "$source_context" -n finance "$@"; }
sure_resources() {
  kubectl kustomize "$2" |
    kubectl --context "$1" -n finance create --dry-run=client -f - -o json |
    jq -s '[.[] | if .kind=="List" then .items[] else . end]'
}
```

Restore the existing private `k8s/cluster.env` in this checkout. Preserve `SECRET_KEY_BASE` (it lives in Infisical, so keep Infisical's own backup and `ENCRYPTION_KEY` outside the cluster). The database password exists only in the cluster as `sure-db`; a restore does not need it. Allow temporary storage for the native bundle and its outer tar file, plus 14 days of full backups on the destination.

### Check the existing backup volume

Run this before applying Sure or changing a schedule. The default uses the existing backup PVC. If that volume shares a node with either database or uploads, the off-node overlay selects a separate claim. An unbound claim needs a schedulable node with enough disk outside both source nodes.

```bash
k apply -f k8s/namespaces/finance.yaml
test "$(kubectl --context "$source_context" get sc local-path -o jsonpath='{.volumeBindingMode}')" = WaitForFirstConsumer
volume_node() {
  local pv
  pv=$(k get pvc "$1" --ignore-not-found -o jsonpath='{.spec.volumeName}') || return 1
  if [[ -n "$pv" ]]; then
    kubectl --context "$source_context" get pv "$pv" -o json | jq -er '
      [.spec.nodeAffinity.required.nodeSelectorTerms[].matchExpressions[] |
       select(.key=="kubernetes.io/hostname" and .operator=="In") | .values[]] | unique |
      if length==1 then .[0] else error("Inspect this volume’s node affinity before continuing") end'
  fi
}
storage_node=$(volume_node sure-storage)
database_node=$(volume_node data-sure-postgres-0)
shares_source_node() {
  [[ -n "$1" && ( "$1" == "$storage_node" || "$1" == "$database_node" ) ]]
}
cluster_config=$(realpath k8s/cluster.env)
separate=$(unset SURE_BACKUP_SEPARATE_VOLUME; . "$cluster_config"; printf %s "${SURE_BACKUP_SEPARATE_VOLUME:-false}")
case "$separate" in true|false) ;; *) echo 'Invalid SURE_BACKUP_SEPARATE_VOLUME setting' >&2; exit 1 ;; esac
if [[ "$separate" == false ]]; then
  existing_node=$(volume_node sure-backups)
  if shares_source_node "$existing_node"; then separate=true; fi
fi
sure_dir=k8s/apps/sure
if [[ "$separate" == true ]]; then
  sure_dir=k8s/overlays/sure-offnode
  selected_node=$(volume_node sure-backups-offnode)
  if shares_source_node "$selected_node"; then
    echo 'The off-node claim also shares a source node. Keep both PVCs and the old schedule.' >&2
    exit 1
  fi
  updated=$(mktemp "$cluster_config.XXXXXXXX")
  awk '!/^[[:space:]]*(export[[:space:]]+)?SURE_BACKUP_SEPARATE_VOLUME=/ {print}
       END {print "SURE_BACKUP_SEPARATE_VOLUME=true"}' "$cluster_config" > "$updated"
  mv "$updated" "$cluster_config"
fi
echo "Selected $sure_dir"
```

Keep the updated `k8s/cluster.env` with the private configuration used for future checkouts. `k8s/lab.sh apply sure` reads this setting on every deployment. The overlay preserves the old PVC and its database-only CronJob. If the off-node claim is already bound to a source node, leave both claims and the existing schedule in place until a separate destination is available.

### Create the SFTP keys

Create the keys once. On a reinstall, use the original private key directory. The generated host key pins the in-cluster store. Its public half goes into the upload client's `known_hosts`. Keep these files on private, encrypted storage outside the cluster.

```bash
read -rp 'Existing private directory for off-cluster keys and backups: ' vault
test -d "$vault"
if [[ -z "$(k get secret sure-backup-keys --ignore-not-found -o name)" ]]; then
  keys="$vault/sure-backup-keys"
  if [[ ! -d "$keys" ]]; then
    mkdir -m 700 "$keys"
    ssh-keygen -q -t ed25519 -N '' -f "$keys/server-key"
    ssh-keygen -q -t ed25519 -N '' -f "$keys/client-key"
    awk '{print "[sure-backup-store]:2022", $1, $2}' "$keys/server-key.pub" > "$keys/known_hosts"
  fi
  k create secret generic sure-backup-keys \
    --from-file=server-key="$keys/server-key" --from-file=client-key="$keys/client-key" \
    --from-file=client.pub="$keys/client-key.pub" --from-file=known_hosts="$keys/known_hosts"
fi
```

### Run a backup before switching schedules

Apply Sure with the new CronJob suspended. The old database-only schedule can run throughout the restore drill. The render contains private credentials. Pipe it directly to the target cluster.

```bash
if [[ -z "$(k get cronjob sure-full-backup --ignore-not-found -o name)" ]]; then
  sure_resources "$source_context" "$sure_dir" |
    jq -e '.[] | select(.kind=="CronJob" and .metadata.name=="sure-full-backup") | .spec.suspend=true' |
    k create -f -
else
  k patch cronjob sure-full-backup --type=merge -p '{"spec":{"suspend":true}}'
fi
k apply -k "$sure_dir"
test "$(k get cronjob sure-full-backup -o jsonpath='{.spec.suspend}')" = true
k rollout status sts/sure-postgres --timeout=5m
for app in sure-web sure-worker sure-backup-store; do k rollout status "deploy/$app" --timeout=10m; done
k get pods -l 'app.kubernetes.io/name in (sure-web,sure-postgres,sure-worker,sure-backup-store)' -o wide
job="sure-full-backup-check-$(date -u +%Y%m%d%H%M%S)"
k create job "$job" --from=cronjob/sure-full-backup
k wait --for=condition=complete "job/$job" --timeout=2h
stored_archive() {
  local pod
  pod=$(k get pods -l "batch.kubernetes.io/job-name=$1" --field-selector=status.phase=Succeeded \
    -o json | jq -er '.items[0].metadata.name') || return 1
  k logs "$pod" -c upload | sed -nE 's/^Stored (sure-full-[[:alnum:]-]+[.]tar)$/\1/p'
}
archive=$(stored_archive "$job")
echo "$archive"
[[ "$archive" =~ ^sure-full-[[:alnum:]-]+[.]tar$ ]]
```

Confirm the store is on a different node from the database and uploads. If the store is pending, inspect its pod events with `k describe pod -l app.kubernetes.io/name=sure-backup-store`. If the job fails, inspect `k logs "job/$job" -c create` and `k logs "job/$job" -c upload`. Leave the old schedule running.

### Copy the bundle off-cluster

Use the archive name from the successful job. To copy an older backup, list published archives with `k exec deploy/sure-backup-store -c sftp -- ls /backups` and set `archive` to the chosen `.tar` filename.

```bash
[[ "$archive" =~ ^sure-full-[[:alnum:]-]+[.]tar$ ]]
copy=$(mktemp -d "$vault/sure-restore.XXXXXXXX")
k exec deploy/sure-backup-store -c sftp -- cat "/backups/$archive" > "$copy/$archive"
mkdir "$copy/bundle"
tar -C "$copy/bundle" -xf "$copy/$archive"
(cd "$copy/bundle" && shasum -a 256 -c SHA256SUMS)
```

Keep the archive and the original Sure credentials on private, offline storage. The SFTP store's local volume alone cannot recover from loss of the cluster. Perform the restore drill below before cutting over.

## Restore a backup in an isolated cluster

Use an **empty replacement cluster** with its own storage, the same Sure image, and the original `SECRET_KEY_BASE`. Keep it isolated from users and bank providers. Use the checkout and Bash functions above. For recovery from offline storage, extract the saved archive in a private directory at `$copy/bundle` and run `(cd "$copy/bundle" && shasum -a 256 -c SHA256SUMS)`. Set a distinct context and confirm the API server is different. The commands below restore the replacement database and uploads.

```bash
read -rp 'Empty replacement Kubernetes context: ' recovery
test "$recovery" != "$source_context"
server() { kubectl config view --context "$1" --minify -o jsonpath='{.clusters[0].cluster.server}'; }
test "$(server "$recovery")" != "$(server "$source_context")"
rk() { kubectl --context "$recovery" -n finance "$@"; }
kubectl --context "$recovery" create namespace finance --dry-run=client -o yaml | rk apply -f -
test -z "$(rk get pvc,deploy,sts,cronjob -o name)"
openssl rand -hex 24 | tr -d '\n' | rk create secret generic sure-db --from-literal=POSTGRES_USER=sure --from-file=POSTGRES_PASSWORD=/dev/stdin
read -rsp 'Original SECRET_KEY_BASE: ' key; printf %s "$key" | rk create secret generic sure-keys --from-file=SECRET_KEY_BASE=/dev/stdin; unset key
sure_resources "$recovery" k8s/apps/sure | jq '{apiVersion:"v1",kind:"List",items:[
  .[] | select(.metadata.name | test("^sure-(web|worker|postgres|redis|storage|config)$")) |
  select(.kind!="Ingress") |
  if .kind=="Deployment" and (.metadata.name=="sure-web" or .metadata.name=="sure-worker")
  then .spec.replicas=0 else . end]}' | rk apply -f -
rk rollout status sts/sure-postgres --timeout=5m
rk get deploy sure-web -o json | jq '{apiVersion:"v1",kind:"Pod",metadata:{name:"sure-restore"},
  spec:(.spec.template.spec | .restartPolicy="Never" | .containers[0] |=
  (del(.startupProbe,.readinessProbe) | .securityContext.runAsUser=0 | .command=["sleep","7200"]))}' | rk create -f -
rk wait --for=condition=Ready pod/sure-restore --timeout=5m
rk exec sure-restore -c web -- mkdir /tmp/saved-bundle
tar -C "$copy/bundle" -cf - . | rk exec -i sure-restore -c web -- tar -C /tmp/saved-bundle -xf -
rk exec sure-restore -c web -- sh -ec 'export POSTGRES_HOST="$DB_HOST" POSTGRES_PORT="$DB_PORT"; /rails/bin/sure-backup restore /tmp/saved-bundle --yes'
rk delete pod sure-restore
rk scale deploy/sure-web --replicas=1
rk rollout status deploy/sure-web --timeout=5m
rk port-forward svc/sure-web 18300:80
```

Open `http://localhost:18300` and sign in. Download a known original statement and compare its SHA-256 to a trusted copy. Check its account, transactions and closing valuation. Keep the replacement worker stopped during the drill. For disaster recovery, start the worker with `rk scale deploy/sure-worker --replicas=1` after verification. Configure backups on the replacement before directing clients to it.

## Switch schedules after the restore drill

Return to the source shell. Enable the new schedule. Leave the previous schedule running until a **scheduled** full backup completes.

```bash
k patch cronjob sure-full-backup -p '{"spec":{"suspend":false}}'
k get cronjob sure-full-backup
k get jobs -o json | jq -r '.items[] | select(
  any(.metadata.ownerReferences[]?; .name=="sure-full-backup") and
  .metadata.annotations["cronjob.kubernetes.io/instantiate"]!="manual") |
  [.metadata.name,(.status.succeeded//0)] | @tsv'
```

Select a controller-scheduled job from this list. Check the archive on the store before retiring the old CronJob.

```bash
read -rp 'Successful scheduled job: ' scheduled
k get job "$scheduled" -o json | jq -e '
  any(.metadata.ownerReferences[]?; .name=="sure-full-backup") and
  .metadata.annotations["cronjob.kubernetes.io/instantiate"]!="manual"' >/dev/null
k wait --for=condition=complete "job/$scheduled" --timeout=2h
stored=$(stored_archive "$scheduled")
[[ "$stored" =~ ^sure-full-[[:alnum:]-]+[.]tar$ ]]
k exec deploy/sure-backup-store -c sftp -- test -s "/backups/$stored"
if [[ -n "$(k get cronjob sure-pg-dump --ignore-not-found -o name)" ]]; then
  k get cronjob sure-pg-dump -o json | jq '
    .metadata={name:.metadata.name,namespace:.metadata.namespace} |
    del(.status) | .spec.suspend=true' > "$copy/prior-cronjob.json"
  k patch cronjob sure-pg-dump -p '{"spec":{"suspend":true}}'
  k get jobs -o json | jq -r '.items[] | select(
    any(.metadata.ownerReferences[]?; .name=="sure-pg-dump") and (.status.active//0)>0) | .metadata.name' |
    while read -r running; do k wait --for=condition=complete "job/$running" --timeout=2h; done
  k delete cronjob sure-pg-dump
fi
```

Keep the previous backups, their claim and the old CronJob's Secret. If the full backup fails before retirement, suspend it with `k patch cronjob sure-full-backup -p '{"spec":{"suspend":true}}'`. Resume the old schedule with `k patch cronjob sure-pg-dump -p '{"spec":{"suspend":false}}'`. If it has already been retired, use the copy saved during cutover.

```bash
k patch cronjob sure-full-backup -p '{"spec":{"suspend":true}}'
k get secret sure-db -o name
k apply -f "$copy/prior-cronjob.json"
k patch cronjob sure-pg-dump -p '{"spec":{"suspend":false}}'
```

## Rotate the Sure database password

`k8s/lab.sh apply` never changes the database password, which lives in the Secret `sure-db`. PostgreSQL also keeps the role's password on its data volume, so a rotation changes both. Schedule a brief interruption, then run:

```bash
kubectl -n finance exec -it sure-postgres-0 -- psql -U sure -d sure_production -c '\password sure'
```

Enter the new password twice. Store the same password in `sure-db` and restart the pods that read it:

```bash
read -rsp 'New password: ' pw && test -n "$pw" && printf %s "$pw" | kubectl -n finance create secret generic sure-db --from-literal=POSTGRES_USER=sure --from-file=POSTGRES_PASSWORD=/dev/stdin --dry-run=client -o yaml | kubectl apply -f -; unset pw
kubectl -n finance rollout restart sts/sure-postgres deploy/sure-web deploy/sure-worker
kubectl -n finance rollout status sts/sure-postgres
kubectl -n finance rollout status deploy/sure-web
kubectl -n finance rollout status deploy/sure-worker
kubectl -n finance exec deploy/sure-web -c web -- /rails/bin/rails runner 'puts ActiveRecord::Base.connection.select_value("SELECT 1")'
```

Expect `1`. If the connection fails, set the PostgreSQL role and `sure-db` to the same password and repeat the restart and checks. Preserve `SECRET_KEY_BASE`, the data volumes and backups throughout.
