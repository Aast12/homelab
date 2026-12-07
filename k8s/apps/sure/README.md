# Back up Sure with Windmill

Windmill schedules `f/ops/sure_backup` daily at 03:00 Mexico City time. A restricted SSH key runs one command on the k3s control plane. Sure's own `bin/sure-backup` runs inside its web pod and reads the database and uploaded files. A temporary pod on a different node verifies the bundle and saves it on the backup PVC. Windmill holds no Sure database password. A successful run returns the bundle directory name. Bundles older than 14 days are pruned after a successful backup.

## Install after merge

1. Use Bash and the [clean merged checkout and Windmill installation](../windmill/README.md). Wait for the **Sure image** workflow for the merged release to publish the tag in `images/sure/TAG`. In that checkout, restore the existing private `k8s/cluster.env` and `k8s/apps/sure/secrets.env` from your private storage. Preserve `SECRET_KEY_BASE` and the current database password. Allow room for one compressed bundle in the web pod’s temporary storage and 14 days of bundles on the backup volume. Keep an off-cluster copy of the Sure secrets and a verified bundle.

   ```bash
   set -euo pipefail
   kubectl config current-context
   k8s/lab.sh apply sure
   kubectl -n finance rollout status sts/sure-postgres
   kubectl -n finance rollout status deploy/sure-web
   kubectl -n finance rollout status deploy/sure-worker
   kubectl -n finance get pods -l 'app.kubernetes.io/name in (sure-postgres,sure-web)' -o wide
   claim=sure-backups
   pv=$(kubectl -n finance get pvc "$claim" -o jsonpath='{.spec.volumeName}')
   if test -n "$pv"; then kubectl get pv "$pv" -o json | jq '.spec.nodeAffinity'; fi
   ```

   An unbound claim binds on a different node when the first writer starts. If the existing volume is on the web or database node, keep it for earlier backups and create a separate claim. This requires another schedulable node with sufficient free disk. Run these commands **only for that placement conflict**:

   ```bash
   claim=sure-backups-offnode
   kubectl -n finance get pvc sure-backups -o json | jq --arg name "$claim" \
     '{apiVersion,kind,metadata:{name:$name,namespace:"finance"},spec:(.spec|del(.volumeName,.dataSource,.dataSourceRef))}' |
     kubectl apply -f -
   ```

2. Choose an existing SSH operator on the control plane. From a trusted administrative SSH connection, install the merged helper and a dedicated public key. Verify the server's SSH host fingerprint through the control-plane console or a previously trusted connection. The worker must resolve the hostname and reach TCP 22. Only the SSH user’s **public** authorized key goes to the node.

   ```bash
   umask 077
   read -rp 'Control-plane SSH hostname reachable from Windmill: ' host
   read -rp 'Control-plane SSH username: ' user
   read -rp 'Private off-cluster directory for the backup key and config: ' private_root
   private=$(mktemp -d "$private_root/sure-backup.XXXXXXXX")
   ssh-keygen -q -t ed25519 -N '' -f "$private/key"
   scp k8s/apps/sure/backup.sh "$user@$host:homelab-sure-backup.install"
   ssh -t "$user@$host" 'sudo install -o root -g root -m 0755 ~/homelab-sure-backup.install /usr/local/sbin/homelab-sure-backup && rm ~/homelab-sure-backup.install'
   ssh "$user@$host" 'cat /etc/ssh/ssh_host_ed25519_key.pub' |
     awk -v host="$host" '{print host, $1, $2}' > "$private/known_hosts"
   ssh-keygen -lf "$private/known_hosts"
   printf 'restrict,command="sudo -n /usr/local/sbin/homelab-sure-backup %s" %s\n' \
     "$claim" "$(cat "$private/key.pub")" |
     ssh "$user@$host" 'umask 077; mkdir -p ~/.ssh; cat >> ~/.ssh/authorized_keys'
   ```

   If that operator needs a password for sudo, open `sudo visudo -f /etc/sudoers.d/homelab-sure-backup` on the control plane. Add the following line using the actual username and the exact claim selected above. Validate with `sudo visudo -c`.

   ```text
   USERNAME ALL=(root) NOPASSWD: /usr/local/sbin/homelab-sure-backup sure-backups
   ```

