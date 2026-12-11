#!/usr/bin/env bash
# Sets up and deploys the k3s cluster. Runs from your laptop, reads
# k8s/cluster.env, reaches nodes over SSH and the cluster with kubectl.
#
#   lab.sh node <server|agent> [--media] <ssh-target>
#       Install k3s on a machine (or update it). `server` is the control-plane
#       node, the machine at K3S_SERVER; `agent` is a worker node, every other
#       machine. --media marks the node as one that holds the media library at
#       /data.
#   lab.sh apply [--strict] [app ...]
#       Apply namespaces, infrastructure and the apps in k8s/apps (all of them,
#       or the ones named). Anything whose secrets.env is missing or incomplete
#       is skipped, and so is an app that reads secrets from Infisical while
#       infra/infisical-operator is not configured or Infisical has not yet
#       provided them; --strict stops instead.
#   lab.sh rotate-db <sure|windmill|litellm>
#       Give the app's database a new random password and restart the app's
#       workloads that read it.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
media_label=lab.alamst.me/media

die() { echo "lab.sh: $*" >&2; exit 1; }
usage() { sed -n '2,18s/^# \{0,1\}//p' "$0" >&2; exit 2; }

load_env() {
  [[ -f $here/cluster.env ]] || die "no k8s/cluster.env: copy k8s/cluster.env.example and fill it in"
  set -a; . "$here/cluster.env"; set +a
  : "${INFISICAL_PROJECT_SLUG:=homelab}" "${INFISICAL_ENV:=prod}"
  export INFISICAL_PROJECT_SLUG INFISICAL_ENV
}
need() { for v; do [[ -n ${!v:-} ]] || die "set $v in k8s/cluster.env"; done; }

# ---------------------------------------------------------------- node
cmd_node() {
  local type=${1:-} media=false target=""
  shift || true
  for a in "$@"; do
    case $a in
      --media) media=true ;;
      -*) die "unknown flag $a" ;;
      *) target=$a ;;
    esac
  done
  [[ $type == server || $type == agent ]] && [[ -n $target ]] || usage
  load_env; need K3S_VERSION K3S_SERVER K3S_TOKEN

  local args=("$type")
  if [[ $type == server ]]; then
    args+=(--disable servicelb)              # kube-vip serves CLUSTER_VIP instead
  else
    args+=(--server "https://$K3S_SERVER:6443")
  fi
  $media && args+=(--node-label "$media_label=true")

  # k3s runs as the control-plane service (k3s.service) or the worker service
  # (k3s-agent.service) on a machine, not both: refuse before installing the
  # other one. --media is separate and fits either.
  local other_unit=k3s-agent other_kind="a worker node"
  [[ $type == agent ]] && other_unit=k3s other_kind="the control-plane node"
  local check="if [ -f /etc/systemd/system/$other_unit.service ]; then echo 'lab.sh: this machine is already $other_kind; \`node $type\` is for the other machines' >&2; exit 3; fi; "

  local prep="" post=""
  $media && prep="sudo mkdir -p /data && "
  # hand the admin kubeconfig to the SSH user, so it can be fetched without sudo
  [[ $type == server ]] && post=" && sudo install -m 600 -o \$(id -un) /etc/rancher/k3s/k3s.yaml ~/.k3s-kubeconfig"
  ssh -t "$target" "${check}${prep}curl -sfL https://get.k3s.io | sudo INSTALL_K3S_VERSION='$K3S_VERSION' K3S_TOKEN='$K3S_TOKEN' sh -s - ${args[*]}${post}"

  if [[ $type == server && ! -s $here/kubeconfig ]]; then
    (
      umask 077
      tmp=$(mktemp "$here/.kubeconfig.XXXXXXXX")
      trap 'rm -f "$tmp"' EXIT
      ssh "$target" 'cat ~/.k3s-kubeconfig' |
        sed "s#https://127.0.0.1:6443#https://$K3S_SERVER:6443#" > "$tmp"
      fetched=$(kubectl --kubeconfig="$tmp" config view --minify -o jsonpath='{.clusters[0].cluster.server}')
      [[ "$fetched" == "https://$K3S_SERVER:6443" ]] || die "downloaded kubeconfig has no matching cluster"
      mv "$tmp" "$here/kubeconfig"
    )
    echo "Saved k8s/kubeconfig. Use it with: export KUBECONFIG=$here/kubeconfig"
  fi

  # k3s applies --node-label only when a node first registers; label existing
  # nodes directly.
  if $media; then
    local node
    node=$(ssh "$target" hostname)
    if kubectl get node "$node" >/dev/null 2>&1; then
      kubectl label node "$node" "$media_label=true" --overwrite
    fi
  fi
}

