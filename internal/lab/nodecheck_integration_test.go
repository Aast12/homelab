package lab

import (
	"context"
	"fmt"
	"net"
	"net/netip"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/moby/moby/api/types/container"
	"github.com/moby/moby/api/types/network"
	"github.com/testcontainers/testcontainers-go"
	"github.com/testcontainers/testcontainers-go/wait"
)

const sshdImage = "debian:trixie"

type sshMachine struct {
	opts []string
	port int
}

func sshKey(t *testing.T, dir, name string) string {
	t.Helper()
	path := filepath.Join(dir, name)
	if out, err := exec.Command("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", path).CombinedOutput(); err != nil {
		t.Fatalf("ssh-keygen: %v\n%s", err, out)
	}
	return path
}

func sshOptions(t *testing.T, dir, key string, port int) []string {
	t.Helper()
	cfg := filepath.Join(dir, "ssh_config")
	text := fmt.Sprintf("Host *\n  Port %d\n  IdentityFile %s\n  IdentitiesOnly yes\n  IdentityAgent none\n  UserKnownHostsFile %s\n  StrictHostKeyChecking no\n  LogLevel ERROR\n",
		port, key, filepath.Join(dir, "known_hosts"))
	if err := os.WriteFile(cfg, []byte(text), 0o600); err != nil {
		t.Fatal(err)
	}
	return []string{"-F", cfg}
}

func startSSHD(t *testing.T) sshMachine {
	t.Helper()
	if testing.Short() {
		t.Skip("starts an sshd container")
	}
	if _, err := exec.LookPath("ssh-keygen"); err != nil {
		skipUnlessCI(t, "ssh-keygen not installed")
	}
	ctx := context.Background()
	provider, err := testcontainers.ProviderDefault.GetProvider()
	if err == nil {
		defer provider.Close()
		err = provider.Health(ctx)
	}
	if err != nil {
		skipUnlessCI(t, "docker unavailable: "+err.Error())
	}
	dir := t.TempDir()
	key := sshKey(t, dir, "id")
	pub, err := os.Open(key + ".pub")
	if err != nil {
		t.Fatal(err)
	}
	defer pub.Close()

	loopback := netip.MustParseAddr("127.0.0.1")
	c, err := testcontainers.Run(ctx, sshdImage,
		testcontainers.WithName(fmt.Sprintf("lab-node-check-it-%d", os.Getpid())),
		testcontainers.WithCmd("sh", "-c", "apt-get update -qq && apt-get install -y -qq openssh-server >/dev/null && mkdir -p /run/sshd && exec /usr/sbin/sshd -D -e"),
		testcontainers.WithExposedPorts("22/tcp"),
		testcontainers.WithFiles(testcontainers.ContainerFile{Reader: pub, ContainerFilePath: "/root/.ssh/authorized_keys", FileMode: 0o600}),
		testcontainers.WithHostConfigModifier(func(hc *container.HostConfig) {
			hc.PortBindings = network.PortMap{network.MustParsePort("22/tcp"): {{HostIP: loopback, HostPort: "0"}}}
		}),
		testcontainers.WithWaitStrategyAndDeadline(5*time.Minute, wait.ForLog("Server listening")),
	)
	testcontainers.CleanupContainer(t, c)
	if err != nil {
		t.Fatal(err)
	}
	mapped, err := c.MappedPort(ctx, "22/tcp")
	if err != nil {
		t.Fatal(err)
	}
	port, err := strconv.Atoi(mapped.Port())
	if err != nil {
		t.Fatal(err)
	}
	return sshMachine{opts: sshOptions(t, dir, key, port), port: port}
}

func TestProbeAgainstRealSSHD(t *testing.T) {
	m := startSSHD(t)
	l, _ := testLab(t)
	l.Kube = nil
	write(t, l.Root, "k8s/cluster.env", "K3S_VERSION=v1.2.3+k3s1\nK3S_SERVER=server.invalid\nCLUSTER_VIP=192.0.2.200\n")

	checks, err := l.checkNode("root@127.0.0.1", true, m.opts)
	if err != nil {
		t.Fatal(err)
	}
	for name, want := range map[string]Result{
		"ssh": OK, "sudo": OK, "os": Fail, "arch": OK, "hostname": OK, "k3s": OK, "curl": Fail, "media /data": Warn,
	} {
		if got := byName(checks, name); got.Result != want {
			t.Errorf("%s = %s %q, want %s", name, got.Result, got.Detail, want)
		}
	}
	if d := byName(checks, "os").Detail; !strings.Contains(d, "systemd") {
		t.Errorf("os detail = %q", d)
	}
	if d := byName(checks, "distro").Detail; !strings.Contains(d, "Debian GNU/Linux 13") {
		t.Errorf("distro detail = %q", d)
	}
	if n := CountFailed(checks); n < 2 {
		t.Errorf("failed = %d, want the missing systemd and curl", n)
	}

	other := sshKey(t, t.TempDir(), "other")
	wrong := sshOptions(t, t.TempDir(), other, m.port)
	checks, err = l.checkNode("root@127.0.0.1", false, wrong)
	if err != nil {
		t.Fatal(err)
	}
	if got := byName(checks, "ssh"); got.Result != Fail || !strings.Contains(got.Detail, "Permission denied") {
		t.Errorf("wrong key: %v", got)
	}
}

func TestCheckNodeReportsAnUnreachableMachine(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	port := ln.Addr().(*net.TCPAddr).Port
	ln.Close()
	l, _ := testLab(t)
	l.Kube = nil
	write(t, l.Root, "k8s/cluster.env", "K3S_VERSION=v1\nK3S_SERVER=server.invalid\n")
	opts := []string{"-F", "/dev/null", "-p", strconv.Itoa(port), "-o", "UserKnownHostsFile=/dev/null"}
	checks, err := l.checkNode("root@127.0.0.1", false, opts)
	if err != nil {
		t.Fatal(err)
	}
	if len(checks) != 1 || checks[0].Name != "ssh" || checks[0].Result != Fail || !strings.Contains(checks[0].Detail, "Connection refused") {
		t.Errorf("checks = %v", checks)
	}
}
