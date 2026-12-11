package lab

import (
	"bufio"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"
)

var exampleKey = regexp.MustCompile(`^([A-Za-z0-9_]+)=`)

// MissingConfig says why a folder (relative to the repository root, like
// "apps/sure") is not configured, or returns "" when it is. A folder is
// configured when it needs no secrets.env, or every uncommented key of its
// secrets.env.example has a value in secrets.env. One that syncs secrets from
// Infisical also needs the operator's identity.
func MissingConfig(root, rel string) string {
	k8s := filepath.Join(root, "k8s")
	dir := filepath.Join(k8s, rel)
	if fileExists(filepath.Join(dir, "infisical-secret.yaml")) {
		if why := MissingConfig(root, "infra/infisical-operator"); why != "" {
			return "infra/infisical-operator: " + why
		}
	}
	example, err := os.Open(filepath.Join(dir, "secrets.env.example"))
	if err != nil {
		return ""
	}
	defer example.Close()
	actual, err := os.ReadFile(filepath.Join(dir, "secrets.env"))
	if err != nil {
		return "no secrets.env"
	}
	set := map[string]bool{}
	for _, line := range strings.Split(string(actual), "\n") {
		if k, v, ok := strings.Cut(line, "="); ok && v != "" {
			set[k] = true
		}
	}
	var missing []string
	sc := bufio.NewScanner(example)
	for sc.Scan() {
		if m := exampleKey.FindStringSubmatch(sc.Text()); m != nil && !set[m[1]] {
			missing = append(missing, m[1])
		}
	}
	if len(missing) == 0 {
		return ""
	}
	return fmt.Sprintf("empty in secrets.env: %s", strings.Join(missing, " "))
}

func fileExists(p string) bool {
	st, err := os.Stat(p)
	return err == nil && st.Mode().IsRegular()
}
