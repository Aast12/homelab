repo=$1
core=$repo/core
get() { grep -E "^$1=" "$core/.env" </dev/null 2>/dev/null | tail -n 1 | cut -d= -f2-; }

if has bash; then emit bash yes; else emit bash no; fi
if has python3; then emit python3 yes; else emit python3 no; fi

docker_up=no
if has docker; then
	emit docker yes
	if docker compose version </dev/null >/dev/null 2>&1; then emit compose yes; else emit compose no; fi
	out=$(docker info </dev/null 2>&1) && state=ok || state=stopped
	case $out in *ermission\ denied*) state=denied ;; esac
	[ "$state" = ok ] && docker_up=yes
	emit docker_state "$state"
else
	emit docker no
fi
if has git; then emit git yes; else emit git no; fi

if [ -f "$core/setup.sh" ] && [ -f "$core/.env.example" ]; then
	emit repo yes
	if has git; then
		emit repo_branch "$(git -C "$repo" rev-parse --abbrev-ref HEAD </dev/null 2>/dev/null | one)"
		emit repo_commit "$(git -C "$repo" rev-parse --short HEAD </dev/null 2>/dev/null | one)"
	fi
else
	emit repo no
fi

if [ -f "$core/.env.example" ]; then
	emit env_example yes
elif [ -f "$core/setup.sh" ]; then
	emit env_example no
fi

data=
if [ -f "$core/.env" ]; then
	emit env_file yes
	if [ -f "$core/.env.example" ]; then
		missing=
		for key in $(grep -oE '^[A-Z0-9_]+=' "$core/.env.example" </dev/null | tr -d =); do
			[ -n "$(get "$key")" ] || missing="$missing $key"
		done
		emit env_missing "$missing"
	fi
	emit pi_ip "$(get PI_IP | one)"
	emit cluster_ip "$(get CLUSTER_IP | one)"
	if grep -qE '^PUBLISH_NETBIRD_DNS=' "$core/.env" </dev/null 2>/dev/null; then
		case $(get PUBLISH_NETBIRD_DNS | sed 's/[[:space:]]#.*//; s/^[[:space:]]*//; s/[[:space:]]*$//' | tr -d "\"'") in
		true) emit publish_dns true ;;
		false) emit publish_dns false ;;
		*) emit publish_dns invalid ;;
		esac
	else
		emit publish_dns empty
	fi
	data=$(get DATA_DIR)
else
	emit env_file no
fi

if [ -n "$data" ]; then
	if [ -d "$data/traefik/letsencrypt" ]; then emit data_certs yes; else emit data_certs no; fi
	if [ -f "$data/homeassistant/home-assistant_v2.db" ]; then emit data_ha yes; else emit data_ha no; fi
	dir=$data
	while [ ! -d "$dir" ] && [ "$dir" != / ] && [ "$dir" != . ]; do dir=$(dirname "$dir"); done
	emit disk_free_kb "$(df -Pk "$dir" </dev/null 2>/dev/null | awk 'NR==2{print $4}' | one)"
fi
if [ -d "$core/homeassistant/.storage" ]; then emit ha_storage yes; else emit ha_storage no; fi
if [ -d /run/dbus ]; then emit dbus yes; else emit dbus no; fi
if has ip && [ -n "$(ip -4 -o addr show dev wt0 </dev/null 2>/dev/null)" ]; then emit netbird yes; else emit netbird no; fi

if has ss && listeners=$(ss -H -lntup </dev/null 2>/dev/null); then
	running=
	if [ "$docker_up" = yes ]; then
		running=$(docker ps --format '{{.Names}}' </dev/null 2>/dev/null | tr '\n' ' ')
	fi
	if printf '%s\n' "$listeners" | awk '$5 ~ /^127\.0\.0\.53(%[^:]*)?:53$/ {found = 1} END {exit !found}'; then emit resolved_stub yes; fi
	pi_ip=$(get PI_IP)
	for spec in 53:blocky 80:traefik 443:traefik 8080:traefik; do
		port=${spec%%:*}
		owner=${spec#*:}
		holder=$(printf '%s\n' "$listeners" | awk -v port="$port" -v pi="$pi_ip" '
			{
				n = split($5, p, ":"); a = $5; sub(":[0-9]+$", "", a)
				if (p[n] != port) next
				if (port == 53 && !(a == pi || a == "0.0.0.0" || a == "*" || a == "[::]" || a == "::")) next
				name = "?"
				if (match($7, /\(\("[^"]*"/)) name = substr($7, RSTART + 3, RLENGTH - 4)
				print name; exit
			}')
		if [ -z "$holder" ]; then
			value=free
		else
			case " $running" in
			*" $owner "*) value=own ;;
			*) value=$(printf '%s' "$holder" | tr -cd 'A-Za-z0-9._?-') ;;
			esac
		fi
		emit "port_$port" "$value"
	done
fi

emit probe done
