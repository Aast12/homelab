# Homelab workspace

Scripts live under `f/`. `k8s/lab.sh apply windmill` creates the workspace `homelab` and publishes
every module of `f/finance` in it, so nothing is set up by hand in the Windmill interface. Each script also gets a
place in the PostgreSQL job queue and a run page.

## Sure imports

A Shortcut sends a file to `https://import.lab.alamst.me/import`; `https://nubank.lab.alamst.me/import`, the address the
Shortcut used before, reaches the same service. The service passes the file as it is, with its filename when it has
one, to the Windmill script `f/finance/sure_import` and replies with the script's summary. It does not look at the
file: which bank it came from, and what to write to Sure, is decided by the framework in `f/finance`.

### How the framework is laid out

| File in `windmill/f/finance` | What it does |
|---|---|
| `sure_import.py` | The Windmill entry point. Lists the registered sources and calls `importer.run`. Carries the `pypdf` pin the PDF source needs. |
| `importer.py` | The pipeline and what every source shares: the `Refused` error, the result types (`Parsed`, `Transaction`, `Purchase`, `Statement`, `Valuation`), text decoding, CSV reading under an exact header, Spanish month dates, money, stable external ids and the summary. |
| `sure.py` | The only code that talks to Sure (accounts, transactions, purchases, filed statements, valuations) and the only reader of Windmill variables. |
| `nubank.py`, `briq.py` | The sources. Each one only recognises its files, parses them and checks its own setting. |

`importer.run` does the same for every file:

1. Asks every registered source `claims(file, filename)`. Exactly one must claim the file; none gives 422 `no importer for this file`.
2. The source parses the file, checking it as a whole before anything is written, and returns a `Parsed`: what the file is, its period and balance, the settings variable that names the Sure account, the Sure account types it may go into, its transactions, any purchases, and optionally the statement file and a closing valuation. A file that is not valid raises `Refused` with the reason.
3. With `?dry_run` it stops here and sends the summary: nothing is read from the settings and nothing is written to Sure.
4. Otherwise it reads the source's settings variable, lets the source check it against the file (`check`), looks the account up in Sure and refuses an account of another type, then writes in a fixed order: the statement, the transactions, the purchases, the valuation. Sure ignores a transaction or purchase it already has, so a file can be sent again.
5. Replies with one summary in Spanish: the label and period, the balance, how many movements and purchases are new and how many were already there, and for a filed statement what Sure read from it and what was corrected.

### Add a source

1. Write `windmill/f/finance/<name>.py` with `claims(file, filename)`, `parse(file)` returning an `importer.Parsed` (raise `importer.Refused` for a file it cannot import) and `check(parsed, setting)` for what the setting must match in the file. `Parsed.setting` names its settings variable and `Parsed.account_types` the Sure account types it may go into.
2. Register it: import it in `windmill/f/finance/sure_import.py` and add it to `SOURCES`, and list its file in `windmill/kustomization.yaml` so it reaches the cluster.
3. Give it its setting: a new folder in Infisical with one key holding `{"sure_account_id": "<UUID>"}` plus whatever its `check` reads, a second document for that folder in `k8s/apps/windmill/infisical-secret.yaml`, and its Secret under `sources` in `k8s/apps/windmill/publish.yaml`.

Neither the upload service nor `publish.py` change: the job copies every key of the mounted Secrets, except `UPLOAD_TOKEN`, to a secret variable `f/finance/<key in lowercase>` and publishes every module.

### Set the values

Each source keeps its values in its own Infisical folder (project `homelab`, environment `prod`). A folder reaches the cluster as the
Secret of the same name in namespace `windmill`, and `k8s/lab.sh apply windmill` waits for every one of them. Apply again after changing a value;
a new `UPLOAD_TOKEN` takes effect within a minute without it.

| Folder | Secret | Key | What it is |
|---|---|---|---|
| `/nubank` | `nubank-import` | `UPLOAD_TOKEN` | The token the Shortcut sends in `X-Token`. Any long random string: `openssl rand -hex 32`. |
| `/nubank` | `nubank-import` | `SURE_API_KEY` | The existing Sure API key, with read and write access. Every source uses it. |
| `/nubank` | `nubank-import` | `NUBANK_DEBIT` | JSON for the debit account, below. |
| `/nubank` | `nubank-import` | `NUBANK_CREDIT` | The same JSON for the credit card, plus `"primary_holder"`: the full name printed after **Tarjeta titular**. |
| `/briq` | `briq-import` | `BRIQ` | JSON for the Briq.mx account, below. |

```json
{"statement_ref":"<reference on this account’s statement>","sure_account_id":"<this account’s UUID>"}
```

For debit, copy the full **Cuenta Nu** number, including leading zeroes. For credit, copy the four digits
after the masked card number. Open the corresponding account in Sure and copy its UUID from its URL. At the first
import of a file the source checks the cardholder for credit and the reference, and the job checks the account's type in Sure,
before anything is posted. Nubank debit goes into a Checking (depository) account and credit into a Credit Card account.

`BRIQ` holds only the Sure account that receives the Briq.mx rows, copied from its URL in Sure:

```json
{"sure_account_id":"<the Briq.mx account’s UUID>"}
```

The job does not check a value when it copies it. A value that is wrong is reported by the first import of a file of that source, before anything is written, and never stops the other sources.

### Set up Briq.mx

