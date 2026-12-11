package lab

import (
	"bytes"
	"fmt"
	"os"
	"os/exec"
	"regexp"
	"strings"

	"k8s.io/client-go/tools/clientcmd"
)

// MediaLabel marks a node that holds the media library at /data.
const MediaLabel = "lab.alamst.me/media"

var hostName = regexp.MustCompile(`^[A-Za-z0-9._:-]+$`)

func shellQuote(s string) string { return "'" + strings.ReplaceAll(s, "'", `'\''`) + "'" }

// NodeCommand builds the shell command that runs on the machine over SSH to
// install k3s there. nodeType is "server" or "agent".
func NodeCommand(nodeType string, media bool, env *Env) string {
	args := []string{nodeType}
	if nodeType == "server" {
		args = append(args, "--disable", "servicelb")
	} else {
		args = append(args, "--server", "https://"+env.Get("K3S_SERVER")+":6443")
	}
	if media {
		args = append(args, "--node-label", MediaLabel+"=true")
	}
	otherUnit, otherKind := "k3s-agent", "a worker node"
	if nodeType == "agent" {
		otherUnit, otherKind = "k3s", "the control-plane node"
	}
	check := fmt.Sprintf("if [ -f /etc/systemd/system/%s.service ]; then echo 'lab: this machine is already %s; `node add %s` is for the other machines' >&2; exit 3; fi; ",
		otherUnit, otherKind, nodeType)
	prep, post := "", ""
	if media {
		prep = "sudo mkdir -p /data && "
	}
	if nodeType == "server" {
		post = " && sudo install -m 600 -o $(id -un) /etc/rancher/k3s/k3s.yaml ~/.k3s-kubeconfig"
	}
	return fmt.Sprintf("%s%scurl -sfL https://get.k3s.io | sudo INSTALL_K3S_VERSION=%s K3S_TOKEN=%s sh -s - %s%s",
		check, prep, shellQuote(env.Get("K3S_VERSION")), shellQuote(env.Get("K3S_TOKEN")), strings.Join(args, " "), post)
}

func checkTarget(target string) error {
	if target == "" || strings.HasPrefix(target, "-") {
		return fmt.Errorf("ssh target %q must not be empty or start with -", target)
	}
	return nil
}

// checkNodeInput refuses an ssh target that ssh would read as an option and a
// K3S_SERVER that is not a plain host name or address.
func checkNodeInput(target string, env *Env) error {
	if err := checkTarget(target); err != nil {
		return err
	}
	if server := env.Get("K3S_SERVER"); !hostName.MatchString(server) || strings.HasPrefix(server, "-") {
		return fmt.Errorf("K3S_SERVER %q is not a host name or address", server)
	}
	return nil
}

// AddNode installs k3s on the machine at target over SSH.
func (l *Lab) AddNode(nodeType string, media bool, target string) error {
	env, err := LoadEnv(l.Root)
	if err != nil {
		return err
	}
	if err := env.Need("K3S_VERSION", "K3S_SERVER", "K3S_TOKEN"); err != nil {
		return err
	}
	if err := checkNodeInput(target, env); err != nil {
		return err
	}
	install := exec.Command("ssh", "-t", "--", target, NodeCommand(nodeType, media, env))
	install.Stdin, install.Stdout, install.Stderr = os.Stdin, l.Out, l.Err
	if err := install.Run(); err != nil {
		return err
	}

	if nodeType == "server" {
		if st, err := os.Stat(l.k8s("kubeconfig")); err != nil || st.Size() == 0 {
			if err := l.fetchKubeconfig(target, env.Get("K3S_SERVER")); err != nil {
				return err
			}
			fmt.Fprintf(l.Out, "Saved k8s/kubeconfig. Use it with: export KUBECONFIG=%s\n", l.k8s("kubeconfig"))
		}
	}

	if media {
		out, err := exec.Command("ssh", "--", target, "hostname").Output()
		if err != nil {
			return err
		}
		node := strings.TrimSpace(string(out))
		found, err := l.Kube.NodeExists(node)
		if err != nil {
			fmt.Fprintf(l.Err, "could not look up node %s: %v\n", node, err)
		}
		if found {
			if err := l.Kube.LabelNode(node, MediaLabel, "true"); err != nil {
				return err
			}
			fmt.Fprintf(l.Out, "node/%s labeled\n", node)
		}
	}
	return nil
}

// fetchKubeconfig copies the admin kubeconfig from the server into
// k8s/kubeconfig (mode 0600) after checking that it points at the server.
func (l *Lab) fetchKubeconfig(target, server string) error {
	var buf bytes.Buffer
	cat := exec.Command("ssh", "--", target, "cat ~/.k3s-kubeconfig")
	cat.Stdout, cat.Stderr = &buf, l.Err
	if err := cat.Run(); err != nil {
		return err
	}
	want := "https://" + server + ":6443"
	data := bytes.ReplaceAll(buf.Bytes(), []byte("https://127.0.0.1:6443"), []byte(want))
	mismatch := fmt.Errorf("downloaded kubeconfig has no matching cluster")
	cfg, err := clientcmd.Load(data)
	if err != nil {
		return mismatch
	}
	ctx := cfg.Contexts[cfg.CurrentContext]
	if ctx == nil || cfg.Clusters[ctx.Cluster] == nil || cfg.Clusters[ctx.Cluster].Server != want {
		return mismatch
	}
	tmp, err := os.CreateTemp(l.k8s(""), ".kubeconfig.*")
	if err != nil {
		return err
	}
	defer os.Remove(tmp.Name())
	if _, err := tmp.Write(data); err != nil {
		tmp.Close()
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}
	return os.Rename(tmp.Name(), l.k8s("kubeconfig"))
}
