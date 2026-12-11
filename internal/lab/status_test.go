package lab

import (
	"path/filepath"
	"strings"
	"testing"
	"time"

	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/client-go/kubernetes/fake"
	kptr "k8s.io/utils/ptr"
)

var testNow = time.Date(2026, 1, 10, 12, 0, 0, 0, time.UTC)

func TestPodProblemDecisions(t *testing.T) {
	waiting := func(reason string) corev1.ContainerStatus {
		return corev1.ContainerStatus{Name: "c", State: corev1.ContainerState{Waiting: &corev1.ContainerStateWaiting{Reason: reason}}}
	}
	running := func(ready bool, last *corev1.ContainerStateTerminated) corev1.ContainerStatus {
		return corev1.ContainerStatus{Name: "c", Ready: ready, RestartCount: 3,
			State:                corev1.ContainerState{Running: &corev1.ContainerStateRunning{}},
			LastTerminationState: corev1.ContainerState{Terminated: last}}
	}
	ended := func(ago time.Duration) *corev1.ContainerStateTerminated {
		return &corev1.ContainerStateTerminated{Reason: "Error", FinishedAt: metav1.NewTime(testNow.Add(-ago))}
	}
	young := func(p *corev1.Pod) { p.CreationTimestamp = metav1.NewTime(testNow.Add(-time.Minute)) }
	terminating := func(p *corev1.Pod) { p.DeletionTimestamp = &metav1.Time{Time: testNow} }
	owned := func(p *corev1.Pod) {
		p.OwnerReferences = []metav1.OwnerReference{{Kind: "Job", Name: "j", Controller: kptr.To(true)}}
	}
	cases := []struct {
		name   string
		phase  corev1.PodPhase
		status []corev1.ContainerStatus
		conds  []corev1.PodCondition
		want   Result
		detail string
		mod    func(*corev1.Pod)
	}{
		{"healthy", corev1.PodRunning, []corev1.ContainerStatus{running(true, nil)}, nil, OK, "", nil},
		{"completed job", corev1.PodSucceeded, nil, nil, OK, "", nil},
		{"crash loop", corev1.PodRunning, []corev1.ContainerStatus{waiting("CrashLoopBackOff")}, nil, Fail, "CrashLoopBackOff", nil},
		{"between crash restarts", corev1.PodRunning, []corev1.ContainerStatus{{Name: "c", State: corev1.ContainerState{Terminated: &corev1.ContainerStateTerminated{Reason: "Error", ExitCode: 1}}}}, nil, Fail, "Error (exit 1)", nil},
		{"image pull", corev1.PodPending, []corev1.ContainerStatus{waiting("ImagePullBackOff")}, nil, Fail, "ImagePullBackOff", nil},
		{"unschedulable", corev1.PodPending, nil, []corev1.PodCondition{{Type: corev1.PodScheduled, Status: corev1.ConditionFalse, Reason: "Unschedulable"}}, Fail, "Unschedulable", nil},
		{"creating for long", corev1.PodPending, []corev1.ContainerStatus{waiting("ContainerCreating")}, nil, Fail, "Pending", nil},
		{"creating just now", corev1.PodPending, []corev1.ContainerStatus{waiting("ContainerCreating")}, nil, Warn, "starting", young},
		{"not ready just now", corev1.PodRunning, []corev1.ContainerStatus{running(false, nil)}, nil, Warn, "starting", young},
		{"terminating", corev1.PodRunning, []corev1.ContainerStatus{{Name: "c", State: corev1.ContainerState{Terminated: &corev1.ContainerStateTerminated{Reason: "Error", ExitCode: 137}}}}, nil, OK, "", terminating},
		{"failed with a controller", corev1.PodFailed, nil, nil, Warn, "Failed", owned},
		{"evicted", corev1.PodFailed, nil, nil, Warn, "Evicted", func(p *corev1.Pod) { p.Status.Reason = "Evicted" }},
		{"node shutdown", corev1.PodFailed, nil, nil, Warn, "NodeShutdown", func(p *corev1.Pod) { p.Status.Reason = "NodeShutdown" }},
		{"not ready", corev1.PodRunning, []corev1.ContainerStatus{running(false, nil)}, nil, Fail, "not ready", nil},
		{"restarted recently", corev1.PodRunning, []corev1.ContainerStatus{running(true, ended(10*time.Minute))}, nil, Warn, "restarted 3 times", nil},
		{"restarted long ago", corev1.PodRunning, []corev1.ContainerStatus{running(true, ended(3*time.Hour))}, nil, OK, "", nil},
		{"failed", corev1.PodFailed, nil, nil, Fail, "Failed", nil},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			p := &corev1.Pod{ObjectMeta: metav1.ObjectMeta{CreationTimestamp: metav1.NewTime(testNow.Add(-time.Hour))}, Status: corev1.PodStatus{Phase: c.phase, ContainerStatuses: c.status, Conditions: c.conds}}
			if c.mod != nil {
				c.mod(p)
			}
			got, detail := podProblem(p, testNow)
			if got != c.want || !strings.Contains(detail, c.detail) {
				t.Fatalf("got %s %q, want %s containing %q", got, detail, c.want, c.detail)
			}
		})
	}
}

