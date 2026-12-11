package lab

import (
	"net/netip"
	"os/exec"
	"strconv"
	"strings"
	"testing"
)

func healthyFacts() Facts {
	return Facts{
		"kernel": "Linux", "arch": "x86_64", "hostname": "newbox", "uid": "1000", "distro": "Debian GNU/Linux 13 (trixie)",
		"systemd": "yes", "sudo": "ok", "k3s_units": "", "server_reach": "yes", "addrs": "192.0.2.50/24",
		"ntp": "yes", "swap_lines": "1", "cgroup_v2": "yes", "cgroup_controllers": "cpuset cpu io memory pids",
		"module_overlay": "yes", "module_br_netfilter": "yes", "curl": "yes", "disk_free_kb": strconv.Itoa(100 << 20),
		"firewall_ufw": "inactive", "firewall_firewalld": "inactive", "data": "mount", "probe": "done",
	}
}

func healthyInput() NodeInput {
	return NodeInput{
		Server: "198.51.100.1", Version: "v1.2.3+k3s1", VIP: netip.MustParseAddr("192.0.2.200"),
		Cluster: []ClusterNode{{"alpha", "Debian GNU/Linux 13 (trixie)", "amd64"}},
	}
}

func decide(t *testing.T, name string, change func(Facts, *NodeInput)) Check {
	t.Helper()
	f, in := healthyFacts(), healthyInput()
	if change != nil {
		change(f, &in)
	}
	return byName(NodeChecks(f, in), name)
}

func TestNodeChecksHealthyMachineHasNoWarning(t *testing.T) {
	in := healthyInput()
	in.Media = true
	for _, c := range NodeChecks(healthyFacts(), in) {
		if c.Result != OK {
			t.Errorf("%s: %s %s", c.Name, c.Result, c.Detail)
		}
	}
}

