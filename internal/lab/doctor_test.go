package lab

import (
	"net"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"k8s.io/cli-runtime/pkg/genericclioptions"
)

func byName(checks []Check, name string) Check {
	for _, c := range checks {
		if c.Name == name {
			return c
		}
	}
	return Check{Name: name, Result: "missing"}
}

func kubeFor(kubeconfig string) *Kube {
	flags := genericclioptions.NewConfigFlags(true)
	cache := os.TempDir()
	flags.KubeConfig, flags.CacheDir = &kubeconfig, &cache
	return NewKube(flags)
}

func TestMissingEnvKeysNamesEmptyAndAbsentKeys(t *testing.T) {
	root := t.TempDir()
	write(t, root, "k8s/cluster.env.example", "# A=1\nK3S_VERSION=v1\nK3S_SERVER=\nK3S_TOKEN=\nCLUSTER_VIP=\nINFISICAL_ENV=prod\n")
	env := mustParse(t, "K3S_VERSION=v2\nK3S_SERVER=\nCLUSTER_VIP=x\n")
	got, err := MissingEnvKeys(root, env)
	if err != nil {
		t.Fatal(err)
	}
	if want := []string{"K3S_SERVER", "K3S_TOKEN"}; !slices.Equal(got, want) {
		t.Fatalf("missing = %v, want %v (keys with a default are not required)", got, want)
	}
}

func TestDoctorFailsWithoutRepo(t *testing.T) {
	t.Setenv("LAB_REPO", "")
	checks := Doctor(t.TempDir(), nil)
	if len(checks) != 1 || checks[0].Name != "repo" || checks[0].Result != Fail {
		t.Fatalf("checks = %+v", checks)
	}
}

func TestDoctorEnvChecks(t *testing.T) {
	t.Setenv("K3S_TOKEN", "")
	cases := []struct {
		name, env string
		want      Result
		detail    string
	}{
		{"no file", "", Fail, "no k8s/cluster.env"},
		{"empty key", "K3S_SERVER=s\nK3S_TOKEN=\n", Fail, "K3S_TOKEN"},
		{"complete", "K3S_SERVER=s\nK3S_TOKEN=secret-value\n", OK, ""},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			root := t.TempDir()
			write(t, root, "k8s/cluster.env.example", "K3S_SERVER=\nK3S_TOKEN=\n")
			if c.env != "" {
				write(t, root, "k8s/cluster.env", c.env)
			}
			_, checks := (&Lab{Root: root}).envChecks()
			got := byName(checks, "cluster.env")
			if got.Result != c.want || !strings.Contains(got.Detail, c.detail) || strings.Contains(got.Detail, "secret-value") {
				t.Fatalf("check = %+v, want %s containing %q", got, c.want, c.detail)
			}
		})
	}
}

func TestDoctorSSHOnPath(t *testing.T) {
	root := t.TempDir()
	write(t, root, "k8s/cluster.env.example", "")
	t.Setenv("PATH", t.TempDir())
	if got := byName(Doctor(root, kubeFor(filepath.Join(root, "none"))), "ssh"); got.Result != Fail {
		t.Fatalf("ssh = %+v, want FAIL without ssh on PATH", got)
	}
	bin := t.TempDir()
	write(t, bin, "ssh", "#!/bin/sh\n")
	os.Chmod(filepath.Join(bin, "ssh"), 0o755)
	t.Setenv("PATH", bin)
	if got := byName(Doctor(root, kubeFor(filepath.Join(root, "none"))), "ssh"); got.Result != OK {
		t.Fatalf("ssh = %+v, want ok", got)
	}
}

func TestDoctorClusterChecks(t *testing.T) {
	root := t.TempDir()
	write(t, root, "k8s/cluster.env.example", "")
	write(t, root, "k8s/cluster.env", "")

	if got := byName((&Lab{Root: root, Kube: kubeFor(filepath.Join(root, "none"))}).clusterChecks(nil), "kubeconfig"); got.Result != Fail {
		t.Fatalf("missing kubeconfig = %+v, want FAIL", got)
	}

	write(t, root, "kubeconfig", `apiVersion: v1
kind: Config
current-context: c
clusters: [{name: c, cluster: {server: "https://127.0.0.1:1"}}]
contexts: [{name: c, context: {cluster: c, user: u}}]
users: [{name: u, user: {token: t}}]
`)
	checks := (&Lab{Root: root, Kube: kubeFor(filepath.Join(root, "kubeconfig"))}).clusterChecks(nil)
	if got := byName(checks, "kubeconfig"); got.Result != OK || !strings.Contains(got.Detail, "context c") {
		t.Fatalf("kubeconfig = %+v", got)
	}
	if got := byName(checks, "api server"); got.Result != Fail {
		t.Fatalf("api server = %+v, want FAIL when nothing listens", got)
	}
}

func TestVIPCheckWarnsWhenNothingAnswers(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	_, port, _ := net.SplitHostPort(ln.Addr().String())
	old := vipPort
	vipPort = port
	t.Cleanup(func() { vipPort = old })
	if got := vipCheck("127.0.0.1"); got.Result != OK {
		t.Fatalf("listening vip = %+v, want ok", got)
	}
	ln.Close()
	if got := vipCheck("127.0.0.1"); got.Result != Warn {
		t.Fatalf("closed vip = %+v, want warn", got)
	}
}

func TestConfigChecksWarnForUnconfiguredFolders(t *testing.T) {
	l, _ := testLab(t)
	checks := l.configChecks()
	if got := byName(checks, "apps/alpha"); got.Result != OK {
		t.Fatalf("alpha = %+v", got)
	}
	if got := byName(checks, "apps/beta"); got.Result != Warn || !strings.Contains(got.Detail, "no secrets.env") {
		t.Fatalf("beta = %+v, want warn about secrets.env", got)
	}
	if CountFailed(checks) != 0 {
		t.Fatal("an unconfigured folder must warn, not fail")
	}
}
