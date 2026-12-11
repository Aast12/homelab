package lab

import (
	"bytes"
	"context"
	"errors"
	"io"
	"os/exec"
	"strings"
	"testing"
)

const fakeToken = "fake-cloudflare-token-9f3a1c"

func inContainer(t *testing.T, m sshMachine, script string) {
	t.Helper()
	code, r, err := m.c.Exec(context.Background(), []string{"sh", "-c", script})
	if err != nil {
		t.Fatal(err)
	}
	out, _ := io.ReadAll(r)
	if code != 0 {
		t.Fatalf("exit %d: %s", code, out)
	}
}

func rendered(checks []Check) string {
	var b bytes.Buffer
	PrintChecks(&b, checks)
	return b.String()
}

func TestCoreCheckAndSetupAgainstRealSSHD(t *testing.T) {
	m := startSSHD(t)
	l, _ := testLab(t)
	l.Out = &bytes.Buffer{}
	write(t, l.Root, "k8s/cluster.env", "CLUSTER_VIP=192.0.2.200\n")

	raw, err := runProbe(coreProbeScript, "root@127.0.0.1", DefaultCoreRepo, m.opts)
	if err != nil {
		t.Fatal(err)
	}
	f, err := parseFacts(raw)
	if err != nil {
		t.Fatal(err)
	}
	if f["docker"] != "no" || f["repo"] != "no" || f["env_file"] != "no" || f["kernel"] != "Linux" || f["bash"] != "yes" {
		t.Errorf("facts = %v", f)
	}

	checks, err := l.checkCore("root@127.0.0.1", DefaultCoreRepo, m.opts)
	if err != nil {
		t.Fatal(err)
	}
	for name, want := range map[string]Result{"ssh": OK, "os": OK, "sudo": Fail, "docker": Fail, "compose": Fail, "docker access": Fail, "repo": Fail, "core/.env": Fail, "port 80": OK, "port 53": OK} {
		if got := byName(checks, name); got.Result != want {
			t.Errorf("%s = %s %q, want %s", name, got.Result, got.Detail, want)
		}
	}

	inContainer(t, m, `mkdir -p /root/homelab/core && cd /root/homelab/core &&
printf '#!/bin/sh\necho stub setup ran in $(pwd)\nexit 3\n' >setup.sh && chmod +x setup.sh &&
printf 'DOMAIN=lab.example\nPI_IP=\nCLUSTER_IP=\nDATA_DIR=/srv/none/data\nCF_DNS_API_TOKEN=\n# PUBLISH_NETBIRD_DNS=false\n' >.env.example &&
printf 'DOMAIN=lab.example\nPI_IP=192.0.2.99\nCLUSTER_IP=192.0.2.201\nDATA_DIR=/srv/none/data\nCF_DNS_API_TOKEN=`+fakeToken+`\n' >.env &&
printf 'EXTRA_KEY=\n' >>.env.example`)
	raw, err = runProbe(coreProbeScript, "root@127.0.0.1", DefaultCoreRepo, m.opts)
	if err != nil {
		t.Fatal(err)
	}
	checks, err = l.checkCore("root@127.0.0.1", DefaultCoreRepo, m.opts)
	if err != nil {
		t.Fatal(err)
	}
	text := rendered(checks)
	if strings.Contains(text, fakeToken) || strings.Contains(string(raw), fakeToken) {
		t.Errorf("the token value reached the output:\n%s", text)
	}
	for _, c := range checks {
		if strings.Contains(c.Detail, "could not tell") && c.Name != "time sync" {
			t.Errorf("%s: %s", c.Name, c.Detail)
		}
	}
	for name, want := range map[string]Result{"repo": OK, "core/.env": Fail, "PI_IP": Fail, "CLUSTER_IP": Warn, "data": Warn} {
		if got := byName(checks, name); got.Result != want {
			t.Errorf("%s = %s %q, want %s", name, got.Result, got.Detail, want)
		}
	}
	if got := byName(checks, "disk"); !strings.Contains(got.Detail, "GB free for DATA_DIR") {
		t.Errorf("disk = %s %q", got.Result, got.Detail)
	}
	if got := byName(checks, "core/.env"); !strings.Contains(got.Detail, "EXTRA_KEY") || strings.Contains(got.Detail, "CF_DNS_API_TOKEN") {
		t.Errorf("core/.env = %q, want only EXTRA_KEY named", got.Detail)
	}

	err = l.setupCore("root@127.0.0.1", DefaultCoreRepo, m.opts)
	var exit *exec.ExitError
	if !errors.As(err, &exit) || exit.ExitCode() != 3 {
		t.Fatalf("setup err = %v, want exit status 3", err)
	}
	if !strings.Contains(l.Out.(*bytes.Buffer).String(), "stub setup ran in /root/homelab") {
		t.Errorf("setup output = %q", l.Out.(*bytes.Buffer).String())
	}
}
