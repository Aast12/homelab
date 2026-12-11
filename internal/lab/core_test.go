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

func healthyCoreFacts() facts {
	return facts{
		"kernel": "Linux", "arch": "aarch64", "sudo": "ok", "addrs": "192.0.2.10/24 198.51.100.7/24", "ntp": "yes", "bash": "yes", "python3": "yes", "publish_dns": "empty",
		"docker": "yes", "compose": "yes", "docker_state": "ok", "git": "yes", "repo": "yes", "repo_branch": "main", "repo_commit": "abc1234",
		"env_file": "yes", "env_missing": "", "pi_ip": "192.0.2.10", "cluster_ip": "192.0.2.200",
		"data_certs": "yes", "data_ha": "yes", "ha_storage": "yes", "dbus": "yes", "netbird": "yes",
		"port_53": "free", "port_80": "free", "port_443": "free", "port_8080": "free",
		"disk_free_kb": strconv.Itoa(100 << 20), "probe": "done",
	}
}

func decideCore(t *testing.T, name string, change func(facts, *coreInput)) Check {
	t.Helper()
	f, in := healthyCoreFacts(), coreInput{VIP: netip.MustParseAddr("192.0.2.200")}
	if change != nil {
		change(f, &in)
	}
	return byName(coreChecks(f, in), name)
}

func TestCoreChecksHealthyMachineHasNoWarning(t *testing.T) {
	for _, c := range coreChecks(healthyCoreFacts(), coreInput{VIP: netip.MustParseAddr("192.0.2.200")}) {
		if c.Result != OK {
			t.Errorf("%s: %s %s", c.Name, c.Result, c.Detail)
		}
	}
}

