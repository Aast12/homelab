package lab

import (
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"time"
)

var (
	awaitTimeout = 2 * time.Minute
	awaitPoll    = 5 * time.Second
)

var baseDirs = []string{"namespaces", "infra/kube-vip", "infra/media-library", "infra/cert-manager", "infra/infisical-operator", "infra/dashboard-reader"}

// Lab is one run of the CLI against a repository and a cluster.
type Lab struct {
	Root string
	Kube *Kube
	Out  io.Writer
	Err  io.Writer
}

func (l *Lab) k8s(parts ...string) string {
	return filepath.Join(append([]string{l.Root, "k8s"}, parts...)...)
}

// randomHex returns n random bytes as hex.
func randomHex(n int) string {
	b := make([]byte, n)
	if _, err := rand.Read(b); err != nil {
		panic(err)
	}
	return hex.EncodeToString(b)
}

// ListApps returns the folders under k8s/apps whose names do not start with a
// dot.
func (l *Lab) ListApps() ([]string, error) {
	entries, err := os.ReadDir(l.k8s("apps"))
	if err != nil {
		return nil, err
	}
	var apps []string
	for _, e := range entries {
		if strings.HasPrefix(e.Name(), ".") {
			continue
		}
		if st, err := os.Stat(l.k8s("apps", e.Name())); err == nil && st.IsDir() {
			apps = append(apps, e.Name())
		}
	}
	return apps, nil
}

// ValidateApp accepts only the name of a listed app.
func (l *Lab) ValidateApp(name string) error {
	apps, err := l.ListApps()
	if err != nil {
		return err
	}
	if !slices.Contains(apps, name) {
		return fmt.Errorf("no app folder k8s/apps/%s", name)
	}
	return nil
}

// Apply applies the namespaces, the infrastructure and the apps (all of them
// when apps is empty). Folders that are not configured are skipped, or refuse
// the whole run when strict.
func (l *Lab) Apply(strict bool, apps []string) error {
	for _, a := range apps {
		if err := l.ValidateApp(a); err != nil {
			return err
		}
	}
	env, err := LoadEnv(l.Root)
	if err != nil {
		return err
	}
	if err := env.Need("CLUSTER_VIP"); err != nil {
		return err
	}
	vars := env.SubstVars()
	if len(apps) == 0 {
		if apps, err = l.ListApps(); err != nil {
			return err
		}
	}
	dirs := append([]string{}, baseDirs...)
	for _, a := range apps {
		dirs = append(dirs, "apps/"+a)
	}

	var todo, skipped []string
	for _, d := range dirs {
		if why := MissingConfig(l.Root, d); why != "" {
			skipped = append(skipped, fmt.Sprintf("%s (%s)", d, why))
		} else {
			todo = append(todo, d)
		}
	}
	if strict && len(skipped) > 0 {
		fmt.Fprintln(l.Err, "not configured:")
		for _, s := range skipped {
			fmt.Fprintln(l.Err, "  "+s)
		}
		return fmt.Errorf("nothing applied (--strict)")
	}

	for _, d := range todo {
		fmt.Fprintln(l.Out, "applying "+d)
		if fileExists(l.k8s(d, "infisical-secret.yaml")) {
			if why := l.awaitSyncedSecrets(l.k8s(d), vars); why != "" {
				if strict {
					return fmt.Errorf("%s: %s", d, why)
				}
				fmt.Fprintln(l.Out, "  skipped: "+why)
				skipped = append(skipped, fmt.Sprintf("%s (%s)", d, why))
				continue
			}
		}
		if app, ok := strings.CutPrefix(d, "apps/"); ok {
			if err := l.ensureDBPassword(app); err != nil {
				return err
			}
		}
		if d == "apps/windmill" {
			if err := l.generateSecret("windmill", "windmill-superadmin", "SUPERADMIN_SECRET"); err != nil {
				return err
			}
		}
		if err := l.applyDir(l.k8s(d), vars); err != nil {
			return err
		}
	}
	if len(skipped) > 0 {
		fmt.Fprintln(l.Out, "skipped, not configured:")
		for _, s := range skipped {
			fmt.Fprintln(l.Out, "  "+s)
		}
	}
	return nil
}

// applyDir deletes the objects labelled run-on-apply, then applies the folder.
func (l *Lab) applyDir(dir string, vars map[string]string) error {
	manifest, err := Render(dir, vars)
	if err != nil {
		return err
	}
	if err := l.Kube.DeleteRunOnApply(manifest); err != nil {
		fmt.Fprintf(l.Err, "  could not delete the run-on-apply objects of %s: %v\n", dir, err)
	}
	return l.Kube.Apply(manifest, l.Out, l.Err)
}

// awaitSyncedSecrets applies the folder's infisical-secret.yaml alone and
// waits up to two minutes for the Secrets it targets to hold every key listed
// in its lab.alamst.me/required-keys annotation. It returns "" when they do,
// else why not.
func (l *Lab) awaitSyncedSecrets(dir string, vars map[string]string) string {
	raw, err := os.ReadFile(filepath.Join(dir, "infisical-secret.yaml"))
	if err != nil {
		return err.Error()
	}
	manifest := Substitute(raw, vars)
	if err := l.Kube.Apply(manifest, io.Discard, io.Discard); err != nil {
		return "its infisical-secret.yaml did not apply"
	}
	deadline := time.Now().Add(awaitTimeout)
	for {
		missing, fatal := l.missingSynced(manifest)
		if fatal != "" {
			return fatal
		}
		if len(missing) == 0 {
			return ""
		}
		if !time.Now().Before(deadline) {
			return "Infisical has not provided " + strings.Join(missing, " ")
		}
		time.Sleep(awaitPoll)
	}
}

const noTargets = "the Secrets its infisical-secret.yaml targets"

func (l *Lab) missingSynced(manifest []byte) (missing []string, fatal string) {
	rows, err := l.Kube.LiveSyncTargets(manifest)
	if err != nil {
		return []string{fmt.Sprintf("%s (%v)", noTargets, err)}, ""
	}
	if len(rows) == 0 {
		return []string{noTargets}, ""
	}
	for _, r := range rows {
		if len(r.Targets) == 0 {
			missing = append(missing, noTargets)
			continue
		}
		if len(r.Keys) == 0 {
			return nil, "its infisical-secret.yaml lists no required-keys"
		}
		for _, t := range r.Targets {
			ns, name, _ := strings.Cut(t, "/")
			for _, key := range r.Keys {
				_, err := l.Kube.SecretValue(ns, name, key)
				if errors.Is(err, errNotThere) {
					missing = append(missing, name+"/"+key)
				} else if err != nil {
					return nil, fmt.Sprintf("cannot read secret %s/%s: %v", ns, name, err)
				}
			}
		}
	}
	return missing, ""
}

// generateSecret creates the Secret with a random value unless it exists.
func (l *Lab) generateSecret(ns, name, key string) error {
	if ok, err := l.Kube.SecretExists(ns, name); err != nil {
		return err
	} else if ok {
		return nil
	}
	if err := l.Kube.CreateSecret(ns, name, map[string]string{key: randomHex(32)}); err != nil {
		return err
	}
	fmt.Fprintf(l.Out, "secret/%s created\n", name)
	return nil
}
