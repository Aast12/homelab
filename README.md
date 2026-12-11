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
| HolyArrs, Prowlarr, FlareSolverr, qBittorrent and NZBGet behind a VPN | cluster, `media` | `k8s/apps/arr` |
| Sure (personal finance, [custom image](images/sure)), with a nightly database dump | cluster, `finance` | `k8s/apps/sure` |
| Windmill (scripts and jobs: file imports into Sure) | cluster, `windmill` | `k8s/apps/windmill`, [`windmill/`](windmill) |
| LiteLLM (model gateway) | cluster, `litellm` | `k8s/apps/litellm` |
| Infisical (secrets) | cluster, `infisical` | `k8s/apps/infisical` |
| Nod (assistant, host-native Docker on one node) | cluster node | `host/nod`, `k8s/apps/nod` |

Values specific to a home live in git-ignored files, each with an `.example` beside it that
explains every value: `core/.env` on the Pi, `k8s/cluster.env`, and a `secrets.env` in the few
folders that need one. App keys live in Infisical; database passwords are created inside the
cluster.

## 1. Set up the Pi

Give the Pi a stable address, install Docker with the Compose plugin, add your user to the `docker`
group, and clone this repository on the Pi. Install `lab` on your laptop (section 2), fill
in `core/.env` on the Pi, then check the Pi and run the setup from the laptop:

```bash
ssh <user>@<Pi address> 'cd homelab/core && cp .env.example .env'
ssh -t <user>@<Pi address> nano homelab/core/.env
lab core check <user>@<Pi address>
lab core setup <user>@<Pi address>
```

