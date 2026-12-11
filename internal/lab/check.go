package lab

import (
	"fmt"
	"io"
	"text/tabwriter"
)

// Result is the outcome of one check.
type Result string

const (
	OK   Result = "ok"
	Warn Result = "warn"
	Fail Result = "FAIL"
)

// Check is one line of a report: what was looked at, the outcome and why.
type Check struct {
	Name   string
	Result Result
	Detail string
}

// Section is a titled group of checks.
type Section struct {
	Title  string
	Checks []Check
}

func failure(name string, err error) Check { return Check{name, Fail, err.Error()} }

// PrintChecks writes the checks as an aligned table.
func PrintChecks(w io.Writer, checks []Check) {
	tw := tabwriter.NewWriter(w, 0, 0, 2, ' ', 0)
	for _, c := range checks {
		fmt.Fprintf(tw, "%s\t%s\t%s\n", c.Result, c.Name, c.Detail)
	}
	tw.Flush()
}

// PrintSections writes each section's title and its checks.
func PrintSections(w io.Writer, sections []Section) {
	for i, s := range sections {
		if i > 0 {
			fmt.Fprintln(w)
		}
		fmt.Fprintln(w, s.Title)
		PrintChecks(w, s.Checks)
	}
}

// CountFailed returns how many of the checks failed.
func CountFailed(checks []Check) int {
	n := 0
	for _, c := range checks {
		if c.Result == Fail {
			n++
		}
	}
	return n
}
