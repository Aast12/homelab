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

One machine is the control-plane node (`K3S_SERVER` in `k8s/cluster.env`); the others are workers.
Add `--media` to any machine that holds the media library at `/data`.

```bash
cp k8s/cluster.env.example k8s/cluster.env && $EDITOR k8s/cluster.env
k8s/lab.sh node server [--media] <user@control-plane-node>
export KUBECONFIG=$PWD/k8s/kubeconfig
k8s/lab.sh node agent [--media] <user@worker-node>     # once per worker
```

A new media node needs the same library at `/data`, from a shared disk or a NAS.

## 3. Deploy

```bash
k8s/lab.sh apply              # everything configured; prints what it skipped and why
k8s/lab.sh apply sure arr     # only these apps
k8s/lab.sh apply --strict     # stop if anything is not configured
```

`apply` creates the namespaces and infrastructure first and is safe to re-run after any change.
It creates each app's database password once and never changes it; to change one, run
`k8s/lab.sh rotate-db <sure|windmill|litellm>`. An app is skipped until its inputs exist:

| Input | Needed by |
|---|---|
| `k8s/infra/cert-manager/secrets.env`: a Cloudflare DNS token | the wildcard certificate |
| `k8s/apps/infisical/secrets.env` | Infisical |
| `k8s/infra/infisical-operator/secrets.env` and the values in Infisical ([4](#4-secrets-in-infisical)) | Sure, Windmill, LiteLLM, the media apps (VPN and Usenet) |
| `k8s/apps/arr/secrets.env` ([media apps](#media-apps)) | the media apps |

## 4. Secrets in Infisical

1. Fill in `k8s/apps/infisical/secrets.env` and run `k8s/lab.sh apply infisical`. Keep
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
   | `/arr` | `WIREGUARD_PRIVATE_KEY` | Required. The Proton VPN key for the downloads: the `PrivateKey` line of a WireGuard config made with NAT-PMP (port forwarding) on ([media apps](#media-apps)). Shown once by Proton. Never generate a second one for an install that already has one |
   | `/arr` | `SERVER_COUNTRIES` | Optional. Only use VPN servers in these countries, e.g. `Mexico,United States` |
   | `/arr` | `USENET_HOST`, `USENET_PORT`, `USENET_SSL`, `USENET_USER`, `USENET_PASSWORD`, `USENET_CONNECTIONS` | Optional. Your Usenet provider (paid; none are free), from its account page. Without `USENET_HOST` NZBGet gets no news server. The port defaults to `563`, `USENET_SSL` to `yes` and the connections to `8` |

3. Organization → Access Control → Machine Identities → Create: name `k3s`, role `No Access`.
   On its page, Universal Auth → Add Client Secret.
4. Project → Access Control → Machine Identities → Add Machine Identity to Project: `k3s` as
   `Viewer`.
5. Put the client ID and secret in `k8s/infra/infisical-operator/secrets.env` and run
   `k8s/lab.sh apply`.

The operator copies each folder into a Kubernetes Secret every minute; pods pick up a changed value
when they restart. Nothing restarts them for you: after changing a value in `/arr`, run
`kubectl -n media rollout restart deploy/downloads` (the VPN reconnects) for a VPN value; the setup
Job reads the Usenet values every time `k8s/lab.sh apply arr` runs it. A project slug or environment
other than `homelab`/`prod` goes in `k8s/cluster.env`.

## 5. First use of each app

### Media apps

HolyArrs (requests, searching, downloads and the library), Prowlarr (indexers), FlareSolverr,
qBittorrent and NZBGet behind the VPN, Jellyfin and Audiobookshelf. Sign in with `ADMIN_USER` and
`ADMIN_PASSWORD` everywhere; HolyArrs is at `https://arrs.lab.alamst.me`.

1. In Proton: Downloads → WireGuard configuration, GNU/Linux, turn on **NAT-PMP (Port
   Forwarding)**, pick a P2P server and create it. Copy the `PrivateKey` (shown once).
2. In Infisical ([4](#4-secrets-in-infisical)) create the folder `/arr` and add `WIREGUARD_PRIVATE_KEY`
   (and, if you have a Usenet provider, the `USENET_*` secrets). Fill in `k8s/apps/arr/secrets.env`
   (one login, the Prowlarr and HolyArrs keys; the commands to make the keys are in
   `secrets.env.example`) and run `k8s/lab.sh apply jellyfin arr`. `arr` is skipped until the
   Infisical operator is configured and `/arr` holds the VPN key.
3. Read the setup Job's log. It ends with `done: N changes` and fails with the reason when something
   could not be set up:

   ```bash
   kubectl -n media logs job/holyarrs-setup
   ```

Every `k8s/lab.sh apply arr` runs the `holyarrs-setup` Job (`k8s/apps/arr/setup/holyarrs.py`). It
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

To check it, run `k8s/lab.sh apply arr` again: the log ends with `done: 0 changes`. In HolyArrs,
**Settings > Library folders** shows the three folders with no warning, **Settings > Downloaders**
shows both as Working, **Settings > Sources** has the Prowlarr link, and **Settings > Media servers**
shows Jellyfin as working after **Test**.

The Job's tests run from the repository root with
`python3 -m unittest discover -s k8s/apps/arr/setup`.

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
2. Delete the old apps' Deployments, Services and Ingresses. `lab.sh apply` does not remove what a
   file no longer lists. Their config claims stay for now.

   ```bash
   for app in sonarr radarr lidarr bazarr jellyseerr; do
     kubectl -n media delete deployment/$app service/$app ingress/$app --ignore-not-found
   done
   ```

3. If this install already has the VPN key and Usenet settings in `k8s/apps/arr/secrets.env`, move
   them to Infisical first; they now live there, not in `secrets.env`:
   1. In Infisical create the folder `/arr` in `prod` and copy the CURRENT values from `secrets.env`
      into it exactly: `WIREGUARD_PRIVATE_KEY`, and `SERVER_COUNTRIES` and the `USENET_*` ones if
      set. Never generate a new WireGuard key. `k8s/lab.sh` skips the `arr` folder until the
      Infisical operator ([4](#4-secrets-in-infisical)) is configured.
   2. Run `k8s/lab.sh apply arr`, then check that
      `kubectl -n media get secret arr-external` exists and that the downloads Pod's VPN is
      connected. The downloaders start only once the VPN is up, so the Pod being Ready is the check;
      the VPN's own log is `kubectl -n media logs deploy/downloads -c gluetun`.
   3. Only then delete those lines (`WIREGUARD_PRIVATE_KEY`, `SERVER_COUNTRIES`, `USENET_*`) from
      `secrets.env`.
4. In `k8s/apps/arr/secrets.env` delete the old keys `SONARR_API_KEY`, `RADARR_API_KEY`,
   `LIDARR_API_KEY`, `BAZARR_API_KEY` and the subtitle settings; they are not read. The apply in the
   next step changes the `arr` Secret, so it restarts Prowlarr, HolyArrs and the downloads Pod once:
   the VPN reconnects and downloads pause and resume.
5. Apply, then read the Job's log. It removes the old applications from Prowlarr and the `homelab` API
   key from Jellyfin, and ends with `done: N changes`. Applying Windmill removes the old media script,
   its variables and its folder:

   ```bash
   k8s/lab.sh apply arr
   kubectl -n media logs job/holyarrs-setup
   k8s/lab.sh apply windmill
   ```

6. Verify. A second `k8s/lab.sh apply arr` ends the Job log with `done: 0 changes`;
   `kubectl -n media get deploy,svc,ingress` lists none of the five old apps; Prowlarr under
   **Settings > Apps** has only the applications named `HolyArrs ...`; and HolyArrs's pages in the list
   above all work.
7. Last, only once HolyArrs works: delete the old apps' config claims. This deletes the old apps'
   settings and databases for good.

   ```bash
   for app in sonarr radarr lidarr bazarr jellyseerr; do
     kubectl -n media delete pvc/$app-config --ignore-not-found
   done
   ```

To remove HolyArrs's own resources, delete them as below. Deleting the entries from the kustomization
is not how `lab.sh` removes things, and until the files are removed from `k8s/apps/arr` the next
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

`k8s/lab.sh apply windmill` publishes the imports and serves the address the Shortcut sends files to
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
