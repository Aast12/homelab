# Homelab

Two kinds of machine serve everything under one domain (`lab.alamst.me`):

- **A Raspberry Pi** (`core/`, Docker Compose): DNS (Blocky), the front proxy (Traefik), the
  dashboard (Glance) and Home Assistant.
- **A k3s cluster** (`k8s/`): the other apps, except Nod's host-native Docker stack (`host/nod/`)
  on a cluster node. Some nodes are **media nodes**: they hold the media library at `/data`,
  and only they run the apps that need it.

Blocky answers the domain and every name under it with the Pi's address. The Pi's Traefik serves
its own apps and forwards every other name to the cluster's floating address, which kube-vip
keeps on one healthy node. So DNS never changes when you add an app.

The values specific to a home (addresses, domain, tokens) live in two git-ignored files:
`core/.env` on the Pi and `k8s/cluster.env` on the machine you run the cluster script from. Each
has an `.example` beside it that explains every value.

## Set up the Pi

Give the Pi a stable address (a DHCP reservation or a static address), then:

```bash
cp core/.env.example core/.env && $EDITOR core/.env
core/setup.sh
```

Point the router's DHCP DNS server at the Pi so every device resolves the domain through Blocky.

Home Assistant keeps its HTTP settings outside the repo. Open it once directly at
`http://<Pi address>:8123`, go to Settings → System → Network, turn on the reverse proxy
(X-Forwarded-For), and trust `172.16.0.0/12`, the range Docker gives Traefik's network. Until then,
`https://ha.<domain>` answers 400.

Away from home, devices reach the lab over NetBird. `setup.sh` points the public records for the
domain and `*.` the domain at the Pi's NetBird address, so they resolve anywhere without clashing
with the network you are on; at home Blocky answers with the Pi's home address. Re-run
`setup.sh` if the Pi ever gets a new NetBird address.

## Set up the cluster

A machine's role and whether it holds media are separate:

- **Role:** one machine is the **control-plane node** (k3s calls it the *server*), the one at
  `K3S_SERVER` in `k8s/cluster.env`. Every other machine is a **worker node** (k3s: *agent*).
- **Media:** `--media` marks any machine, control-plane or worker, that holds the media library at
  `/data`.

Steps 2 and 3 run once per machine; machines already in the cluster don't need them again.

1. Give every machine a stable address and fill in `k8s/cluster.env`:

   ```bash
   cp k8s/cluster.env.example k8s/cluster.env && $EDITOR k8s/cluster.env
   ```

2. Install k3s on the control-plane node. Add `--media` if it holds the media library:

   ```bash
   k8s/lab.sh node server [--media] <user@control-plane-node>
   export KUBECONFIG=$PWD/k8s/kubeconfig
   ```

3. Install k3s on each worker node, with `--media` on the ones that hold the media library:

   ```bash
   k8s/lab.sh node agent [--media] <user@worker-node>
   ```

Fill in the `secrets.env` of every folder you want running (copy its `secrets.env.example`; the
comments say where each value comes from), then deploy:

```bash
k8s/lab.sh apply              # everything that is configured; prints what it skipped
k8s/lab.sh apply sure arr     # only these apps
k8s/lab.sh apply --strict     # everything, or stop if anything is not configured
```

`apply` always applies the namespaces and the infrastructure first. Re-run it after any change.

