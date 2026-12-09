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

By default, `core/setup.sh` publishes the Pi's NetBird address in public DNS. Devices away
from home can resolve the names and connect over NetBird.

### Use private DNS for the lab

For Wi-Fi clients using iCloud Private Relay, a publicly nonexistent lab name can fall back
to Blocky. Off-site clients then need private DNS, such as a NetBird nameserver for the lab
domain with a route to Blocky.

1. On the Pi, start at the root of the merged checkout used for setup. Edit `core/.env` and
   add or replace the line `PUBLISH_NETBIRD_DNS=false`. Keep the Cloudflare token for
   certificate renewal. Confirm the setting and check the local answer before proceeding:

   ```bash
   grep '^PUBLISH_NETBIRD_DNS=' core/.env | tail -1
   domain=$(sed -n 's/^DOMAIN=//p' core/.env | tail -1)
   pi=$(sed -n 's/^PI_IP=//p' core/.env | tail -1)
   dig @"$pi" "sure.$domain" A +short
   ```

   Expect `PUBLISH_NETBIRD_DNS=false` and the Pi's LAN address. The setting takes effect
   on the next setup run. This migration requires no service restart.
2. With setup idle, open the zone in **Cloudflare → DNS → Records**. Privately save the
   name, value, TTL, proxy status and comment of the lab apex A pointing to the Pi's
   NetBird address and the wildcard CNAME pointing to the lab apex. Delete the wildcard
   first, then the apex A. Leave all certificate-validation TXT records in place.
3. Use an authoritative nameserver from the zone's DNS page. Check the public replies
   for the dashboard, Sure and a new subdomain, then compare with Blocky:

   ```bash
   read -rp 'Authoritative nameserver: ' ns
   probe="wifi-check-$(date +%s).$domain"
   for name in "$domain" "sure.$domain" "$probe"; do
     for type in A AAAA TYPE65; do
       dig @"$ns" "$name" "$type" +norecurse +noall +comments +answer
     done
     dig @"$pi" "$name" A +short
   done
   ```

   Public DNS should supply no address or alias. A fresh subdomain should return
   `NXDOMAIN`; the apex may return an empty answer if another record exists there.
   If a public address, alias or HTTPS target remains, inspect its owner before proceeding.
   Blocky should return the Pi's LAN address for all three. Allow the old public TTL to expire. On home Wi-Fi with Private Relay on and VPN off, open the dashboard and
   `https://sure.<domain>/` (the Sure sign-in page or your dashboard).
4. To roll back, restore the saved A and then the wildcard CNAME in Cloudflare with their
   original settings. Restore the previous `PUBLISH_NETBIRD_DNS` setting in `core/.env`.
   Repeat the authoritative checks and confirm the public answers lead to the saved address.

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

