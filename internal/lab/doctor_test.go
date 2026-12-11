package lab

import (
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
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
	got, err := missingEnvKeys(root, env)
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
		{"empty node add key", "K3S_VERSION=v\nCLUSTER_VIP=v\nK3S_SERVER=s\nK3S_TOKEN=\n", Warn, "lab node add needs it"},
		{"empty vip", "K3S_VERSION=v\nCLUSTER_VIP=\nK3S_SERVER=s\nK3S_TOKEN=t\n", Fail, "CLUSTER_VIP"},
		{"empty k3s version", "K3S_VERSION=\nCLUSTER_VIP=v\nK3S_SERVER=s\nK3S_TOKEN=t\n", Fail, "K3S_VERSION"},
		{"complete", "K3S_VERSION=v\nCLUSTER_VIP=v\nK3S_SERVER=s\nK3S_TOKEN=secret-value\n", OK, ""},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			root := t.TempDir()
			write(t, root, "k8s/cluster.env.example", "K3S_VERSION=\nCLUSTER_VIP=\nK3S_SERVER=\nK3S_TOKEN=\n")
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

func TestDoctorWarnsWithoutSSH(t *testing.T) {
	root := t.TempDir()
	write(t, root, "k8s/cluster.env.example", "")
	t.Setenv("PATH", t.TempDir())
	if got := byName(Doctor(root, kubeFor(filepath.Join(root, "none"))), "ssh"); got.Result != Warn || !strings.Contains(got.Detail, "lab node add needs it") {
		t.Fatalf("ssh = %+v, want warn without ssh on PATH", got)
	}
}

func TestDoctorChecksTheVIPWhetherOrNotTheAPIAnswers(t *testing.T) {
	root := t.TempDir()
	write(t, root, "k8s/cluster.env.example", "CLUSTER_VIP=\n")
	kube := kubeFor(filepath.Join(root, "none"))
	if _, ok := lookup(Doctor(root, kube), "cluster vip"); ok {
		t.Fatal("a vip check ran without CLUSTER_VIP")
	}
	write(t, root, "k8s/cluster.env", "CLUSTER_VIP=127.0.0.1\n")
	if got := byName(Doctor(root, kube), "api server"); got.Result == OK {
		t.Fatal("the API must not answer in this test")
	}
	if _, ok := lookup(Doctor(root, kube), "cluster vip"); !ok {
		t.Fatal("no vip check when kubeconfig is unusable")
	}
}

func lookup(checks []Check, name string) (Check, bool) {
	for _, c := range checks {
		if c.Name == name {
			return c, true
		}
	}
	return Check{}, false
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

func TestVIPCheck(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	_, port, _ := net.SplitHostPort(ln.Addr().String())
	if got := vipCheck("127.0.0.1", port); got.Result != OK {
		t.Fatalf("listening vip = %+v, want ok", got)
	}
	ln.Close()
	want := "CLUSTER_VIP does not answer on " + port + " from this machine within 3s"
	if got := vipCheck("127.0.0.1", port); got.Result != Warn || got.Detail != want {
		t.Fatalf("closed vip = %+v, want warn %q", got, want)
	}
}

func TestDoctorWarnsOnVersionMismatch(t *testing.T) {
	api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprint(w, `{"major":"1","minor":"37","gitVersion":"v1.37.2+k3s1"}`)
	}))
	defer api.Close()
	root := t.TempDir()
	write(t, root, "kubeconfig", fmt.Sprintf(`apiVersion: v1
kind: Config
current-context: c
clusters: [{name: c, cluster: {server: %q}}]
contexts: [{name: c, context: {cluster: c, user: u}}]
users: [{name: u, user: {token: t}}]
`, api.URL))
	l := &Lab{Root: root, Kube: kubeFor(filepath.Join(root, "kubeconfig"))}
	got := byName(l.clusterChecks(mustParse(t, "K3S_VERSION=v1.0.0\n")), "k3s version")
	if got.Result != Warn || !strings.Contains(got.Detail, "server runs v1.37.2+k3s1, K3S_VERSION is v1.0.0") {
		t.Fatalf("k3s version = %+v, want warn", got)
	}
	if got := byName(l.clusterChecks(mustParse(t, "K3S_VERSION=v1.37.2+k3s1\n")), "k3s version"); got.Result != OK {
		t.Fatalf("k3s version = %+v, want ok", got)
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

func TestPathCheck(t *testing.T) {
	dir := t.TempDir()
	exe := filepath.Join(dir, "lab")
	other := filepath.Join(dir, "other-lab")
	for _, p := range []string{exe, other} {
		if err := os.WriteFile(p, nil, 0o755); err != nil {
			t.Fatal(err)
		}
	}
	link := filepath.Join(dir, "link-lab")
	if err := os.Symlink(exe, link); err != nil {
		t.Fatal(err)
	}
	cases := []struct {
		name   string
		found  string
		err    error
		result Result
		detail string
	}{
		{"not on PATH", "", fmt.Errorf("not found"), Warn, "GOBIN="},
		{"this binary", exe, nil, OK, exe},
		{"a link to this binary", link, nil, OK, link},
		{"another binary", other, nil, Warn, "typing lab runs " + other},
	}
	for _, c := range cases {
		got := pathCheck(exe, func(string) (string, error) { return c.found, c.err })
		if got.Result != c.result || !strings.Contains(got.Detail, c.detail) {
			t.Errorf("%s: %+v", c.name, got)
		}
	}
}
