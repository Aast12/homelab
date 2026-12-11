package lab

import (
	"bytes"
	"cmp"
	"context"
	_ "embed"
	"errors"
	"fmt"
	"net/netip"
	"os/exec"
	"slices"
	"strconv"
	"strings"
	"time"

	"k8s.io/apimachinery/pkg/util/validation"
)

//go:embed probe_common.sh
var commonProbe string

//go:embed probe.sh
var nodeProbe string

//go:embed probe_core.sh
var coreProbe string

var (
	probeScript     = commonProbe + nodeProbe
	coreProbeScript = commonProbe + coreProbe
)

const (
	probeOutputLimit = 64 << 10
	probeValueLimit  = 512
	probeTimeout     = 90 * time.Second
	sshWaitDelay     = 5 * time.Second
	sshConnectSecs   = "10"
	minFreeKB        = 20 << 20
)

var (
	probeKeys = []string{
		"kernel", "arch", "hostname", "uid", "systemd", "sudo", "k3s_units", "k3s_version",
		"server_reach", "addrs", "ntp", "swap_lines", "cgroup_v2", "cgroup_controllers", "raspberry_pi",
		"module_overlay", "module_br_netfilter", "curl", "disk_free_kb", "firewall_ufw",
		"firewall_firewalld", "data", "probe", "bash", "python3", "publish_dns", "env_example",
		"docker", "compose", "docker_state", "git", "repo", "repo_branch", "repo_commit", "env_file", "env_missing",
		"pi_ip", "cluster_ip", "data_certs", "data_ha", "ha_storage", "dbus", "netbird", "resolved_stub",
		"port_53", "port_80", "port_443", "port_8080",
	}
	k8sArch = map[string]string{"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64", "armv7l": "arm", "armv6l": "arm"}
)

type facts map[string]string

// parseFacts reads the known key=value lines of the probe output.
func parseFacts(out []byte) (facts, error) {
	if len(out) > probeOutputLimit {
		return nil, fmt.Errorf("probe output is larger than %d KiB", probeOutputLimit>>10)
	}
	f := facts{}
	for _, line := range strings.Split(string(out), "\n") {
		key, value, ok := strings.Cut(strings.TrimSuffix(line, "\r"), "=")
		if !ok || !slices.Contains(probeKeys, key) {
			continue
		}
		if _, dup := f[key]; dup {
			return nil, fmt.Errorf("probe output repeats %q", key)
		}
		if len(value) > probeValueLimit {
			return nil, fmt.Errorf("probe output has an unusable value for %q", key)
		}
		f[key] = strings.TrimSpace(value)
	}
	if f["probe"] != "done" {
		return nil, errors.New("the probe did not finish on the machine")
	}
	return f, nil
}

// nodeInput is what the checks compare the machine with; Cluster is nil when the cluster could not be read.
type nodeInput struct {
	Server  string
	Version string
	VIP     netip.Addr
	Media   bool
	Cluster []ClusterNode
}

func unknown(name, what string) Check {
	return Check{name, Warn, "could not tell " + what}
}

func parseAddrs(s string) []netip.Prefix {
	var out []netip.Prefix
	for _, f := range strings.Fields(s) {
		if p, err := netip.ParsePrefix(f); err == nil && p.Addr().Is4() {
			out = append(out, p)
		}
	}
	return out
}

// machineChecks fails only for what stops node add or k3s.
func machineChecks(f facts, in nodeInput) []Check {
	checks := []Check{
		sudoCheck(f, "node add", Check{"sudo", Warn, "node add will ask for the sudo password; allow passwordless sudo for this user to avoid it"}),
		osCheck(f),
		archCheck(f, in),
		hostnameCheck(f, in),
		k3sCheck(f, in),
		controlPlaneCheck(f, in),
		addressCheck(f, in),
		timeCheck(f),
		swapCheck(f),
		cgroupCheck(f),
		moduleCheck(f),
		curlCheck(f),
		diskCheck(f, minFreeKB, "under /var/lib", "k3s, images and volumes want at least 20 GB"),
		firewallCheck(f),
	}
	if in.Media {
		checks = append(checks, mediaCheck(f))
	}
	return checks
}

func sudoCheck(f facts, runner string, password Check) Check {
	switch f["sudo"] {
	case "ok":
		return Check{"sudo", OK, "passwordless"}
	case "password":
		return password
	case "missing":
		return Check{"sudo", Fail, "sudo is not installed: " + runner + " runs sudo, install it and allow this user to use it"}
	}
	return unknown("sudo", "whether sudo works")
}

