package lab

import (
	"bytes"
	"maps"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

const fakeClusterEnv = "K3S_VERSION=v1.0.0+k3s1\nK3S_SERVER=k3s.example.test\nK3S_TOKEN=fake-token-do-not-use\nCLUSTER_VIP=vip.example.test\nINFISICAL_PROJECT_SLUG=proj\nINFISICAL_ENV=staging\nEXTRA_NAME=extra\n"

func needTools(t *testing.T) {
	t.Helper()
	for _, tool := range []string{"kubectl", "envsubst"} {
		if _, err := exec.LookPath(tool); err != nil {
			skipUnlessCI(t, tool+" not installed")
		}
	}
}

func skipUnlessCI(t *testing.T, why string) {
	t.Helper()
	if os.Getenv("CI") != "" {
		t.Fatal(why)
	}
	t.Skip(why)
}

func envsubstCmd(t *testing.T, e *Env, vars map[string]string, stdin []byte) []byte {
	t.Helper()
	var list []string
	for _, k := range slices.Sorted(maps.Keys(vars)) {
		list = append(list, "$"+k)
	}
	cmd := exec.Command("envsubst", strings.Join(list, " "))
	cmd.Env = os.Environ()
	for k, v := range vars {
		cmd.Env = append(cmd.Env, k+"="+v)
	}
	cmd.Stdin = bytes.NewReader(stdin)
	out, err := cmd.Output()
	if err != nil {
		t.Fatal(err)
	}
	return out
}

func TestSubstituteMatchesEnvsubst(t *testing.T) {
	needTools(t)
	e := mustParse(t, fakeClusterEnv)
	vars := e.SubstVars()
	inputs := []string{
		"a: $CLUSTER_VIP\nb: ${CLUSTER_VIP}\nc: $K3S_TOKEN ${K3S_TOKEN}\n",
		"$$CLUSTER_VIP $$ $ ${ ${CLUSTER_VIP $UNKNOWN ${UNKNOWN} ${CLUSTER_VIP:-x} $1 $-",
		`pg_isready -U "$POSTGRES_USER" -d "${POSTGRES_DB}" $INFISICAL_ENV$INFISICAL_ENV`,
		"$EXTRA_NAME_MORE $EXTRA_NAME-more ${EXTRA_NAME}more é$EXTRA_NAME",
		"trailing $",
		"$K3S_VERSION",
	}
	for _, in := range inputs {
		want := envsubstCmd(t, e, vars, []byte(in))
		if got := Substitute([]byte(in), vars); !bytes.Equal(got, want) {
			t.Errorf("input %q\n got  %q\n want %q", in, got, want)
		}
	}
}

func TestRenderMatchesKubectlKustomizeThroughEnvsubst(t *testing.T) {
	needTools(t)
	wd, _ := os.Getwd()
	root, err := FindRepo(wd)
	if err != nil {
		skipUnlessCI(t, err.Error())
	}
	e := mustParse(t, fakeClusterEnv)
	vars := e.SubstVars()
	tmp := t.TempDir()
	for _, sub := range []string{"k8s", "windmill"} {
		if err := os.CopyFS(filepath.Join(tmp, sub), os.DirFS(filepath.Join(root, sub))); err != nil {
			t.Fatal(err)
		}
	}
	examples, _ := filepath.Glob(filepath.Join(tmp, "k8s", "*", "*", "secrets.env.example"))
	for _, ex := range examples {
		data, _ := os.ReadFile(ex)
		var filled []string
		for _, line := range strings.Split(string(data), "\n") {
			if m := exampleKey.FindStringSubmatch(line); m != nil {
				filled = append(filled, m[1]+"=fake-"+m[1])
			}
		}
		if err := os.WriteFile(filepath.Join(filepath.Dir(ex), "secrets.env"), []byte(strings.Join(filled, "\n")+"\n"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	l := &Lab{Root: tmp}
	apps, err := l.ListApps()
	if err != nil {
		t.Fatal(err)
	}
	dirs := append([]string{}, baseDirs...)
	for _, a := range apps {
		dirs = append(dirs, "apps/"+a)
	}
	for _, d := range dirs {
		t.Run(d, func(t *testing.T) {
			dir := l.k8s(d)
			kustomized, err := exec.Command("kubectl", "kustomize", dir).Output()
			if err != nil {
				t.Fatal(err)
			}
			want := envsubstCmd(t, e, vars, kustomized)
			got, err := Render(dir, vars)
			if err != nil {
				t.Fatal(err)
			}
			if !bytes.Equal(got, want) {
				t.Fatalf("render of %s differs from kubectl kustomize | envsubst (%d vs %d bytes)", d, len(got), len(want))
			}
		})
	}
}
