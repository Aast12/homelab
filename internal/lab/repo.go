package lab

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
)

const marker = "k8s/cluster.env.example"

// FindRepo returns the repository root: the nearest folder above start that
// holds k8s/cluster.env.example, else the folder named by LAB_REPO.
func FindRepo(start string) (string, error) {
	for dir := start; ; {
		if isRepo(dir) {
			return dir, nil
		}
		parent := filepath.Dir(dir)
		if parent == dir {
			break
		}
		dir = parent
	}
	if env := os.Getenv("LAB_REPO"); env != "" {
		if isRepo(env) {
			return filepath.Abs(env)
		}
		return "", fmt.Errorf("LAB_REPO=%s has no %s", env, marker)
	}
	return "", errors.New("not inside the homelab repository (no " + marker + " in this folder or any above it) and LAB_REPO is not set")
}

func isRepo(dir string) bool {
	st, err := os.Stat(filepath.Join(dir, marker))
	return err == nil && st.Mode().IsRegular()
}
