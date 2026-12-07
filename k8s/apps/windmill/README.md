# Windmill and bank statement uploads

Windmill Community runs one server, one worker and a dedicated PostgreSQL instance in the finance namespace. PostgreSQL holds the workspace, encrypted variables, job queue and results. The worker mounts the existing statement archive. Give script-editing access only to people trusted with those files. Back up PostgreSQL and the archive to private off-node storage.

The upload service accepts the existing Shortcut’s token and raw PDF or multipart body (up to 25 MiB). It saves the file before submitting its digest to Windmill. A quick job returns its result. A slower one returns HTTP 202 and a protected receipt URL. The original upload page and historical receipt links use the same token. Windmill runs the bank code independently of the client connection.

## Install after merge

1. Start in the repository with the intended Kubernetes context. Enter the full merge commit from the pull request. Use Bash for the commands in this guide.

   ```bash
   set -euo pipefail
   git fetch origin main
   read -rp 'Merged revision: ' release
   git merge-base --is-ancestor "$release" origin/main || exit 1
   umask 077
   safe=$(mktemp -d "$HOME/windmill-rollout.XXXXXXXX")
   git worktree add --detach "$safe/release" "$release"
   cd "$safe/release"
   test -z "$(git status --porcelain)" || exit 1
   kubectl config current-context
   kubectl apply -f k8s/namespaces/finance.yaml
   ```

2. On the first installation, generate the database secret once. For subsequent installs or recovery, restore the existing private `secrets.env` instead. Save it in your password manager. The archive PVC keeps its original name and data.

   ```bash
   test ! -e k8s/apps/windmill/secrets.env || exit 1
   if kubectl -n finance get pvc data-windmill-postgres-0 >/dev/null 2>&1; then
     echo "Existing database: restore its saved secrets.env and skip password generation"; exit 1
   fi
   dbpass=$(openssl rand -hex 32)
   printf 'POSTGRES_PASSWORD=%s\nDATABASE_URL=postgres://windmill:%s@windmill-postgres:5432/windmill?sslmode=disable\n' \
     "$dbpass" "$dbpass" > k8s/apps/windmill/secrets.env
   unset dbpass
   kubectl apply -k k8s/apps/windmill
   kubectl -n finance rollout status sts/windmill-postgres --timeout=5m
   until kubectl -n finance get deploy/windmill-app >/dev/null 2>&1; do sleep 2; done
   kubectl -n finance rollout status deploy/windmill-app --timeout=10m
   kubectl -n finance rollout status deploy/windmill-workers-default --timeout=10m
   kubectl -n finance port-forward svc/windmill-app 18080:8000
   ```

3. Open `http://localhost:18080`. On a fresh instance, sign in as `admin@windmill.dev` with `changeme` and change the admin password before enabling the UI Ingress. Create workspace **Banks** with ID `banks`, then create folder `banks`. In **Variables**, add secret `f/banks/sure_api_key` with the existing Sure read/write API key. The Sure accounts are **Nu Débito** and **Nu Crédito**. Create an operator token under your user settings for publishing the script. Keep the port-forward running. In a second Bash terminal in the same clean checkout, run:

   ```bash
   read -rsp 'Windmill operator token: ' WM_TOKEN; echo
   export WM_TOKEN WM_WORKSPACE=banks BASE_INTERNAL_URL=http://localhost:18080
   (cd k8s/apps/bank-import/workspace && npx --yes windmill-cli@1.903.1 script push f/banks/nubank.py)
   ```

4. Create a separate, workspace-bound token for the uploader. Enter the Shortcut’s existing upload token. On a fresh install, generate and save a token for the new clients. The following writes the private Kubernetes configuration without displaying either token.

   ```bash
   set -o pipefail
   umask 077
   read -rsp 'Shared upload token: ' upload; echo
   run_token=$(curl -fsS -H "Authorization: Bearer $WM_TOKEN" -H 'Content-Type: application/json' \
     -d '{"label":"bank-intake","workspace_id":"banks","scopes":["jobs:run:scripts:f/banks/nubank","jobs:read"]}' \
     "$BASE_INTERNAL_URL/api/users/tokens/create") || exit 1
   test -n "$upload" && test -n "$run_token" || exit 1
   printf 'UPLOAD_TOKEN=%s\nWM_RUN_TOKEN=%s\n' "$upload" "$run_token" > k8s/apps/bank-import/secrets.env
   unset run_token WM_TOKEN
   kubectl apply -k k8s/apps/bank-import
   kubectl -n finance rollout status deploy/bank-import --timeout=5m
   kubectl apply -f k8s/apps/windmill/ui-ingress.yaml
   kubectl -n finance port-forward svc/bank-import 18081:80
   ```

