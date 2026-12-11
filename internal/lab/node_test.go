package lab

import (
	"strings"
	"testing"
)

func nodeEnv(t *testing.T) *Env {
	return mustParse(t, "K3S_VERSION=v1.2.3+k3s1\nK3S_SERVER=server.example\nK3S_TOKEN=tok\n")
}

func TestNodeCommandServer(t *testing.T) {
	got := NodeCommand("server", false, nodeEnv(t))
	for _, want := range []string{
		"-f /etc/systemd/system/k3s-agent.service",
		"already a worker node",
		"exit 3",
		"curl -sfL https://get.k3s.io | sudo INSTALL_K3S_VERSION='v1.2.3+k3s1' K3S_TOKEN='tok' sh -s - server --disable servicelb",
		" && sudo install -m 600 -o $(id -un) /etc/rancher/k3s/k3s.yaml ~/.k3s-kubeconfig",
	} {
		if !strings.Contains(got, want) {
			t.Errorf("missing %q in %q", want, got)
		}
	}
	for _, not := range []string{"--server", "--node-label", "mkdir"} {
		if strings.Contains(got, not) {
			t.Errorf("unexpected %q in %q", not, got)
		}
	}
}

func TestNodeCommandAgent(t *testing.T) {
	got := NodeCommand("agent", false, nodeEnv(t))
	for _, want := range []string{
		"-f /etc/systemd/system/k3s.service",
		"already the control-plane node",
		"sh -s - agent --server https://server.example:6443",
	} {
		if !strings.Contains(got, want) {
			t.Errorf("missing %q in %q", want, got)
		}
	}
	for _, not := range []string{"servicelb", "k3s-kubeconfig", "--node-label", "mkdir"} {
		if strings.Contains(got, not) {
			t.Errorf("unexpected %q in %q", not, got)
		}
	}
}

func TestNodeCommandMedia(t *testing.T) {
	for _, typ := range []string{"server", "agent"} {
		got := NodeCommand(typ, true, nodeEnv(t))
		if !strings.Contains(got, "sudo mkdir -p /data && curl") {
			t.Errorf("%s: no /data preparation in %q", typ, got)
		}
		if !strings.Contains(got, "--node-label lab.alamst.me/media=true") {
			t.Errorf("%s: no media label in %q", typ, got)
		}
	}
}

func TestNodeCommandRefusalCheckRunsFirst(t *testing.T) {
	got := NodeCommand("agent", true, nodeEnv(t))
	if !strings.HasPrefix(got, "if [ -f /etc/systemd/system/k3s.service ]; then echo 'lab: ") {
		t.Fatalf("got %q", got)
	}
	if strings.Index(got, "mkdir") < strings.Index(got, "exit 3") {
		t.Fatal("the refusal check must run before anything is changed")
	}
}
