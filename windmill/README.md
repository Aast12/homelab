# Homelab workspace

Scripts live under `f/`. Each deployed script gets an authenticated webhook, a place in the PostgreSQL job queue, and a run page. Add the next bank as another script under `f/banks/` and deploy it to the same workspace.

## Publish the Nubank job

1. Complete the [Windmill installation](../k8s/apps/windmill/README.md) and roll out the merged [Sure image and backup](../k8s/apps/sure/README.md). Start at the root of the clean merged checkout with the Windmill port-forward active. In the **Homelab** workspace, create the **banks** folder, restrict its access to the people who handle statements, and add a secret variable at `f/banks/sure_api_key` containing the existing Sure read/write API key. Create two more **secret** variables in the same folder, `f/banks/nubank_debit` and `f/banks/nubank_credit`. Use this JSON object for debit. For credit also include `"primary_holder"` with the full name printed after **Tarjeta titular**.

   ```json
   {"statement_ref":"<reference on this account’s statement>","sure_account_id":"<this account’s UUID>"}
   ```

   For debit, copy the full **Cuenta Nu** number, including leading zeroes. For credit, copy the four digits after the masked card number. Open the corresponding account in Sure and copy its UUID from its URL. Verify the pairing against the statement. The script checks the cardholder for credit and the PDF reference before uploading and the returned Sure account before posting transactions.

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

If the drain or comparison fails, keep the deployment and volume. Restore the Service with `kubectl -n finance patch svc nubank-import -p '{"spec":{"selector":{"cutover":null}}}'` and inspect the error. Before deleting anything, complete the [Sure restore drill](../k8s/apps/sure/README.md#restore-a-backup-in-an-isolated-cluster), verify the private archive and confirm the first new statement submitted through Windmill is filed in Sure with the expected transactions and closing balance. Use a new statement once. The saved tarball restores into an empty private directory with `tar -xzf "$backup/archive.tgz" -C "$restore_dir"`. Windmill never reads or replays that archive.

```bash
kubectl -n finance delete --ignore-not-found ingress/nubank-import service/nubank-import deployment/nubank-import
kubectl -n finance get configmap,secret -o name | awk '/^(configmap\/nubank-import-app|secret\/nubank-import)(-[a-z0-9]{10})?$/' > "$backup/retired-config-names"
cat "$backup/retired-config-names"
# After checking these names belong only to the retired deployment:
while read -r resource; do kubectl -n finance delete --ignore-not-found "$resource"; done < "$backup/retired-config-names"
kubectl -n finance delete --ignore-not-found pvc/nubank-statements
```

## Configure the media apps

The on-demand script sets application logins, connects downloaders and configures libraries. Run it after applying Jellyfin and the media apps, and after changing their settings. The downloader init container still sets credentials on disk before the processes start.

1. From the clean merged checkout, run `k8s/lab.sh apply jellyfin arr`. Connect to Windmill as in the installation guide. In **Homelab**, create the **media** folder and restrict access to administrators. Set the CLI credentials in Bash:

   ```bash
   set -euo pipefail
   read -rsp 'Windmill operator token: ' WM_TOKEN; echo
   export WM_TOKEN WM_WORKSPACE=homelab BASE_INTERNAL_URL=http://localhost:18080
   wm() { npx --yes windmill-cli@1.903.1 "$@"; }
   ```

2. Refresh the encrypted settings from the Secret used by the running Sonarr deployment. The filter includes the settings used to configure the apps. The VPN’s private key stays on the downloads pod.

   ```bash
   (
     umask 077
     tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
     secret=$(kubectl -n media get deploy sonarr -o json | jq -er '
       .spec.template.spec.containers[].env[]?.valueFrom.secretKeyRef |
       select(.key=="SONARR_API_KEY").name')
     kubectl -n media get secret "$secret" -o json | jq -ce '
       .data | with_entries(select(.key | test("^(ADMIN_|USENET_|OPENSUBTITLES_|ADDIC7ED_)|^(SONARR|RADARR|LIDARR|PROWLARR|BAZARR|JELLYFIN|JELLYSEERR|FLARESOLVERR|QBITTORRENT|NZBGET)_URL$|^(SONARR_API_KEY|RADARR_API_KEY|LIDARR_API_KEY|PROWLARR_API_KEY|BAZARR_API_KEY|SUBDL_API_KEY|SUBTITLE_LANGUAGES)$")))
       | map_values(@base64d) | {value:tojson,is_secret:true,description:"Media application settings"}' > "$tmp/settings.variable.json"
     wm variable push "$tmp/settings.variable.json" f/media/settings --plain-secrets
   )
   ```

3. On the **first migration only**, seed the old Jellyfin key if it exists. Skip this step on a fresh installation or once the Windmill variable exists. On fresh installs the script creates the variable as a secret after it obtains the Jellyfin key.

   ```bash
   (
     umask 077
     tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
     kubectl -n media get secret jellyfin-api-key --ignore-not-found -o json > "$tmp/old"
     if test -s "$tmp/old"; then
       jq -e '{value:(.data.key|@base64d),is_secret:true,description:"Jellyfin management key"}' \
         "$tmp/old" > "$tmp/key.variable.json"
       wm variable push "$tmp/key.variable.json" f/media/jellyfin_api_key --plain-secrets
     fi
   )
   ```

4. From the repository root, run the script and check its result. Sign into Jellyfin and open a configured application’s download-client settings. On failure, inspect its Windmill run, refresh the credentials and retry.

   ```bash
   (cd windmill && wm script push f/media/configure.py && wm script run f/media/configure)
   ```

5. Once the setup succeeds, retire the old setup Job, its cluster permissions and its saved key. Keep the app Secrets, downloader init ConfigMap and media volumes.

   ```bash
   kubectl -n media delete --ignore-not-found job/media-setup rolebinding/media-setup \
     role/media-setup serviceaccount/media-setup secret/jellyfin-api-key
   kubectl -n media rollout status deploy/downloads
   kubectl -n media get configmap -o json | jq -r '.items[] |
     select((.metadata.name|startswith("media-setup-")) and (.data|has("setup.py"))) | .metadata.name' |
     while read -r cm; do
       kubectl -n media get pods -o json | jq -e --arg cm "$cm"          '[.items[].spec.volumes[]?.configMap.name] | index($cm)==null' >/dev/null
       kubectl -n media delete configmap "$cm"
     done
   unset WM_TOKEN
   ```

[Install and verify the nightly Sure backup](../k8s/apps/sure/README.md).
