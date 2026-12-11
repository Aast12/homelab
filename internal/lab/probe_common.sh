#!/bin/sh
emit() { printf '%s=%s\n' "$1" "$2"; }
has() { command -v "$1" >/dev/null 2>&1 </dev/null; }
one() { tr -d '\r\n' | cut -c1-200; }

emit kernel "$(uname -s </dev/null 2>/dev/null | one)"
emit arch "$(uname -m </dev/null 2>/dev/null | one)"
emit hostname "$(hostname </dev/null 2>/dev/null | one)"
emit uid "$(id -u </dev/null 2>/dev/null | one)"
if ! has sudo; then
	emit sudo missing
elif sudo -n true </dev/null >/dev/null 2>&1; then
	emit sudo ok
else
	emit sudo password
fi

if has ip; then
	emit addrs "$(ip -4 -o addr show scope global </dev/null 2>/dev/null | awk '{print $4}' | tr '\n' ' ' | one)"
fi

emit ntp "$(timedatectl show -p NTPSynchronized --value </dev/null 2>/dev/null | one)"