Fill in the `secrets.env` of every folder you want running that has a `secrets.env.example` (the
comments say where each value comes from). Sure, Windmill and LiteLLM need none: their secrets come
from [Infisical](#secrets-from-infisical). Then deploy:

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
| `k8s/infra/infisical-operator` | Copies secrets from [Infisical](#secrets-from-infisical) into the apps' namespaces | `infisical-operator` | Infisical machine identity |
| `k8s/infra/media-library` | The library on the media nodes | `media` | no |
| `k8s/infra/dashboard-reader` | The [dashboard](#the-dashboard)'s read-only account | `dashboard` | no |
| `k8s/apps/jellyfin` | Jellyfin | `media` | no |
| `k8s/apps/audiobookshelf` | Audiobookshelf | `media` | no |
| `k8s/apps/arr` | Jellyseerr, Sonarr, Radarr, Lidarr, Bazarr, Prowlarr, FlareSolverr, qBittorrent and nzbget behind a VPN, configured by Windmill | `media` | one login, API keys, Proton VPN key |
| `k8s/apps/sure` | Sure ([the homelab image](#the-sure-image)), with [nightly backups of its database and uploaded files](k8s/apps/sure/README.md) | `finance` | no (Infisical) |
| `k8s/apps/windmill` | Shared workflow server, workers and PostgreSQL job queue | `windmill` | no (Infisical) |
| `k8s/apps/syncfy-bridge` | Feeds the American Express card from Syncfy to Sure | `finance` | Syncfy API key and user, bridge token |
| `k8s/apps/litellm` | [LiteLLM model gateway](#litellm-model-gateway) | `litellm` | no (Infisical) |
| `k8s/apps/infisical` | [Infisical secrets manager](#infisical-secrets-manager) | `infisical` | app keys and passwords for Postgres and Redis |
| `k8s/apps/nod` | Private routing to host-native Nod; installation uses `host/nod/nod.sh` | `nod` | no |

### The media apps

The Windmill media script sets the shared login and connects the apps: download clients and
library folders in Sonarr, Radarr and Lidarr; Prowlarr to all three and to FlareSolverr; Bazarr to
Sonarr and Radarr; Jellyfin's libraries; Jellyseerr to Jellyfin, Sonarr and Radarr. It changes only what differs.

1. Make the VPN key. In your Proton account, open Downloads → WireGuard configuration, pick
   GNU/Linux, turn on **NAT-PMP (Port Forwarding)**, choose a server marked P2P, and create it.
   Copy the `PrivateKey` value; Proton shows it only once.
2. Fill in `k8s/apps/arr/secrets.env` from its example: the login, five API keys (the example
   has the command that makes them) and the VPN key. Subtitle and Usenet accounts are optional.
3. Deploy Jellyfin too, since Jellyseerr signs in through it:
   `k8s/lab.sh apply jellyfin arr`. Run the [Windmill media setup](windmill/README.md#configure-the-media-apps) after deployment.

What stays in the apps' own screens: indexers in Prowlarr (Indexers → Add; it pushes them to
the others), quality profiles, and anything you want beyond the defaults.

To change the login, edit `secrets.env` and run `k8s/lab.sh apply arr` again: the apps restart
with the new login. Refresh the Windmill media settings and run the setup script again. A password changed inside an app is
put back on the next run.

## The dashboard

Glance at `https://<domain>` lists the apps, their status, the versions behind their latest
release, the cluster nodes and the last 30 days of AI cost. It finds all of these by itself (see
[Add an app](#add-an-app)). The Pi starts without the three settings below; until they are set,
the widgets that need them say so. Once the cluster and LiteLLM run:

1. **Cluster access.** After `k8s/lab.sh apply`, on the machine with the kubeconfig:

   ```bash
   kubectl -n dashboard get secret glance-token -o jsonpath='{.data.token}' | base64 -d   # K8S_TOKEN
   kubectl config view --raw --minify -o jsonpath='{.clusters[0].cluster.certificate-authority-data}' | base64 -d > k3s-ca.crt
   ```

   Put the token in `core/.env` as `K8S_TOKEN` and copy `k3s-ca.crt` to `$DATA_DIR/glance/`
   on the Pi, so Glance checks the cluster's certificate before it sends the token.
2. **AI cost.** In the LiteLLM dashboard, add an internal user with the role **Admin Viewer**
   and a virtual key owned by it, of type **Management** (it reads every team's spend and can call
   no model). Put it in `core/.env` as `LITELLM_GLANCE_KEY`.
3. **Release lookups (optional).** A GitHub token with no permissions, as `GITHUB_TOKEN`, lifts
   GitHub's limit of 60 lookups an hour, which a few restarts of Glance can use up.
4. On the Pi: `cd core && docker compose up -d --force-recreate glance` (Glance reads the CA only
   when it starts).

## Infisical secrets manager

The app installs its own PostgreSQL and password-protected Redis StatefulSets. No external
Redis service is needed. Unlike the managed services in the [upstream production guide](https://infisical.com/docs/self-hosting/deployment-options/kubernetes-helm#production),
each uses one `local-path` volume. Infisical runs one app pod; neither store has failover or scheduled backups.

From the repo root, with the lab kubeconfig selected:

```bash
app=k8s/apps/infisical
(umask 077; cp -n "$app/secrets.env.example" "$app/secrets.env")
"${EDITOR:-vi}" "$app/secrets.env"
```

Fill the empty values using the example's comments. Keep a secure copy of `ENCRYPTION_KEY`
outside the cluster. Infisical's own keys stay here; it cannot hold its own. Restrict ingress access to the operator before applying: the first user
to sign up becomes the instance administrator.

```bash
k8s/lab.sh apply --strict infisical
kubectl -n infisical get pods -w  # wait for Postgres, Redis and the app pod to be Ready; Ctrl-C
curl -fsS https://infisical.lab.alamst.me/api/status
```

Open `https://infisical.lab.alamst.me`, create the first account, and confirm you can sign in
before allowing other users access. Before storing real secrets, back up PostgreSQL off-node
and test restoring it with the original encryption key. If startup fails after a credential change,
restore the original credentials and reapply; don't delete the PVC or regenerate the
key. Changing `POSTGRES_PASSWORD` in the env file does not change an initialized database.

## Secrets from Infisical

Sure, Windmill and LiteLLM read their keys from the Infisical above, through its Kubernetes
operator (`k8s/infra/infisical-operator`), which copies a folder of Infisical secrets into a
Kubernetes Secret every minute. Their database passwords are never written down: `k8s/lab.sh apply`
creates each in the cluster once (`sure-db`, `windmill-db`, `litellm-db`) and never changes it. An
install that already runs a database keeps the password that database uses.

Set up once, after `k8s/lab.sh apply infisical` and your first sign-in:

1. Create a project named `homelab` with the default environments. Its slug (Project Settings)
   and the environment that holds the secrets are `INFISICAL_PROJECT_SLUG=homelab` and
   `INFISICAL_ENV=prod` in `k8s/cluster.env`; set them only if yours differ.
2. In `prod`, create the folders and secrets below (Secrets → Add Folder, then Add Secret).
3. In the organization, Access Control → Machine Identities → Create: name `k3s`, role
   `No Access`. On its page, Universal Auth → Add Client Secret. Copy the client ID and the
   client secret.
4. In the project, Access Control → Machine Identities → Add Machine Identity to Project → Assign
   Existing: `k3s` with the role `Viewer`.
5. Copy `k8s/infra/infisical-operator/secrets.env.example` to `secrets.env` and fill in the client ID
   and client secret.
6. `k8s/lab.sh apply`. Apps that need the operator are skipped until step 5 is done.

| Folder | Secret | Value |
|---|---|---|
| `/sure` | `SECRET_KEY_BASE` | `openssl rand -hex 64`. Sure encrypts its data with it: never change it |
| `/litellm` | `LITELLM_MASTER_KEY` | `sk-` and `openssl rand -hex 32`; the dashboard login |
| `/litellm` | `LITELLM_SALT_KEY` | `openssl rand -hex 32`. Never change it |
| `/nubank` | `UPLOAD_TOKEN`, `SURE_API_KEY`, `NUBANK_DEBIT`, `NUBANK_CREDIT` | the Nubank import's values, synced as the Secret `nubank-import` in `windmill` |

On an existing install, copy `SECRET_KEY_BASE`, `LITELLM_MASTER_KEY`, `LITELLM_SALT_KEY` and the
Nubank values from the old `secrets.env` files and cluster Secrets into Infisical exactly as they
are, before applying. Add a model provider's API key to the `/litellm` folder (for example
`ANTHROPIC_API_KEY`) only if a model in the LiteLLM dashboard refers to it by environment
variable; every secret in a folder reaches the app. A changed value reaches the app's pods when
they restart.

## LiteLLM model gateway

Sign in to the [dashboard](https://litellm.lab.alamst.me) as `admin` with
`LITELLM_MASTER_KEY` (from [Infisical](#secrets-from-infisical)). Add models under **Models + Endpoints** and create a virtual key for Nod.

In Nod, add an **OpenAI-compatible** connection with the base URL
`https://litellm-api.lab.alamst.me/v1` and that virtual key.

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

## Bank jobs in Windmill

The shared Windmill instance runs scripts from [the workspace](windmill). The Nubank job reads Mexican debit and credit statement PDFs, validates their totals and imports the original PDF, transactions and closing balance into Sure. It uses stable transaction IDs for repeat submissions.

[Install Windmill](k8s/apps/windmill/README.md), then [publish and run the bank script](windmill/README.md). The same workspace supports additional scripts, schedules and webhooks.

## Sync American Express

Sure reads the Amex card through its built-in SimpleFIN connection, from a small bridge to
Syncfy in the cluster. Syncfy logs in to Amex with the password it saved when the card was
connected. It syncs only when Sure does (the first visit of the day, or the Sync button), and at
most once every 24 hours (`MIN_SYNC_HOURS` in `deployment.yaml`). Syncfy usually holds about 60
days of history.

It needs a Syncfy user with the card connected and its password saved. Connecting a bank isn't
in this repo yet ([#16](https://github.com/Aast12/homelab/issues/16)).

1. Fill in `k8s/apps/syncfy-bridge/secrets.env` and run `k8s/lab.sh apply syncfy-bridge`.
2. Wait for the new pod, then print a one-use setup token:
   ```bash
   kubectl -n finance rollout status deploy/syncfy-bridge
   kubectl -n finance exec deploy/syncfy-bridge -- python /app/syncfy_bridge.py setup-token
   ```
3. In Sure, go to Settings → Bank sync → SimpleFIN and paste the token. Sure lists the card; set
   it up as a **Credit Card**, or link it to an existing card account.

When upgrading from reusable setup tokens, generate a fresh `BRIDGE_TOKEN` before applying:
old setup tokens contained the old access password. Reconnect Sure using steps 2–3 and link
the existing card. Do the same after each password rotation. If the pod is replaced before
Sure claims a setup token, print a new one; an already connected Sure needs no change for a
pod replacement alone.

If Syncfy can't log in, Sure's sync summary shows why and the card keeps its last data. To see
what Sure receives, without syncing:
`kubectl -n finance exec deploy/syncfy-bridge -- python /app/syncfy_bridge.py check`.

## The Sure image

The cluster runs `ghcr.io/aast12/homelab-sure`, built from `images/sure`: the Sure release pinned
in its `Dockerfile`, plus an API to upload, read and correct account statements; Sure's own API can't
correct them. The Nubank import files statements through it.

GitHub Actions builds it on every push that changes `images/sure`, and publishes it from `main`
under the tag in `images/sure/TAG`. A published tag is never overwritten.

To move to a newer Sure:

1. Change `FROM` in `images/sure/Dockerfile`, bump `images/sure/TAG`, and set the same tag in
   `k8s/apps/sure/kustomization.yaml` (web, worker and backup).
2. Merge, and wait for the **Sure image** workflow on `main` to finish.
3. Run `k8s/lab.sh apply sure`.

## Where the data lives

| Where | What |
|---|---|
| Pi, `$DATA_DIR/traefik/letsencrypt` | The Pi's certificates |
| Pi, `$DATA_DIR/homeassistant` | Home Assistant's database |
| Pi, `core/homeassistant`, `core/glance` | Home Assistant and Glance settings, in the repo |
| Media nodes, `/data` | The media library in `/data/media`, downloads in `/data/torrents` and `/data/usenet`; the same paths inside every media app |
| Windmill PostgreSQL volume | Workspaces, encrypted variables, script versions, queued inputs and run history |
| Syncfy, outside the homelab | The Amex login and password, and the card's balance and transactions |
| Cluster volumes | Each app's settings. `kubectl get pv` lists them; k3s keeps them under `/var/lib/rancher/k3s/storage` on the node that runs the app |

## Add an app

- **In the cluster:** a folder in `k8s/apps` with a `kustomization.yaml`, and an Ingress for
  `<name>.lab.alamst.me`. Apps that need the library get the node selector
  `lab.alamst.me/media: "true"` and mount the `media-library` claim.
- **On the Pi:** a service in `core/docker-compose.yml` on the `proxy` network, with the labels
  `traefik.enable=true`, ``traefik.http.routers.<name>.rule=Host(`<name>.${DOMAIN}`)`` and
  `traefik.http.routers.<name>.entrypoints=websecure`.
- **On the dashboard:** Glance finds apps by themselves. These keys go in an Ingress's
  annotations (cluster) or a service's labels (Pi):
  - `lab.alamst.me/dashboard`: the list it appears in, `home`, `media` or `admin`. Without it,
    the app is not listed.
  - `lab.alamst.me/title`: the name shown.
  - `lab.alamst.me/icon`: an SVG icon, `si:`, `sh:`, `di:` or `mdi:` followed by its name, as in
    Glance's monitor widget (`si:jellyfin`, `sh:lidarr`, `di:sure`, `mdi:robot-outline`), or a
    full URL.
  - `lab.alamst.me/url`: Pi services only. The cluster takes the Ingress's first host.
- **For the outdated-versions widget:** the annotation `lab.alamst.me/releases` on a
  Deployment, StatefulSet or DaemonSet, or the label on a Pi service, names the GitHub repository
  whose releases each container follows:
  - In the cluster, the value is `<container>=<owner>/<repo>`, separated by spaces when there
    are several containers. A container left out of the list is not checked.
  - On the Pi, the value is `<owner>/<repo>`, and the image needs a version tag, not `latest`.
  - The version compared is the image tag. A Pi service built here has no meaningful tag, so it
    gives its version in the label `lab.alamst.me/version`, which wins over the tag.
  - `none` leaves the workload out on purpose:
    - a database whose project publishes no GitHub releases
    - a stock language image running our own code
    - a component that ships in the same release as a tracked one, such as LiteLLM's UI next to
      its gateway
  - A workload with neither the annotation nor `none` shows under "Not tracked", so a missed one
    is visible. The exception is k3s's own components in `kube-system`: the k3s row covers them.

## Add a media node

Run `k8s/lab.sh node agent --media <user@node>`. A pod only sees the disk of the node it runs on,
so the new node needs the same library at `/data`, from a shared disk or a NAS mounted
there.

## Apply the Blocky management-port change

On the Pi, verify the deployment revision is in `origin/main` and use its clean checkout. Supply the existing private `core/.env` and the running Compose project name. This recreates Blocky and briefly interrupts DNS.

```bash
set -euo pipefail
git fetch origin main
git merge-base --is-ancestor HEAD origin/main
test -z "$(git status --porcelain)"
cd core
read -rp 'Absolute path to existing core/.env: ' envfile
project=$(docker inspect -f '{{ index .Config.Labels "com.docker.compose.project" }}' blocky)
docker compose --project-name "$project" --env-file "$envfile" up -d --no-deps blocky
docker port blocky 4000/tcp | grep -Fx '127.0.0.1:4000'
curl -fsS --retry 12 --retry-connrefused http://127.0.0.1:4000/api/blocking/status
```

From a LAN device, query a lab hostname with the Pi as its DNS server and verify TCP port 4000 on the Pi refuses connections. If DNS fails, reapply only Blocky from the previous clean merged revision with the same project and env file. A successful server bootstrap now writes a private, validated `k8s/kubeconfig`. Retry the original `k8s/lab.sh node server <ssh-target>` if its first fetch failed.
