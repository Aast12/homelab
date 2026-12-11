package lab

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestFindRepoWalksUp(t *testing.T) {
	root := t.TempDir()
	write(t, root, "k8s/cluster.env.example", "")
	deep := filepath.Join(root, "a", "b")
	if err := os.MkdirAll(deep, 0o755); err != nil {
		t.Fatal(err)
	}
	t.Setenv("LAB_REPO", "")
	got, err := FindRepo(deep)
	if err != nil || got != root {
		t.Fatalf("got %q, %v", got, err)
	}
}

func TestFindRepoFallsBackToEnv(t *testing.T) {
	repo, elsewhere := t.TempDir(), t.TempDir()
	write(t, repo, "k8s/cluster.env.example", "")
	t.Setenv("LAB_REPO", repo)
	got, err := FindRepo(elsewhere)
	if err != nil || got != repo {
		t.Fatalf("got %q, %v", got, err)
	}
}

func TestFindRepoPrefersTheFolderYouAreIn(t *testing.T) {
	here, other := t.TempDir(), t.TempDir()
	write(t, here, "k8s/cluster.env.example", "")
	write(t, other, "k8s/cluster.env.example", "")
	t.Setenv("LAB_REPO", other)
	if got, _ := FindRepo(here); got != here {
		t.Fatalf("got %q", got)
	}
}

func TestFindRepoErrorsNameBothWays(t *testing.T) {
	t.Setenv("LAB_REPO", "")
	_, err := FindRepo(t.TempDir())
	if err == nil || !strings.Contains(err.Error(), "k8s/cluster.env.example") || !strings.Contains(err.Error(), "LAB_REPO") {
		t.Fatalf("got %v", err)
	}
	t.Setenv("LAB_REPO", t.TempDir())
	if _, err := FindRepo(t.TempDir()); err == nil || !strings.Contains(err.Error(), "LAB_REPO=") {
		t.Fatalf("got %v", err)
	}
}
