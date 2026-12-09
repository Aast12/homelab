# Self-host Windmill

The official Helm chart runs the Community server and worker in namespace `windmill`. PostgreSQL stores scripts, encrypted variables, queued inputs and run history. The database is the platform’s only persistent volume.

### Deploy Windmill

1. Start in `~/projs/homelab` at the clean revision verified on remote main. For a new database, set `POSTGRES_PASSWORD` in the private file `k8s/apps/windmill/secrets.env`. Generate a password with `openssl rand -hex 32` and save a private backup. For an existing database, keep the current password. You can remove the old `DATABASE_URL` line.

2. Install Windmill, its HTTPS ingress and the Nubank upload service.

   ```bash
   cd ~/projs/homelab
   KUBECONFIG="$PWD/k8s/kubeconfig" k8s/lab.sh apply --strict windmill
   ```

   The first start takes a few minutes. The apply also creates the Secret `windmill-superadmin` once, which the upload service and the publishing job use to call Windmill, and runs the job `windmill-publish` on every apply. It creates the workspace `homelab` and its `banks` folder, copies the Nubank values into the folder's variables and publishes `f/banks/nubank`. Follow it with `kubectl -n windmill logs -f job/windmill-publish`.

3. Set the [Nubank values](../../../windmill/README.md#set-the-values). The upload service starts once the Secret `nubank-import` exists; apply again after changing them.

4. Open [the dashboard](https://windmill.lab.alamst.me). The first login is `admin@windmill.dev` / `changeme`: replace those credentials. The `homelab` workspace is already there.

If startup fails, keep the database volume and the saved password and reapply after correcting the configuration.

## Backup and recovery

Keep the database credentials and a private, off-node backup of the whole PostgreSQL cluster, including Windmill’s database roles. Run from the operator machine:

```bash
set -euo pipefail
umask 077
backup=$(mktemp -d "$HOME/windmill-backup.XXXXXXXX")
kubectl -n windmill exec windmill-postgres-0 -- pg_dumpall -U windmill > "$backup/cluster.sql"
```

To verify or recover, use a fresh PostgreSQL 17 instance initialised with `POSTGRES_USER=windmill` and `POSTGRES_DB=postgres`, isolated from workers. The restore skips just the creation of the existing bootstrap role and restores its original permissions and password. Set the context and pod to this empty replacement. Restore and check the workspace and scripts:

```bash
read -rp 'Replacement Kubernetes context: ' recovery_context
read -rp 'Replacement database pod (in namespace windmill): ' recovery_pod
set -o pipefail
awk '!seen && $0 == "CREATE ROLE windmill;" {seen=1; next} {print} END {if (!seen) exit 1}' "$backup/cluster.sql" | \
  kubectl --context "$recovery_context" -n windmill exec -i "$recovery_pod" -- \
  psql -X -v ON_ERROR_STOP=1 -U windmill -d postgres > /dev/null
kubectl --context "$recovery_context" -n windmill exec "$recovery_pod" -- \
  psql -X -U windmill -d windmill -c 'SELECT id FROM workspace' -c 'SELECT DISTINCT path FROM script'
```

For an actual recovery, keep the workers stopped until you have checked pending imports against Sure. Point the platform’s database secret at the verified replacement, then reapply the platform and verify its API over HTTPS.