3. In Windmill, create the **ops** folder and restrict it to backup administrators. From the repository root with the Windmill port-forward active, publish the secret and script. The JSON includes the verified host key and the dedicated SSH key. Keep the private directory outside the repo.

   ```bash
   read -rsp 'Windmill operator token: ' WM_TOKEN; echo
   export WM_TOKEN WM_WORKSPACE=homelab BASE_INTERNAL_URL=http://localhost:18080
   wm() { npx --yes windmill-cli@1.903.1 "$@"; }
   jq -n --arg host "$host" --arg user "$user" --rawfile key "$private/key" \
     --rawfile known "$private/known_hosts" \
     '{value:({host:$host,user:$user,private_key:$key,known_hosts:$known}|tojson),is_secret:true,description:"Restricted Sure backup key"}' \
     > "$private/ssh.variable.json"
   (cd windmill && wm variable push "$private/ssh.variable.json" f/ops/sure_backup_ssh --plain-secrets &&
     wm script push f/ops/sure_backup.sh && wm script run f/ops/sure_backup)
   ```

4. Copy the resulting bundle off-cluster and perform the recovery check below. During this rehearsal the old database-only CronJob may continue to run. After verifying recovery, suspend it if present, wait for any active jobs, enable Windmill's schedule and confirm its next run in **Schedules → f/ops/nightly_sure**.

   ```bash
   if test -n "$(kubectl -n finance get cronjob sure-pg-dump --ignore-not-found -o name)"; then
     kubectl -n finance patch cronjob sure-pg-dump -p '{"spec":{"suspend":true}}'
     kubectl -n finance get jobs -o json | jq -r '.items[] | select(
       any(.metadata.ownerReferences[]?; .name=="sure-pg-dump") and (.status.active//0)>0) | .metadata.name' |
       while read -r job; do kubectl -n finance wait --for=condition=complete "job/$job" --timeout=2h; done
   fi
   (cd windmill && wm schedule push f/ops/nightly_sure.schedule.yaml f/ops/nightly_sure)
   unset WM_TOKEN
   ```

   After the first scheduled run returns a verified bundle, retire the old CronJob with `kubectl -n finance delete cronjob sure-pg-dump --ignore-not-found`. Keep all previous backups. Once the old CronJob and its jobs are gone, the previous fixed-name Secret can be retired after verifying that no active workload uses it. If the new schedule fails before retirement, disable it in Windmill, then run `kubectl -n finance patch cronjob sure-pg-dump -p '{"spec":{"suspend":false}}'`. If already retired, repair the job or reapply the CronJob from the prior merged checkout with its original Secret before resuming it.

## Copy a bundle and check recovery

On the operator machine, use the source context and the claim selected above. Enter the successful Windmill run’s bundle name. The temporary reader mounts the backup volume read-only.

```bash
set -euo pipefail
umask 077
read -rp 'Private off-cluster destination directory: ' destination
read -rp 'Bundle name returned by Windmill: ' bundle
[[ "$bundle" =~ ^bundle-[0-9]{8}T[0-9]{6}Z-[a-z0-9]+$ ]]
copy=$(mktemp -d "$destination/sure-restore.XXXXXXXX")
reader=$(jq -n --arg claim "$claim" '{
  apiVersion:"v1",kind:"Pod",metadata:{generateName:"sure-backup-read-",namespace:"finance"},
  spec:{restartPolicy:"Never",automountServiceAccountToken:false,activeDeadlineSeconds:7200,
  containers:[{name:"reader",image:"postgres:17",command:["sleep","7200"],
    volumeMounts:[{name:"backup",mountPath:"/backup",readOnly:true}]}],
  volumes:[{name:"backup",persistentVolumeClaim:{claimName:$claim,readOnly:true}}]}}' |
  kubectl create -f - -o name)
kubectl -n finance wait --for=condition=Ready "$reader" --timeout=5m
kubectl -n finance exec "$reader" -- tar -C /backup -cf - "$bundle" | tar -C "$copy" -xf -
kubectl -n finance delete "$reader"
(cd "$copy/$bundle" && shasum -a 256 -c SHA256SUMS)
```

