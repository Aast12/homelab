package lab

import (
	"os"
	"testing"
)

func mustParse(t *testing.T, s string) *Env {
	t.Helper()
	e, err := ParseEnv([]byte(s))
	if err != nil {
		t.Fatal(err)
	}
	return e
}

func TestParseEnvForms(t *testing.T) {
	cases := []struct {
		name, in, key, want string
	}{
		{"plain", "A=1\n", "A", "1"},
		{"comment line", "# A=1\nA=2\n", "A", "2"},
		{"export prefix", "export A=1\n", "A", "1"},
		{"double quotes", `A="x y"` + "\n", "A", "x y"},
		{"single quotes literal", "A='x $B y'\n", "A", "x $B y"},
		{"inline comment", "A=1 # note\n", "A", "1"},
		{"quoted hash", `A="1 # not a comment"` + "\n", "A", "1 # not a comment"},
		{"spaces around equals", "A = 1\n", "A", "1"},
		{"duplicate last wins", "A=1\nA=2\n", "A", "2"},
		{"crlf", "A=1\r\nB=2\r\n", "B", "2"},
		{"crlf first", "A=1\r\nB=2\r\n", "A", "1"},
		{"empty value", "A=\n", "A", ""},
		{"no trailing newline", "A=1", "A", "1"},
		{"variable from earlier line", "A=1\nB=${A}2\n", "B", "12"},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			if got := mustParse(t, c.in).Get(c.key); got != c.want {
				t.Fatalf("%s = %q, want %q", c.key, got, c.want)
			}
		})
	}
}

func TestGetFallsBackToProcessEnvironment(t *testing.T) {
	t.Setenv("LAB_TEST_ONLY_IN_ENV", "from-env")
	t.Setenv("LAB_TEST_BOTH", "from-env")
	e := mustParse(t, "LAB_TEST_BOTH=from-file\n")
	if got := e.Get("LAB_TEST_ONLY_IN_ENV"); got != "from-env" {
		t.Fatalf("got %q", got)
	}
	if got := e.Get("LAB_TEST_BOTH"); got != "from-file" {
		t.Fatalf("got %q", got)
	}
}

func TestNeed(t *testing.T) {
	e := mustParse(t, "A=1\nB=\n")
	if err := e.Need("A"); err != nil {
		t.Fatal(err)
	}
	for _, k := range []string{"B", "C"} {
		err := e.Need("A", k)
		if err == nil || err.Error() != "set "+k+" in k8s/cluster.env" {
			t.Fatalf("Need(%s) = %v", k, err)
		}
	}
}

func TestSubstVars(t *testing.T) {
	os.Unsetenv("INFISICAL_PROJECT_SLUG")
	os.Unsetenv("INFISICAL_ENV")
	e := mustParse(t, "K3S_VERSION=v1\nK3S_TOKEN=sekrit\nCLUSTER_VIP=x\nlowercase=no\nINFISICAL_ENV=\n")
	vars := e.SubstVars()
	if _, ok := vars["K3S_TOKEN"]; ok {
		t.Fatal("K3S_TOKEN must never be substituted")
	}
	if _, ok := vars["lowercase"]; ok {
		t.Fatal("only upper-case names are substituted")
	}
	want := map[string]string{"K3S_VERSION": "v1", "CLUSTER_VIP": "x", "INFISICAL_PROJECT_SLUG": "homelab", "INFISICAL_ENV": "prod"}
	if len(vars) != len(want) {
		t.Fatalf("got %v", vars)
	}
	for k, v := range want {
		if vars[k] != v {
			t.Fatalf("%s = %q, want %q", k, vars[k], v)
		}
	}
}

func TestSubstVarsKeepsClusterEnvInfisicalValues(t *testing.T) {
	e := mustParse(t, "INFISICAL_PROJECT_SLUG=mine\nINFISICAL_ENV=dev\n")
	vars := e.SubstVars()
	if vars["INFISICAL_PROJECT_SLUG"] != "mine" || vars["INFISICAL_ENV"] != "dev" {
		t.Fatalf("got %v", vars)
	}
}

func TestSubstitute(t *testing.T) {
	vars := map[string]string{"A": "1", "B_2": "two", "EMPTY": ""}
	cases := []struct{ in, want string }{
		{"$A", "1"},
		{"${A}", "1"},
		{"x${A}y", "x1y"},
		{"$A$A", "11"},
		{"$B_2", "two"},
		{"[$EMPTY]", "[]"},
		{"$UNKNOWN ${UNKNOWN}", "$UNKNOWN ${UNKNOWN}"},
		{"$$", "$$"},
		{"$$A", "$1"},
		{"$", "$"},
		{"$1 $ {A} ${", "$1 $ {A} ${"},
		{"${A", "${A"},
		{"${A-default}", "${A-default}"},
		{`pg_isready -U "$POSTGRES_USER"`, `pg_isready -U "$POSTGRES_USER"`},
		{"$AB", "$AB"},
		{"é$A", "é1"},
		{"", ""},
	}
	for _, c := range cases {
		if got := string(Substitute([]byte(c.in), vars)); got != c.want {
			t.Errorf("Substitute(%q) = %q, want %q", c.in, got, c.want)
		}
	}
}
