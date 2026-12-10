# Homelab workspace

Scripts live under `f/`. `k8s/lab.sh apply windmill` creates the workspace `homelab` and publishes
the Sure import scripts in it, so nothing is set up by hand in the Windmill interface. Each script also gets a
place in the PostgreSQL job queue and a run page. Add the next source as another script under `f/finance/`.

## Sure imports

A Shortcut sends a file to `https://import.lab.alamst.me/import` or `https://nubank.lab.alamst.me/import`; both addresses reach the same service.
A small service there reads the file, starts the matching job in Windmill and replies with its result:

| The file | Job | Imports |
|---|---|---|
| Starts with `%PDF` | `f/finance/nubank` | A Nubank México statement, debit account or credit card. |
| First line is `Fecha,Descripcion,Cantidad,Saldo` | `f/finance/briq` | A Briq.mx transaction export (CSV). |

Any other file is refused with status 422.

### Set the values

Set these five values in Infisical (project `homelab`, environment `prod`, folder `/nubank`). They reach the cluster as the Secret `nubank-import` in namespace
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

### Set up Briq.mx

1. In Sure, create the Briq.mx account as type **Investment**, balance 0, currency MXN. The import refuses any other type, because Sure takes investments only as trades on an Investment account. The first file you import must start with the account's first Briq.mx row.
2. Copy the account's UUID from its URL.
3. In Infisical (project `homelab`, environment `prod`, folder `/nubank`), add `BRIQ` with the value `{"sure_account_id":"<uuid>"}`. Do this before the next step: without it `k8s/lab.sh apply windmill` waits and then skips Windmill.
4. Run `k8s/lab.sh apply windmill`.

The first apply also does these once. It deletes the `f/banks` script, variables and folder. It creates a new upload token and deletes the old one, so uploads can fail with 502 for about 3 minutes, until the upload pods read the new token: wait, then send again.

Check it:

- `kubectl -n windmill logs job/windmill-publish` shows `f/finance/nubank` and `f/finance/briq` published.
- A dry run writes nothing to Sure. Put the `UPLOAD_TOKEN` value in `TOKEN`, then send a Briq.mx CSV and a Nubank PDF:

  ```bash
  curl -sS -w '\nHTTP %{http_code}\n' -H "X-Token: $TOKEN" --data-binary @briq.csv "https://import.lab.alamst.me/import?dry_run"
  curl -sS -w '\nHTTP %{http_code}\n' -H "X-Token: $TOKEN" --data-binary @statement.pdf "https://import.lab.alamst.me/import?dry_run"
  ```

  Each answers `HTTP 200` and ends its summary with `(prueba: no se escribió nada en Sure)`. A dry run does not read `BRIQ` or the account; the first real import checks both and refuses before writing.
- After the first real import, Sure shows the cash (`Saldo` of the newest row, Briq.mx's “Saldo disponible”) and one holding, `BRIQMX`, for the money in campaigns (Briq.mx's “Valor actual de tu portafolio”). The account's balance is their sum. Send the same file again: the summary says `Inversiones: 0 nuevas`. If the holding has another name, Sure matched `BRIQMX` to a market security: tell the maintainer before importing more.

### Briq.mx rows

Sure’s account must be of type Investment. It shows the cash in Briq.mx and one holding, `BRIQMX`, for the principal invested in campaigns, not one holding per project.

| Row | Sign | In Sure |
|---|---|---|
| `Depósito desde cuenta de banco` | + | Income |
| `Pago de interés de <campaign>` | + | Income |
| `Rendimiento generado durante el fondeo de una campaña` | + | Income |
| `Retención de ISR de intereses de <campaign>` | − | Expense |
| `Comisión de Briq.mx de <campaign>` | − | Expense |
| `Inversión en campaña <campaign>` | − | A purchase of the `BRIQMX` holding: quantity is the amount, price 1 |

- Rows come newest first, as Briq.mx exports them. The file may be UTF-8 or Windows-1252 and at most 1 MiB.
- A zero amount on one of these rows is accepted and not posted or bought.
- Any other row, or one of these with the other sign, fails the whole import with the row’s text and writes nothing. The first principal repayment and a withdrawal are such rows: send the row’s text to get it added.
- The `Saldo` column is checked from the oldest row to the newest; a row that does not follow from the one before it fails the import too.
- Sending the same file again, or a longer one, adds only the new rows, and a failed import can simply be sent again. Transactions have a stable ID. Purchases have none, so the import counts the account's `BRIQMX` purchases by date and amount and buys only the investments beyond them. So do not edit, delete or add `BRIQMX` purchases by hand, and wait for a run to finish (see **Runs**) before sending a file again: two runs at once buy the same investments twice.
- Import every month’s file: each starts from the previous month’s cash.

Recovery: after a wrong `BRIQ` value, fix it in Infisical and apply again. Rows posted into a wrong account are deleted in Sure; the transactions have the source `briq`, and the purchases are the `BRIQMX` trades.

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
25 MB (1 MiB for a CSV), 422 not a Nubank statement or Briq.mx export, or one that does not add up, 502 the import did not finish. The job keeps
running in Windmill if the phone disconnects: open **Runs** in the workspace to see it. Run inputs contain
the file and follow Windmill’s run retention; filed PDFs are stored with the account in Sure.

To switch the existing **Enviar a Sure** Shortcut from Nubank PDFs to both kinds of file: change its input type from PDFs to **Files**, change the host in its URL from `nubank` to `import`, and turn on **Show in Share Sheet** (and, on the Mac, **Use as Quick Action** with the Services menu). `nubank.lab.alamst.me` can be removed later.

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
