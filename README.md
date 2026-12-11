# Homelab

Everything is served under one domain (`lab.alamst.me`) by two kinds of machine:

- **A Raspberry Pi** (`core/`, Docker Compose): DNS (Blocky), the front proxy (Traefik), the
  dashboard (Glance) and Home Assistant.
- **A k3s cluster** (`k8s/`): every other app. **Media nodes** hold the media library at `/data`
  and run the apps that need it.

Blocky answers every name under the domain with the Pi's address. The Pi's Traefik serves its own
apps and forwards the rest to the cluster's floating address, which kube-vip keeps on a healthy
node, so DNS never changes when an app is added.

| App | Where | Folder |
|---|---|---|
| Home Assistant, Glance, Blocky, Traefik | Pi | `core/` |
| Jellyfin, Audiobookshelf | cluster, `media` | `k8s/apps/jellyfin`, `k8s/apps/audiobookshelf` |
| Jellyseerr, Sonarr, Radarr, Lidarr, Bazarr, Prowlarr, FlareSolverr, qBittorrent and NZBGet behind a VPN | cluster, `media` | `k8s/apps/arr` |
| Sure (personal finance, [custom image](images/sure)), with a nightly database dump | cluster, `finance` | `k8s/apps/sure` |
| Windmill (scripts and jobs: file imports into Sure, media setup) | cluster, `windmill` | `k8s/apps/windmill`, [`windmill/`](windmill) |
| LiteLLM (model gateway) | cluster, `litellm` | `k8s/apps/litellm` |
| Infisical (secrets) | cluster, `infisical` | `k8s/apps/infisical` |
| Nod (assistant, host-native Docker on one node) | cluster node | `host/nod`, `k8s/apps/nod` |

Values specific to a home live in git-ignored files, each with an `.example` beside it that
explains every value: `core/.env` on the Pi, `k8s/cluster.env`, and a `secrets.env` in the few
folders that need one. App keys live in Infisical; database passwords are created inside the
cluster.

## 1. Set up the Pi

Give the Pi a stable address, then:

```bash
cp core/.env.example core/.env && $EDITOR core/.env
core/setup.sh
```

Point the router's DHCP DNS server at the Pi. By default `core/setup.sh` also publishes the Pi's
NetBird address in public DNS so devices away from home can reach the lab; set
`PUBLISH_NETBIRD_DNS=false` to resolve the names only through Blocky.