For a restore drill, use an **empty, isolated replacement cluster** with private volumes, the same Sure image and a PostgreSQL 17 database with pgvector. Select its context explicitly. Restore the original encryption key in its private `secrets.env` before applying Sure. Keep it isolated from importers, bank providers and end users. The following commands replace the database and files **in the replacement cluster**. They require a fresh target with no existing Sure workloads or claims.

```bash
read -rp 'Empty replacement Kubernetes context: ' recovery
test "$recovery" != "$(kubectl config current-context)"
k() { kubectl --context "$recovery" -n finance "$@"; }
kubectl --context "$recovery" create namespace finance --dry-run=client -o yaml | kubectl --context "$recovery" apply -f -
test -z "$(k get pvc,deploy,sts -o name)"
kubectl kustomize k8s/apps/sure | kubectl --context "$recovery" create --dry-run=client -f - -o json |
  jq -s '{apiVersion:"v1",kind:"List",items:[.[] | select(.kind!="Ingress") |
    if .kind=="Deployment" and (.metadata.name=="sure-web" or .metadata.name=="sure-worker")
    then .spec.replicas=0 else . end]}' | k apply -f -
k rollout status sts/sure-postgres --timeout=5m
k get deploy sure-web -o json | jq '{apiVersion:"v1",kind:"Pod",metadata:{name:"sure-restore"},
  spec:(.spec.template.spec | .restartPolicy="Never" | .containers[0] |=
  (del(.startupProbe,.readinessProbe) | .securityContext.runAsUser=0 | .command=["sleep","7200"]))}' | k create -f -
k wait --for=condition=Ready pod/sure-restore --timeout=5m
k exec sure-restore -c web -- mkdir /tmp/saved-bundle
tar -C "$copy/$bundle" -cf - . | k exec -i sure-restore -c web -- tar -C /tmp/saved-bundle -xf -
k exec sure-restore -c web -- sh -ec 'export POSTGRES_HOST="$DB_HOST"; /rails/bin/sure-backup restore /tmp/saved-bundle --yes'
k delete pod sure-restore
k scale deploy/sure-web --replicas=1
k rollout status deploy/sure-web --timeout=5m
k port-forward svc/sure-web 18300:80
```

Open `http://localhost:18300`. Sign in, open a previously filed statement, download its original PDF and compare its SHA-256 to a known copy. Check its account, transactions and closing valuation. Keep the replacement worker stopped during a drill. For actual recovery, point clients at the verified replacement, then start its worker with `k scale deploy/sure-worker --replicas=1`.

## Rotate the Sure database password

A credential change creates a new versioned Secret and rolls the web, Sidekiq and PostgreSQL pods. PostgreSQL retains role passwords on its data volume. To rotate an existing installation, first save the old private `secrets.env` off-cluster. Schedule a brief interruption, then run:

```bash
kubectl -n finance exec -it sure-postgres-0 -- psql -U sure -d sure_production -c '\password sure'
```

Enter the new password twice. Update only `POSTGRES_PASSWORD` in `k8s/apps/sure/secrets.env` to match. Apply and verify:

```bash
k8s/lab.sh apply sure
kubectl -n finance rollout status sts/sure-postgres
kubectl -n finance rollout status deploy/sure-web
kubectl -n finance rollout status deploy/sure-worker
kubectl -n finance exec deploy/sure-web -c web -- /rails/bin/rails runner 'puts ActiveRecord::Base.connection.select_value("SELECT 1")'
```

Expect `1`. If the connection fails, set the PostgreSQL role back with the same password prompt, restore the saved env file, and repeat the apply and checks. Preserve `SECRET_KEY_BASE`, the data volumes and backups throughout.
