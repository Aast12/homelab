# Homelab workspace

Scripts live under `f/`. `k8s/lab.sh apply windmill` creates the workspace `homelab` and publishes
every module of `f/finance` in it, so nothing is set up by hand in the Windmill interface. Each script also gets a
place in the PostgreSQL job queue and a run page.

## Sure imports

A Shortcut sends one file to `https://import.lab.alamst.me/import`; `https://nubank.lab.alamst.me/import` reaches the same
service (`sure-upload`, `k8s/apps/windmill/sure_upload.py`). The service accepts one file of at most 25 MiB, passes it as it is to
the Windmill script `f/finance/sure_import` and replies with the script's summary. It does not look at the file: which
source it came from, and what to write to Sure, is decided by the framework in `f/finance`.

### How the framework is laid out

| File in `windmill/f/finance` | What it does |
|---|---|
| `records.py` | The values the other files pass to each other: `Refused`, `Transaction`, `Purchase`, `Statement`, `Valuation`, `Parsed` and `Filed`. Imports nothing from `f.finance`. |
| `sure.py` | The Sure client, and nothing else: accounts, transactions, purchases, filed statements, valuations. |
| `importer.py` | The pipeline `run` and the summary; the Windmill settings (`variable`, `target`); the readers the sources share: text decoding, CSV, PDF text, Spanish dates, money, stable ids. |
| `sure_import.py` | The Windmill entry point `main(file, dry_run)`. Lists the registered sources and calls `importer.run`. Carries the library pins (`pypdf`). |
| `nubank.py`, `briq.py` | The sources. Each one recognises its files (`claims(file)`) and parses them (`parse(file)`). |

`importer.run` does the same for every file:

1. Refuses a file over 25 MiB, the limit the upload service applies too.
2. Asks every registered source `claims(file)`. Exactly one must claim the file; none gives 422 `no importer for this file`.
3. The source parses the file, checking it as a whole before anything is written, and returns a `Parsed`: what the file is, its period and balance, `setting` (the variable that names the Sure account), `expects` (what the file requires in that setting), `account_types` (the Sure account types it may go into; empty means any), its transactions, any purchases, and optionally the statement file and a closing valuation. A file that is not valid raises `Refused` with the reason.
4. With `?dry_run` it stops here and sends the summary: nothing is read from the settings and nothing is written to Sure.
5. Otherwise it reads the setting, compares each `expects` value with the setting's value (ignoring case and spacing; an empty expected value never matches), checks the account's type when `account_types` is not empty, then writes in a fixed order: the statement, the transactions, the purchases, the valuation. If Sure holds the filed statement for another account, it refuses (422) before writing the rest.
6. Replies with one summary in Spanish: the label and period, the balance, how many movements and purchases are new and how many were already there, and for a filed statement what Sure read from it and what was corrected.

Sure ignores a transaction whose external id it has; trades have none, so the importer counts the account's trades by security, date and quantity and buys only the ones beyond them. A file can therefore be sent again.

### Add a source

1. Write `windmill/f/finance/<name>.py` with `claims(file)` and `parse(file)` returning a `Parsed` (raise `Refused` for a file it cannot import). Import records from `f.finance.records` and helpers from `f.finance.importer`: every `f.finance` import names a full module path.
2. Register it in `windmill/f/finance/sure_import.py` (`import f.finance.<name> as <name>` and add it to `SOURCES`) and list its file in `windmill/kustomization.yaml` so it reaches the cluster. If it needs a library, add a `# requirements:` pin at the top of `sure_import.py` and nowhere else.
3. Give it its setting: a new folder in Infisical with one key holding JSON that has `"sure_account_id"` (the key in lowercase is the `Parsed.setting` variable), a second document for that folder in `k8s/apps/windmill/infisical-secret.yaml` with its `lab.alamst.me/required-keys` annotation, and its Secret in the projected `sources` of `k8s/apps/windmill/publish.yaml`.

Neither the upload service nor `publish.py` change: the job copies every key of the mounted Secrets, except `UPLOAD_TOKEN`, to a secret variable `f/finance/<key in lowercase>` and publishes every module.

### Set the values

Each source keeps its values in its own Infisical folder (project `homelab`, environment `prod`). A folder reaches the cluster as the
Secret of the same name in namespace `windmill`, and `k8s/lab.sh apply windmill` waits for every one of them and skips Windmill when one does not arrive.
Apply again after changing a value; a new `UPLOAD_TOKEN` takes effect within a few minutes without it.