5. In a third terminal, preflight the new intake through the port-forward. An authenticated non-PDF is a safe rejection test. If it returns a pending receipt, open its `Location` on the same localhost port with the same header and wait for HTTP 422. Confirm the run appears under **Banks → Runs**.

   ```bash
   read -rsp 'Shared upload token: ' upload; echo
   curl -fsS http://localhost:18081/healthz
   curl -si -H "X-Token: $upload" --data-binary 'synthetic validation check' http://localhost:18081/import
   unset upload
   ```

## Switch the existing upload hostname

For an upgrade, pause submissions and keep the old worker running while it drains. Start in the clean checkout. Use a private backup directory with enough space for the entire archive. Skip the old-deployment steps on a fresh install.

```bash
set -euo pipefail
umask 077
backup=$(mktemp -d "$HOME/bank-backup.XXXXXXXX")
kubectl -n finance get ingress nubank-import -o json |
  jq 'del(.status,.metadata.managedFields,.metadata.resourceVersion,.metadata.uid,.metadata.creationTimestamp,.metadata.generation)' > "$backup/ingress.json"
kubectl -n finance patch svc nubank-import -p '{"spec":{"selector":{"cutover":"paused"}}}'
kubectl -n finance exec -i deploy/nubank-import -- python - <<'PY'
from pathlib import Path
import sqlite3, time
p = Path("/statements/jobs.sqlite")
if p.exists():
    with sqlite3.connect(f"{p.as_uri()}?mode=ro", uri=True) as db:
        while db.execute("select count(*) from jobs where status=202").fetchone()[0]:
            time.sleep(2)
PY
# Continue only after the drain exits successfully and all clients have finished sending.
kubectl -n finance exec deploy/nubank-import -- tar -C /statements -czf - . > "$backup/archive.tgz" &&
  tar -tzf "$backup/archive.tgz" >/dev/null || exit 1
kubectl -n finance scale deploy/nubank-import --replicas=0
```

For both upgrades and fresh installs, publish the route, verify HTTPS at the existing hostname and use the original Shortcut for the next new statement. Check its run in Windmill and match the statement, closing balance and transaction IDs in Sure. Keep the backup and old receipt database. A new worker must never replay the legacy queue.

```bash
kubectl apply -f k8s/apps/bank-import/legacy-ingress.yaml
host=$(kubectl -n finance get ingress nubank-import -o jsonpath='{.spec.rules[0].host}')
curl -fsS "https://$host/healthz"
```

## Recovery

Before switching, removing the pause restores intake on a running old service:
`kubectl -n finance patch svc nubank-import -p '{"spec":{"selector":{"cutover":null}}}'`.
After switching, pause submissions, scale `bank-import` to zero, and let every queued or running bank job finish in **Banks → Runs**. If a job cannot finish, inspect its receipt and Sure before retrying anything. To revert an upgrade, start at the merged checkout and use the previous merged importer on the same archive:

```bash
prior=$(git rev-parse HEAD^1)
git fetch origin main
git merge-base --is-ancestor "$prior" origin/main || exit 1
git worktree add --detach "$backup/previous" "$prior"
old="$backup/previous/k8s/apps/nubank-import"
test -f "$old/kustomization.yaml" || exit 1
# Restore the original private secrets.env (Sure key and unchanged upload token).
read -rp 'Path to original importer secrets.env: ' previous_secrets
install -m 600 "$previous_secrets" "$old/secrets.env"
kubectl -n finance scale deploy/bank-import --replicas=0
kubectl apply -k "$old"
kubectl -n finance patch svc nubank-import -p '{"spec":{"selector":{"cutover":null}}}'
kubectl -n finance rollout status deploy/nubank-import --timeout=5m
kubectl apply -f "$backup/ingress.json"
curl -fsS "https://$host/healthz"
```

Keep Windmill and both PVCs for receipts and recovery. For disaster recovery, restore the database and archive from the same quiesced backup. A private database dump can be taken with `kubectl -n finance exec windmill-postgres-0 -- pg_dump -Fc -U windmill windmill > "$backup/windmill.dump"`.

## Add a bank job

Publish a script under `f/banks/<bank>` in the same workspace. Jobs started in Windmill can define their own inputs and schedules. To accept PDFs from the shared uploader, accept `digest`, `filename_b64` and `dry_run`. Read and verify the SHA-256 of `/statements/<first 16 hex characters>.pdf` (or `.bin` for rejected inputs). Return `{"status":200,"message":"…"}` on completion or 422 for a rejected input. Add the bank slug to `BANK_SCRIPTS` in the intake deployment and grant its exact script-run scope when issuing the replacement service token. Submit to `POST /import/<bank>`. The original `POST /import` continues to select Nubank.