func TestCoreChecksDecisions(t *testing.T) {
	set := func(kv ...string) func(facts, *coreInput) {
		return func(f facts, _ *coreInput) {
			for i := 0; i < len(kv); i += 2 {
				f[kv[i]] = kv[i+1]
			}
		}
	}
	cases := []struct {
		name, check string
		change      func(facts, *coreInput)
		want        Result
		detail      string
	}{
		{"sudo password", "sudo", set("sudo", "password"), OK, "prompt"},
		{"sudo missing", "sudo", set("sudo", "missing"), Fail, "core/setup.sh runs sudo"},
		{"not linux", "os", set("kernel", "Darwin"), Fail, "not Linux"},
		{"arch amd64", "arch", set("arch", "x86_64"), OK, "amd64"},
		{"arch unknown", "arch", set("arch", ""), Warn, "could not tell"},
		{"no docker", "docker", set("docker", "no"), Fail, "install Docker Engine"},
		{"docker stopped", "docker", set("docker_state", "stopped"), Fail, "systemctl enable --now docker"},
		{"no compose", "compose", set("compose", "no"), Fail, "docker-compose-plugin"},
		{"docker denied", "docker access", set("docker_state", "denied"), Fail, "usermod -aG docker"},
		{"docker access without docker", "docker access", set("docker", "no", "docker_state", ""), Fail, "install Docker first"},
		{"no git", "git", set("git", "no"), Fail, "install it"},
		{"repo shown", "repo", nil, OK, "main abc1234"},
		{"repo version unreadable", "repo", set("repo_branch", "", "repo_commit", ""), OK, "version unreadable"},
		{"no repo", "repo", set("repo", "no"), Fail, "--repo"},
		{"no bash", "bash", set("bash", "no"), Fail, "install bash"},
		{"publish invalid", "PUBLISH_NETBIRD_DNS", set("publish_dns", "invalid"), Fail, "true or false"},
		{"publish off", "PUBLISH_NETBIRD_DNS", set("publish_dns", "false"), OK, "left as they are"},
		{"publish without env", "PUBLISH_NETBIRD_DNS", set("publish_dns", ""), Warn, "could not tell"},
		{"no python3, publishing on", "python3", set("python3", "no"), Warn, "PUBLISH_NETBIRD_DNS=false"},
		{"no python3, publishing off", "python3", set("python3", "no", "publish_dns", "false"), OK, "not needed"},
		{"no python3, publishing unknown", "python3", set("python3", "no", "publish_dns", ""), Warn, "could not tell"},
		{"no env example", "core/.env", set("env_example", "no"), Fail, "core/.env.example is missing"},
		{"no env file", "core/.env", set("env_file", "no"), Fail, "copy it from the old host"},
		{"env keys without a value", "core/.env", set("env_missing", " CF_DNS_API_TOKEN K8S_API"), Fail, "CF_DNS_API_TOKEN, K8S_API"},
		{"pi ip is an address", "PI_IP", nil, OK, "address of this machine"},
		{"pi ip is not an address", "PI_IP", set("pi_ip", "192.0.2.99"), Fail, "192.0.2.10, 198.51.100.7"},
		{"pi ip invalid", "PI_IP", set("pi_ip", "not an ip"), Fail, "not an IPv4 address"},
		{"pi ip without env", "PI_IP", set("env_file", "no"), Warn, "could not tell"},
		{"pi ip without addresses", "PI_IP", set("addrs", ""), Warn, "iproute2"},
		{"cluster ip equals vip", "CLUSTER_IP", nil, OK, "as CLUSTER_VIP"},
		{"cluster ip differs", "CLUSTER_IP", set("cluster_ip", "192.0.2.201"), Warn, "differs from CLUSTER_VIP"},
		{"cluster ip, no laptop vip", "CLUSTER_IP", func(_ facts, in *coreInput) { in.VIP = netip.Addr{} }, OK, "not compared"},
		{"cluster ip invalid", "CLUSTER_IP", set("cluster_ip", "x"), Fail, "not an IP address"},
		{"port 53 held by blocky", "port 53", set("port_53", "own"), OK, "own blocky container"},
		{"port 53 held by a process", "port 53", set("port_53", "dnsmasq"), Fail, "in use by dnsmasq"},
		{"port 53 held by an unseen process", "port 53", set("port_53", "?"), Fail, "in use:"},
		{"port 53 with the resolved stub", "port 53", set("resolved_stub", "yes"), OK, "127.0.0.53"},
		{"port 80 held by traefik", "port 80", set("port_80", "own"), OK, "own traefik container"},
		{"no certificates", "data", set("data_certs", "no"), Warn, "new certificates will be requested"},
		{"no ha database", "data", set("data_ha", "no"), Warn, "Home Assistant starts empty; copy it from the old host"},
		{"data unknown", "data", set("data_ha", "", "data_certs", ""), Warn, "could not tell"},
		{"no ha storage", "ha storage", set("ha_storage", "no"), Warn, "integrations, users and dashboards"},
		{"no dbus", "dbus", set("dbus", "no"), Warn, "/run/dbus"},
		{"no netbird", "netbird", set("netbird", "no"), Warn, "remote access and public DNS publication need NetBird"},
		{"disk small", "disk", set("disk_free_kb", strconv.Itoa(9<<20)), Warn, "9 GB"},
		{"disk just enough", "disk", set("disk_free_kb", strconv.Itoa(10<<20)), OK, "10 GB"},
		{"disk unknown", "disk", set("disk_free_kb", ""), Warn, "could not tell"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			got := decideCore(t, tc.check, tc.change)
			if got.Result != tc.want || !strings.Contains(got.Detail, tc.detail) {
				t.Errorf("%s = %s %q, want %s containing %q", tc.check, got.Result, got.Detail, tc.want, tc.detail)
			}
		})
	}
}

func TestCoreChecksEmptyFactsNeverPass(t *testing.T) {
	for _, c := range coreChecks(facts{}, coreInput{}) {
		if c.Result == OK {
			t.Errorf("%s is ok with no facts: %s", c.Name, c.Detail)
		}
	}
}

func TestCheckCoreRefusesBadInput(t *testing.T) {
	l, _ := testLab(t)
	for _, c := range [][2]string{{"", "homelab"}, {"-oProxyCommand=x", "homelab"}, {"me@box", ""}, {"me@box", "a\nb"}, {"me@box", "~/homelab"}} {
		if _, err := l.CheckCore(c[0], c[1]); err == nil {
			t.Errorf("CheckCore(%q, %q) accepted", c[0], c[1])
		}
		if err := l.SetupCore(c[0], c[1]); err == nil {
			t.Errorf("SetupCore(%q, %q) accepted", c[0], c[1])
		}
	}
	if _, err := l.CheckCore("me@box", "~/homelab"); err == nil || !strings.Contains(err.Error(), "relative to the home directory") {
		t.Errorf("err = %v, want a hint about the home directory", err)
	}
}

