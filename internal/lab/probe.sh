#!/bin/sh
server=$1
port=6443

emit() { printf '%s=%s\n' "$1" "$2"; }
has() { command -v "$1" >/dev/null 2>&1; }
one() { tr -d '\r\n' | cut -c1-200; }

emit kernel "$(uname -s 2>/dev/null | one)"
emit arch "$(uname -m 2>/dev/null | one)"
emit hostname "$(hostname 2>/dev/null | one)"
emit uid "$(id -u 2>/dev/null | one)"
if [ -r /etc/os-release ]; then
	emit distro "$(sed -n 's/^PRETTY_NAME=//p' /etc/os-release | head -n 1 | tr -d '"' | one)"
fi
if [ -d /run/systemd/system ]; then emit systemd yes; else emit systemd no; fi

if ! has sudo; then
	emit sudo missing
elif sudo -n true </dev/null >/dev/null 2>&1; then
	emit sudo ok
else
	emit sudo password
fi

units=
for u in k3s k3s-agent; do
	if [ -f "/etc/systemd/system/$u.service" ]; then units="$units $u"; fi
done
emit k3s_units "$units"
for bin in "$(command -v k3s 2>/dev/null)" /usr/local/bin/k3s; do
	if [ -n "$bin" ] && [ -x "$bin" ]; then
		emit k3s_version "$("$bin" --version 2>/dev/null | sed -n 's/^k3s version \([^ ]*\).*/\1/p' | head -n 1 | one)"
		break
	fi
done

reach=unknown
if has nc; then
	if nc -z -w 3 "$server" "$port" </dev/null >/dev/null 2>&1; then reach=yes; else reach=no; fi
elif has curl; then
	curl -sk --connect-timeout 3 -o /dev/null "https://$server:$port" </dev/null >/dev/null 2>&1
	case $? in
	6 | 7 | 28) reach=no ;;
	*) reach=yes ;;
	esac
fi
emit server_reach "$reach"

if has ip; then
	emit addrs "$(ip -4 -o addr show scope global 2>/dev/null | awk '{print $4}' | tr '\n' ' ' | one)"
fi

emit ntp "$(timedatectl show -p NTPSynchronized --value 2>/dev/null | one)"
emit swap_lines "$(cat /proc/swaps 2>/dev/null | wc -l | tr -d ' ')"

if [ -r /sys/fs/cgroup/cgroup.controllers ]; then
	emit cgroup_v2 yes
	emit cgroup_controllers "$(one </sys/fs/cgroup/cgroup.controllers)"
else
	emit cgroup_v2 no
fi
if cat /proc/device-tree/model 2>/dev/null | tr -d '\0' | grep -q 'Raspberry Pi'; then emit raspberry_pi yes; fi

for m in overlay br_netfilter; do
	if grep -q "^$m " /proc/modules 2>/dev/null || [ -d "/sys/module/$m" ] ||
		{ [ "$m" = overlay ] && grep -qw overlay /proc/filesystems 2>/dev/null; } ||
		{ has modinfo && modinfo "$m" >/dev/null 2>&1; }; then
		emit "module_$m" yes
	else
		emit "module_$m" no
	fi
done

if has curl; then emit curl yes; else emit curl no; fi

dir=/var/lib
[ -d "$dir" ] || dir=/
emit disk_free_kb "$(df -Pk "$dir" 2>/dev/null | awk 'NR==2{print $4}' | one)"

emit firewall_ufw "$(systemctl is-active ufw 2>/dev/null | one)"
emit firewall_firewalld "$(systemctl is-active firewalld 2>/dev/null | one)"

if [ ! -d /data ]; then
	emit data none
elif awk '$2 == "/data" {found = 1} END {exit !found}' /proc/mounts 2>/dev/null; then
	emit data mount
else
	emit data folder
fi

emit probe done