Home Assistant keeps its proxy settings outside the repo: open it once at
`http://<Pi address>:8123`, go to Settings → System → Network, turn on the reverse proxy and trust
`172.16.0.0/12` (Docker's range for Traefik). Until then `https://ha.<domain>` answers 400.

## 2. Install the cluster

Install the `lab` CLI from the repository root (needs Go; the binary lands in `$(go env GOPATH)/bin`,
which must be on your `PATH`). `lab` finds the repository from the folder you run it in, or from
`LAB_REPO`.

```bash
go install ./cmd/lab
lab --help
lab doctor    # is this machine ready to run lab against the cluster?
```

`lab doctor` checks the repository, `k8s/cluster.env`, `ssh`, the kubeconfig and the cluster, and
exits 1 if any check fails.

One machine is the control-plane node (`K3S_SERVER` in `k8s/cluster.env`); the others are workers.
Add `--media` to any machine that holds the media library at `/data`.

```bash
cp k8s/cluster.env.example k8s/cluster.env && $EDITOR k8s/cluster.env
lab node check [--media] <user@control-plane-node>
lab node add server [--media] <user@control-plane-node>
export KUBECONFIG=$PWD/k8s/kubeconfig
lab node check [--media] <user@worker-node>         # before each worker
lab node add agent [--media] <user@worker-node>     # once per worker
```

`lab node check` logs in with your key, reads what the machine has (it changes nothing), and tells what
it still needs before `lab node add`: each line is `ok`, `warn` or `FAIL`, with what to do. It exits 1
when anything stops k3s from working. A new machine needs:

- Linux with systemd, and `curl`
- key login over ssh for your user, and `sudo` (passwordless, or `node add` asks for the password)
- cgroup v2 with the memory controller (on a Raspberry Pi, `cgroup_memory=1 cgroup_enable=memory` in `cmdline.txt`)
- a synchronised clock, swap off, and 20 GB free
- a stable address on the same network as `CLUSTER_VIP`, and not `CLUSTER_VIP` itself
- a host name no other node uses
- for `--media`, `/data` mounted from the shared disk or NAS

A new media node needs the same library at `/data`, from a shared disk or a NAS.

## 3. Deploy

```bash
lab apply              # everything configured; prints what it skipped and why
lab apply sure arr     # only these apps
lab apply --strict     # stop if anything is not configured
```

Check the cluster with `lab status`: nodes, pods and workloads that are not healthy, certificates
that are expired, not Ready or overdue for renewal, and what `apply` skipped. It only reads and exits 1 when
anything has failed.

`apply` creates the namespaces and infrastructure first and is safe to re-run after any change.
It creates each app's database password once and never changes it; to change one, run
`lab db rotate <sure|windmill|litellm>`. An app is skipped until its inputs exist:

| Input | Needed by |
|---|---|
| `k8s/infra/cert-manager/secrets.env`: a Cloudflare DNS token | the wildcard certificate |
| `k8s/apps/infisical/secrets.env` | Infisical |
| `k8s/infra/infisical-operator/secrets.env` and the values in Infisical ([4](#4-secrets-in-infisical)) | Sure, Windmill, LiteLLM |
| `k8s/apps/arr/secrets.env` ([media apps](#media-apps)) | the media apps |

## 4. Secrets in Infisical

1. Fill in `k8s/apps/infisical/secrets.env` and run `lab apply infisical`. Keep
   `ENCRYPTION_KEY` in your password manager: without it Infisical's data can't be read. Open
   `https://infisical.lab.alamst.me` and create the first account (it becomes the administrator).
2. Create a project `homelab` and, in its `prod` environment, these folders and secrets
   (Secrets → Add Folder, then Add Secret). On an existing install, copy the current values into
   Infisical exactly (Sure's `SECRET_KEY_BASE`, LiteLLM's master and salt keys, the Nubank
   `UPLOAD_TOKEN` and `SURE_API_KEY`) and never generate new ones:

   | Folder | Secret | Value |
   |---|---|---|
   | `/sure` | `SECRET_KEY_BASE` | `openssl rand -hex 64`. Sure encrypts data with it: never change it |
   | `/litellm` | `LITELLM_MASTER_KEY` | `sk-` followed by `openssl rand -hex 32`; the dashboard login |
   | `/litellm` | `LITELLM_SALT_KEY` | `openssl rand -hex 32`. Never change it |
   | `/litellm` | provider keys, e.g. `ANTHROPIC_API_KEY` | only for models that read a key from the environment |
   | `/nubank` | `UPLOAD_TOKEN`, `SURE_API_KEY`, `NUBANK_DEBIT`, `NUBANK_CREDIT` | see [Sure imports](windmill/README.md#set-the-values) |
   | `/briq` | `BRIQ` | see [Sure imports](windmill/README.md#set-the-values) |

3. Organization → Access Control → Machine Identities → Create: name `k3s`, role `No Access`.
   On its page, Universal Auth → Add Client Secret.
4. Project → Access Control → Machine Identities → Add Machine Identity to Project: `k3s` as
   `Viewer`.
5. Put the client ID and secret in `k8s/infra/infisical-operator/secrets.env` and run
   `lab apply`.

The operator copies each folder into a Kubernetes Secret every minute; pods pick up a changed value
when they restart. A project slug or environment other than `homelab`/`prod` goes in
`k8s/cluster.env`.

## 5. First use of each app

### Media apps

1. In Proton: Downloads → WireGuard configuration, GNU/Linux, turn on **NAT-PMP (Port
   Forwarding)**, pick a P2P server and create it. Copy the `PrivateKey` (shown once).
2. Fill in `k8s/apps/arr/secrets.env` (one login, five API keys, the VPN key) and run
   `lab apply jellyfin arr`.
3. Run the [Windmill media setup](windmill/README.md#configure-the-media-apps). It connects the
   apps to each other and is safe to re-run.

Indexers (in Prowlarr) and quality profiles stay in the apps' own screens.

### Sure imports

`lab apply windmill` publishes the imports and serves the address the Shortcut sends files to
(Nubank statements, Briq.mx exports). Set the values and the Shortcut as in
[the workspace guide](windmill/README.md#sure-imports).

### LiteLLM

Sign in to `https://litellm.lab.alamst.me` as `admin` with `LITELLM_MASTER_KEY`, add models under
**Models + Endpoints** and create virtual keys. Clients use `https://litellm-api.lab.alamst.me/v1`.

### Nod

Nod runs upstream's host-native Docker stack on one cluster node, managed by `host/nod/nod.sh`
(`--help` lists its commands and requirements). Export `NOD_SSH_USER`, `NOD_SSH_KEY` (a path),
`NOD_CONTROL_HOST` and `NOD_HOSTNAME` from a private file outside git, then
`host/nod/nod.sh deploy <node>`. Its login token is in `/opt/nod/current/.env` on that node.

### Dashboard

Glance at `https://<domain>` lists the apps, their status and pending upgrades, the nodes and AI
cost. Its widgets that need these values say so until they are set in `core/.env`:

1. `K8S_TOKEN`: `kubectl -n dashboard get secret glance-token -o jsonpath='{.data.token}' | base64 -d`.
   Also copy the cluster CA to `$DATA_DIR/glance/k3s-ca.crt` on the Pi:
   `kubectl config view --raw --minify -o jsonpath='{.clusters[0].cluster.certificate-authority-data}' | base64 -d`.
2. `LITELLM_GLANCE_KEY`: in LiteLLM, an internal user with role **Admin Viewer** and a
   **Management** virtual key owned by it.
3. `GITHUB_TOKEN` (optional): a token with no permissions, to lift GitHub's lookup limit.

Then `cd core && docker compose up -d --force-recreate glance` on the Pi.

## Where the data lives

| Where | What |
|---|---|
| Pi, `$DATA_DIR` | Certificates, Home Assistant's database |
| Media nodes, `/data` | The library (`/data/media`) and downloads (`/data/torrents`, `/data/usenet`) |
| Cluster volumes (`kubectl get pv`; on the node under `/var/lib/rancher/k3s/storage`) | Each app's settings and databases, Sure's uploaded files, and Sure's nightly database dumps (on a different node from its database, 14 days) |
| Infisical | App keys; Infisical's own `ENCRYPTION_KEY` is in your password manager |
