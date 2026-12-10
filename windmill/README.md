# Homelab workspace

Scripts live under `f/`. `k8s/lab.sh apply windmill` creates the workspace `homelab` and publishes
the Sure import scripts in it, so nothing is set up by hand in the Windmill interface. Each script also gets a
place in the PostgreSQL job queue and a run page. Add the next source as another script under `f/finance/`.

## Sure imports

One Shortcut sends a file to `https://import.lab.alamst.me/import` (`https://nubank.lab.alamst.me/import` still works).
A small service there reads the file, starts the matching job in Windmill and replies with its result:

| The file | Job | Imports |
|---|---|---|
| Starts with `%PDF` | `f/finance/nubank` | A Nubank México statement, debit account or credit card. |
| First line is `Fecha,Descripcion,Cantidad,Saldo` | `f/finance/briq` | A Briq.mx transaction export (CSV). |

Any other file is refused with status 422.

### Set the values

Set these five values in Infisical. They reach the cluster as the Secret `nubank-import` in namespace
`windmill`, and `k8s/lab.sh apply windmill` copies the last four into secret variables of the
workspace's `finance` folder. Apply again after changing any of them; a new `UPLOAD_TOKEN` takes effect
within a minute without it.

| Value | What it is |
|---|---|
| `UPLOAD_TOKEN` | The token the Shortcut sends in `X-Token`. Any long random string: `openssl rand -hex 32`. |
| `SURE_API_KEY` | The existing Sure API key, with read and write access. |
| `NUBANK_DEBIT` | JSON for the debit account, below. |
| `NUBANK_CREDIT` | The same JSON for the credit card, plus `"primary_holder"`: the full name printed after **Tarjeta titular**. |
| `BRIQ` | JSON for the Briq.mx account, below. |

```json
{"statement_ref":"<reference on this account’s statement>","sure_account_id":"<this account’s UUID>"}
```

For debit, copy the full **Cuenta Nu** number, including leading zeroes. For credit, copy the four digits
after the masked card number. Open the corresponding account in Sure and copy its UUID from its URL. The
job checks the cardholder for credit and the PDF reference before uploading, and the returned Sure account
before posting transactions.

`BRIQ` holds only the Sure account that receives the Briq.mx rows, copied from its URL in Sure:

```json
{"sure_account_id":"<the Briq.mx account’s UUID>"}
```

### Briq.mx exports

Sure’s balance for the account is the sum of the posted rows: the cash in Briq plus the principal invested in campaigns.

| Row | Sign | In Sure |
|---|---|---|
| `Depósito desde cuenta de banco` | + | Income |
| `Pago de interés de <campaign>` | + | Income |
| `Rendimiento generado durante el fondeo de una campaña` | + | Income |
| `Retención de ISR de intereses de <campaign>` | − | Expense |
| `Comisión de Briq.mx de <campaign>` | − | Expense |
| `Inversión en campaña <campaign>` | − | Not posted: the money moves into a campaign and stays yours |

Any other row, or one of these with the other sign (a principal repayment or a withdrawal, for example),
fails the whole import and names the row; nothing is written until the script knows it. The `Saldo`
column is checked from the oldest row to the newest, and a row that does not follow from the one before it fails the import too.
Each row has a stable ID, so sending the same file again, or a later export of the same account, adds only the new rows.
The file may be UTF-8 or Windows-1252 and at most 1 MiB.

### Send a file from the iPhone or the Mac

Create one Shortcut, **Enviar a Sure**. Set its input type to **Files** (PDF and CSV), turn on **Show in Share Sheet**
(iPhone and Mac) and, on the Mac, **Use as Quick Action**. Add **Get Contents of URL**:

| Setting | Value |
|---|---|
| URL | `https://import.lab.alamst.me/import` |
| Method | POST |
| Header | `X-Token` with the `UPLOAD_TOKEN` value |
| Request body | File, with the shared file |

Add `?dry_run` to the URL to check a file without writing to Sure. **Show Result** displays the
import's summary. The status says what happened: 200 imported, 401 wrong token, 413 not one file of at most
25 MB, 422 not a Nubank statement or Briq.mx export, or one that does not add up, 502 the import did not finish. The job keeps
running in Windmill if the phone disconnects: open **Runs** in the workspace to see it. Run inputs contain
the file and follow Windmill’s run retention; filed PDFs are stored with the account in Sure.

If a run fails during a write, check the run and the account in Sure before sending the file again.
Transaction external IDs and the period-end valuation upsert are stable across retries.

## Configure the media apps

The on-demand script sets application logins, connects downloaders and configures libraries. Run it after applying Jellyfin and the media apps, and after changing their settings. The downloader init container still sets credentials on disk before the processes start.

1. After `k8s/lab.sh apply jellyfin arr`, sign in to the Windmill dashboard and create an operator token in your user settings. In **Homelab**, create the **media** folder and restrict access to administrators. Set the CLI credentials in Bash:

   ```bash
   set -euo pipefail
   read -rsp 'Windmill operator token: ' WM_TOKEN; echo
   wm() { npx --yes windmill-cli@1.903.1 --workspace homelab --base-url https://windmill.lab.alamst.me --token "$WM_TOKEN" "$@"; }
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

3. From the repository root, run the script and check its result. Sign into Jellyfin and open a configured application’s download-client settings. On failure, inspect its Windmill run, refresh the credentials and retry.

   ```bash
   (cd windmill && wm script push f/media/configure.py && wm script run f/media/configure)
   ```