| Folder | What | Namespace | Needs `secrets.env` |
|---|---|---|---|
| `k8s/infra/kube-vip` | The cluster's floating address | `kube-system` | no |
| `k8s/infra/cert-manager` | Wildcard certificate for the domain | `cert-manager` | Cloudflare token |
| `k8s/infra/media-library` | The library on the media nodes | `media` | no |
| `k8s/apps/jellyfin` | Jellyfin | `media` | no |
| `k8s/apps/audiobookshelf` | Audiobookshelf | `media` | no |
| `k8s/apps/arr` | Jellyseerr, Sonarr, Radarr, Lidarr, Bazarr, Prowlarr, FlareSolverr, qBittorrent and nzbget behind a VPN, and the Job that wires them | `media` | one login, API keys, Proton VPN key |
| `k8s/apps/sure` | Sure ([the homelab image](#the-sure-image)), with nightly database dumps | `finance` | app secrets |
| `k8s/apps/nubank-import` | Imports Nubank statement PDFs into Sure | `finance` | Sure API key, upload token |
| `k8s/apps/syncfy-bridge` | Feeds the American Express card from Syncfy to Sure | `finance` | Syncfy API key and user, bridge token |
| `k8s/apps/litellm` | [LiteLLM model gateway](#litellm-model-gateway) | `litellm` | provider keys and database credentials |
| `k8s/apps/nod` | Private routing to host-native Nod; installation uses `host/nod/nod.sh` | `nod` | no |

## LiteLLM model gateway

Kustomize creates the `litellm` namespace and places the gateway, PostgreSQL,
and their generated configuration and credentials there. In `10-config.yaml`,
`os.environ/ANTHROPIC_API_KEY` tells LiteLLM to read the variable from the
gateway container. Kustomize builds the Secret from `secrets.env`, and the
Deployment imports it with `envFrom`.

The private gateway is `https://litellm.lab.alamst.me/v1`. It offers `fast`
(Claude Haiku 5.5), `strong` (Claude Sonnet 5.5), and `auto` for chat.
`auto` classifies each request independently and sends the simple tier to Haiku.
For a Nod task that spans multiple tool calls, select a fixed alias to keep the
same model throughout.

1. Copy `k8s/apps/litellm/secrets.env.example` to `secrets.env` in the same
   directory, set mode 600 and fill in the keys. Set `OPENROUTER_DECISION_MODEL`
   to a Decisions model available to your OpenRouter account, such as
   `typesafe/jev-1.14`. Use a hex database password so
   it can be placed directly in a PostgreSQL URL. Retain the salt and back up the
   PostgreSQL volume to preserve application keys and spend records.
2. Run `k8s/lab.sh apply litellm` from a configured checkout. Wait for
   `kubectl -n litellm rollout status deployment/litellm`. The cluster's usual
   private DNS and TLS route makes the gateway reachable from host-native Nod.
3. To issue application keys, run
   `kubectl -n litellm port-forward svc/litellm 4000:4000` and use a second
   terminal. The following commands assume `LITELLM_MASTER_KEY` is exported.
   The first command creates a chat key. The second creates a key for permission
   checks. An app requests `permission-check` on `POST /v1/decisions`.
   LiteLLM sends that request to OpenRouter using `OPENROUTER_API_KEY`.
   `OPENROUTER_DECISION_MODEL` selects the backend for that role. Store each
   returned `key` in the corresponding client.

```sh
curl --fail-with-body -sS http://localhost:4000/key/generate \
  -H "Authorization: Bearer ${LITELLM_MASTER_KEY}" -H 'Content-Type: application/json' \
  -d '{"models":["fast","strong","auto"],"allowed_routes":["/v1/models","/v1/chat/completions"]}'

curl --fail-with-body -sS http://localhost:4000/key/generate \
  -H "Authorization: Bearer ${LITELLM_MASTER_KEY}" -H 'Content-Type: application/json' \
  -d '{"models":["permission-check"],"allowed_routes":["/v1/decisions"]}'
```

In Nod, add an **OpenAI-compatible** connection with the gateway URL and chat
key. Choose `strong` for conversations, `fast` for routine schedules, and a
model for work Nod starts on its own. The gateway records provider spend.
Nod treats generic compatible models as unpriced and text-only.

The three model selectors choose who performs work. The separate server setting
`NOD_TRUST_MODEL` chooses who checks permission for an action, a strict read,
or an approval reply. Its upstream default is `selected`, which uses the main
model at its lowest reasoning level. Upstream Nod can send decision checks
directly to OpenRouter. Its compatible chat connection configures chat only.

## Nod on a cluster node

Nod uses the pinned, unmodified upstream host-native Docker stack, not Kubernetes workloads or
a new VM. Keep upstream resource limits; choose a node with enough capacity and move Nod when
more capacity is needed.

The private address is `https://<hostname>`, using the DNS hostname supplied in `NOD_HOSTNAME`
and existing ingress TLS. Clients need DNS resolution and network access to that ingress.
Only `host/nod/nod.sh` manages the rendered Ingress and active-node EndpointSlice.
`k8s/lab.sh apply` can reapply Nod's namespace and selectorless Service, but cannot install Nod,
render its Ingress or reset its placement. No DNS or TLS-provider changes are needed for a move.
Move and rollback require `NOD_HOSTNAME` to match the deployed Ingress before either host is
changed; keep the stable hostname when relocating or recovering an installation.

After deployment, read `NOD_AUTH_TOKEN` locally from `/opt/nod/current/.env` on the node reported
by `status` (root access required), enter it in the web access form, and complete provider
onboarding. Deployment does not connect an AI provider or copy credentials from other tools.

Run from this checkout with local Bash, SSH, Python 3 and tar, trusted SSH host keys, and
noninteractive sudo. Keep personal settings in a private local file **outside Git**, export the
following variables there, and source that file before running commands:

| Variable | Required value |
| --- | --- |
| `NOD_SSH_USER` | SSH account used for the control host and target nodes |
| `NOD_SSH_KEY` | Local path to that account's SSH private key, not the key contents |
| `NOD_CONTROL_HOST` | SSH hostname of the control host with `sudo -n k3s kubectl` available |
| `NOD_HOSTNAME` | DNS hostname for Nod, without a scheme, port or path; the controller builds `https://<hostname>` |

There are no defaults for these private values. Optional `NOD_DEFAULT_NODE` supplies the initial
deployment target; an explicit `deploy <node>` overrides it. Without either target, deployment
fails before SSH. Other commands do not require `NOD_DEFAULT_NODE`, and `--help` requires no
configuration. The controller reads exported environment variables; it does not load a config file.
Do not put raw credentials in the settings file.

A target must be a registered **Ready** cluster node, reachable at `<node>.local`, with a private
InternalIP, compatible Debian 13 AMD64 Docker packages, and enough memory and disk (at least
12 GiB free at both `/opt` and `/var/lib` for staging, plus backup space). Unmanaged existing
Docker installations are rejected. Initial artifact retrieval uses authenticated local `gh`;
credentials and SSH keys are never copied to nodes. The verified bundle is retained under
`/opt/nod` for later moves even after the upstream Actions artifact expires.

```bash
host/nod/nod.sh deploy <node>    # initial install; omit node only with NOD_DEFAULT_NODE set
host/nod/nod.sh status           # routed node/IP, pending operation and host health
host/nod/nod.sh backup           # retain a private snapshot on the active host
host/nod/nod.sh move <node>      # controlled downtime; node must already be Ready
host/nod/nod.sh rollback         # recover an interrupted move, not a general undo
```

Standalone `backup` pauses and resumes the previously running assistant through the upstream
backup script; snapshots contain private keys and application data and must stay private.

A move prepares the target first, then stops the source server, browser and workspace before
backing up. It transfers the snapshot into a fresh same-revision installation, restores keys
and data, and switches routing only after target health checks. This is **not zero-downtime
failover**. The source stays stopped; its old volumes and private backups under
`/var/lib/nod/backups` are retained. Mutations are serialized with a cluster operation marker.
An interrupted move leaves that marker for recovery: rollback must confirm the target is
stopped before restarting and routing to the preserved source. An unreachable old host is not
permission to start a second writer; fencing is required. To relocate an existing installation,
use `move`, not `deploy` on another node.
Failures outside a move also retain `nod/nod-operation`; inspect the failure and host state
before explicitly removing that marker. `rollback` does not recover deploy or backup failures.

Cross-node transfer/routing cutover and sustained load have not been verified. This privacy
revision has not been deployed.

## Import Nubank statements

Send a statement PDF from the Nubank app and its transactions and balance land in Sure. It reads
both the Cuenta Nu (debit) and the credit card statements. Sending the same PDF again changes
nothing, and a PDF whose numbers don't match its own summary is refused.

1. In Sure, create two accounts named exactly **Nu Débito** (a cash account) and **Nu Crédito**
   (a credit card), and an API key with read and write access (Settings → API key).
2. Fill in `k8s/apps/nubank-import/secrets.env` and run `k8s/lab.sh apply nubank-import`.
3. On the iPhone, make a Shortcut named **Enviar a Sure**:
   - Shortcut details: turn on **Show in Share Sheet**, receiving **PDFs**.
   - **Get Contents of URL**: `https://nubank.lab.alamst.me/import`, method **POST**, header
     `X-Token` set to the `UPLOAD_TOKEN`, request body **File**: *Shortcut Input*.
   - **Show Result**: *Contents of URL*.

Then, in the Nubank app, open a statement, tap Share and choose **Enviar a Sure**. The phone needs
NetBird on when you're away from home. Without the Shortcut, upload the PDF at
`https://nubank.lab.alamst.me`.

The debit account in Sure holds the whole statement balance (account, cajitas and secured-credit
cajita); moves between the account and the cajitas are left out. Credit card MSI purchases
appear as one charge per instalment, and the card's balance includes what's still pending.

Each PDF is also filed in the account's **Statements** tab in Sure, named with its account and
period. Sure reads what it can from it first; the import then fills in or corrects the period and
balances from the statement's checked totals, and its result lists what Sure read and what was
corrected. The credit card's opening balance stays blank: the statement's "Adeudo del periodo
anterior" leaves out pending MSI. Filing uses the statement API in
[the homelab's Sure image](#the-sure-image).

### The media apps

Every media app gets the same login, and the setup Job connects them: download clients and
library folders in Sonarr, Radarr and Lidarr; Prowlarr to all three and to FlareSolverr; Bazarr to
Sonarr and Radarr; Jellyfin's libraries; Jellyseerr to Jellyfin, Sonarr and Radarr. It runs on
every `lab.sh apply arr` and changes only what differs.

1. Make the VPN key. In your Proton account, open Downloads → WireGuard configuration, pick
   GNU/Linux, turn on **NAT-PMP (Port Forwarding)**, choose a server marked P2P, and create it.
   Copy the `PrivateKey` value; Proton shows it only once.
2. Fill in `k8s/apps/arr/secrets.env` from its example: the login, five API keys (the example
   has the command that makes them) and the VPN key. Subtitle and Usenet accounts are optional.
3. Deploy Jellyfin too, since Jellyseerr signs in through it:
   `k8s/lab.sh apply jellyfin arr`. Follow the setup with
   `kubectl -n media logs -f job/media-setup`; it ends with `done: N change(s)`.

What stays in the apps' own screens: indexers in Prowlarr (Indexers → Add; it pushes them to
the others), quality profiles, and anything you want beyond the defaults.

To change the login, edit `secrets.env` and run `k8s/lab.sh apply arr` again: the apps restart
with it and the Job updates every app, Jellyfin included. A password changed inside an app is
put back on the next run.

## Sync American Express

Sure reads the Amex card through its built-in SimpleFIN connection, from a small bridge to
Syncfy in the cluster. Syncfy logs in to Amex with the password it saved when the card was
connected. It syncs only when Sure does (the first visit of the day, or the Sync button), and at
most once every 24 hours (`MIN_SYNC_HOURS` in `deployment.yaml`). Syncfy usually holds about 60
days of history.

It needs a Syncfy user with the card connected and its password saved. Connecting a bank isn't
in this repo yet ([#16](https://github.com/Aast12/homelab/issues/16)).

1. Fill in `k8s/apps/syncfy-bridge/secrets.env` and run `k8s/lab.sh apply syncfy-bridge`.
2. Print the setup token:
   ```bash
   kubectl -n finance exec deploy/syncfy-bridge -- python /app/syncfy_bridge.py setup-token
   ```
3. In Sure, go to Settings → Bank sync → SimpleFIN and paste the token. Sure lists the card; set
   it up as a **Credit Card**, or link it to an existing card account.

If Syncfy can't log in, Sure's sync summary shows why and the card keeps its last data. To see
what Sure receives, without syncing:
`kubectl -n finance exec deploy/syncfy-bridge -- python /app/syncfy_bridge.py check`.

## The Sure image

The cluster runs `ghcr.io/aast12/homelab-sure`, built from `images/sure`: the Sure release pinned
in its `Dockerfile`, plus an API to upload, read and correct account statements, which Sure v0.7.6
only offers on its web page. The Nubank import files statements through it.

GitHub Actions builds it on every push that changes `images/sure`, and publishes it from `main`
under the tag in `images/sure/TAG`. A published tag is never overwritten.

To move to a newer Sure:

1. Change `FROM` in `images/sure/Dockerfile`, bump `images/sure/TAG`, and set the same tag in
   `k8s/apps/sure/40-app.yaml` (both deployments).
2. Merge, and wait for the **Sure image** workflow on `main` to finish.
3. Run `k8s/lab.sh apply sure`.

## Where the data lives

| Where | What |
|---|---|
| Pi, `$DATA_DIR/traefik/letsencrypt` | The Pi's certificates |
| Pi, `$DATA_DIR/homeassistant` | Home Assistant's database |
| Pi, `core/homeassistant`, `core/glance` | Home Assistant and Glance settings, in the repo |
| Media nodes, `/data` | The media library in `/data/media`, downloads in `/data/torrents` and `/data/usenet`; the same paths inside every media app |
| Cluster volume `nubank-statements` | Every Nubank statement uploaded, imported or refused, with the result of each attempt |
| Syncfy, outside the homelab | The Amex login and password, and the card's balance and transactions |
| Cluster volumes | Each app's settings. `kubectl get pv` lists them; k3s keeps them under `/var/lib/rancher/k3s/storage` on the node that runs the app |

## Add an app

- **In the cluster:** a folder in `k8s/apps` with a `kustomization.yaml`, and an Ingress for
  `<name>.lab.alamst.me`. Apps that need the library get the node selector
  `lab.alamst.me/media: "true"` and mount the `media-library` claim.
- **On the Pi:** a service in `core/docker-compose.yml` on the `proxy` network, with the labels
  `traefik.enable=true`, ``traefik.http.routers.<name>.rule=Host(`<name>.${DOMAIN}`)`` and
  `traefik.http.routers.<name>.entrypoints=websecure`.

## Add a media node

Run `k8s/lab.sh node agent --media <user@node>`. A pod only sees the disk of the node it runs on,
so the new node needs the same library at `/data`, from a shared disk or a NAS mounted
there.

## Moving from the old Compose stack

Copy the old stack's `media/` folder to this machine, deploy the arr stack, then load each app's
old settings into its new volume:

```bash
k8s/lab.sh import-arr <path to old media folder>
```

The settings still point at the old fixed container addresses. Change them in each app (download
clients in Sonarr, Radarr and Lidarr; apps and the FlareSolverr proxy in Prowlarr; Sonarr and
Radarr in Bazarr; Jellyfin, Sonarr and Radarr in Jellyseerr):

| Old address | New address |
|---|---|
| `172.39.0.2:8080` (qBittorrent) | `downloads:8080` |
| `172.39.0.2:6789` (nzbget) | `downloads:6789` |
| `172.39.0.3:8989`, `.4:7878`, `.5:8686`, `.6:6767`, `.7:9696` | `sonarr:80`, `radarr:80`, `lidarr:80`, `bazarr:80`, `prowlarr:80` |
| `172.39.0.9:8191` (FlareSolverr) | `flaresolverr:8191` |
| Jellyfin, port 8096 | `jellyfin:80` |
