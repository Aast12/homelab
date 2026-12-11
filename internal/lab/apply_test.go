package lab

import (
	"bytes"
	"strings"
	"testing"
)

func testLab(t *testing.T) (*Lab, *bytes.Buffer) {
	t.Helper()
	root := t.TempDir()
	write(t, root, "k8s/cluster.env.example", "")
	write(t, root, "k8s/cluster.env", "CLUSTER_VIP=vip\nK3S_VERSION=v1\nK3S_SERVER=s\nK3S_TOKEN=t\n")
	for _, a := range []string{"alpha", "beta"} {
		write(t, root, "k8s/apps/"+a+"/kustomization.yaml", "")
	}
	write(t, root, "k8s/apps/beta/secrets.env.example", "KEY=\n")
	write(t, root, "k8s/apps/file", "not a folder")
	write(t, root, "k8s/infra/outside/kustomization.yaml", "")
	var errOut bytes.Buffer
	return &Lab{Root: root, Out: &bytes.Buffer{}, Err: &errOut}, &errOut
}

func TestValidateApp(t *testing.T) {
	l, _ := testLab(t)
	for _, name := range []string{"alpha", "beta"} {
		if err := l.ValidateApp(name); err != nil {
			t.Errorf("%s: %v", name, err)
		}
	}
	for _, name := range []string{"../infra/outside", "/etc", l.k8s("apps", "alpha"), "alpha/", "alpha/sub", "..", ".", "", "missing", "file", `..\infra`, "./alpha"} {
		err := l.ValidateApp(name)
		if err == nil || err.Error() != "no app folder k8s/apps/"+name {
			t.Errorf("%q: got %v", name, err)
		}
	}
}

func TestListApps(t *testing.T) {
	l, _ := testLab(t)
	apps, err := l.ListApps()
	if err != nil || strings.Join(apps, ",") != "alpha,beta" {
		t.Fatalf("got %v, %v", apps, err)
	}
}

func TestApplyRefusesBadAppBeforeAnythingElse(t *testing.T) {
	l, _ := testLab(t)
	err := l.Apply(false, []string{"alpha", "../infra/outside"})
	if err == nil || !strings.Contains(err.Error(), "no app folder") {
		t.Fatalf("got %v", err)
	}
}

func TestApplyStrictRefusesWhenSomethingIsNotConfigured(t *testing.T) {
	l, errOut := testLab(t)
	err := l.Apply(true, nil)
	if err == nil || err.Error() != "nothing applied (--strict)" {
		t.Fatalf("got %v", err)
	}
	if !strings.Contains(errOut.String(), "not configured:\n  apps/beta (no secrets.env)\n") {
		t.Fatalf("stderr: %q", errOut.String())
	}
	if l.Out.(*bytes.Buffer).Len() != 0 {
		t.Fatalf("strict refusal printed %q", l.Out.(*bytes.Buffer).String())
	}
}

func TestApplyNeedsClusterEnvAndVIP(t *testing.T) {
	l, _ := testLab(t)
	write(t, l.Root, "k8s/cluster.env", "K3S_VERSION=v1\n")
	if err := l.Apply(false, nil); err == nil || err.Error() != "set CLUSTER_VIP in k8s/cluster.env" {
		t.Fatalf("got %v", err)
	}
	write(t, l.Root, "k8s/cluster.env", "")
	l.Root = t.TempDir()
	if err := l.Apply(false, nil); err == nil || !strings.HasPrefix(err.Error(), "no k8s/cluster.env") {
		t.Fatalf("got %v", err)
	}
}