func kernelCheck(f facts, why string) Check {
	switch kernel := f["kernel"]; kernel {
	case "":
		return unknown("os", "the operating system")
	case "Linux":
		return Check{"os", OK, "Linux"}
	default:
		return Check{"os", Fail, kernel + " is not Linux: " + why}
	}
}

func osCheck(f facts) Check {
	c := kernelCheck(f, "k3s runs on Linux only, install a Linux distribution with systemd")
	if c.Result != OK {
		return c
	}
	if f["systemd"] != "yes" {
		return Check{"os", Fail, "systemd is not running: k3s is installed as a systemd service, use a Linux distribution that boots with systemd"}
	}
	return Check{"os", OK, "Linux with systemd"}
}

func archName(raw string) string {
	return cmp.Or(k8sArch[raw], raw)
}

func archCheck(f facts, in nodeInput) Check {
	raw := f["arch"]
	if raw == "" {
		return unknown("arch", "the CPU architecture")
	}
	arch := archName(raw)
	var have []string
	for _, n := range in.Cluster {
		if !slices.Contains(have, n.Arch) {
			have = append(have, n.Arch)
		}
	}
	if len(have) > 0 && !slices.Contains(have, arch) {
		return Check{"arch", Warn, arch + " differs from the cluster's nodes (" + strings.Join(have, ", ") + "): every image an app uses must also be built for " + arch}
	}
	return Check{"arch", OK, arch}
}

func hostnameCheck(f facts, in nodeInput) Check {
	name := strings.ToLower(f["hostname"])
	switch {
	case name == "":
		return unknown("hostname", "the host name")
	case name == "localhost" || name == "localhost.localdomain" || len(validation.IsDNS1123Subdomain(name)) > 0:
		return Check{"hostname", Fail, fmt.Sprintf("%q cannot name a node: set a unique host name with `sudo hostnamectl set-hostname <name>`", f["hostname"])}
	}
	if slices.ContainsFunc(in.Cluster, func(n ClusterNode) bool { return n.Name == name }) {
		if f["k3s_units"] != "" {
			return Check{"hostname", OK, name + ": already in the cluster"}
		}
		return Check{"hostname", Fail, name + " is the name of a node already in the cluster and k3s is not installed here: set a different host name with `sudo hostnamectl set-hostname <name>`, or remove that node first"}
	}
	return Check{"hostname", OK, name}
}

func k3sCheck(f facts, in nodeInput) Check {
	units := strings.Fields(f["k3s_units"])
	switch {
	case len(units) > 1:
		return Check{"k3s", Fail, "both k3s and k3s-agent are installed: uninstall one with /usr/local/bin/k3s-uninstall.sh or k3s-agent-uninstall.sh"}
	case len(units) == 0:
		return Check{"k3s", OK, "not installed; node add will install " + in.Version}
	}
	have := f["k3s_version"]
	switch {
	case have == "":
		return Check{"k3s", Warn, units[0] + " is installed, version unreadable"}
	case have == in.Version:
		return Check{"k3s", OK, units[0] + " installed at " + have + ", as K3S_VERSION"}
	}
	return Check{"k3s", Warn, fmt.Sprintf("%s installed at %q, K3S_VERSION is %s: node add will change it", units[0], have, in.Version)}
}

func controlPlaneCheck(f facts, in nodeInput) Check {
	name := "control plane"
	addrs := parseAddrs(f["addrs"])
	if strings.EqualFold(f["hostname"], in.Server) || slices.ContainsFunc(addrs, func(p netip.Prefix) bool { return p.Addr().String() == in.Server }) {
		return Check{name, OK, "this machine is K3S_SERVER"}
	}
	switch f["server_reach"] {
	case "yes":
		return Check{name, OK, "reaches K3S_SERVER on 6443"}
	case "no":
		if _, err := netip.ParseAddr(in.Server); err != nil {
			return Check{name, Warn, "nothing answers K3S_SERVER on 6443/tcp: fine if this machine is to be the first server and has another name; otherwise check that the server is up and that no firewall blocks it"}
		}
		if len(addrs) == 0 {
			return Check{name, Warn, "nothing answers K3S_SERVER on 6443/tcp, and this machine's addresses could not be read to tell whether it is K3S_SERVER: install iproute2 and check again"}
		}
		return Check{name, Fail, "cannot reach K3S_SERVER on 6443/tcp: check K3S_SERVER, that the server is up and that no firewall or network separation blocks it; if this machine is to be the control plane, K3S_SERVER must be its own address"}
	}
	return unknown(name, "whether K3S_SERVER answers on 6443")
}

