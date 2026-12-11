package lab

import (
	"os"
	"path/filepath"
	"testing"
)

func write(t *testing.T, root, rel, content string) {
	t.Helper()
	p := filepath.Join(root, rel)
	if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(p, []byte(content), 0o644); err != nil {
		t.Fatal(err)
	}
}

func TestMissingConfig(t *testing.T) {
	example := "# NOT_A_KEY=ignored\nFIRST=\nSECOND=\n#THIRD=\n"
	cases := []struct {
		name    string
		secrets *string
		want    string
	}{
		{"no secrets.env", nil, "no secrets.env"},
		{"all set", ptr("FIRST=a\nSECOND=b\n"), ""},
		{"empty key", ptr("FIRST=a\nSECOND=\n"), "empty in secrets.env: SECOND"},
		{"absent key", ptr("FIRST=a\n"), "empty in secrets.env: SECOND"},
		{"both missing, in example order", ptr(""), "empty in secrets.env: FIRST SECOND"},
		{"whitespace-only counts as set", ptr("FIRST=a\nSECOND= \n"), ""},
		{"commented keys in example are ignored", ptr("FIRST=a\nSECOND=b\n"), ""},
		{"commented line in secrets.env does not count", ptr("FIRST=a\n#SECOND=b\n"), "empty in secrets.env: SECOND"},
		{"prefix of another key does not count", ptr("FIRST=a\nSECOND_X=b\n"), "empty in secrets.env: SECOND"},
		{"crlf values count", ptr("FIRST=a\r\nSECOND=b\r\n"), ""},
		{"value containing equals", ptr("FIRST=a=b\nSECOND=c\n"), ""},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			root := t.TempDir()
			write(t, root, "k8s/apps/x/secrets.env.example", example)
			if c.secrets != nil {
				write(t, root, "k8s/apps/x/secrets.env", *c.secrets)
			}
			if got := MissingConfig(root, "apps/x"); got != c.want {
				t.Fatalf("got %q, want %q", got, c.want)
			}
		})
	}
}

func ptr(s string) *string { return &s }

func TestMissingConfigNeedsNoSecretsWithoutExample(t *testing.T) {
	root := t.TempDir()
	write(t, root, "k8s/apps/x/kustomization.yaml", "")
	if got := MissingConfig(root, "apps/x"); got != "" {
		t.Fatalf("got %q", got)
	}
}

func TestMissingConfigInfisicalDependency(t *testing.T) {
	root := t.TempDir()
	write(t, root, "k8s/infra/infisical-operator/secrets.env.example", "CLIENT_ID=\n")
	write(t, root, "k8s/apps/y/infisical-secret.yaml", "")

	if got, want := MissingConfig(root, "apps/y"), "infra/infisical-operator: no secrets.env"; got != want {
		t.Fatalf("got %q, want %q", got, want)
	}
	write(t, root, "k8s/infra/infisical-operator/secrets.env", "CLIENT_ID=\n")
	if got, want := MissingConfig(root, "apps/y"), "infra/infisical-operator: empty in secrets.env: CLIENT_ID"; got != want {
		t.Fatalf("got %q, want %q", got, want)
	}
	write(t, root, "k8s/infra/infisical-operator/secrets.env", "CLIENT_ID=abc\n")
	if got := MissingConfig(root, "apps/y"); got != "" {
		t.Fatalf("got %q", got)
	}
}

func TestMissingConfigInfisicalDependencyComesFirst(t *testing.T) {
	root := t.TempDir()
	write(t, root, "k8s/infra/infisical-operator/secrets.env.example", "CLIENT_ID=\n")
	write(t, root, "k8s/apps/y/infisical-secret.yaml", "")
	write(t, root, "k8s/apps/y/secrets.env.example", "OWN=\n")
	if got, want := MissingConfig(root, "apps/y"), "infra/infisical-operator: no secrets.env"; got != want {
		t.Fatalf("got %q, want %q", got, want)
	}
}
