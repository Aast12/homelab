package lab

import (
	"cmp"
	"errors"
	"fmt"
	"net/netip"
	"os"
	"os/exec"
	"slices"
	"strconv"
	"strings"
)

const (
	DefaultCoreRepo = "homelab"
	coreMinFreeKB   = 10 << 20
)

type coreInput struct {
	VIP netip.Addr
}

func coreChecks(f facts, in coreInput) []Check {
	checks := []Check{
		coreSudoCheck(f),
		coreOSCheck(f),
		coreArchCheck(f),
		dockerCheck(f),
		composeCheck(f),
		dockerAccessCheck(f),
		gitCheck(f),
		repoCheck(f),
		envCheck(f),
		piIPCheck(f),
		clusterIPCheck(f, in),
	}
	for _, port := range []string{"53", "80", "443", "8080"} {
		checks = append(checks, portCheck(f, port))
	}
	return append(checks, dataCheck(f), haStorageCheck(f), dbusCheck(f), netbirdCheck(f), timeCheck(f), coreDiskCheck(f))
}

func coreSudoCheck(f facts) Check {
	switch f["sudo"] {
	case "ok":
		return Check{"sudo", OK, "passwordless"}
	case "password":
		return Check{"sudo", OK, "asks for a password: core setup will prompt for it"}
	case "missing":
		return Check{"sudo", Fail, "sudo is not installed: core/setup.sh runs sudo, install it and allow this user to use it"}
	}
	return unknown("sudo", "whether sudo works")
}

func coreOSCheck(f facts) Check {
	switch kernel := f["kernel"]; kernel {
	case "":
		return unknown("os", "the operating system")
	case "Linux":
		return Check{"os", OK, "Linux"}
	default:
		return Check{"os", Fail, kernel + " is not Linux: the core services run in Docker on Linux, install a Linux distribution"}
	}
}

func coreArchCheck(f facts) Check {
	if f["arch"] == "" {
		return unknown("arch", "the CPU architecture")
	}
	return Check{"arch", OK, cmp.Or(k8sArch[f["arch"]], f["arch"]) + " (the images are built for amd64 and arm64)"}
}

func dockerCheck(f facts) Check {
	switch {
	case f["docker"] == "no":
		return Check{"docker", Fail, "Docker is not installed: install Docker Engine (docs.docker.com/engine/install)"}
	case f["docker"] == "":
		return unknown("docker", "whether Docker is installed")
	case f["docker_state"] == "stopped":
		return Check{"docker", Fail, "Docker is installed but not running: run `sudo systemctl enable --now docker`"}
	}
	return Check{"docker", OK, "installed"}
}

func composeCheck(f facts) Check {
	switch f["compose"] {
	case "yes":
		return Check{"compose", OK, "Compose v2 plugin installed"}
	case "no":
		return Check{"compose", Fail, "the Compose v2 plugin is missing: install `docker-compose-plugin` (the one from Docker's own package repository)"}
	}
	if f["docker"] == "no" {
		return Check{"compose", Fail, "install the Compose v2 plugin (`docker-compose-plugin`) together with Docker"}
	}
	return unknown("compose", "whether the Compose plugin is installed")
}

func dockerAccessCheck(f facts) Check {
	switch f["docker_state"] {
	case "ok":
		return Check{"docker access", OK, "this user can use Docker without sudo"}
	case "denied":
		return Check{"docker access", Fail, "this user cannot use Docker: run `sudo usermod -aG docker $USER`, then log out and in again; core/setup.sh runs docker without sudo"}
	case "stopped":
		return unknown("docker access", "whether this user can use Docker while it is not running")
	}
	if f["docker"] == "no" {
		return Check{"docker access", Fail, "install Docker first; this user must then be in the docker group"}
	}
	return unknown("docker access", "whether this user can use Docker")
}

func gitCheck(f facts) Check {
	switch f["git"] {
	case "yes":
		return Check{"git", OK, "installed"}
	case "no":
		return Check{"git", Fail, "git is not installed: install it (for example `sudo apt install git`) to clone the repository"}
	}
	return unknown("git", "whether git is installed")
}

