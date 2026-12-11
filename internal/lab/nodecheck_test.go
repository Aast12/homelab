package lab

import (
	"net/netip"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
)

func healthyfacts() facts {
	return facts{
		"kernel": "Linux", "arch": "x86_64", "hostname": "newbox", "uid": "1000",
		"systemd": "yes", "sudo": "ok", "k3s_units": "", "server_reach": "yes", "addrs": "192.0.2.50/24",
		"ntp": "yes", "swap_lines": "1", "cgroup_v2": "yes", "cgroup_controllers": "cpuset cpu io memory pids",
		"module_overlay": "yes", "module_br_netfilter": "yes", "curl": "yes", "disk_free_kb": strconv.Itoa(100 << 20),
		"firewall_ufw": "inactive", "firewall_firewalld": "inactive", "data": "mount", "probe": "done",
	}
}

func healthyInput() nodeInput {
	return nodeInput{
		Server: "198.51.100.1", Version: "v1.2.3+k3s1", VIP: netip.MustParseAddr("192.0.2.200"),
		Cluster: []ClusterNode{{"alpha", "amd64"}},
	}
}

func decide(t *testing.T, name string, change func(facts, *nodeInput)) Check {
	t.Helper()
	f, in := healthyfacts(), healthyInput()
	if change != nil {
		change(f, &in)
	}
	return byName(machineChecks(f, in), name)
}

func TestMachineChecksHealthyMachineHasNoWarning(t *testing.T) {
	in := healthyInput()
	in.Media = true
	for _, c := range machineChecks(healthyfacts(), in) {
		if c.Result != OK {
			t.Errorf("%s: %s %s", c.Name, c.Result, c.Detail)
		}
	}
}

