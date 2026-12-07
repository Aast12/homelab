# Homelab workspace

Scripts live under `f/`. Each deployed script gets an authenticated webhook, a place in the PostgreSQL job queue, and a run page. Add the next bank as another script under `f/banks/` and deploy it to the same workspace.

## Publish the Nubank job

1. Complete the [Windmill installation](../k8s/apps/windmill/README.md). Start at the root of the clean merged checkout with the Windmill port-forward active. In the **Homelab** workspace, create the **banks** folder, restrict its access to the people who handle statements, and add a secret variable at `f/banks/sure_api_key` containing the existing Sure read/write API key. Sure needs accounts named **Nu Débito** and **Nu Crédito**.

2. Create an operator token in Windmill user settings. Publish the tracked script, schema and dependency lock:

   ```bash
   read -rsp 'Windmill operator token: ' WM_TOKEN; echo
   export WM_TOKEN WM_WORKSPACE=homelab BASE_INTERNAL_URL=http://localhost:18080
   (cd windmill && npx --yes windmill-cli@1.903.1 script push f/banks/nubank.py)
   unset WM_TOKEN
   ```

3. Open `f/banks/nubank` in Windmill. Under **Details and Triggers → UUID/Async**, copy the webhook URL for the script **path** and generate a webhook-specific token. Use your HTTPS Windmill hostname. The endpoint ends in `/api/w/homelab/jobs/run/p/f/banks/nubank`.

## Send a PDF from the iPhone

In **Enviar a Sure**, keep the Share Sheet input type **PDFs**. Add **Base64 Encode** on **Shortcut Input**, with **Line Breaks → None**. Configure **Get Contents of URL** as follows:

| Setting | Value |
|---|---|
| URL | The Windmill async webhook URL copied above |
| Method | POST |
| Header | `Authorization` with value `Bearer <webhook-specific token>` |
| Request body | JSON, with a **Text** field named `pdf` set to the Base64 Encode result |

Remove the previous upload header and File body. **Show Result** displays the Windmill run UUID immediately. Open **Runs** in the workspace for success, validation errors, or the Sure result. A preview with `dry_run` set to **true** validates the totals without writing to Sure. A regular run sends the original PDF, transactions and period-end valuation to Sure. Runs are marked visible to the runner only. Their inputs contain the PDF and follow Windmill’s run retention; filed PDFs are stored with the account in Sure.

To verify setup before sending the next new statement, submit a harmless invalid file. Expect HTTP 201 with a UUID, then a failed run in Windmill with “Expected a statement PDF” and no Sure writes.

```bash
read -rp 'Windmill async HTTPS URL: ' hook
read -rsp 'Webhook-specific token: ' token; echo
printf 'Authorization: Bearer %s\n' "$token" | curl -fsS -H @- -H 'Content-Type: application/json' \
  --data '{"pdf":"bm90IGEgcGRm","dry_run":true}' "$hook"
unset token
```

For the next new statement, match the run’s account, dates, transaction count and closing balance against the statement filed in Sure. If a run fails during a write, check the run and the account in Sure before retrying. Transaction external IDs and the period-end valuation upsert are stable across retries.

## Retire the previous deployment once

This step applies only where the standalone importer was installed. Pause existing submissions. From the operator machine, work against the `finance` namespace. First disable new requests and let already accepted jobs finish. The archive backup contains financial data. Place it on private storage outside the cluster.

```bash
set -euo pipefail
umask 077
read -rp 'Private off-cluster backup directory: ' destination
backup=$(mktemp -d "$destination/statements.XXXXXXXX")
kubectl -n finance patch svc nubank-import -p '{"spec":{"selector":{"cutover":"paused"}}}'
for attempt in {1..30}; do
  n=$(kubectl -n finance get endpointslice -l kubernetes.io/service-name=nubank-import -o json | jq '[.items[].endpoints[]?] | length')
  test "$n" = 0 && break
  sleep 1
done
test "$n" = 0
kubectl -n finance exec -i deploy/nubank-import -- python - <<'PY'
import sqlite3, time
from pathlib import Path
source = Path("/app/nubank_import.py").read_text()
if "threading.Thread(target=server.serve_forever" in source:
    idle_threads = 2
elif 'ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()' in source:
    idle_threads = 1
else:
    raise SystemExit("Unknown running importer; inspect in-flight uploads before retiring it")
deadline = time.monotonic() + 600
def wait():
    if time.monotonic() >= deadline:
        raise SystemExit("Drain timed out; inspect the running importer and keep its volume")
    time.sleep(1)
while len(list(Path("/proc/1/task").iterdir())) > idle_threads:
    wait()
db = Path("/statements/jobs.sqlite")
if db.exists():
    with sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True) as conn:
        while conn.execute("select count(*) from jobs where status=202").fetchone()[0]:
            wait()
PY
kubectl -n finance exec deploy/nubank-import -- tar -C /statements -czf - . > "$backup/archive.tgz"
kubectl -n finance exec -i deploy/nubank-import -- tar -C /statements -dzf - < "$backup/archive.tgz"
```

If the drain or comparison fails, keep the deployment and volume. Restore the Service with `kubectl -n finance patch svc nubank-import -p '{"spec":{"selector":{"cutover":null}}}'` and inspect the error. Before deleting anything, verify the private backup and confirm the first new statement submitted through Windmill is filed in Sure with the expected transactions and closing balance. Use a new statement once. The saved tarball restores into an empty private directory with `tar -xzf "$backup/archive.tgz" -C "$restore_dir"`. Windmill never reads or replays that archive.

```bash
kubectl -n finance delete --ignore-not-found ingress/nubank-import service/nubank-import deployment/nubank-import
kubectl -n finance get configmap,secret -o name | awk '/^(configmap\/nubank-import-app|secret\/nubank-import)(-[a-z0-9]{10})?$/' > "$backup/retired-config-names"
cat "$backup/retired-config-names"
# After checking these names belong only to the retired deployment:
while read -r resource; do kubectl -n finance delete --ignore-not-found "$resource"; done < "$backup/retired-config-names"
kubectl -n finance delete --ignore-not-found pvc/nubank-statements
```