func repoCheck(f facts) Check {
	switch f["repo"] {
	case "yes":
		at := strings.TrimSpace(f["repo_branch"] + " " + f["repo_commit"])
		if at == "" {
			at = "version unreadable"
		}
		return Check{"repo", OK, at}
	case "no":
		return Check{"repo", Fail, "no clone of the homelab repository at that path: clone it there, or give its path with --repo"}
	}
	return unknown("repo", "whether the repository is there")
}

func envCheck(f facts) Check {
	switch f["env_file"] {
	case "yes":
		if missing := strings.Fields(f["env_missing"]); len(missing) > 0 {
			return Check{"core/.env", Fail, "no value for " + strings.Join(missing, ", ") + ": set each in core/.env (see core/.env.example), core/setup.sh stops on an empty one"}
		}
		return Check{"core/.env", OK, "every key of core/.env.example has a value"}
	case "no":
		return Check{"core/.env", Fail, "core/.env is missing: copy it from the old host, or copy core/.env.example to core/.env and fill it in"}
	}
	return unknown("core/.env", "whether core/.env exists")
}

func piIPCheck(f facts) Check {
	const name = "PI_IP"
	if f["env_file"] != "yes" {
		return unknown(name, "PI_IP without core/.env")
	}
	ip, err := netip.ParseAddr(f["pi_ip"])
	if err != nil || !ip.Is4() {
		return Check{name, Fail, "PI_IP in core/.env is not an IPv4 address"}
	}
	addrs := parseAddrs(f["addrs"])
	if len(addrs) == 0 {
		return unknown(name, "this machine's addresses; is `ip` (iproute2) installed?")
	}
	var shown []string
	for _, p := range addrs {
		if p.Addr() == ip {
			return Check{name, OK, ip.String() + " is an address of this machine"}
		}
		shown = append(shown, p.Addr().String())
	}
	return Check{name, Fail, ip.String() + " is not an address of this machine (it has " + strings.Join(shown, ", ") + "): Blocky binds PI_IP:53; give the machine that address, or set PI_IP in core/.env to one of its own and point the router's DHCP DNS at it"}
}

func clusterIPCheck(f facts, in coreInput) Check {
	const name = "CLUSTER_IP"
	if f["env_file"] != "yes" {
		return unknown(name, "CLUSTER_IP without core/.env")
	}
	ip, err := netip.ParseAddr(f["cluster_ip"])
	if err != nil {
		return Check{name, Fail, "CLUSTER_IP in core/.env is not an IP address"}
	}
	switch {
	case !in.VIP.IsValid():
		return Check{name, OK, ip.String() + " (not compared: no CLUSTER_VIP in k8s/cluster.env here)"}
	case ip != in.VIP:
		return Check{name, Warn, ip.String() + " differs from CLUSTER_VIP in k8s/cluster.env (" + in.VIP.String() + "): Traefik forwards unknown names there; correct whichever is wrong"}
	}
	return Check{name, OK, ip.String() + ", as CLUSTER_VIP"}
}

func portCheck(f facts, port string) Check {
	name := "port " + port
	holder, ok := f["port_"+port]
	if !ok {
		return unknown(name, "who uses port "+port+": is `ss` (iproute2) installed?")
	}
	own := map[string]string{"53": "blocky", "80": "traefik", "443": "traefik", "8080": "traefik"}[port]
	stub := ""
	if port == "53" && f["resolved_stub"] == "yes" {
		stub = "; systemd-resolved listens on 127.0.0.53, which does not block PI_IP:53"
	}
	switch holder {
	case "free":
		return Check{name, OK, "free" + stub}
	case "own":
		return Check{name, OK, "held by the core's own " + own + " container" + stub}
	case "?":
		holder = "in use"
	default:
		holder = "in use by " + holder
	}
	return Check{name, Fail, holder + ": stop what holds port " + port + " before core setup"}
}