func TestMachineChecksDecisions(t *testing.T) {
	cases := []struct {
		name, check string
		change      func(facts, *nodeInput)
		want        Result
		detail      string
	}{
		{"sudo password", "sudo", func(f facts, _ *nodeInput) { f["sudo"] = "password" }, Warn, "will ask for the sudo password"},
		{"sudo missing", "sudo", func(f facts, _ *nodeInput) { f["sudo"] = "missing" }, Fail, "node add runs sudo"},
		{"k3s version unreadable", "k3s", func(f facts, _ *nodeInput) { f["k3s_units"], f["k3s_version"] = "k3s", "" }, Warn, "unreadable"},
		{"control plane by name, nothing answers", "control plane", func(f facts, in *nodeInput) { f["server_reach"], in.Server = "no", "server.example" }, Warn, "another name"},
		{"swap file missing", "swap", func(f facts, _ *nodeInput) { f["swap_lines"] = "" }, Warn, "could not tell"},
		{"not linux", "os", func(f facts, _ *nodeInput) { f["kernel"] = "Darwin" }, Fail, "not Linux"},
		{"no systemd", "os", func(f facts, _ *nodeInput) { f["systemd"] = "no" }, Fail, "systemd"},
		{"arch differs", "arch", func(f facts, _ *nodeInput) { f["arch"] = "aarch64" }, Warn, "amd64"},
		{"arch matches under another name", "arch", func(f facts, in *nodeInput) { f["arch"], in.Cluster[0].Arch = "aarch64", "arm64" }, OK, "arm64"},
		{"arch, cluster unknown", "arch", func(f facts, in *nodeInput) { f["arch"], in.Cluster = "aarch64", nil }, OK, "arm64"},
		{"hostname empty", "hostname", func(f facts, _ *nodeInput) { f["hostname"] = "" }, Warn, "could not tell"},
		{"hostname localhost", "hostname", func(f facts, _ *nodeInput) { f["hostname"] = "localhost" }, Fail, "hostnamectl"},
		{"hostname invalid", "hostname", func(f facts, _ *nodeInput) { f["hostname"] = "bad name!" }, Fail, "cannot name a node"},
		{"hostname collides", "hostname", func(f facts, _ *nodeInput) { f["hostname"] = "Alpha" }, Fail, "already in the cluster"},
		{"hostname is that node", "hostname", func(f facts, _ *nodeInput) { f["hostname"], f["k3s_units"] = "alpha", "k3s-agent" }, OK, "already in the cluster"},
		{"k3s absent", "k3s", nil, OK, "will install v1.2.3+k3s1"},
		{"k3s current", "k3s", func(f facts, _ *nodeInput) { f["k3s_units"], f["k3s_version"] = "k3s", "v1.2.3+k3s1" }, OK, "as K3S_VERSION"},
		{"k3s older", "k3s", func(f facts, _ *nodeInput) { f["k3s_units"], f["k3s_version"] = "k3s-agent", "v1.1.0+k3s1" }, Warn, "node add will change it"},
		{"k3s both units", "k3s", func(f facts, _ *nodeInput) { f["k3s_units"] = "k3s k3s-agent" }, Fail, "uninstall"},
		{"control plane unreachable", "control plane", func(f facts, _ *nodeInput) { f["server_reach"] = "no" }, Fail, "6443"},
		{"control plane unreachable, own addresses unknown", "control plane", func(f facts, _ *nodeInput) { f["server_reach"], f["addrs"] = "no", "" }, Warn, "iproute2"},
		{"control plane unknown", "control plane", func(f facts, _ *nodeInput) { f["server_reach"] = "unknown" }, Warn, "could not tell"},
		{"is the server by address", "control plane", func(f facts, in *nodeInput) { f["server_reach"], in.Server = "no", "192.0.2.50" }, OK, "this machine"},
		{"is the server by name", "control plane", func(f facts, in *nodeInput) { f["server_reach"], in.Server = "no", "NEWBOX" }, OK, "this machine"},
		{"has the vip", "address", func(f facts, _ *nodeInput) { f["addrs"] = "192.0.2.50/24 192.0.2.200/32" }, Fail, "floating address"},
		{"vip off subnet", "address", func(f facts, _ *nodeInput) { f["addrs"] = "203.0.113.5/24" }, Warn, "same network"},
		{"vip on a second subnet", "address", func(f facts, _ *nodeInput) { f["addrs"] = "203.0.113.5/24 192.0.2.60/24" }, OK, "not CLUSTER_VIP"},
		{"no vip set", "address", func(_ facts, in *nodeInput) { in.VIP = netip.Addr{} }, OK, "not set"},
		{"no addresses", "address", func(f facts, _ *nodeInput) { f["addrs"] = "not-an-address ::1/128" }, Warn, "iproute2"},
		{"time off", "time sync", func(f facts, _ *nodeInput) { f["ntp"] = "no" }, Warn, "set-ntp"},
		{"swap on", "swap", func(f facts, _ *nodeInput) { f["swap_lines"] = "2" }, Warn, "swapoff"},
		{"cgroup v1", "cgroup memory", func(f facts, _ *nodeInput) { f["cgroup_v2"] = "no" }, Fail, "cgroup v2"},
		{"cgroup without memory", "cgroup memory", func(f facts, _ *nodeInput) { f["cgroup_controllers"] = "cpu io memorylike" }, Fail, "memory controller"},
		{"cgroup without memory on a pi", "cgroup memory", func(f facts, _ *nodeInput) { f["cgroup_controllers"], f["raspberry_pi"] = "cpu", "yes" }, Fail, "cgroup_enable=memory"},
		{"module missing", "kernel modules", func(f facts, _ *nodeInput) { f["module_br_netfilter"] = "no" }, Warn, "br_netfilter"},
		{"curl missing", "curl", func(f facts, _ *nodeInput) { f["curl"] = "no" }, Fail, "install"},
		{"disk small", "disk", func(f facts, _ *nodeInput) { f["disk_free_kb"] = strconv.Itoa(8 << 20) }, Warn, "8 GB"},
		{"disk just enough", "disk", func(f facts, _ *nodeInput) { f["disk_free_kb"] = strconv.Itoa(20 << 20) }, OK, "20 GB"},
		{"disk garbage", "disk", func(f facts, _ *nodeInput) { f["disk_free_kb"] = "-5" }, Warn, "could not tell"},
		{"ufw", "firewall", func(f facts, _ *nodeInput) { f["firewall_ufw"] = "active" }, Warn, "6443/tcp"},
		{"firewalld", "firewall", func(f facts, _ *nodeInput) { f["firewall_firewalld"] = "active" }, Warn, "8472/udp"},
		{"media folder", "media /data", func(f facts, in *nodeInput) { f["data"], in.Media = "folder", true }, Warn, "shared disk or NAS"},
		{"media missing", "media /data", func(f facts, in *nodeInput) { f["data"], in.Media = "none", true }, Warn, "does not exist"},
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

func TestMachineChecksSkipMediaWithoutFlag(t *testing.T) {
	if c := decide(t, "media /data", nil); c.Result != "missing" {
		t.Errorf("media check ran without --media: %v", c)
	}
}

func TestMachineChecksEmptyFactsNeverPass(t *testing.T) {
	for _, c := range machineChecks(facts{}, nodeInput{Server: "s", Version: "v1.2.3", Media: true}) {
		switch c.Name {
		case "k3s", "address", "hostname", "firewall", "arch", "control plane":
			continue
		}
		if c.Result == OK {
			t.Errorf("%s is ok with no facts: %s", c.Name, c.Detail)
		}
	}
}

func TestParseFacts(t *testing.T) {
	f, err := parseFacts([]byte("Welcome!\nkernel=Linux\r\nnot a line\nunknown=1\n=x\nhostname=box=1\nprobe=done\n"))
	if err != nil {
		t.Fatal(err)
	}
	if f["kernel"] != "Linux" || f["hostname"] != "box=1" || len(f) != 3 {
		t.Errorf("facts = %v", f)
	}
}

func TestParseFactsRefusesHostileOutput(t *testing.T) {
	cases := map[string]string{
		"unfinished":        "kernel=Linux\n",
		"finished in value": "kernel=probe=done\n",
		"duplicate key":     "kernel=Linux\nkernel=Darwin\nprobe=done\n",
		"long value":        "hostname=" + strings.Repeat("a", probeValueLimit+1) + "\nprobe=done\n",
		"huge output":       strings.Repeat("junk\n", probeOutputLimit/4) + "probe=done\n",
	}
	for name, out := range cases {
		if f, err := parseFacts([]byte(out)); err == nil {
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
	other := sshFailure("box", "ssh: connect to host box port 22: Connection refused\n", errString("x"))
	if !strings.Contains(other, "Connection refused") || !strings.Contains(other, "sshd runs") {
		t.Errorf("other = %q", other)
	}
	changed := sshFailure("me@box", "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @\nHost key verification failed.\n", errString("x"))
	if !strings.Contains(changed, "host key changed") || !strings.Contains(changed, "ssh-keygen -R box") || strings.Contains(changed, "accept its host key") {
		t.Errorf("changed = %q", changed)
	}
	unresolved := sshFailure("me@k3s-02", "ssh: Could not resolve hostname k3s-02: nodename nor servname provided, or not known\n", errString("x"))
	if !strings.Contains(unresolved, "does not resolve") || strings.Contains(unresolved, "sshd runs") {
		t.Errorf("unresolved = %q", unresolved)
	}
	hostKey := sshFailure("me@box", "Host key verification failed.\n", errString("x"))
	if !strings.Contains(hostKey, "ssh me@box") || !strings.Contains(hostKey, "host key") {
		t.Errorf("hostKey = %q", hostKey)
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
	write(t, l.Root, "k8s/cluster.env", "K3S_VERSION=v1\nK3S_SERVER=s\nCLUSTER_VIP=not-an-ip\n")
	if _, err := l.CheckNode("me@box", false); err == nil || !strings.Contains(err.Error(), "CLUSTER_VIP") {
		t.Errorf("err = %v", err)
	}
	for _, server := range []string{"$(reboot)", "-oProxyCommand=x"} {
		write(t, l.Root, "k8s/cluster.env", "K3S_VERSION=v1\nK3S_SERVER="+server+"\n")
		if _, err := l.CheckNode("me@box", false); err == nil {
			t.Errorf("accepted K3S_SERVER %q", server)
		}
	}
}

func TestCheckNodeWarnsWhenTheClusterCannotBeRead(t *testing.T) {
	bin := t.TempDir()
	if err := os.WriteFile(filepath.Join(bin, "ssh"), []byte("#!/bin/sh\ncat >/dev/null\nprintf 'kernel=Linux\\nprobe=done\\n'\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin+":"+os.Getenv("PATH"))
	l, _ := testLab(t)
	write(t, l.Root, "k8s/cluster.env", "K3S_VERSION=v1\nK3S_SERVER=s\n")
	l.Kube = kubeFor(filepath.Join(l.Root, "none"))
	checks, err := l.CheckNode("me@box", false)
	if err != nil {
		t.Fatal(err)
	}
	if got := byName(checks, "cluster"); got.Result != Warn || !strings.Contains(got.Detail, "not compared") {
		t.Errorf("cluster = %v", got)
	}
}

func probeReach(t *testing.T, nc, curl string) string {
	t.Helper()
	bin := t.TempDir()
	for name, body := range map[string]string{"nc": nc, "curl": curl} {
		if err := os.WriteFile(filepath.Join(bin, name), []byte("#!/bin/sh\n"+body+"\n"), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	cmd := exec.Command("sh", "-s", "--", "server.invalid")
	cmd.Env = []string{"PATH=" + bin + ":/usr/bin:/bin"}
	cmd.Stdin = strings.NewReader(probeScript)
	out, err := cmd.Output()
	if err != nil {
		t.Fatal(err)
	}
	f, err := parseFacts(out)
	if err != nil {
		t.Fatal(err)
	}
	return f["server_reach"]
}

func TestProbeReachNeverClaimsUnreachableFromAnNcUsageError(t *testing.T) {
	cases := []struct{ name, nc, curl, want string }{
		{"nc answers", "exit 0", "exit 7", "yes"},
		{"nc refused", "exit 1", "exit 0", "no"},
		{"nc exit 64", "exit 64", "exit 0", "yes"},
		{"nc exit 2", "exit 2", "exit 0", "yes"},
		{"nc without -z", "echo \"nc: invalid option -- 'z'\" >&2; exit 1", "exit 0", "yes"},
		{"nc usage text", "echo 'usage: nc [-h]' >&2; exit 1", "exit 0", "yes"},
		{"curl connect timeout", "exit 64", "printf 0.000000; exit 28", "no"},
		{"curl slow answer after connecting", "exit 64", "printf 0.120000; exit 28", "yes"},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			if got := probeReach(t, c.nc, c.curl); got != c.want {
				t.Errorf("server_reach = %q, want %q", got, c.want)
			}
		})
	}
}