| Folder | Secret | Key | What it is |
|---|---|---|---|
| `/nubank` | `nubank-import` | `UPLOAD_TOKEN` | The token the Shortcut sends in `X-Token`. Any long random string: `openssl rand -hex 32`. |
| `/nubank` | `nubank-import` | `SURE_API_KEY` | The Sure API key, with read and write access. |
| `/nubank` | `nubank-import` | `NUBANK_DEBIT` | JSON for the debit account, below. |
| `/nubank` | `nubank-import` | `NUBANK_CREDIT` | The same JSON for the credit card, plus `"primary_holder"`. |
| `/briq` | `briq-import` | `BRIQ` | JSON for the Briq.mx account, below. |

`UPLOAD_TOKEN` and `SURE_API_KEY` live in `/nubank` and serve every import, Briq.mx included.

The job does not check a value when it copies it. A value that is wrong is reported by the first import of a file of that source, before anything is written, and never stops the other sources.

### Nubank

- **Reads:** a Nubank México statement PDF, debit (**Cuenta Nu**) or credit (**Tarjeta de Crédito Nu**). It is claimed when its text is one of those statements.
- **Setting:** `NUBANK_DEBIT` and `NUBANK_CREDIT`, JSON of this shape. Open the account in Sure and copy its UUID from its URL.

  ```json
  {"statement_ref":"<reference on this account’s statement>","sure_account_id":"<this account’s UUID>"}
  ```

  For debit, `statement_ref` is the full **Cuenta Nu** number, including leading zeroes. For credit, it is the four digits after the masked card number, and `"primary_holder"` is the full name printed after **Tarjeta titular**. The import is refused when the file's reference or holder differs from the setting, or when a credit statement does not name exactly one holder.
- **Writes to Sure:** the statement PDF, filed with its checked period and balances (Sure's own reading is corrected where it differs); every movement as a transaction with source `nubank` (debit leaves out moves to and from cajitas and adds the month's interest and fees; credit has one charge per instalment); and the closing balance as a valuation on the last day of the period.
- **Limits:** the statement is checked against its own summary before anything is written. The type of the Sure account is not checked. A PDF that cannot be read is refused.

### Briq.mx

- **Reads:** the transaction export (CSV) of Briq.mx, UTF-8 or Windows-1252, rows newest first. It is claimed when its first record is `Fecha,Descripcion,Cantidad,Saldo`.
- **Setting:** `BRIQ`, only the Sure account, copied from its URL in Sure. Nothing in the file says which account it belongs to, so nothing else is checked against it.

  ```json
  {"sure_account_id":"<the Briq.mx account’s UUID>"}
  ```

  The account must be of type **Investment**, balance 0, currency MXN: Sure takes investments only as trades on an Investment account, and the import refuses any other type. The first file imported must start with the account's first Briq.mx row.
