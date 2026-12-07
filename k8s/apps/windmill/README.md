# Self-host Windmill

The official Helm chart runs the Community server and worker in namespace `windmill`. PostgreSQL stores scripts, encrypted variables, queued inputs and run history. The database is the platform’s only persistent volume.

1. Start at the repository root in Bash. Select the target Kubernetes context and use the exact merged revision.

   ```bash
   set -euo pipefail
   git fetch origin main
   read -rp 'Full merged revision: ' rev
   git merge-base --is-ancestor "$rev" origin/main
   umask 077
   checkout=$(mktemp -d "$HOME/windmill-release.XXXXXXXX")/repo
   git worktree add --detach "$checkout" "$rev"
   cd "$checkout"
   test -z "$(git status --porcelain)"
   kubectl config current-context
   ```

2. For an existing Windmill database, restore its saved `k8s/apps/windmill/secrets.env` and proceed to step 3. For a first install, generate and privately save the database credentials.

   ```bash
   test ! -e k8s/apps/windmill/secrets.env
   claim=$(kubectl -n windmill get pvc data-windmill-postgres-0 --ignore-not-found -o name)
   test -z "$claim"
   password=$(openssl rand -hex 32)
   printf 'POSTGRES_PASSWORD=%s\nDATABASE_URL=postgres://windmill:%s@windmill-postgres:5432/windmill?sslmode=disable\n' \
     "$password" "$password" > k8s/apps/windmill/secrets.env
   unset password
   ```

3. Apply Windmill and connect to the UI on localhost.

   ```bash
   kubectl apply -k k8s/apps/windmill
   kubectl -n windmill rollout status sts/windmill-postgres --timeout=5m
   kubectl -n windmill wait --for=create deploy/windmill-app --timeout=10m
   kubectl -n windmill rollout status deploy/windmill-app --timeout=10m
   kubectl -n windmill rollout status deploy/windmill-workers-default --timeout=10m
   kubectl -n windmill port-forward svc/windmill-app 18080:8000
   ```

4. Open `http://localhost:18080`. On a fresh instance, sign in as `admin@windmill.dev` with `changeme`, change the administrator password, and create a workspace named **Homelab** with ID `homelab`. Keep the port-forward open. In a second terminal in the clean checkout, expose and verify the shared UI and API:

   ```bash
   kubectl apply -f k8s/apps/windmill/ui-ingress.yaml
   host=$(kubectl -n windmill get ingress windmill -o jsonpath='{.spec.rules[0].host}')
   curl -fsS --retry 8 "https://$host/api/version"
   ```

For the first script and Shortcut setup, see [the workspace guide](../../../windmill/README.md).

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

For an actual recovery, keep the workers stopped until you have checked pending imports against Sure. Point the platform’s database secret at the verified replacement, then reapply the platform and verify its API as in steps 3–4.
