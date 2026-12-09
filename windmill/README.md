# Homelab workspace

Scripts live under `f/`. `k8s/lab.sh apply windmill` creates the workspace `homelab` and publishes
the Nubank script in it, so nothing is set up by hand in the Windmill interface. Each script also gets a
place in the PostgreSQL job queue and a run page. Add the next bank as another script under `f/banks/`.

## Nubank statements

Install Windmill as in [the platform guide](../k8s/apps/windmill/README.md). The iPhone Shortcut sends a
statement PDF to `https://nubank.lab.alamst.me/import`; a small service there starts the `f/banks/nubank`
job and replies with its result.

### Set the values

Set these four values in Infisical. They reach the cluster as the Secret `nubank-import` in namespace
`windmill`, and `k8s/lab.sh apply windmill` copies the last three into secret variables of the
workspace's `banks` folder. Apply again after changing any of them; a new `UPLOAD_TOKEN` takes effect
within a minute without it.

| Value | What it is |
|---|---|
| `UPLOAD_TOKEN` | The token the Shortcut sends in `X-Token`. Any long random string: `openssl rand -hex 32`. |
| `SURE_API_KEY` | The existing Sure API key, with read and write access. |
| `NUBANK_DEBIT` | JSON for the debit account, below. |
| `NUBANK_CREDIT` | The same JSON for the credit card, plus `"primary_holder"`: the full name printed after **Tarjeta titular**. |

```json
{"statement_ref":"<reference on this account’s statement>","sure_account_id":"<this account’s UUID>"}
```

For debit, copy the full **Cuenta Nu** number, including leading zeroes. For credit, copy the four digits
after the masked card number. Open the corresponding account in Sure and copy its UUID from its URL. The
job checks the cardholder for credit and the PDF reference before uploading, and the returned Sure account
before posting transactions.

### Send a PDF from the iPhone

In **Enviar a Sure**, keep the Share Sheet input type **PDFs** and configure **Get Contents of URL**:

| Setting | Value |
|---|---|
| URL | `https://nubank.lab.alamst.me/import` |
| Method | POST |
| Header | `X-Token` with the `UPLOAD_TOKEN` value |
| Request body | File, with the shared PDF |

Add `?dry_run` to the URL to check a statement without writing to Sure. **Show Result** displays the
import's summary. The status says what happened: 200 imported, 401 wrong token, 413 not one PDF of at most
25 MB, 422 not a Nubank statement or one that does not add up, 502 the import did not finish. The job keeps
running in Windmill if the phone disconnects: open **Runs** in the workspace to see it. Run inputs contain
the PDF and follow Windmill’s run retention; filed PDFs are stored with the account in Sure.

If a run fails during a write, check the run and the account in Sure before sending the PDF again.
Transaction external IDs and the period-end valuation upsert are stable across retries.

## Configure the media apps

The on-demand script sets application logins, connects downloaders and configures libraries. Run it after applying Jellyfin and the media apps, and after changing their settings. The downloader init container still sets credentials on disk before the processes start.

1. From the clean merged checkout, run `k8s/lab.sh apply jellyfin arr`. Sign in to the Windmill dashboard and create an operator token in your user settings. In **Homelab**, create the **media** folder and restrict access to administrators. Set the CLI credentials in Bash:

   ```bash
   set -euo pipefail
   read -rsp 'Windmill operator token: ' WM_TOKEN; echo
   export WM_TOKEN WM_WORKSPACE=homelab BASE_INTERNAL_URL=https://windmill.lab.alamst.me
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
