package main

import (
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func TestMain(m *testing.M) {
	if os.Getenv("LAB_TEST_RUN_MAIN") == "1" {
		main()
		os.Exit(0)
	}
	os.Exit(m.Run())
}

func runLab(t *testing.T, dir string, env []string, args ...string) (int, string) {
	t.Helper()
	cmd := exec.Command(os.Args[0], args...)
	cmd.Dir = dir
	cmd.Env = append(os.Environ(), append([]string{"LAB_TEST_RUN_MAIN=1", "LAB_REPO="}, env...)...)
	out, err := cmd.CombinedOutput()
	var exit *exec.ExitError
	if errors.As(err, &exit) {
		return exit.ExitCode(), string(out)
	}
	if err != nil {
		t.Fatal(err)
	}
	return 0, string(out)
}

func repoWithSSH(t *testing.T, sshScript string) (dir string, env []string) {
	t.Helper()
	dir = t.TempDir()
	for name, content := range map[string]string{
		"k8s/cluster.env.example": "",
		"k8s/cluster.env":         "K3S_VERSION=v1\nK3S_SERVER=server.example\nK3S_TOKEN=t\n",
	} {
		if err := os.MkdirAll(filepath.Dir(filepath.Join(dir, name)), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(dir, name), []byte(content), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	bin := t.TempDir()
	if err := os.WriteFile(filepath.Join(bin, "ssh"), []byte("#!/bin/sh\n"+sshScript), 0o755); err != nil {
		t.Fatal(err)
	}
	return dir, []string{"PATH=" + bin + string(os.PathListSeparator) + os.Getenv("PATH")}
}

func TestExitCodes(t *testing.T) {
	notARepo := t.TempDir()
	repo, env := repoWithSSH(t, "exit 7\n")
	noLogin, noLoginEnv := repoWithSSH(t, "echo 'box: Permission denied (publickey).' >&2\nexit 255\n")
	cases := []struct {
		name string
		dir  string
		env  []string
		args []string
		want int
		out  string
	}{
		{"help", notARepo, nil, []string{"--help"}, 0, "Usage:"},
		{"group without a subcommand", notARepo, nil, []string{"node"}, 0, "Available Commands:"},
		{"unknown command", notARepo, nil, []string{"bogus"}, 2, `unknown command "bogus" for "lab"`},
		{"unknown subcommand", notARepo, nil, []string{"node", "bogus"}, 2, `unknown command "bogus"`},
		{"unknown flag", notARepo, nil, []string{"apply", "--nope"}, 2, "unknown flag: --nope"},
		{"missing argument", notARepo, nil, []string{"node", "add"}, 2, "accepts 2 arg(s), received 0"},
		{"bad node type", notARepo, nil, []string{"node", "add", "middle", "host"}, 2, "node type must be server or agent"},
		{"outside the repository", notARepo, nil, []string{"apply"}, 1, "not inside the homelab repository"},
		{"unknown database", repo, env, []string{"db", "rotate", "nope"}, 1, `no database for "nope"`},
		{"doctor outside the repository", notARepo, nil, []string{"doctor"}, 1, "FAIL  repo"},
		{"doctor with an unreachable cluster", repo, append([]string{"KUBECONFIG=" + filepath.Join(repo, "none")}, env...), []string{"doctor"}, 1, "FAIL  kubeconfig"},
		{"status outside the repository", notARepo, nil, []string{"status"}, 1, "not inside the homelab repository"},
		{"node check reports a refused login", noLogin, noLoginEnv, []string{"node", "check", "me@box"}, 1, "FAIL  ssh"},
		{"core check reports a refused login", noLogin, noLoginEnv, []string{"core", "check", "me@box"}, 1, "FAIL  ssh"},
		{"core check refuses an option as target", repo, env, []string{"core", "check", "-oProxyCommand=x"}, 2, "unknown shorthand flag"},
		{"core check refuses an empty repo", repo, env, []string{"core", "check", "me@box", "--repo", ""}, 1, "--repo must be a path"},
		{"core setup refuses a target starting with a dash", repo, env, []string{"core", "setup", "--", "-oProxyCommand=x"}, 1, "must not be empty or start with -"},
		{"core setup passes the exit status through", repo, env, []string{"core", "setup", "me@box"}, 7, "lab core check me@box"},
		{"core without a subcommand", notARepo, nil, []string{"core"}, 0, "Available Commands:"},
		{"ssh exit status passes through", repo, env, []string{"node", "add", "agent", "host"}, 7, ""},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			code, out := runLab(t, c.dir, c.env, c.args...)
			if code != c.want {
				t.Fatalf("exit %d, want %d:\n%s", code, c.want, out)
			}
			if !strings.Contains(out, c.out) {
				t.Fatalf("output lacks %q:\n%s", c.out, out)
			}
		})
	}
}
