package lab

import (
	"bufio"
	"fmt"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"
)

var (
	apiTimeout = 10 * time.Second
	vipTimeout = 3 * time.Second
	vipPort    = "6443"
)

// Doctor checks that this machine can run lab against the cluster. It fails
// only for what stops lab working and warns for the rest.
func Doctor(wd string, kube *Kube) []Check {
	root, err := FindRepo(wd)
	if err != nil {
		return []Check{failure("repo", err)}
	}
	checks := []Check{{"repo", OK, root}}
	l := &Lab{Root: root, Kube: kube}

	env, envChecks := l.envChecks()
	checks = append(checks, envChecks...)
	if _, err := exec.LookPath("ssh"); err != nil {
		checks = append(checks, Check{"ssh", Fail, "not on PATH (needed by node add)"})
	} else {
		checks = append(checks, Check{"ssh", OK, "on PATH"})
	}
	checks = append(checks, l.clusterChecks(env)...)
	return append(checks, l.configChecks()...)
}

func (l *Lab) envChecks() (*Env, []Check) {
	env, err := LoadEnv(l.Root)
	if err != nil {
		return nil, []Check{failure("cluster.env", err)}
	}
	missing, err := MissingEnvKeys(l.Root, env)
	switch {
	case err != nil:
		return env, []Check{failure("cluster.env", err)}
	case len(missing) > 0:
		return env, []Check{{"cluster.env", Fail, "no value for " + strings.Join(missing, " ")}}
	}
	return env, []Check{{"cluster.env", OK, "every key of cluster.env.example has a value"}}
}

// MissingEnvKeys returns the keys of k8s/cluster.env.example that env gives
// no value, leaving out the ones with a default.
func MissingEnvKeys(root string, env *Env) ([]string, error) {
	example, err := os.Open(filepath.Join(root, "k8s", "cluster.env.example"))
	if err != nil {
		return nil, err
	}
	defer example.Close()
	var missing []string
	sc := bufio.NewScanner(example)
	for sc.Scan() {
		m := exampleKey.FindStringSubmatch(sc.Text())
		if m == nil || env.Get(m[1]) != "" {
			continue
		}
		if _, ok := envDefaults[m[1]]; !ok {
			missing = append(missing, m[1])
		}
	}
	return missing, sc.Err()
}

func (l *Lab) clusterChecks(env *Env) []Check {
	file, kubeContext, err := l.Kube.Kubeconfig()
	if err != nil {
		return []Check{failure("kubeconfig", err)}
	}
	checks := []Check{{"kubeconfig", OK, fmt.Sprintf("%s, context %s", file, kubeContext)}}
	version, err := l.Kube.ServerVersion(apiTimeout)
	if err != nil {
		return append(checks, Check{"api server", Fail, fmt.Sprintf("no answer within %s: %v", apiTimeout, err)})
	}
	checks = append(checks, Check{"api server", OK, "answers, " + version})
	if env != nil {
		if want := env.Get("K3S_VERSION"); want != "" {
			if version == want {
				checks = append(checks, Check{"k3s version", OK, "matches K3S_VERSION"})
			} else {
				checks = append(checks, Check{"k3s version", Warn, fmt.Sprintf("server runs %s, K3S_VERSION is %s", version, want)})
			}
		}
		if vip := env.Get("CLUSTER_VIP"); vip != "" {
			checks = append(checks, vipCheck(vip))
		}
	}
	return checks
}

func vipCheck(vip string) Check {
	conn, err := net.DialTimeout("tcp", net.JoinHostPort(vip, vipPort), vipTimeout)
	if err != nil {
		return Check{"cluster vip", Warn, fmt.Sprintf("CLUSTER_VIP does not answer on %s within %s: kube-vip is not holding it", vipPort, vipTimeout)}
	}
	conn.Close()
	return Check{"cluster vip", OK, "answers on " + vipPort}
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