func dataCheck(f facts) Check {
	if f["data_certs"] == "" || f["data_ha"] == "" {
		return unknown("data", "$DATA_DIR without core/.env")
	}
	var notes []string
	if f["data_certs"] == "no" {
		notes = append(notes, "no $DATA_DIR/traefik/letsencrypt: new certificates will be requested")
	}
	if f["data_ha"] == "no" {
		notes = append(notes, "no Home Assistant database in $DATA_DIR/homeassistant: Home Assistant starts empty; copy it from the old host")
	}
	if len(notes) > 0 {
		return Check{"data", Warn, strings.Join(notes, "; ")}
	}
	return Check{"data", OK, "certificates and Home Assistant database present"}
}

func haStorageCheck(f facts) Check {
	switch f["ha_storage"] {
	case "yes":
		return Check{"ha storage", OK, "core/homeassistant/.storage present"}
	case "no":
		return Check{"ha storage", Warn, "no core/homeassistant/.storage: Home Assistant's integrations, users and dashboards live there and are not in git; copy it from the old host"}
	}
	return unknown("ha storage", "whether core/homeassistant/.storage exists")
}

func dbusCheck(f facts) Check {
	switch f["dbus"] {
	case "yes":
		return Check{"dbus", OK, "/run/dbus present"}
	case "no":
		return Check{"dbus", Warn, "/run/dbus is missing: Home Assistant mounts it for Bluetooth; install and start dbus (`sudo apt install dbus`)"}
	}
	return unknown("dbus", "whether /run/dbus exists")
}

func netbirdCheck(f facts) Check {
	switch f["netbird"] {
	case "yes":
		return Check{"netbird", OK, "wt0 has an address"}
	case "no":
		return Check{"netbird", Warn, "wt0 has no address: remote access and public DNS publication need NetBird; install it and join the network"}
	}
	return unknown("netbird", "whether NetBird is up")
}

func coreDiskCheck(f facts) Check {
	kb, err := strconv.ParseInt(f["disk_free_kb"], 10, 64)
	switch {
	case err != nil || kb < 0:
		return unknown("disk", "the free disk space for DATA_DIR")
	case kb < coreMinFreeKB:
		return Check{"disk", Warn, fmt.Sprintf("%d GB free for DATA_DIR: want at least 10 GB", kb>>20)}
	}
	return Check{"disk", OK, fmt.Sprintf("%d GB free for DATA_DIR", kb>>20)}
}

// CheckCore reports what the machine at target still needs before core setup.
func (l *Lab) CheckCore(target, repo string) ([]Check, error) {
	return l.checkCore(target, repo, nil)
}

func (l *Lab) checkCore(target, repo string, sshOpts []string) ([]Check, error) {
	if err := checkCoreInput(target, repo); err != nil {
		return nil, err
	}
	var in coreInput
	if env, err := LoadEnv(l.Root); err == nil {
		if vip, err := netip.ParseAddr(env.Get("CLUSTER_VIP")); err == nil {
			in.VIP = vip
		}
	}
	out, err := runProbe(coreProbeScript, target, repo, sshOpts)
	if err != nil {
		return []Check{{"ssh", Fail, err.Error()}}, nil
	}
	f, err := parseFacts(out)
	if err != nil {
		return []Check{{"ssh", Fail, "logged in, but " + err.Error()}}, nil
	}
	return append([]Check{{"ssh", OK, "key login works"}}, coreChecks(f, in)...), nil
}

func checkCoreInput(target, repo string) error {
	if err := checkTarget(target); err != nil {
		return err
	}
	if repo == "" || strings.ContainsAny(repo, "\x00\n") {
		return errors.New("--repo must be a path on the machine")
	}
	return nil
}

// SetupCore runs core/setup.sh in the clone at repo on the machine at target,
// interactively so sudo can ask for a password.
func (l *Lab) SetupCore(target, repo string) error {
	return l.setupCore(target, repo, nil)
}

func (l *Lab) setupCore(target, repo string, sshOpts []string) error {
	if err := checkCoreInput(target, repo); err != nil {
		return err
	}
	fmt.Fprintf(l.Out, "Run `lab core check %s` first if you have not: setup stops on what it reports.\n", target)
	args := append(slices.Clone(sshOpts), "-t", "--", target, "cd -- "+shellQuote(repo)+" && core/setup.sh")
	run := exec.Command("ssh", args...)
	run.Stdin, run.Stdout, run.Stderr = os.Stdin, l.Out, l.Err
	return run.Run()
}