func certificate(name, ready, notAfter string, renewal ...string) *unstructured.Unstructured {
	c := &unstructured.Unstructured{Object: map[string]any{
		"apiVersion": "cert-manager.io/v1", "kind": "Certificate",
		"metadata": map[string]any{"namespace": "a", "name": name},
		"status": map[string]any{
			"conditions": []any{map[string]any{"type": "Ready", "status": ready, "message": "issuing"}},
		},
	}}
	if len(renewal) > 0 {
		unstructured.SetNestedField(c.Object, renewal[0], "status", "renewalTime")
	}
	if notAfter != "" {
		unstructured.SetNestedField(c.Object, notAfter, "status", "notAfter")
	}
	return c
}

func TestCertificateProblemDecisions(t *testing.T) {
	cases := []struct {
		name string
		cert *unstructured.Unstructured
		want Result
		why  string
	}{
		{"valid", certificate("c", "True", testNow.Add(60*24*time.Hour).Format(time.RFC3339)), OK, ""},
		{"not ready", certificate("c", "False", ""), Fail, "not Ready: issuing"},
		{"ends soon", certificate("c", "True", testNow.Add(10*24*time.Hour).Format(time.RFC3339)), Fail, "ends 2026-01-20"},
		{"ends soon but renewal is ahead", certificate("c", "True", testNow.Add(10*24*time.Hour).Format(time.RFC3339), testNow.Add(24*time.Hour).Format(time.RFC3339)), OK, ""},
		{"renewal overdue", certificate("c", "True", testNow.Add(40*24*time.Hour).Format(time.RFC3339), testNow.Add(-time.Hour).Format(time.RFC3339)), Fail, "renewal overdue since 2026-01-10"},
		{"expired and not ready", certificate("c", "False", testNow.Add(-time.Hour).Format(time.RFC3339)), Fail, "expired 2026-01-10"},
		{"no message", func() *unstructured.Unstructured {
			c := certificate("c", "False", "")
			unstructured.SetNestedSlice(c.Object, []any{map[string]any{"type": "Ready", "status": "False", "reason": "Pending"}}, "status", "conditions")
			return c
		}(), Fail, "not Ready: Pending"},
		{"expired", certificate("c", "True", testNow.Add(-time.Hour).Format(time.RFC3339)), Fail, "expired 2026-01-10"},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			if got, why := certificateProblem(c.cert, testNow); got != c.want || why != c.why {
				t.Fatalf("got %s %q, want %s %q", got, why, c.want, c.why)
			}
		})
	}
}

func TestNodeChecks(t *testing.T) {
	node := func(name string, ready corev1.ConditionStatus, version string, labels map[string]string) *corev1.Node {
		return &corev1.Node{ObjectMeta: metav1.ObjectMeta{Name: name, Labels: labels},
			Status: corev1.NodeStatus{NodeInfo: corev1.NodeSystemInfo{KubeletVersion: version},
				Conditions: []corev1.NodeCondition{{Type: corev1.NodeReady, Status: ready}}}}
	}
	cs := fake.NewClientset(
		node("cp", corev1.ConditionTrue, "v1", map[string]string{"node-role.kubernetes.io/control-plane": "true", MediaLabel: "true"}),
		node("old", corev1.ConditionTrue, "v0", nil),
		node("down", corev1.ConditionFalse, "v1", nil),
	)
	checks := nodeChecks(cs, "v1")
	if got := byName(checks, "cp"); got.Result != OK || got.Detail != "Ready, v1, media=true, roles control-plane" {
		t.Fatalf("cp = %+v", got)
	}
	if got := byName(checks, "old"); got.Result != Warn {
		t.Fatalf("old = %+v, want warn for a version that differs", got)
	}
	if got := byName(checks, "down"); got.Result != Fail {
		t.Fatalf("down = %+v, want FAIL", got)
	}
	if got := byName(nodeChecks(cs, ""), "old"); got.Result != OK {
		t.Fatalf("old without K3S_VERSION = %+v, want ok", got)
	}
}

func TestStatusStopsWithOneFailureWhenTheAPIDoesNotAnswer(t *testing.T) {
	root := t.TempDir()
	l := &Lab{Root: root, Kube: kubeFor(filepath.Join(root, "none"))}
	sections := l.Status()
	if len(sections) != 1 || len(sections[0].Checks) != 1 || sections[0].Checks[0].Name != "kubeconfig" || StatusFailed(sections) != 1 {
		t.Fatalf("no kubeconfig: %+v", sections)
	}
	write(t, root, "kubeconfig", `apiVersion: v1
kind: Config
current-context: c
clusters: [{name: c, cluster: {server: "https://127.0.0.1:1"}}]
contexts: [{name: c, context: {cluster: c, user: u}}]
users: [{name: u, user: {token: t}}]
`)
	l.Kube = kubeFor(filepath.Join(root, "kubeconfig"))
	sections = l.Status()
	if len(sections) != 1 || len(sections[0].Checks) != 1 || sections[0].Checks[0].Name != "api server" || StatusFailed(sections) != 1 {
		t.Fatalf("closed port: %+v", sections)
	}
}

func TestStatusFailedCountsEverySection(t *testing.T) {
	sections := []Section{{"a", []Check{{"x", Fail, ""}, {"y", Warn, ""}}}, {"b", []Check{{"z", Fail, ""}}}}
	if got := StatusFailed(sections); got != 2 {
		t.Fatalf("StatusFailed = %d, want 2", got)
	}
}