# ---------------------------------------------------------------- apply
# A folder is configured when it needs no secrets.env, or every uncommented key
# of its secrets.env.example has a value in secrets.env. One that syncs secrets
# from Infisical also needs the operator's identity.
missing_config() {
  local dir=$1 key missing=() why
  if [[ -f $dir/infisical-secret.yaml ]]; then
    why=$(missing_config "$here/infra/infisical-operator")
    [[ -z $why ]] || { echo "infra/infisical-operator: $why"; return; }
  fi
  [[ -f $dir/secrets.env.example ]] || return 0
  [[ -f $dir/secrets.env ]] || { echo "no secrets.env"; return; }
  while IFS= read -r key; do
    grep -qE "^$key=.+" "$dir/secrets.env" || missing+=("$key")
  done < <(grep -oE '^[A-Za-z0-9_]+=' "$dir/secrets.env.example" | tr -d =)
  ((${#missing[@]} == 0)) || echo "empty in secrets.env: ${missing[*]}"
}

# Values from cluster.env that manifests may use as ${NAME}.
subst_vars() {
  grep -oE '^[A-Z0-9_]+=' "$here/cluster.env" | grep -v K3S_TOKEN | sed 's/^/$/; s/=$//' | tr '\n' ' '
  echo '$INFISICAL_PROJECT_SLUG $INFISICAL_ENV'
}

# Where an app's database runs: sets ns, sts (its StatefulSet) and rollouts (the
# workloads that read its password) in the caller. Fails for an app without one.
db_of() {
  case $1 in
    sure) ns=finance sts=sure-postgres rollouts="deploy/sure-web deploy/sure-worker" ;;
    windmill) ns=windmill sts=windmill-postgres rollouts="deploy/windmill-app deploy/windmill-workers-default" ;;
    litellm) ns=litellm sts=postgres rollouts="deploy/litellm-proxy-backend deploy/litellm-proxy-gateway" ;;
    *) return 1 ;;
  esac
}

# Stores the password on stdin as the secret <app>-db in namespace $2; $3 is
# create or replace.
store_db_password() {
  kubectl -n "$2" create secret generic "$1-db" --from-literal=POSTGRES_USER="$1" \
    --from-file=POSTGRES_PASSWORD=/dev/stdin --dry-run=client -o yaml | kubectl "$3" -f - >/dev/null
}

# An app's database password is made here once, at random, and never changed.
# An install that predates this keeps the password its running database uses.
ensure_db_password() {
  local app=$1 ns sts rollouts old pw
  db_of "$app" || return 0
  [[ -z $(kubectl -n "$ns" get secret "$app-db" --ignore-not-found -o name) ]] || return 0
  old=$(kubectl -n "$ns" get statefulset "$sts" --ignore-not-found -o \
    jsonpath='{.spec.template.spec.containers[0].env[?(@.name=="POSTGRES_PASSWORD")].valueFrom.secretKeyRef.name}')
  if [[ -n $old ]]; then
    pw=$(kubectl -n "$ns" get secret "$old" -o jsonpath='{.data.POSTGRES_PASSWORD}' | base64 -d) ||
      die "cannot read the database password of $sts from secret $old"
  else
    pw=$(openssl rand -hex 24)
  fi
  [[ -n $pw ]] || die "empty database password for $sts"
  printf %s "$pw" | store_db_password "$app" "$ns" create
  echo "  created secret $app-db"
}

# Gives an app's database a new password. The database changes first, so a
# failure there leaves everything as it was; the app's workloads read the new
# secret when they restart.
cmd_rotate_db() {
  local app=${1:-} ns sts rollouts pw w
  db_of "$app" || usage
  pw=$(openssl rand -hex 24)
  printf "ALTER USER CURRENT_USER PASSWORD '%s';\n" "$pw" |
    kubectl -n "$ns" exec -i "sts/$sts" -- sh -c 'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres' >/dev/null ||
    die "could not change the password in $sts; nothing was changed"
  printf %s "$pw" | store_db_password "$app" "$ns" replace ||
    die "the password in $sts changed but secret $app-db did not: run rotate-db $app again"
  for w in $rollouts; do kubectl -n "$ns" rollout restart "$w"; done
  for w in $rollouts; do kubectl -n "$ns" rollout status "$w" --timeout=10m; done
}

# Applies the manifest on stdin. cert-manager and the Infisical operator install
# their own resource types; the first apply can race them.
apply_manifest() {
  local manifest out tries=0
  manifest=$(cat)
  until out=$(kubectl apply -f - <<<"$manifest" 2>&1); do
    if grep -qE 'ensure CRDs are installed|could not find the requested resource' <<<"$out" && ((tries++ < 30)); then
      echo "  waiting for resource types to be installed..." >&2; sleep 10
    else
      echo "$out" >&2; return 1
    fi
  done
  echo "$out" | sed 's/^/  /'
}