func TestNodeChecksDecisions(t *testing.T) {
	cases := []struct {
		name, check string
		change      func(Facts, *NodeInput)
		want        Result
		detail      string
	}{
		{"sudo password", "sudo", func(f Facts, _ *NodeInput) { f["sudo"] = "password" }, Warn, "will ask for the sudo password"},
		{"sudo missing", "sudo", func(f Facts, _ *NodeInput) { f["sudo"] = "missing" }, Fail, "install sudo"},
		{"sudo missing as root", "sudo", func(f Facts, _ *NodeInput) { f["sudo"], f["uid"] = "missing", "0" }, OK, "root"},
		{"not linux", "os", func(f Facts, _ *NodeInput) { f["kernel"] = "Darwin" }, Fail, "not Linux"},
		{"no systemd", "os", func(f Facts, _ *NodeInput) { f["systemd"] = "no" }, Fail, "systemd"},
		{"distro differs", "distro", func(f Facts, _ *NodeInput) { f["distro"] = "Ubuntu 24.04" }, Warn, "differs"},
		{"distro, cluster unknown", "distro", func(_ Facts, in *NodeInput) { in.Cluster = nil }, OK, "Debian"},
		{"distro unreadable", "distro", func(f Facts, _ *NodeInput) { delete(f, "distro") }, Warn, "os-release"},
		{"arch differs", "arch", func(f Facts, _ *NodeInput) { f["arch"] = "aarch64" }, Warn, "amd64"},
		{"arch matches under another name", "arch", func(f Facts, in *NodeInput) { f["arch"], in.Cluster[0].Arch = "aarch64", "arm64" }, OK, "arm64"},
		{"arch unsupported", "arch", func(f Facts, _ *NodeInput) { f["arch"] = "riscv64" }, Warn, "riscv64"},
		{"arch, cluster unknown", "arch", func(f Facts, in *NodeInput) { f["arch"], in.Cluster = "aarch64", nil }, OK, "arm64"},
		{"hostname empty", "hostname", func(f Facts, _ *NodeInput) { f["hostname"] = "" }, Warn, "could not tell"},
		{"hostname localhost", "hostname", func(f Facts, _ *NodeInput) { f["hostname"] = "localhost" }, Fail, "hostnamectl"},
		{"hostname invalid", "hostname", func(f Facts, _ *NodeInput) { f["hostname"] = "bad name!" }, Fail, "cannot name a node"},
		{"hostname collides", "hostname", func(f Facts, _ *NodeInput) { f["hostname"] = "Alpha" }, Fail, "already in the cluster"},
		{"hostname is that node", "hostname", func(f Facts, _ *NodeInput) { f["hostname"], f["k3s_units"] = "alpha", "k3s-agent" }, OK, "already in the cluster"},
		{"k3s absent", "k3s", nil, OK, "will install v1.2.3+k3s1"},
		{"k3s current", "k3s", func(f Facts, _ *NodeInput) { f["k3s_units"], f["k3s_version"] = "k3s", "v1.2.3+k3s1" }, OK, "as K3S_VERSION"},
		{"k3s older", "k3s", func(f Facts, _ *NodeInput) { f["k3s_units"], f["k3s_version"] = "k3s-agent", "v1.1.0+k3s1" }, Warn, "node add will change it"},
		{"k3s version garbage", "k3s", func(f Facts, _ *NodeInput) { f["k3s_units"], f["k3s_version"] = "k3s", "$(reboot)" }, Warn, "unreadable"},
		{"k3s both units", "k3s", func(f Facts, _ *NodeInput) { f["k3s_units"] = "k3s k3s-agent" }, Fail, "uninstall"},
		{"control plane unreachable", "control plane", func(f Facts, _ *NodeInput) { f["server_reach"] = "no" }, Fail, "6443"},
		{"control plane unknown", "control plane", func(f Facts, _ *NodeInput) { f["server_reach"] = "unknown" }, Warn, "could not tell"},
		{"is the server by address", "control plane", func(f Facts, in *NodeInput) { f["server_reach"], in.Server = "no", "192.0.2.50" }, OK, "this machine"},
		{"is the server by name", "control plane", func(f Facts, in *NodeInput) { f["server_reach"], in.Server = "no", "NEWBOX" }, OK, "this machine"},
		{"has the vip", "address", func(f Facts, _ *NodeInput) { f["addrs"] = "192.0.2.50/24 192.0.2.200/32" }, Fail, "floating address"},
		{"vip off subnet", "address", func(f Facts, _ *NodeInput) { f["addrs"] = "203.0.113.5/24" }, Warn, "same network"},
		{"vip on a second subnet", "address", func(f Facts, _ *NodeInput) { f["addrs"] = "203.0.113.5/24 192.0.2.60/24" }, OK, "not CLUSTER_VIP"},
		{"no vip set", "address", func(_ Facts, in *NodeInput) { in.VIP = netip.Addr{} }, OK, "not set"},
		{"no addresses", "address", func(f Facts, _ *NodeInput) { f["addrs"] = "not-an-address ::1/128" }, Warn, "could not tell"},
		{"time off", "time sync", func(f Facts, _ *NodeInput) { f["ntp"] = "no" }, Warn, "set-ntp"},
		{"time unknown", "time sync", func(f Facts, _ *NodeInput) { f["ntp"] = "" }, Warn, "could not tell"},
		{"swap on", "swap", func(f Facts, _ *NodeInput) { f["swap_lines"] = "2" }, Warn, "swapoff"},
		{"swap garbage", "swap", func(f Facts, _ *NodeInput) { f["swap_lines"] = "lots" }, Warn, "could not tell"},
		{"cgroup v1", "cgroup memory", func(f Facts, _ *NodeInput) { f["cgroup_v2"] = "no" }, Fail, "cgroup v2"},
		{"cgroup without memory", "cgroup memory", func(f Facts, _ *NodeInput) { f["cgroup_controllers"] = "cpu io memorylike" }, Fail, "memory controller"},
		{"cgroup without memory on a pi", "cgroup memory", func(f Facts, _ *NodeInput) { f["cgroup_controllers"], f["raspberry_pi"] = "cpu", "yes" }, Fail, "cgroup_enable=memory"},
		{"module missing", "kernel modules", func(f Facts, _ *NodeInput) { f["module_br_netfilter"] = "no" }, Warn, "br_netfilter"},
		{"curl missing", "curl", func(f Facts, _ *NodeInput) { f["curl"] = "no" }, Fail, "install"},
		{"disk small", "disk", func(f Facts, _ *NodeInput) { f["disk_free_kb"] = strconv.Itoa(8 << 20) }, Warn, "8 GB"},
		{"disk just enough", "disk", func(f Facts, _ *NodeInput) { f["disk_free_kb"] = strconv.Itoa(20 << 20) }, OK, "20 GB"},
		{"disk garbage", "disk", func(f Facts, _ *NodeInput) { f["disk_free_kb"] = "-5" }, Warn, "could not tell"},
		{"ufw", "firewall", func(f Facts, _ *NodeInput) { f["firewall_ufw"] = "active" }, Warn, "6443/tcp"},
		{"firewalld", "firewall", func(f Facts, _ *NodeInput) { f["firewall_firewalld"] = "active" }, Warn, "8472/udp"},
		{"media folder", "media /data", func(f Facts, in *NodeInput) { f["data"], in.Media = "folder", true }, Warn, "shared disk or NAS"},
		{"media missing", "media /data", func(f Facts, in *NodeInput) { f["data"], in.Media = "none", true }, Warn, "does not exist"},
		{"media mounted", "media /data", func(f Facts, in *NodeInput) { in.Media = true }, OK, "mount point"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			got := decide(t, tc.check, tc.change)
			if got.Result != tc.want || !strings.Contains(got.Detail, tc.detail) {
				t.Errorf("%s = %s %q, want %s containing %q", tc.check, got.Result, got.Detail, tc.want, tc.detail)
			}
		})
	}
}