`lab core check` only reads: it lists what would stop `core/setup.sh` (missing Docker, a busy
port, an empty value in `core/.env`, `PI_IP` not an address of the machine) and what is missing
that is not in git (certificates, Home Assistant's database and settings). `lab core setup` runs
`core/setup.sh` on the Pi over SSH, so `sudo` can ask for its password. Both look for the clone at
`~/homelab`; give another path with `--repo <path on the Pi>`.

On the Pi itself the same thing works without `lab`:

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

### Move the core host to a new machine

This replaces the Pi (the old host) with another machine (the new host) and keeps the certificates
and Home Assistant as they are. Nothing in `core/` is ARM-only: the images are built for amd64 and
arm64, so an x86 machine such as a ZimaBoard works. Nothing on the old host is deleted, so the old
host can take over again at any step. Replace each `<placeholder>` with your value; `lab` runs on
your laptop.

Blocky is the LAN's DNS server, so the house has no DNS from the moment step 5 stops the old host
until step 9 shows the new one answering. Do steps 1 to 4 beforehand and steps 5 to 10 in one
sitting.

1. Prepare the new host: install a Linux distribution (Debian or similar), then Docker Engine with
   the Compose plugin ([docs.docker.com/engine/install](https://docs.docker.com/engine/install/)),
   `git`, `rsync`, `python3` and NetBird, and join it to your NetBird network. The host needs
   internet access to `ghcr.io` and `github.com`: setup builds the images with `--pull`. Create
   your user with `sudo`, add it to the `docker` group (`sudo usermod -aG docker $USER`, then log
   in again) and copy your key: `ssh-copy-id <user>@<new address>`. Home Assistant's Bluetooth
   devices need a USB Bluetooth adapter if the new machine has none.
2. Clone the repository on the new host, in the user's home:

   ```bash
   ssh <user>@<new address> git clone <repository URL> homelab
   ```

3. Copy `core/.env` from the old host (it is not in git):

   ```bash
   scp <user>@<old address>:homelab/core/.env /tmp/core.env
   scp /tmp/core.env <user>@<new address>:homelab/core/.env && rm /tmp/core.env
   ```

4. Check the new host while the old one still serves:

   ```bash
   lab core check <user>@<new address>
   ```

   Fix every `FAIL` now, except the ones expected until the cut-over: `PI_IP` not being an address
   of the new host, and the `warn` lines for `data` and `ha storage`.
5. The outage starts here. Stop the services on the old host, so the files are not written while
   they are copied:

   ```bash
   ssh <user>@<old address> 'cd homelab/core && docker compose down'
   ```

6. Copy what git does not hold. `<DATA_DIR>` is the `DATA_DIR` of `core/.env` (default `/data`). The
   old host needs passwordless `sudo` for this. Log in to the new host with agent forwarding
   (`ssh -A <user>@<new address>`) and run there; `sudo tar` on both ends keeps owners and modes:

   ```bash
   sudo mkdir -p <DATA_DIR>
   ssh <user>@<old address> 'sudo tar -C <DATA_DIR> -cpf - .' | sudo tar -C <DATA_DIR> -xpf -
   ssh <user>@<old address> 'cd homelab/core/homeassistant && sudo tar -cpf - .storage .cloud secrets.yaml' |
     sudo tar -C homelab/core/homeassistant -xpf -
   ```

   `<DATA_DIR>` holds the certificates (`traefik/letsencrypt`), Home Assistant's database
   (`homeassistant`) and the cluster CA for Glance (`glance/k3s-ca.crt`). `.storage` holds Home
   Assistant's integrations, users and dashboards, `.cloud` its cloud link and `secrets.yaml` its
   secrets; none is in git. If the old host has none of `.cloud` or `secrets.yaml`, `tar` prints an
   error for it and copies the rest.
7. Decide the address Blocky answers with, right before the setup:
   - The new host takes the old address: first take the old host off the network (power it off,
     or move its DHCP reservation on the router away), then give the new host that address (a DHCP
     reservation for its MAC address) and reconnect it or reboot it so it takes the address.
     `PI_IP` in `core/.env` stays as copied. Two hosts must never hold the address at once. From
     here on, `<new address>` means the address the new host has now: the old one.
   - The new host keeps its own address: set it as `PI_IP` and point the router's DHCP DNS server
     at it:

     ```bash
     ssh <user>@<new address> "sed -i 's/^PI_IP=.*/PI_IP=<new address>/' homelab/core/.env"
     ```

     (or edit the file: `ssh -t <user>@<new address> nano homelab/core/.env`).
8. Check again, then set up, from your laptop:

   ```bash
   lab core check <user>@<new address>
   lab core setup <user>@<new address>
   ```

   Every `FAIL` and every `warn` must be gone now; a `warn` about the certificates or Home
   Assistant's data means step 6 left something out. Setup also republishes the public DNS records
   to the new host's NetBird address, unless `core/.env` sets `PUBLISH_NETBIRD_DNS=false`.
9. Verify: `dig @<PI_IP> <domain>` answers with `<PI_IP>`; `https://<domain>` shows the dashboard
   with a valid certificate; `https://ha.<domain>` loads Home Assistant with its devices and
   history (a 400 there means `.storage` was not copied). If the address changed, check a device
   after it renews its DHCP lease. DNS is back for the house from here.
10. In the NetBird dashboard, remove the old host's peer (or rename it, to keep it for the
    rollback) and update any NetBird DNS or route entry that names the old host's tunnel address.
11. If anything fails, start the old host again (give it its address back if the new host took it)
    and run `core/setup.sh` there: it brings the services up and republishes the public DNS
    records to the old host's NetBird address. Nothing on it was deleted. Retire the old host only
    once the new one has run for a few days.

## 2. Install the cluster

Install the `lab` CLI from the repository root (needs Go). `go install` never changes your `PATH`,
so put the binary in a folder that is already on it, such as `~/.local/bin`; `lab doctor` warns when
typing `lab` would not run it. `lab` finds the repository from the folder you run it in, or from
`LAB_REPO`.

```bash
GOBIN="$HOME/.local/bin" go install ./cmd/lab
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
- a stable address: the check verifies the machine is not holding `CLUSTER_VIP` (the floating address) and has an address inside that network; keep that address fixed
- a host name no other node uses
- for `--media`, `/data` mounted from the shared disk or NAS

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
| `k8s/infra/infisical-operator/secrets.env` and the values in Infisical ([4](#4-secrets-in-infisical)) | Sure, Windmill, LiteLLM, the media apps (VPN and Usenet) |
| `k8s/apps/arr/secrets.env` ([media apps](#media-apps)) | the media apps |

## 4. Secrets in Infisical

1. Fill in `k8s/apps/infisical/secrets.env` and run `lab apply infisical`. Keep
   `ENCRYPTION_KEY` in your password manager: without it Infisical's data can't be read. Open
   `https://infisical.lab.alamst.me` and create the first account (it becomes the administrator).
2. Create a project `homelab` and, in its `prod` environment, these folders and secrets
   (Secrets → Add Folder, then Add Secret). On an existing install, copy the current values into
   Infisical exactly (Sure's `SECRET_KEY_BASE`, LiteLLM's master and salt keys, the Nubank
   `UPLOAD_TOKEN` and `SURE_API_KEY`, the media apps' `WIREGUARD_PRIVATE_KEY`) and never generate new
   ones:

   | Folder | Secret | Value |
   |---|---|---|
   | `/sure` | `SECRET_KEY_BASE` | `openssl rand -hex 64`. Sure encrypts data with it: never change it |
   | `/litellm` | `LITELLM_MASTER_KEY` | `sk-` followed by `openssl rand -hex 32`; the dashboard login |
   | `/litellm` | `LITELLM_SALT_KEY` | `openssl rand -hex 32`. Never change it |
   | `/litellm` | provider keys, e.g. `ANTHROPIC_API_KEY` | only for models that read a key from the environment |
   | `/nubank` | `UPLOAD_TOKEN`, `SURE_API_KEY`, `NUBANK_DEBIT`, `NUBANK_CREDIT` | see [Sure imports](windmill/README.md#set-the-values) |
   | `/briq` | `BRIQ` | see [Sure imports](windmill/README.md#set-the-values) |
   | `/vpn` | `WIREGUARD_PRIVATE_KEY` | Required. The Proton VPN key for the downloads: the `PrivateKey` line of a WireGuard config made with NAT-PMP (port forwarding) on ([media apps](#media-apps)). Shown once by Proton. Never generate a second one for an install that already has one |
   | `/vpn` | `SERVER_COUNTRIES` | Optional. Only use VPN servers in these countries, e.g. `Mexico,United States` |
   | `/usenet` | `USENET_HOST`, `USENET_PORT`, `USENET_SSL`, `USENET_USER`, `USENET_PASSWORD`, `USENET_CONNECTIONS` | Optional. Your Usenet provider (paid; none are free), from its account page. Without `USENET_HOST` NZBGet gets no news server. The port defaults to `563`, `USENET_SSL` to `yes` and the connections to `8` |

3. Organization → Access Control → Machine Identities → Create: name `k3s`, role `No Access`.
   On its page, Universal Auth → Add Client Secret.
4. Project → Access Control → Machine Identities → Add Machine Identity to Project: `k3s` as
   `Viewer`.
5. Put the client ID and secret in `k8s/infra/infisical-operator/secrets.env` and run
   `lab apply`.

The operator copies each folder into a Kubernetes Secret every minute; pods pick up a changed value
when they restart. Nothing restarts them for you: after changing a value in `/vpn`, run
`kubectl -n media rollout restart deploy/downloads` (the VPN reconnects); the media setup
Job reads `/usenet` every time `lab apply arr` runs it (the operator copies it within a minute,
so right after creating `/usenet` an apply may still log no news server: apply again). A project
slug or environment other than `homelab`/`prod` goes in `k8s/cluster.env`.

## 5. First use of each app

### Media apps

HolyArrs (requests, searching, downloads and the library), Prowlarr (indexers), FlareSolverr,
qBittorrent and NZBGet behind the VPN, Jellyfin and Audiobookshelf. Sign in with `ADMIN_USER` and
`ADMIN_PASSWORD` everywhere; HolyArrs is at `https://arrs.lab.alamst.me`.

1. In Proton: Downloads → WireGuard configuration, GNU/Linux, turn on **NAT-PMP (Port
   Forwarding)**, pick a P2P server and create it. Copy the `PrivateKey` (shown once).
2. In Infisical ([4](#4-secrets-in-infisical)) create the folder `/vpn` with `WIREGUARD_PRIVATE_KEY`
   and, if you have a Usenet provider, the folder `/usenet` with the `USENET_*` secrets. Fill in `k8s/apps/arr/secrets.env`
   (one login, the Prowlarr and HolyArrs keys; the commands to make the keys are in
   `secrets.env.example`) and run `lab apply jellyfin arr`. `arr` is skipped until the
   Infisical operator is configured and `/vpn` holds the VPN key.
3. Read the setup Job's log. It ends with `done: N changes` and fails with the reason when something
   could not be set up:

   ```bash
   kubectl -n media logs job/holyarrs-setup
   ```

Every `lab apply arr` runs the `holyarrs-setup` Job (`k8s/apps/arr/setup/holyarrs.py`). It
adds what is missing and fixes what drifted, and changes nothing when all is in place:

- Jellyfin: the admin account (`ADMIN_USER`, `ADMIN_PASSWORD`) on the first run, and the libraries
  Movies, Shows and Music at `/data/media/movies`, `/data/media/tv` and `/data/media/music`, and an
  API key named `HolyArrs`. An API key named exactly `homelab` is removed. Jellyfin
  keeps the admin password it was first made with: to change it, change it in Jellyfin under
  **Dashboard > Users** and in `secrets.env`.
- Prowlarr: its login, and a FlareSolverr indexer proxy with the tag `flaresolverr` (tag an indexer
  with it to use FlareSolverr). Applications named Sonarr, Radarr or Lidarr are removed; the ones
  HolyArrs makes stay.
- qBittorrent: downloads to `/data/torrents` with the categories `holyarrs-movies`, `holyarrs-tv` and
  `holyarrs-music`, and the old `tv`, `movies` and `music` categories removed when no torrent uses them
  (the log says `in use, kept` for one that is used).
- NZBGet: its own login (`ADMIN_USER`), the folders under `/data/usenet`, and the Usenet server when
  the optional `USENET_*` keys are filled in (`USENET_SSL` is `yes`, `no`, `true`, `false`, `1` or `0`;
  the server is named after `USENET_HOST`). It ends with exactly three categories, `holyarrs-movies`,
  `holyarrs-tv` and `holyarrs-music`: any other category is cleared, and applying renames the old
  `tv`, `movies` and `music` ones and restarts NZBGet.
- HolyArrs: the library folders, qBittorrent and NZBGet as downloaders, Prowlarr as the search
  Source, and Jellyfin as the media server with an API key named `HolyArrs` made in Jellyfin.

HolyArrs makes its owner and API key from `ADMIN_USER`, `ADMIN_PASSWORD` and `HOLYARRS_API_KEY` at
start, so there is no first-run page for anyone to claim. It fetches titles, artwork and charts from
the HolyArrs metadata server (holyarrs.com). Subtitle languages and subtitle sites are set in
HolyArrs under **Settings > Subtitles** and **Add a Subtitle site**. Indexers are added in Prowlarr
and quality profiles in HolyArrs.

To check it, run `lab apply arr` again: the log ends with `done: 0 changes`. In HolyArrs,
**Settings > Library folders** shows the three folders with no warning, **Settings > Downloaders**
shows both as Working, **Settings > Sources** has the Prowlarr link, and **Settings > Media servers**
shows Jellyfin as working after **Test**.

The Job's tests run from the repository root with
`python3 -m unittest discover -s k8s/apps/arr/setup/tests`.

Changing the password: `ADMIN_PASSWORD` needs at least 8 characters for HolyArrs. HolyArrs keeps the
owner password it was first started with, so changing it in `secrets.env` does not change it there.
Change it in HolyArrs under **My account** and, in the same apply, put a newly generated
`HOLYARRS_API_KEY` in `secrets.env`:

```bash
printf '\nHOLYARRS_API_KEY=%s\n' "hak_$(openssl rand -base64 32 | tr '+/' '-_' | tr -d '=')" >> k8s/apps/arr/secrets.env
```

(replace the old line instead of adding a second one). A password change in HolyArrs removes its API
keys, and HolyArrs then refuses to start until the key file holds a new key. `ADMIN_PASSWORD` in
`secrets.env` stays the login of qBittorrent, NZBGet, Prowlarr and Jellyfin.

#### Moving from Sonarr, Radarr, Lidarr, Bazarr and Jellyseerr

Do this once, after the HolyArrs import screen has read the old apps (**Settings > Import from other
apps**, which only reads them) and you are happy with what it brought in. Start from a checkout of
the merged default branch with `k8s/apps/arr/secrets.env` in place.

1. Check that the old apps have nothing downloading. Applying renames NZBGet's categories and
   restarts it, which would misroute anything an old app still has queued. In Sonarr, Radarr and
   Lidarr open **Activity > Queue**; in qBittorrent and NZBGet (through their ingresses) open the
   download lists and look for items in the categories `tv`, `movies` and `music`. Wait for them to
   finish or remove them.
2. Delete the old apps' Deployments, Services and Ingresses. `lab apply` does not remove what a
   file no longer lists. Their config claims stay for now.

   ```bash
   for app in sonarr radarr lidarr bazarr jellyseerr; do
     kubectl -n media delete deployment/$app service/$app ingress/$app --ignore-not-found
   done
   ```

3. Copy the VPN key and the Usenet settings into Infisical; they now live there, not in
   `secrets.env`. In Infisical ([4](#4-secrets-in-infisical)) create in `prod` the folder `/vpn` and
   copy the CURRENT values from `k8s/apps/arr/secrets.env` into it exactly: `WIREGUARD_PRIVATE_KEY`,
   and `SERVER_COUNTRIES` if set. If `USENET_*` lines are set, copy them the same way into a folder
   `/usenet`. Never generate a new WireGuard key.
4. Save a copy of `secrets.env` outside the repo (step 7 deletes it):

   ```bash
   install -m 600 k8s/apps/arr/secrets.env ~/arr-secrets.env.before-holyarrs
   ```

   Then delete from `secrets.env` the old keys `SONARR_API_KEY`, `RADARR_API_KEY`, `LIDARR_API_KEY`,
   `BAZARR_API_KEY` and the subtitle settings (they are not read) and the lines you copied to
   Infisical. The apply in the next step changes the `arr` Secret, so it restarts Prowlarr, HolyArrs
   and the downloads Pod once: the VPN reconnects and downloads pause and resume.
5. Apply, then read the Job's log. It removes the old applications from Prowlarr and the `homelab` API
   key from Jellyfin, and ends with `done: N changes`. Applying Windmill removes the old media script,
   its variables and its folder:

   ```bash
   lab apply arr
   kubectl -n media logs job/holyarrs-setup
   lab apply windmill
   ```

   `lab apply arr` first waits up to two minutes for Infisical to provide
   `WIREGUARD_PRIVATE_KEY`, and skips `arr` with a message if it does not.

6. Verify. A second `lab apply arr` ends the Job log with `done: 0 changes`;
   `kubectl -n media get deploy,svc,ingress` lists none of the five old apps; Prowlarr under
   **Settings > Apps** has only the applications named `HolyArrs ...`; HolyArrs's pages in the list
   above all work; and the downloads Pod is Ready (qBittorrent and NZBGet start only once the VPN is
   up; the VPN's own log is `kubectl -n media logs deploy/downloads -c gluetun`).
7. Last, only once HolyArrs works: delete the old apps' config claims and the copy of `secrets.env`.
   This deletes the old apps' settings and databases for good.

   ```bash
   rm ~/arr-secrets.env.before-holyarrs
   for app in sonarr radarr lidarr bazarr jellyseerr; do
     kubectl -n media delete pvc/$app-config --ignore-not-found
   done
   ```

To remove HolyArrs's own resources, delete them as below. Deleting the entries from the kustomization
is not how `lab` removes things, and until the files are removed from `k8s/apps/arr` the next
`apply arr` makes them again.

```bash
kubectl -n media delete deployment/holyarrs service/holyarrs ingress/holyarrs job/holyarrs-setup --ignore-not-found
```

The `holyarrs-config` claim (HolyArrs's database) stays, so a later start finds its data. Delete it
only to start HolyArrs from nothing; this is data loss:

```bash
kubectl -n media delete pvc/holyarrs-config --ignore-not-found
```

Also delete the `HolyArrs ...` applications in Prowlarr (**Settings > Apps**) and the `HolyArrs`
API key in Jellyfin (**Dashboard > API Keys**).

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
| Pi, `core/homeassistant/.storage` and `secrets.yaml` (git-ignored) | Home Assistant's integrations, users, dashboards and secrets |
| Media nodes, `/data` | The library (`/data/media`) and downloads (`/data/torrents`, `/data/usenet`) |
| Cluster volumes (`kubectl get pv`; on the node under `/var/lib/rancher/k3s/storage`) | Each app's settings and databases, Sure's uploaded files, and Sure's nightly database dumps (on a different node from its database, 14 days) |
| Infisical | App keys; Infisical's own `ENCRYPTION_KEY` is in your password manager |