- **Writes to Sure:** cash rows as transactions with source `briq`, and each investment in a campaign as a purchase of one holding, `BRIQMX`, at price 1:

  | Row | Sign | In Sure |
  |---|---|---|
  | `Depósito desde cuenta de banco` | + | Income |
  | `Pago de interés de <campaign>` | + | Income |
  | `Rendimiento generado durante el fondeo de una campaña` | + | Income |
  | `Retención de ISR de intereses de <campaign>` | − | Expense |
  | `Comisión de Briq.mx de <campaign>` | − | Expense |
  | `Inversión en campaña <campaign>` | − | A purchase of `BRIQMX`: quantity is the amount, price 1 |

  The account shows the cash (`Saldo` of the newest row, Briq.mx's “Saldo disponible”) and `BRIQMX`, the principal invested in campaigns. Interest is paid out as cash, so the holding does not grow with it and matches Briq.mx's “Valor actual de tu portafolio”. The account's balance is their sum.
- **Limits:**
  - A zero amount on one of these rows is accepted and not posted or bought.
  - Any other row, or one of these with the other sign, fails the whole import with the row's text and writes nothing. The first principal repayment and a withdrawal are such rows: send the row's text to get it added.
  - The `Saldo` column is checked from the oldest row to the newest; a row that does not follow from the one before it fails the import too.
  - Import every month's file: each starts from the previous month's cash.
  - Purchases are matched by count, so do not edit, delete or add `BRIQMX` purchases by hand, and wait for a run to finish (**Runs** page of the workspace `homelab` in Windmill) before sending a file again: two runs at once buy the same investments twice.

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
import's summary. The status says what happened: 200 imported, 400 upload cut short, 401 wrong token, 413 not one file of at most
25 MiB, 422 refused with the reason (no importer for the file, not readable, does not add up, does not match the setting, wrong account), 502 the import did not finish, 504 still running. The job keeps
running in Windmill if the phone disconnects: open **Runs** in the workspace to see it. Run inputs contain
the file and follow Windmill’s run retention; filed PDFs are stored with the account in Sure.

### After merge

Do these in order, once, from a clean checkout of the merged `main` at the repository root. Nothing changes in the cluster before step 4.

1. In Sure, create the Briq.mx account as type **Investment**, balance 0, currency MXN, and copy its UUID from its URL.
2. In Infisical (project `homelab`, environment `prod`), create the folder `/briq` and add `BRIQ` with the value `{"sure_account_id":"<uuid>"}`. Do this before step 4: without it `k8s/lab.sh apply windmill` waits two minutes and then skips Windmill.
3. Check out merged `main`:

   ```bash
   git fetch origin && git switch main && git merge --ff-only origin/main
   git status --short
   export KUBECONFIG=$PWD/k8s/kubeconfig
   ```

   `git status --short` must print nothing.
4. Apply and read what the publish job did:

   ```bash
   k8s/lab.sh apply windmill
   kubectl -n windmill logs job/windmill-publish
   ```

   The log shows each variable `set`, each module of `f/finance` `published`, `sure-upload-token holds a new token` and `removed the old token nubank-upload`, and what it deleted that is not in the repository: `f/finance` scripts and the `f/banks` script, variables and folder. Uploads answer 502 for about 3 minutes, until the `sure-upload` pods read the new token: wait, then send again.
5. Delete the old upload service, which `lab.sh` does not prune. Its Ingress claims `nubank.lab.alamst.me` just like the new one, so delete it right away:

   ```bash
   kubectl -n windmill delete deployment/nubank-upload service/nubank-upload ingress/nubank-upload secret/nubank-upload-token
   for cm in $(kubectl -n windmill get configmap -o name | grep -E '^configmap/(nubank-upload|nubank-script)-[a-z0-9]+$'); do
     kubectl -n windmill delete "$cm"
   done
   kubectl -n windmill get deployment,service,ingress,configmap,secret | grep -E 'nubank-(upload|script)' || echo 'old objects gone'
   ```

   The last line prints `old objects gone` when nothing is left. The Secret `nubank-import` is Nubank's own and stays. If these are deleted too early nothing is lost: the new service already answers on both addresses.
6. Dry run one Briq.mx CSV and one Nubank PDF. A dry run writes nothing to Sure and reads no setting or account:

   ```bash
   printf 'Upload token: '; read -rs TOKEN; echo
   curl -sS -w '\nHTTP %{http_code}\n' -H "X-Token: $TOKEN" --data-binary @briq.csv "https://import.lab.alamst.me/import?dry_run"
   curl -sS -w '\nHTTP %{http_code}\n' -H "X-Token: $TOKEN" --data-binary @statement.pdf "https://import.lab.alamst.me/import?dry_run"
   ```

   Each answers `HTTP 200` and ends its summary with `(prueba: no se escribió nada en Sure)`.
7. Import for real, the oldest month first, because each Briq.mx file starts from the previous month's cash:

   ```bash
   curl -sS -w '\nHTTP %{http_code}\n' -H "X-Token: $TOKEN" --data-binary @briq.csv "https://import.lab.alamst.me/import"
   ```

   Repeat for each later month and for each Nubank PDF. Send the first file again: the summary says `Movimientos: 0 nuevos` and `Inversiones: 0 nuevas`. In Sure, the Briq.mx account shows the cash and one holding named `BRIQMX`; if the holding has another name, Sure matched `BRIQMX` to a market security, so do not import more before fixing that.
8. Switch the existing **Enviar a Sure** Shortcut to every kind of file: change its input type from PDFs to **Files**, turn on **Show in Share Sheet** (iPhone and Mac) and, on the Mac, **Use as Quick Action**, and change the host in its URL from `nubank` to `import`. `nubank.lab.alamst.me` keeps working until its name is removed from `k8s/apps/windmill/sure-upload.yaml`.

### Recovery

- A refusal wrote nothing: fix the file or the setting and send it again. A wrong setting is fixed in Infisical, then `k8s/lab.sh apply windmill`. Rows posted to a wrong Sure account are deleted in Sure: Briq.mx transactions have the source `briq` and its purchases are the `BRIQMX` trades; Nubank transactions have the source `nubank`.
- If a run fails during a write (502), check the run and the account in Sure before sending the file again. Transaction external ids and the period-end valuation upsert are stable across retries, and purchases are matched by count.
- If `k8s/lab.sh apply windmill` printed `skipped, not configured` for Windmill because `BRIQ` was missing, add the folder and key in Infisical (step 2 above) and apply again.

## Configure the media apps

The on-demand script sets application logins, connects downloaders and configures libraries. Run it after applying Jellyfin and the media apps, and after changing their settings. The downloader init container still sets credentials on disk before the processes start. HolyArrs' own setup Job runs with `k8s/lab.sh apply arr`; it can sign in to NZBGet only after this script has run once.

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
