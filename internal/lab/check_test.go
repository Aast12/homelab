package lab

import (
	"bytes"
	"testing"
)

func TestPrintChecksAlignsColumns(t *testing.T) {
	var out bytes.Buffer
	PrintChecks(&out, []Check{{"repo", OK, "/r"}, {"cluster.env", Fail, "no value for A"}, {"x", Warn, "slow"}})
	want := "ok    repo         /r\nFAIL  cluster.env  no value for A\nwarn  x            slow\n"
	if out.String() != want {
		t.Fatalf("got\n%s\nwant\n%s", out.String(), want)
	}
}

func TestCountFailedCountsOnlyFailures(t *testing.T) {
	if n := CountFailed([]Check{{"a", OK, ""}, {"b", Warn, ""}, {"c", Fail, ""}, {"d", Fail, ""}}); n != 2 {
		t.Fatalf("CountFailed = %d, want 2", n)
	}
	if n := StatusFailed([]Section{{"x", []Check{{"a", Fail, ""}}}, {"y", []Check{{"b", Warn, ""}, {"c", Fail, ""}}}}); n != 2 {
		t.Fatalf("StatusFailed = %d, want 2", n)
	}
}
