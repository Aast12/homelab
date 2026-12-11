package lab

import (
	"strings"
	"testing"
	"time"

	appsv1 "k8s.io/api/apps/v1"
	corev1 "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/runtime/schema"
	dynamicfake "k8s.io/client-go/dynamic/fake"
	"k8s.io/client-go/kubernetes/fake"
	clienttesting "k8s.io/client-go/testing"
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
	cases := []struct {
		name   string
		phase  corev1.PodPhase
		status []corev1.ContainerStatus
		conds  []corev1.PodCondition
		want   Result
		detail string
	}{
		{"healthy", corev1.PodRunning, []corev1.ContainerStatus{running(true, nil)}, nil, OK, ""},
		{"completed job", corev1.PodSucceeded, nil, nil, OK, ""},
		{"crash loop", corev1.PodRunning, []corev1.ContainerStatus{waiting("CrashLoopBackOff")}, nil, Fail, "CrashLoopBackOff"},
		{"between crash restarts", corev1.PodRunning, []corev1.ContainerStatus{{Name: "c", State: corev1.ContainerState{Terminated: &corev1.ContainerStateTerminated{Reason: "Error", ExitCode: 1}}}}, nil, Fail, "Error (exit 1)"},
		{"image pull", corev1.PodPending, []corev1.ContainerStatus{waiting("ImagePullBackOff")}, nil, Fail, "ImagePullBackOff"},
		{"unschedulable", corev1.PodPending, nil, []corev1.PodCondition{{Type: corev1.PodScheduled, Status: corev1.ConditionFalse, Reason: "Unschedulable"}}, Fail, "Unschedulable"},
		{"creating", corev1.PodPending, []corev1.ContainerStatus{waiting("ContainerCreating")}, nil, Fail, "Pending"},
		{"not ready", corev1.PodRunning, []corev1.ContainerStatus{running(false, nil)}, nil, Fail, "not ready"},
		{"restarted recently", corev1.PodRunning, []corev1.ContainerStatus{running(true, ended(10*time.Minute))}, nil, Warn, "restarted 3 times"},
		{"restarted long ago", corev1.PodRunning, []corev1.ContainerStatus{running(true, ended(3*time.Hour))}, nil, OK, ""},
		{"failed", corev1.PodFailed, nil, nil, Fail, "Failed"},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			p := &corev1.Pod{Status: corev1.PodStatus{Phase: c.phase, ContainerStatuses: c.status, Conditions: c.conds}}
			got, detail := podProblem(p, testNow)
			if got != c.want || !strings.Contains(detail, c.detail) {
				t.Fatalf("got %s %q, want %s containing %q", got, detail, c.want, c.detail)
			}
		})
	}
}

func TestWorkloadChecksFailBelowDesired(t *testing.T) {
	two := int32(2)
	cs := fake.NewClientset(
		&appsv1.Deployment{ObjectMeta: metav1.ObjectMeta{Namespace: "a", Name: "down"}, Spec: appsv1.DeploymentSpec{Replicas: &two}, Status: appsv1.DeploymentStatus{ReadyReplicas: 1}},
		&appsv1.Deployment{ObjectMeta: metav1.ObjectMeta{Namespace: "a", Name: "fine"}, Spec: appsv1.DeploymentSpec{Replicas: &two}, Status: appsv1.DeploymentStatus{ReadyReplicas: 2}},
		&appsv1.StatefulSet{ObjectMeta: metav1.ObjectMeta{Namespace: "a", Name: "db"}},
		&appsv1.DaemonSet{ObjectMeta: metav1.ObjectMeta{Namespace: "a", Name: "agent"}, Status: appsv1.DaemonSetStatus{DesiredNumberScheduled: 3, NumberReady: 2}},
	)
	checks := workloadChecks(cs)
	if len(checks) != 3 || CountFailed(checks) != 3 {
		t.Fatalf("checks = %+v, want the deployment, the statefulset and the daemonset", checks)
	}
	if got := byName(checks, "deployment/a/down"); got.Detail != "ready 1 of 2" {
		t.Fatalf("deployment = %+v", got)
	}
	if got := workloadChecks(fake.NewClientset()); len(got) != 1 || got[0].Result != OK {
		t.Fatalf("empty cluster = %+v, want one ok", got)
	}
}

func certificate(name, ready, notAfter string) *unstructured.Unstructured {
	c := &unstructured.Unstructured{Object: map[string]any{
		"apiVersion": "cert-manager.io/v1", "kind": "Certificate",
		"metadata": map[string]any{"namespace": "a", "name": name},
		"status": map[string]any{
			"conditions": []any{map[string]any{"type": "Ready", "status": ready, "message": "issuing"}},
		},
	}}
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
	}{
		{"valid", certificate("c", "True", testNow.Add(60*24*time.Hour).Format(time.RFC3339)), OK},
		{"not ready", certificate("c", "False", ""), Fail},
		{"ends soon", certificate("c", "True", testNow.Add(10*24*time.Hour).Format(time.RFC3339)), Fail},
		{"expired", certificate("c", "True", testNow.Add(-time.Hour).Format(time.RFC3339)), Fail},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			if got, _ := certificateProblem(c.cert, testNow); got != c.want {
				t.Fatalf("got %s, want %s", got, c.want)
			}
		})
	}
}

func TestCertificateChecksSkipWithoutCRD(t *testing.T) {
	dc := dynamicfake.NewSimpleDynamicClientWithCustomListKinds(runtime.NewScheme(), map[schema.GroupVersionResource]string{certificates: "CertificateList"})
	dc.PrependReactor("list", "certificates", func(clienttesting.Action) (bool, runtime.Object, error) {
		return true, nil, apierrors.NewNotFound(schema.GroupResource{Group: "cert-manager.io", Resource: "certificates"}, "")
	})
	got := certificateChecks(dc, testNow)
	if len(got) != 1 || got[0].Result != OK || !strings.Contains(got[0].Detail, "skipped") {
		t.Fatalf("got %+v, want one ok line that says it was skipped", got)
	}
}

func TestCertificateChecksListProblems(t *testing.T) {
	dc := dynamicfake.NewSimpleDynamicClientWithCustomListKinds(runtime.NewScheme(),
		map[schema.GroupVersionResource]string{certificates: "CertificateList"},
		certificate("good", "True", testNow.Add(60*24*time.Hour).Format(time.RFC3339)),
		certificate("bad", "False", ""))
	got := certificateChecks(dc, testNow)
	if len(got) != 1 || got[0].Name != "a/bad" || got[0].Result != Fail {
		t.Fatalf("got %+v, want only a/bad", got)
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

func TestPodChecksListsOnlyUnhealthy(t *testing.T) {
	bad := &corev1.Pod{ObjectMeta: metav1.ObjectMeta{Namespace: "n", Name: "bad"}, Status: corev1.PodStatus{Phase: corev1.PodPending}}
	good := &corev1.Pod{ObjectMeta: metav1.ObjectMeta{Namespace: "n", Name: "good"}, Status: corev1.PodStatus{Phase: corev1.PodSucceeded}}
	checks := podChecks(fake.NewClientset(bad, good), testNow)
	if len(checks) != 1 || checks[0].Name != "n/bad" {
		t.Fatalf("checks = %+v", checks)
	}
}