func TestNodeChecksSkipMediaWithoutFlag(t *testing.T) {
	if c := decide(t, "media /data", nil); c.Result != "missing" {
		t.Errorf("media check ran without --media: %v", c)
	}
}

func TestNodeChecksEmptyFactsNeverPass(t *testing.T) {
	for _, c := range NodeChecks(Facts{}, NodeInput{Server: "s", Version: "v1.2.3", Media: true}) {
		switch c.Name {
		case "k3s", "address", "hostname", "firewall", "distro", "arch", "control plane":
			continue
		}
		if c.Result == OK {
			t.Errorf("%s is ok with no facts: %s", c.Name, c.Detail)
		}
	}
}

func TestParseFacts(t *testing.T) {
	f, err := ParseFacts([]byte("Welcome!\nkernel=Linux\r\nnot a line\nunknown=1\n=x\nhostname=box=1\nprobe=done\n"))
	if err != nil {
		t.Fatal(err)
	}
	if f["kernel"] != "Linux" || f["hostname"] != "box=1" || len(f) != 3 {
		t.Errorf("facts = %v", f)
	}
}

func TestParseFactsRefusesHostileOutput(t *testing.T) {
	cases := map[string]string{
		"empty":             "",
		"garbage":           "\x00\x01\x02 not a probe\n",
		"unfinished":        "kernel=Linux\n",
		"finished in value": "kernel=probe=done\n",
		"duplicate key":     "kernel=Linux\nkernel=Darwin\nprobe=done\n",
		"escape sequence":   "hostname=\x1b[2Jbox\nprobe=done\n",
		"long value":        "distro=" + strings.Repeat("a", probeValueLimit+1) + "\nprobe=done\n",
		"huge output":       strings.Repeat("junk\n", probeOutputLimit/4) + "probe=done\n",
	}
	for name, out := range cases {
		if f, err := ParseFacts([]byte(out)); err == nil {
			t.Errorf("%s: accepted %v", name, f)
		}
	}
}

func TestCapWriterDiscardsTheExcess(t *testing.T) {
	w := &capWriter{max: 4}
	if n, err := w.Write([]byte("abcdefgh")); n != 8 || err != nil {
		t.Fatalf("Write = %d, %v", n, err)
	}
	if w.buf.String() != "abcd" {
		t.Errorf("kept %q", w.buf.String())
	}
}

func TestSSHFailureAdvice(t *testing.T) {
	denied := sshFailure("me@box", "me@box: Permission denied (publickey).\n", errString("x"))
	if !strings.Contains(denied, "Permission denied") || !strings.Contains(denied, "ssh-copy-id me@box") {
		t.Errorf("denied = %q", denied)
	}
	other := sshFailure("box", "ssh: connect to host box port 22: Connection refused\x1b[0m\n", errString("x"))
	if strings.Contains(other, "\x1b") || !strings.Contains(other, "Connection refused") || !strings.Contains(other, "sshd runs") {
		t.Errorf("other = %q", other)
	}
}

type errString string

func (e errString) Error() string { return string(e) }

func TestProbeScriptIsValidPOSIXShell(t *testing.T) {
	if out, err := exec.Command("sh", "-n", "probe.sh").CombinedOutput(); err != nil {
		t.Fatalf("sh -n: %v\n%s", err, out)
	}
}

func TestCheckNodeRefusesBadInput(t *testing.T) {
	l, _ := testLab(t)
	l.Kube = nil
	for _, target := range []string{"", "-oProxyCommand=x"} {
		if _, err := l.CheckNode(target, false); err == nil {
			t.Errorf("accepted target %q", target)
		}
	}
	write(t, l.Root, "k8s/cluster.env", "K3S_VERSION=v1\nK3S_SERVER=s\nCLUSTER_VIP=not-an-ip\n")
	if _, err := l.CheckNode("me@box", false); err == nil || !strings.Contains(err.Error(), "CLUSTER_VIP") {
		t.Errorf("err = %v", err)
	}
	write(t, l.Root, "k8s/cluster.env", "K3S_VERSION=v1\nK3S_SERVER=$(reboot)\n")
	if _, err := l.CheckNode("me@box", false); err == nil {
		t.Error("accepted a K3S_SERVER that is not a host name")
	}
}