func TestCheckCoreComparesWithTheLaptopsClusterVIP(t *testing.T) {
	bin := t.TempDir()
	probeOut := "kernel=Linux\nenv_file=yes\ncluster_ip=192.0.2.201\nprobe=done\n"
	if err := os.WriteFile(filepath.Join(bin, "ssh"), []byte("#!/bin/sh\ncat >/dev/null\nprintf '"+strings.ReplaceAll(probeOut, "\n", "\\n")+"'\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin+":"+os.Getenv("PATH"))
	l, _ := testLab(t)
	write(t, l.Root, "k8s/cluster.env", "CLUSTER_VIP=192.0.2.200\n")
	checks, err := l.CheckCore("me@box", DefaultCoreRepo)
	if err != nil {
		t.Fatal(err)
	}
	if got := byName(checks, "CLUSTER_IP"); got.Result != Warn || !strings.Contains(got.Detail, "192.0.2.200") {
		t.Errorf("CLUSTER_IP = %v", got)
	}
	write(t, l.Root, "k8s/cluster.env", "")
	checks, _ = l.CheckCore("me@box", DefaultCoreRepo)
	if got := byName(checks, "CLUSTER_IP"); got.Result != OK || !strings.Contains(got.Detail, "not compared") {
		t.Errorf("CLUSTER_IP without a laptop VIP = %v", got)
	}
}

func TestSetupCoreRunsTheScriptInTheClone(t *testing.T) {
	bin := t.TempDir()
	if err := os.WriteFile(filepath.Join(bin, "ssh"), []byte("#!/bin/sh\nprintf '%s\\n' \"$@\"\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin+":"+os.Getenv("PATH"))
	l, _ := testLab(t)
	out := l.Out.(interface{ String() string })
	if err := l.SetupCore("me@box", "my homes/lab'x"); err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{"lab core check me@box", "-t\n--\nme@box\ncd -- 'my homes/lab'\\''x' && core/setup.sh"} {
		if !strings.Contains(out.String(), want) {
			t.Errorf("output lacks %q:\n%s", want, out.String())
		}
	}
}

type fakeBox struct {
	ss, docker, env  string
	ip, bash, python bool
	noExample        bool
}

func probeCoreOn(t *testing.T, box fakeBox) facts {
	t.Helper()
	bin, repo := t.TempDir(), t.TempDir()
	for _, tool := range []string{"uname", "hostname", "id", "grep", "cut", "tail", "tr", "dirname", "df", "awk", "sed", "head", "cat", "wc"} {
		path, err := exec.LookPath(tool)
		if err != nil {
			t.Skipf("no %s on this machine", tool)
		}
		if err := os.Symlink(path, filepath.Join(bin, tool)); err != nil {
			t.Fatal(err)
		}
	}
	fakes := map[string]string{"ss": box.ss, "docker": box.docker}
	if box.ip {
		fakes["ip"] = "case \"$*\" in *wt0*) echo '5: wt0 inet 198.51.100.1/32' ;; *) echo '2: eth0 inet 192.0.2.10/24 scope global eth0' ;; esac"
	}
	if box.bash {
		fakes["bash"] = "exit 0"
	}
	if box.python {
		fakes["python3"] = "exit 0"
	}
	for name, body := range fakes {
		if body != "" {
			write(t, bin, name, "#!/bin/sh\n"+body+"\n")
			if err := os.Chmod(filepath.Join(bin, name), 0o755); err != nil {
				t.Fatal(err)
			}
		}
	}
	write(t, repo, "core/setup.sh", "")
	if !box.noExample {
		write(t, repo, "core/.env.example", "PI_IP=\n")
	}
	write(t, repo, "core/.env", box.env)
	sh, err := exec.LookPath("sh")
	if err != nil {
		t.Fatal(err)
	}
	cmd := exec.Command(sh, "-s", "--", repo)
	cmd.Env = []string{"PATH=" + bin}
	cmd.Stdin = strings.NewReader(coreProbeScript)
	out, err := cmd.Output()
	if err != nil {
		t.Fatal(err)
	}
	f, err := parseFacts(out)
	if err != nil {
		t.Fatal(err)
	}
	return f
}

func TestCoreProbePortsAndDocker(t *testing.T) {
	const env = "PI_IP=192.0.2.10\n"
	listen := func(addr, proc string) string {
		return "echo 'tcp LISTEN 0 4096 " + addr + " 0.0.0.0:* users:((\"" + proc + "\",pid=7,fd=3))'"
	}
	dockerOK := "case $1 in ps) echo blocky; echo traefik ;; esac"
	cases := []struct {
		name string
		box  fakeBox
		want map[string]string
	}{
		{"port 53 free", fakeBox{ss: listen("192.0.2.10:80", "nginx"), docker: dockerOK}, map[string]string{"port_53": "free", "port_80": "own", "docker_state": "ok"}},
		{"port 53 held by the core's own blocky", fakeBox{ss: listen("192.0.2.10:53", "docker-proxy"), docker: dockerOK}, map[string]string{"port_53": "own"}},
		{"port 53 held by another process", fakeBox{ss: listen("0.0.0.0:53", "dnsmasq")}, map[string]string{"port_53": "dnsmasq"}},
		{"port 53 on another address is not held", fakeBox{ss: listen("192.0.2.99:53", "dnsmasq")}, map[string]string{"port_53": "free"}},
		{"resolved stub with an interface suffix", fakeBox{ss: listen("127.0.0.53%lo:53", "systemd-resolve")}, map[string]string{"resolved_stub": "yes", "port_53": "free"}},
		{"resolved stub without a suffix", fakeBox{ss: listen("127.0.0.53:53", "systemd-resolve")}, map[string]string{"resolved_stub": "yes", "port_53": "free"}},
		{"ss fails", fakeBox{ss: "exit 1"}, map[string]string{"port_53": "-", "port_80": "-", "resolved_stub": "-"}},
		{"ss missing", fakeBox{}, map[string]string{"port_53": "-"}},
		{"docker missing", fakeBox{ss: listen("192.0.2.10:53", "docker-proxy")}, map[string]string{"docker": "no", "docker_state": "-", "port_53": "docker-proxy"}},
		{"docker stopped", fakeBox{ss: listen("192.0.2.10:53", "docker-proxy"), docker: "case $1 in info) echo 'Cannot connect to the Docker daemon' >&2; exit 1 ;; esac"}, map[string]string{"docker": "yes", "docker_state": "stopped", "port_53": "docker-proxy"}},
		{"docker denied", fakeBox{ss: listen("192.0.2.10:53", "docker-proxy"), docker: "case $1 in info) echo 'permission denied while trying to connect' >&2; exit 1 ;; esac"}, map[string]string{"docker_state": "denied", "port_53": "docker-proxy"}},
		{"addresses and NetBird", fakeBox{ip: true}, map[string]string{"addrs": "192.0.2.10/24", "netbird": "yes"}},
		{"bash and python3 present", fakeBox{bash: true, python: true}, map[string]string{"bash": "yes", "python3": "yes"}},
		{"bash and python3 absent", fakeBox{}, map[string]string{"bash": "no", "python3": "no"}},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			tc.box.env = env
			f := probeCoreOn(t, tc.box)
			for key, want := range tc.want {
				got, ok := f[key]
				if want == "-" && ok || want != "-" && got != want {
					t.Errorf("%s = %q (present %v), want %q", key, got, ok, want)
				}
			}
		})
	}
}

func TestCoreProbeReadsPublishAndEnvExample(t *testing.T) {
	cases := []struct {
		name, env, want string
	}{
		{"unset", "PI_IP=192.0.2.10\n", "empty"},
		{"commented out", "# PUBLISH_NETBIRD_DNS=false\n", "empty"},
		{"true", "PUBLISH_NETBIRD_DNS=true\n", "true"},
		{"false", "PUBLISH_NETBIRD_DNS=false\n", "false"},
		{"quoted", "PUBLISH_NETBIRD_DNS=\"false\"\n", "false"},
		{"invalid", "PUBLISH_NETBIRD_DNS=maybe\n", "invalid"},
		{"present but empty", "PUBLISH_NETBIRD_DNS=\n", "invalid"},
		{"trailing comment", "PUBLISH_NETBIRD_DNS=true # on\n", "true"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			if got := probeCoreOn(t, fakeBox{env: tc.env})["publish_dns"]; got != tc.want {
				t.Errorf("publish_dns = %q, want %q", got, tc.want)
			}
		})
	}
	f := probeCoreOn(t, fakeBox{env: "PI_IP=192.0.2.10\n", noExample: true})
	if f["env_example"] != "no" || f["env_file"] != "yes" {
		t.Errorf("facts = %v", f)
	}
}
