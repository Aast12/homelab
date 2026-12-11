package lab

import (
	"fmt"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"
)

const (
	vipTimeout = 3 * time.Second
	vipPort    = "6443"
)

// Doctor checks that this machine is ready to run lab.
func Doctor(wd string, kube *Kube) []Check {
	root, err := FindRepo(wd)
	if err != nil {
		return []Check{failure("repo", err)}
	}
	checks := []Check{{"repo", OK, root}}
	if exe, err := os.Executable(); err == nil {
		checks = append(checks, pathCheck(exe, exec.LookPath))
	}
	l := &Lab{Root: root, Kube: kube}

	env, envChecks := l.envChecks()
	checks = append(checks, envChecks...)
	if _, err := exec.LookPath("ssh"); err != nil {
		checks = append(checks, Check{"ssh", Warn, "not on PATH: lab node add needs it"})
	} else {
		checks = append(checks, Check{"ssh", OK, "on PATH"})
	}
	checks = append(checks, l.clusterChecks(env)...)
	if vip := env.Get("CLUSTER_VIP"); vip != "" {
		checks = append(checks, vipCheck(vip, vipPort))
	}
	return append(checks, l.configChecks()...)
}

func (l *Lab) envChecks() (*Env, []Check) {
	env, err := LoadEnv(l.Root)
	if err != nil {
		return nil, []Check{failure("cluster.env", err)}
	}
	missing, err := missingEnvKeys(l.Root, env)
	if err != nil {
		return env, []Check{failure("cluster.env", err)}
	}
	var required, nodeAdd []string
	for _, k := range missing {
		if k == "K3S_SERVER" || k == "K3S_TOKEN" {
			nodeAdd = append(nodeAdd, k)
		} else {
			required = append(required, k)
		}
	}
	switch {
	case len(required) > 0:
		return env, []Check{{"cluster.env", Fail, "no value for " + strings.Join(required, " ")}}
	case len(nodeAdd) > 0:
		return env, []Check{{"cluster.env", Warn, "no value for " + strings.Join(nodeAdd, " ") + ": lab node add needs it"}}
	}
	return env, []Check{{"cluster.env", OK, "every key of cluster.env.example has a value"}}
}

// missingEnvKeys returns the keys of k8s/cluster.env.example that env gives
// no value, leaving out the ones with a default.
func missingEnvKeys(root string, env *Env) ([]string, error) {
	example, err := os.Open(filepath.Join(root, "k8s", "cluster.env.example"))
	if err != nil {
		return nil, err
	}
	defer example.Close()
	keys, err := exampleKeys(example)
	var missing []string
	for _, k := range keys {
		if _, ok := envDefaults[k]; !ok && env.Get(k) == "" {
			missing = append(missing, k)
		}
	}
	return missing, err
}

func (l *Lab) clusterChecks(env *Env) []Check {
	files, kubeContext, err := l.Kube.Kubeconfig()
	if err != nil {
		return []Check{failure("kubeconfig", err)}
	}
	checks := []Check{{"kubeconfig", OK, fmt.Sprintf("%s, context %s", files, kubeContext)}}
	version, err := l.Kube.ServerVersion()
	if err != nil {
		return append(checks, failure("api server", err))
	}
	checks = append(checks, Check{"api server", OK, "answers, " + version})
	if want := env.Get("K3S_VERSION"); want != "" {
		if version == want {
			checks = append(checks, Check{"k3s version", OK, "matches K3S_VERSION"})
		} else {
			checks = append(checks, Check{"k3s version", Warn, fmt.Sprintf("server runs %s, K3S_VERSION is %s", version, want)})
		}
	}
	return checks
}

func vipCheck(vip, port string) Check {
	conn, err := net.DialTimeout("tcp", net.JoinHostPort(vip, port), vipTimeout)
	if err != nil {
		return Check{"cluster vip", Warn, fmt.Sprintf("CLUSTER_VIP does not answer on %s from this machine within %s", port, vipTimeout)}
	}
	conn.Close()
	return Check{"cluster vip", OK, "answers on " + port}
}

// configChecks reports, for each folder apply would touch, whether it is
// configured.
func (l *Lab) configChecks() []Check {
	dirs := append([]string{}, baseDirs...)
	apps, err := l.ListApps()
	if err != nil {
		return []Check{{"k8s/apps", Warn, err.Error()}}
	}
	for _, a := range apps {
		dirs = append(dirs, "apps/"+a)
	}
	var checks []Check
	for _, d := range dirs {
		if why := MissingConfig(l.Root, d); why != "" {
			checks = append(checks, Check{d, Warn, "skipped by apply: " + why})
		} else {
			checks = append(checks, Check{d, OK, "configured"})
		}
	}
	return checks
}

// installHint installs lab into ~/.local/bin, which is usually on PATH.
const installHint = "install it with `GOBIN=\"$HOME/.local/bin\" go install ./cmd/lab` from the repository, or add its folder to PATH"

// pathCheck warns when typing lab would not run the binary at exe.
func pathCheck(exe string, lookPath func(string) (string, error)) Check {
	found, err := lookPath("lab")
	if err != nil {
		return Check{"lab on PATH", Warn, "no lab on PATH (this one is " + exe + "): " + installHint}
	}
	if sameFile(found, exe) {
		return Check{"lab on PATH", OK, found}
	}
	return Check{"lab on PATH", Warn, "typing lab runs " + found + ", not this one (" + exe + "): reinstall or reorder PATH"}
}

func sameFile(a, b string) bool {
	ai, errA := os.Stat(a)
	bi, errB := os.Stat(b)
	return errA == nil && errB == nil && os.SameFile(ai, bi)
}