apply_dir() {
  local dir=$1
  # A Job can't be changed in place, so Jobs labelled run-on-apply are deleted
  # and created again: they run on every apply, and a finished one stays (with
  # its log) until the next.
  kubectl kustomize "$dir" | envsubst "$(subst_vars)" \
    | kubectl delete -f - -l lab.alamst.me/run-on-apply=true --ignore-not-found --wait >/dev/null 2>&1 || true
  kubectl kustomize "$dir" | envsubst "$(subst_vars)" | apply_manifest
}

# An app's pods are recreated by every apply, so one that reads a Secret from
# Infisical must not be applied before it is there. Applies the folder's
# infisical-secret.yaml alone and waits up to two minutes for the Secrets it
# targets to hold every key listed in its lab.alamst.me/required-keys
# annotation. When they do not, prints why and fails.
await_synced_secrets() {
  local manifest rows keys targets target key value missing deadline=$((SECONDS + 120))
  manifest=$(envsubst "$(subst_vars)" < "$1/infisical-secret.yaml")
  apply_manifest <<<"$manifest" >/dev/null || { echo "its infisical-secret.yaml did not apply"; return 1; }
  while :; do
    missing=()
    if rows=$(kubectl get -f - --request-timeout=10s -o jsonpath='{range .items[*]}{.metadata.annotations.lab\.alamst\.me/required-keys}{"|"}{range .spec.targets[*]}{.namespace}/{.name}{" "}{end}{"\n"}{end}' <<<"$manifest") &&
      [[ -n $rows ]]; then
      while IFS='|' read -r keys targets; do
        [[ -n ${targets// } ]] || { missing+=("the Secrets its infisical-secret.yaml targets"); continue; }
        [[ -n $keys ]] || { echo "its infisical-secret.yaml lists no required-keys"; return 1; }
        for target in $targets; do
          for key in $keys; do
            value=$(kubectl -n "${target%/*}" get secret "${target#*/}" --request-timeout=10s -o jsonpath="{.data.$key}" 2>/dev/null) &&
              [[ -n $value ]] || missing+=("${target#*/}/$key")
          done
        done
      done <<<"$rows"
    else
      missing=("the Secrets its infisical-secret.yaml targets")
    fi
    ((${#missing[@]} == 0)) && return 0
    ((SECONDS < deadline)) || { echo "Infisical has not provided ${missing[*]}"; return 1; }
    sleep 5
  done
}

# Makes a random secret the first time; later applies leave it as it is.
generate_secret() {
  kubectl -n "$1" get secret "$2" >/dev/null 2>&1 ||
    kubectl -n "$1" create secret generic "$2" --from-literal="$3=$(openssl rand -hex 32)"
}

cmd_apply() {
  local strict=false apps=() a
  for a in "$@"; do
    case $a in
      --strict) strict=true ;;
      -*) die "unknown flag $a" ;;
      *) [[ -d $here/apps/$a ]] || die "no app folder k8s/apps/$a"; apps+=("$a") ;;
    esac
  done
  load_env; need CLUSTER_VIP
  if ((${#apps[@]} == 0)); then
    for a in "$here"/apps/*/; do apps+=("$(basename "$a")"); done
  fi

  local dirs=(namespaces infra/kube-vip infra/media-library infra/cert-manager infra/infisical-operator infra/dashboard-reader)
  for a in "${apps[@]}"; do dirs+=("apps/$a"); done

  local todo=() skipped=() d why
  for d in "${dirs[@]}"; do
    why=$(missing_config "$here/$d")
    if [[ -n $why ]]; then skipped+=("$d ($why)"); else todo+=("$d"); fi
  done
  if $strict && ((${#skipped[@]})); then
    printf 'not configured:\n' >&2; printf '  %s\n' "${skipped[@]}" >&2
    die "nothing applied (--strict)"
  fi

  for d in "${todo[@]}"; do
    echo "applying $d"
    if [[ -f $here/$d/infisical-secret.yaml ]] && ! why=$(await_synced_secrets "$here/$d"); then
      $strict && die "$d: $why"
      echo "  skipped: $why"; skipped+=("$d ($why)"); continue
    fi
    ensure_db_password "${d#apps/}"
    if [[ $d == apps/windmill ]]; then generate_secret windmill windmill-superadmin SUPERADMIN_SECRET; fi
    apply_dir "$here/$d"
  done
  if ((${#skipped[@]})); then
    echo "skipped, not configured:"; printf '  %s\n' "${skipped[@]}"
  fi
}

case ${1:-} in
  node) shift; cmd_node "$@" ;;
  apply) shift; cmd_apply "$@" ;;
  rotate-db) shift; cmd_rotate_db "$@" ;;
  *) usage ;;
esac