func addressCheck(f facts, in nodeInput) Check {
	name := "address"
	if !in.VIP.IsValid() {
		return Check{name, OK, "CLUSTER_VIP is not set, not compared"}
	}
	addrs := parseAddrs(f["addrs"])
	if len(addrs) == 0 {
		return Check{name, Warn, "could not read the machine's IPv4 addresses: is `ip` (iproute2) installed?"}
	}
	var shown []string
	for _, p := range addrs {
		if p.Addr() == in.VIP {
			return Check{name, Fail, "the machine has the cluster's floating address (CLUSTER_VIP) as its own: give it a different, fixed address"}
		}
		shown = append(shown, p.Addr().String())
	}
	if !slices.ContainsFunc(addrs, func(p netip.Prefix) bool { return p.Contains(in.VIP) }) {
		return Check{name, Warn, "CLUSTER_VIP is not in the machine's subnet (" + strings.Join(shown, ", ") + "): the floating address only moves between machines on the same network"}
	}
	return Check{name, OK, "own address " + strings.Join(shown, ", ") + " is not CLUSTER_VIP"}
}

func timeCheck(f facts) Check {
	switch f["ntp"] {
	case "yes":
		return Check{"time sync", OK, "clock is synchronised"}
	case "no":
		return Check{"time sync", Warn, "clock is not synchronised: certificates fail on a wrong clock; run `sudo timedatectl set-ntp true`"}
	}
	return unknown("time sync", "whether the clock is synchronised")
}

func swapCheck(f facts) Check {
	lines, err := strconv.Atoi(f["swap_lines"])
	switch {
	case err != nil:
		return unknown("swap", "whether swap is on")
	case lines > 1:
		return Check{"swap", Warn, "swap is on: Kubernetes expects it off; run `sudo swapoff -a` and remove the swap line from /etc/fstab"}
	}
	return Check{"swap", OK, "off"}
}

func cgroupCheck(f facts) Check {
	name := "cgroup memory"
	pi := ""
	if f["raspberry_pi"] == "yes" {
		pi = "; on a Raspberry Pi add `cgroup_memory=1 cgroup_enable=memory` to the line in cmdline.txt (/boot/firmware/cmdline.txt) and reboot"
	}
	switch f["cgroup_v2"] {
	case "yes":
		if slices.Contains(strings.Fields(f["cgroup_controllers"]), "memory") {
			return Check{name, OK, "cgroup v2 with the memory controller"}
		}
		return Check{name, Fail, "the memory controller is not enabled in cgroup v2: k3s needs it" + pi}
	case "no":
		return Check{name, Fail, "cgroup v2 is not mounted: k3s needs it, boot a kernel with cgroup v2" + pi}
	}
	return unknown(name, "the cgroup setup")
}

func moduleCheck(f facts) Check {
	var missing []string
	for _, m := range []string{"overlay", "br_netfilter"} {
		switch f["module_"+m] {
		case "yes":
		case "no":
			missing = append(missing, m)
		default:
			return unknown("kernel modules", "the kernel modules")
		}
	}
	if len(missing) > 0 {
		return Check{"kernel modules", Warn, strings.Join(missing, ", ") + " not available: k3s loads them when it can; if it cannot, install the kernel's extra modules package"}
	}
	return Check{"kernel modules", OK, "overlay and br_netfilter available"}
}

func curlCheck(f facts) Check {
	switch f["curl"] {
	case "yes":
		return Check{"curl", OK, "installed"}
	case "no":
		return Check{"curl", Fail, "curl is not installed: node add downloads k3s with it; install it (for example `sudo apt install curl`)"}
	}
	return unknown("curl", "whether curl is installed")
}

func diskCheck(f facts, minKB int64, where, advice string) Check {
	kb, err := strconv.ParseInt(f["disk_free_kb"], 10, 64)
	switch {
	case err != nil || kb < 0:
		return unknown("disk", "the free disk space")
	case kb < minKB:
		return Check{"disk", Warn, fmt.Sprintf("%d GB free %s: %s", kb>>20, where, advice)}
	}
	return Check{"disk", OK, fmt.Sprintf("%d GB free %s", kb>>20, where)}
}

func firewallCheck(f facts) Check {
	var active []string
	if f["firewall_ufw"] == "active" {
		active = append(active, "ufw")
	}
	if f["firewall_firewalld"] == "active" {
		active = append(active, "firewalld")
	}
	if len(active) > 0 {
		return Check{"firewall", Warn, strings.Join(active, " and ") + " is active: allow 6443/tcp (API server), 10250/tcp (kubelet) and 8472/udp (pod network) from the other machines"}
	}
	return Check{"firewall", OK, "no ufw or firewalld running"}
}

