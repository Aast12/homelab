package lab

import (
	"os"
	"path/filepath"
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

func TestNodeCommandQuotesVersionAndToken(t *testing.T) {
	env := nodeEnv(t)
	env.file["K3S_VERSION"] = "v1'; touch /tmp/pwned; echo '"
	env.file["K3S_TOKEN"] = "a'b"
	got := NodeCommand("server", false, env)
	for _, want := range []string{
		`INSTALL_K3S_VERSION='v1'\''; touch /tmp/pwned; echo '\'''`,
		`K3S_TOKEN='a'\''b'`,
	} {
		if !strings.Contains(got, want) {
			t.Errorf("missing %q in %q", want, got)
		}
	}
}

func TestCheckNodeInputRefusesOptionLookingTargets(t *testing.T) {
	for _, target := range []string{"-oProxyCommand=touch /tmp/x", "-v", ""} {
		if err := checkNodeInput(target, nodeEnv(t)); err == nil {
			t.Errorf("target %q accepted", target)
		}
	}
	for _, target := range []string{"host", "user@host", "192.0.2.1"} {
		if err := checkNodeInput(target, nodeEnv(t)); err != nil {
			t.Errorf("target %q: %v", target, err)
		}
	}
}

func TestCheckNodeInputRefusesUnsafeServer(t *testing.T) {
	for _, server := range []string{"a b", "a'b", `a"b`, "a;b", "a$(x)", "a`x`", "a|b", "a&b", "a\nb", "a>b", "-oProxyCommand=x", ""} {
		env := nodeEnv(t)
		env.file["K3S_SERVER"] = server
		if err := checkNodeInput("host", env); err == nil {
			t.Errorf("K3S_SERVER %q accepted", server)
		}
	}
	env := nodeEnv(t)
	env.file["K3S_SERVER"] = "fd00::1"
	if err := checkNodeInput("host", env); err != nil {
		t.Errorf("ipv6: %v", err)
	}
}

func standInSSH(t *testing.T, script string) {
	t.Helper()
	bin := t.TempDir()
	if err := os.WriteFile(filepath.Join(bin, "ssh"), []byte("#!/bin/sh\n"+script), 0o755); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
}

func kubeconfigFor(server string) string {
	return "apiVersion: v1\nkind: Config\ncurrent-context: default\nclusters:\n- name: default\n  cluster: {server: " + server + "}\ncontexts:\n- name: default\n  context: {cluster: default, user: default}\nusers:\n- name: default\n  user: {token: not-a-real-token}\n"
}

func TestFetchKubeconfig(t *testing.T) {
	l, _ := testLab(t)
	write(t, l.Root, "k8s/.keep", "")
	fixture := filepath.Join(t.TempDir(), "kubeconfig")
	standInSSH(t, `cat "$FIXTURE"`)
	t.Setenv("FIXTURE", fixture)

	write(t, filepath.Dir(fixture), filepath.Base(fixture), kubeconfigFor("https://other.example:6443"))
	if err := l.fetchKubeconfig("host", "s"); err == nil || err.Error() != "downloaded kubeconfig has no matching cluster" {
		t.Fatalf("got %v", err)
	}
	if fileExists(l.k8s("kubeconfig")) {
		t.Fatal("a kubeconfig for another server was saved")
	}

	write(t, filepath.Dir(fixture), filepath.Base(fixture), kubeconfigFor("https://127.0.0.1:6443"))
	if err := l.fetchKubeconfig("host", "s"); err != nil {
		t.Fatal(err)
	}
	st, err := os.Stat(l.k8s("kubeconfig"))
	if err != nil || st.Mode().Perm() != 0o600 {
		t.Fatalf("stat: %v %v", st, err)
	}
	data, _ := os.ReadFile(l.k8s("kubeconfig"))
	if !strings.Contains(string(data), "https://s:6443") {
		t.Fatalf("server not rewritten: %s", data)
	}
	entries, _ := os.ReadDir(l.k8s())
	for _, e := range entries {
		if strings.HasPrefix(e.Name(), ".kubeconfig") {
			t.Fatalf("temp file left: %s", e.Name())
		}
	}
}

func TestAddNodePassesTargetAfterDoubleDash(t *testing.T) {
	l, _ := testLab(t)
	args := filepath.Join(t.TempDir(), "args")
	standInSSH(t, `printf '%s\n' "$@" > "$ARGS_FILE"`)
	t.Setenv("ARGS_FILE", args)

	if err := l.AddNode("agent", false, "-oProxyCommand=touch /tmp/x"); err == nil {
		t.Fatal("option-looking target accepted")
	}
	if fileExists(args) {
		t.Fatal("ssh ran for a refused target")
	}
	if err := l.AddNode("agent", false, "user@host"); err != nil {
		t.Fatal(err)
	}
	got, _ := os.ReadFile(args)
	if lines := strings.SplitN(string(got), "\n", 4); lines[0] != "-t" || lines[1] != "--" || lines[2] != "user@host" {
		t.Fatalf("ssh arguments: %q", got)
	}
}