1. In Sure, create the Briq.mx account as type **Investment**, balance 0, currency MXN. The import refuses any other type, because Sure takes investments only as trades on an Investment account. The first file you import must start with the account's first Briq.mx row.
2. Copy the account's UUID from its URL.
3. In Infisical (project `homelab`, environment `prod`), create the folder `/briq` and add `BRIQ` with the value `{"sure_account_id":"<uuid>"}`. Do this before the next step: without it `k8s/lab.sh apply windmill` waits two minutes and then skips Windmill.
4. Run `k8s/lab.sh apply windmill`.
5. Delete what the previous version left in the cluster, below.

Check it:

- `kubectl -n windmill logs job/windmill-publish` shows each module of `f/finance` published and `sure-import-token holds a new token` on the first run.
- A dry run writes nothing to Sure. Put the `UPLOAD_TOKEN` value in `TOKEN`, then send a Briq.mx CSV and a Nubank PDF:

  ```bash
  curl -sS -w '\nHTTP %{http_code}\n' -H "X-Token: $TOKEN" --data-binary @briq.csv "https://import.lab.alamst.me/import?dry_run"
  curl -sS -w '\nHTTP %{http_code}\n' -H "X-Token: $TOKEN" --data-binary @statement.pdf "https://import.lab.alamst.me/import?dry_run"
  ```

  Each answers `HTTP 200` and ends its summary with `(prueba: no se escribió nada en Sure)`. A dry run does not read the settings or the account; the first real import checks them and refuses before writing.
- After the first real Briq.mx import, Sure shows the cash (`Saldo` of the newest row, Briq.mx's “Saldo disponible”) and one holding, `BRIQMX`, for the money in campaigns (Briq.mx's “Valor actual de tu portafolio”). The account's balance is their sum. Send the same file again: the summary says `Inversiones: 0 nuevas`. If the holding has another name, Sure matched `BRIQMX` to a market security: tell the maintainer before importing more.

### After the first apply of this version

The first apply publishes the new scripts, creates the Secret `sure-import-token` with a new upload token and deletes the old
tokens and the `f/banks` script, variables and folder (and, on every apply, any `f/finance` script that is no longer in the repository). Uploads
can fail with 502 for about 3 minutes, until the `sure-import` pods read the new token: wait, then send again.

The old service is not pruned by `lab.sh`, and its Ingress claims `nubank.lab.alamst.me` just like the new one, so delete it right after the apply:

```bash
kubectl -n windmill delete deployment/nubank-upload service/nubank-upload ingress/nubank-upload secret/nubank-upload-token
for cm in $(kubectl -n windmill get configmap -o name | grep -E '^configmap/(nubank-upload|nubank-script)-[a-z0-9]+$'); do
  kubectl -n windmill delete "$cm"
done
kubectl -n windmill get deployment,service,ingress,configmap,secret | grep -E 'nubank-(upload|script)' || echo 'old objects gone'
```

The last line prints `old objects gone` when nothing is left. The Secret `nubank-import` is Nubank's own and stays. If the old objects are deleted
too early, nothing is lost: the new service already answers on both addresses.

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

- A file is a Briq.mx export when its first line is `Fecha,Descripcion,Cantidad,Saldo`. Rows come newest first, as Briq.mx exports them. The file may be UTF-8 or Windows-1252 and at most 1 MiB.
- A zero amount on one of these rows is accepted and not posted or bought.
- Any other row, or one of these with the other sign, fails the whole import with the row’s text and writes nothing. The first principal repayment and a withdrawal are such rows: send the row’s text to get it added.
- The `Saldo` column is checked from the oldest row to the newest; a row that does not follow from the one before it fails the import too.
- Sending the same file again, or a longer one, adds only the new rows, and a failed import can simply be sent again. Transactions have a stable ID. Purchases have none, so the import counts the account's `BRIQMX` purchases by date and amount and buys only the investments beyond them. So do not edit, delete or add `BRIQMX` purchases by hand, and wait for a run to finish (see **Runs**) before sending a file again: two runs at once buy the same investments twice.
- Import every month’s file: each starts from the previous month’s cash.

### Send a file from the iPhone or the Mac

Create one Shortcut, **Enviar a Sure**. Set its input type to **Files**, turn on **Show in Share Sheet**
(iPhone and Mac) and, on the Mac, **Use as Quick Action**. Add **Get Contents of URL**:

| Setting | Value |
|---|---|
| URL | `https://import.lab.alamst.me/import` |
| Method | POST |
| Header | `X-Token` with the `UPLOAD_TOKEN` value |
| Request body | File, with the shared file |

Add `?dry_run` to the URL to check a file without writing to Sure. **Show Result** displays the
import's summary. The status says what happened: 200 imported, 401 wrong token, 413 not one file of at most
25 MB, 422 refused with the reason (no importer for the file, not readable, does not add up, wrong account), 502 the import did not finish, 504 still running. The job keeps
running in Windmill if the phone disconnects: open **Runs** in the workspace to see it. Run inputs contain
the file and follow Windmill’s run retention; filed PDFs are stored with the account in Sure.

To switch the existing **Enviar a Sure** Shortcut from Nubank PDFs to every kind of file: change its input type from PDFs to **Files** and the host in its URL from `nubank` to `import`. `nubank.lab.alamst.me` keeps working until its name is removed from `k8s/apps/windmill/sure-import.yaml`.

### Recovery

- A refusal wrote nothing: fix the file or the setting and send it again. A wrong setting is fixed in Infisical, then `k8s/lab.sh apply windmill`. Rows posted to a wrong Sure account are deleted in Sure: Briq.mx transactions have the source `briq` and its purchases are the `BRIQMX` trades; Nubank transactions have the source `nubank`.
- If a run fails during a write (502), check the run and the account in Sure before sending the file again.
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