func mediaCheck(f facts) Check {
	switch f["data"] {
	case "mount":
		return Check{"media /data", OK, "is a mount point"}
	case "folder":
		return Check{"media /data", Warn, "is only a folder: the library must be on a shared disk or NAS, mounted at /data"}
	case "none":
		return Check{"media /data", Warn, "does not exist: mount the shared disk or NAS at /data, or node add --media will create an empty local folder"}
	}
	return unknown("media /data", "whether /data is mounted")
}

type capWriter struct {
	buf bytes.Buffer
	max int
}

func (w *capWriter) Write(p []byte) (int, error) {
	n := len(p)
	if room := w.max - w.buf.Len(); len(p) > room {
		p = p[:room]
	}
	w.buf.Write(p)
	return n, nil
}

// probe runs the probe script on target in one ssh call. sshOpts go before
// the target.
func probe(target, server string, sshOpts []string) ([]byte, error) {
	return runProbe(probeScript, target, server, sshOpts)
}

func runProbe(script, target, arg string, sshOpts []string) ([]byte, error) {
	ctx, cancel := context.WithTimeout(context.Background(), probeTimeout)
	defer cancel()
	args := []string{"-o", "BatchMode=yes", "-o", "ConnectTimeout=" + sshConnectSecs}
	args = append(args, sshOpts...)
	args = append(args, "--", target, "sh -s -- "+shellQuote(arg))
	cmd := exec.CommandContext(ctx, "ssh", args...)
	cmd.WaitDelay = sshWaitDelay
	out, errOut := &capWriter{max: probeOutputLimit + 1}, &capWriter{max: 2048}
	cmd.Stdin, cmd.Stdout, cmd.Stderr = strings.NewReader(script), out, errOut
	if err := cmd.Run(); err != nil {
		return nil, errors.New(sshFailure(target, errOut.buf.String(), err))
	}
	return out.buf.Bytes(), nil
}

func sshFailure(target, stderr string, err error) string {
	msg := err.Error()
	for _, line := range strings.Split(stderr, "\n") {
		if line = strings.TrimSpace(line); line != "" {
			msg = line
			break
		}
	}
	msg = strings.TrimRight(msg, ".")
	switch {
	case strings.Contains(stderr, "REMOTE HOST IDENTIFICATION HAS CHANGED"):
		return "the machine's host key changed since you last connected: if you reinstalled it, drop the old key with `ssh-keygen -R " + sshHost(target) + "` and run `ssh " + target + "` once to accept the new one; if you did not, a different machine answers at this address"
	case strings.Contains(stderr, "Could not resolve hostname"):
		return msg + ": the name does not resolve from this machine; use the machine's IP address or a Host alias in ~/.ssh/config"
	case strings.Contains(stderr, "Host key verification failed"):
		return "Host key verification failed: ssh to the machine once by hand (`ssh " + target + "`) to check and accept its host key, then run the check again"
	case strings.Contains(stderr, "Permission denied"):
		return msg + ": log in with a key; copy yours with `ssh-copy-id " + target + "`"
	}
	return msg + ": check the address, that sshd runs on the machine and that your key is accepted"
}

// sshHost is the host part of an ssh target such as user@host.
func sshHost(target string) string {
	return target[strings.LastIndex(target, "@")+1:]
}

// CheckNode reports what the machine at target still needs before node add.
func (l *Lab) CheckNode(target string, media bool) ([]Check, error) {
	return l.checkNode(target, media, nil)
}

func (l *Lab) checkNode(target string, media bool, sshOpts []string) ([]Check, error) {
	env, err := LoadEnv(l.Root)
	if err != nil {
		return nil, err
	}
	if err := env.Need("K3S_VERSION", "K3S_SERVER"); err != nil {
		return nil, err
	}
	if err := checkNodeInput(target, env); err != nil {
		return nil, err
	}
	in := nodeInput{Server: env.Get("K3S_SERVER"), Version: env.Get("K3S_VERSION"), Media: media}
	if vip := env.Get("CLUSTER_VIP"); vip != "" {
		if in.VIP, err = netip.ParseAddr(vip); err != nil {
			return nil, fmt.Errorf("CLUSTER_VIP %q is not an IP address", vip)
		}
	}

	out, err := probe(target, in.Server, sshOpts)
	if err != nil {
		return []Check{{"ssh", Fail, err.Error()}}, nil
	}
	f, err := parseFacts(out)
	if err != nil {
		return []Check{{"ssh", Fail, "logged in, but " + err.Error()}}, nil
	}
	checks := []Check{{"ssh", OK, "key login works"}}
	if l.Kube != nil {
		if in.Cluster, err = l.Kube.ClusterNodes(); err != nil {
			checks = append(checks, Check{"cluster", Warn, "could not read the cluster; hostname clash and CPU type not compared"})
		}
	}
	return append(checks, machineChecks(f, in)...), nil
}
