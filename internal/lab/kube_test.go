package lab

import "testing"

func TestCRDMissingMessages(t *testing.T) {
	for _, msg := range []string{
		`resource mapping not found for name: "x" namespace: "y" from "f.yaml": no matches for kind "Widget" in version "a/v1"` + "\nensure CRDs are installed first",
		`error: the server could not find the requested resource`,
	} {
		if !crdMissing.MatchString(msg) {
			t.Errorf("not retried: %q", msg)
		}
	}
	for _, msg := range []string{
		`The Job "x" is invalid: spec.template: field is immutable`,
		`error: you must be logged in to the server (Unauthorized)`,
	} {
		if crdMissing.MatchString(msg) {
			t.Errorf("retried: %q", msg)
		}
	}
}
