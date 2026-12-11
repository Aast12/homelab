package lab

import (
	"fmt"
	"slices"
	"sort"
	"strings"
	"time"

	corev1 "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/client-go/dynamic"
	"k8s.io/client-go/kubernetes"
	kptr "k8s.io/utils/ptr"
)

const (
	recentRestart = time.Hour
	certExpiry    = 14 * 24 * time.Hour
	startingGrace = 5 * time.Minute
)

var endedReasons = []string{"Evicted", "Terminated", "NodeShutdown", "Shutdown"}

var certificates = schema.GroupVersionResource{Group: "cert-manager.io", Version: "v1", Resource: "certificates"}

// Status reads how the cluster is right now. It only reads.
func (l *Lab) Status() []Section {
	if _, _, err := l.Kube.Kubeconfig(); err != nil {
		return []Section{{"cluster", []Check{failure("kubeconfig", err)}}}
	}
	if _, err := l.Kube.ServerVersion(); err != nil {
		return []Section{{"cluster", []Check{failure("api server", err)}}}
	}
	cs, err := l.Kube.lookup.KubernetesClientSet()
	if err != nil {
		return []Section{{"cluster", []Check{failure("api server", err)}}}
	}
	dc, err := l.Kube.lookup.DynamicClient()
	if err != nil {
		return []Section{{"cluster", []Check{failure("api server", err)}}}
	}
	wantVersion := ""
	if env, err := LoadEnv(l.Root); err == nil {
		wantVersion = env.Get("K3S_VERSION")
	}
	var unconfigured []Check
	for _, c := range l.configChecks() {
		if c.Result != OK {
			unconfigured = append(unconfigured, c)
		}
	}
	if len(unconfigured) == 0 {
		unconfigured = []Check{{"folders", OK, "all configured"}}
	}
	return []Section{
		{"nodes", nodeChecks(cs, wantVersion)},
		{"pods not healthy", podChecks(cs, time.Now())},
		{"workloads below their desired count", workloadChecks(cs)},
		{"certificates", certificateChecks(dc, time.Now())},
		{"local config", unconfigured},
	}
}

// StatusFailed counts the failed checks of all sections.
func StatusFailed(sections []Section) int {
	n := 0
	for _, s := range sections {
		n += CountFailed(s.Checks)
	}
	return n
}

func nodeChecks(cs kubernetes.Interface, wantVersion string) []Check {
	ctx, cancel := withTimeout()
	defer cancel()
	nodes, err := cs.CoreV1().Nodes().List(ctx, metav1.ListOptions{})
	if err != nil {
		return []Check{failure("nodes", err)}
	}
	var checks []Check
	for _, n := range nodes.Items {
		ready := false
		for _, c := range n.Status.Conditions {
			if c.Type == corev1.NodeReady {
				ready = c.Status == corev1.ConditionTrue
			}
		}
		var roles []string
		for label := range n.Labels {
			if role, ok := strings.CutPrefix(label, "node-role.kubernetes.io/"); ok {
				roles = append(roles, role)
			}
		}
		sort.Strings(roles)
		if len(roles) == 0 {
			roles = []string{"worker"}
		}
		version := n.Status.NodeInfo.KubeletVersion
		detail := fmt.Sprintf("%s, media=%t, roles %s", version, n.Labels[MediaLabel] == "true", strings.Join(roles, ","))
		switch {
		case !ready:
			checks = append(checks, Check{n.Name, Fail, "not Ready, " + detail})
		case wantVersion != "" && version != wantVersion:
			checks = append(checks, Check{n.Name, Warn, fmt.Sprintf("Ready, %s (K3S_VERSION is %s)", detail, wantVersion)})
		default:
			checks = append(checks, Check{n.Name, OK, "Ready, " + detail})
		}
	}
	return checks
}

func podChecks(cs kubernetes.Interface, now time.Time) []Check {
	ctx, cancel := withTimeout()
	defer cancel()
	pods, err := cs.CoreV1().Pods("").List(ctx, metav1.ListOptions{})
	if err != nil {
		return []Check{failure("pods", err)}
	}
	var checks []Check
	for _, p := range pods.Items {
		if result, why := podProblem(&p, now); result != OK {
			checks = append(checks, Check{p.Namespace + "/" + p.Name, result, why})
		}
	}
	if len(checks) == 0 {
		return []Check{{"pods", OK, "all running or completed"}}
	}
	return checks
}

// podProblem rates a pod: Fail when it is stuck or broken, Warn while it
// starts or after a recent restart, else OK.
func podProblem(p *corev1.Pod, now time.Time) (Result, string) {
	if p.DeletionTimestamp != nil || p.Status.Phase == corev1.PodSucceeded {
		return OK, ""
	}
	young := now.Sub(p.CreationTimestamp.Time) < startingGrace
	statuses := append(append([]corev1.ContainerStatus{}, p.Status.InitContainerStatuses...), p.Status.ContainerStatuses...)
	for _, s := range statuses {
		if w := s.State.Waiting; w != nil && w.Reason != "" && w.Reason != "PodInitializing" && w.Reason != "ContainerCreating" {
			return Fail, fmt.Sprintf("%s: %s", s.Name, w.Reason)
		}
		if t := s.State.Terminated; t != nil && t.ExitCode != 0 && p.Status.Phase != corev1.PodFailed {
			return Fail, fmt.Sprintf("%s: %s (exit %d)", s.Name, firstNonEmpty(t.Reason, "terminated"), t.ExitCode)
		}
	}
	switch p.Status.Phase {
	case corev1.PodRunning:
	case corev1.PodPending:
		if young {
			return Warn, "starting: " + pendingReason(p)
		}
		return Fail, "Pending: " + pendingReason(p)
	case corev1.PodFailed:
		why := "Failed: " + firstNonEmpty(p.Status.Reason, p.Status.Message, "unknown reason")
		if metav1.GetControllerOf(p) != nil || slices.Contains(endedReasons, p.Status.Reason) {
			return Warn, why
		}
		return Fail, why
	default:
		return Fail, string(p.Status.Phase)
	}
	for _, s := range p.Status.ContainerStatuses {
		if !s.Ready && s.State.Terminated == nil {
			if young {
				return Warn, "starting: " + s.Name + ": not ready"
			}
			return Fail, s.Name + ": not ready"
		}
	}
	for _, s := range p.Status.ContainerStatuses {
		if t := s.LastTerminationState.Terminated; t != nil && now.Sub(t.FinishedAt.Time) < recentRestart {
			return Warn, fmt.Sprintf("%s: restarted %d times, last ended %s ago (%s)", s.Name, s.RestartCount, now.Sub(t.FinishedAt.Time).Round(time.Minute), firstNonEmpty(t.Reason, "terminated"))
		}
	}
	return OK, ""
}

func pendingReason(p *corev1.Pod) string {
	for _, c := range p.Status.Conditions {
		if c.Type == corev1.PodScheduled && c.Status == corev1.ConditionFalse {
			return firstNonEmpty(c.Reason, c.Message)
		}
	}
	return firstNonEmpty(p.Status.Reason, "waiting to start")
}

func firstNonEmpty(values ...string) string {
	for _, v := range values {
		if v != "" {
			return v
		}
	}
	return ""
}

func workloadChecks(cs kubernetes.Interface) []Check {
	ctx, cancel := withTimeout()
	defer cancel()
	var checks []Check
	add := func(kind, ns, name string, ready, want int32) {
		if ready < want {
			checks = append(checks, Check{kind + "/" + ns + "/" + name, Fail, fmt.Sprintf("ready %d of %d", ready, want)})
		}
	}
	deployments, err := cs.AppsV1().Deployments("").List(ctx, metav1.ListOptions{})
	if err != nil {
		return []Check{failure("deployments", err)}
	}
	for _, d := range deployments.Items {
		add("deployment", d.Namespace, d.Name, d.Status.ReadyReplicas, kptr.Deref(d.Spec.Replicas, 1))
	}
	statefulSets, err := cs.AppsV1().StatefulSets("").List(ctx, metav1.ListOptions{})
	if err != nil {
		return append(checks, failure("statefulsets", err))
	}
	for _, s := range statefulSets.Items {
		add("statefulset", s.Namespace, s.Name, s.Status.ReadyReplicas, kptr.Deref(s.Spec.Replicas, 1))
	}
	daemonSets, err := cs.AppsV1().DaemonSets("").List(ctx, metav1.ListOptions{})
	if err != nil {
		return append(checks, failure("daemonsets", err))
	}
	for _, d := range daemonSets.Items {
		add("daemonset", d.Namespace, d.Name, d.Status.NumberReady, d.Status.DesiredNumberScheduled)
	}
	if len(checks) == 0 {
		return []Check{{"workloads", OK, "all ready"}}
	}
	return checks
}

func certificateChecks(dc dynamic.Interface, now time.Time) []Check {
	ctx, cancel := withTimeout()
	defer cancel()
	list, err := dc.Resource(certificates).List(ctx, metav1.ListOptions{})
	if apierrors.IsNotFound(err) {
		return []Check{{"certificates", Warn, "cert-manager is not installed"}}
	}
	if err != nil {
		return []Check{failure("certificates", err)}
	}
	var checks []Check
	for _, c := range list.Items {
		if result, why := certificateProblem(&c, now); result != OK {
			checks = append(checks, Check{c.GetNamespace() + "/" + c.GetName(), result, why})
		}
	}
	if len(checks) == 0 {
		return []Check{{"certificates", OK, fmt.Sprintf("%d, all Ready and not due for renewal", len(list.Items))}}
	}
	return checks
}

// certificateProblem fails a Certificate that is expired, not Ready, overdue
// for renewal or, with no renewal time, ending within 14 days.
func certificateProblem(c *unstructured.Unstructured, now time.Time) (Result, string) {
	if s, _, _ := unstructured.NestedString(c.Object, "status", "notAfter"); s != "" {
		end, err := time.Parse(time.RFC3339, s)
		if err != nil {
			return Fail, "unreadable notAfter " + s
		}
		if !end.After(now) {
			return Fail, "expired " + end.Format("2006-01-02")
		}
	}
	conditions, _, _ := unstructured.NestedSlice(c.Object, "status", "conditions")
	ready, why := false, "no Ready condition yet"
	for _, raw := range conditions {
		if m, ok := raw.(map[string]any); ok && m["type"] == "Ready" {
			ready = m["status"] == "True"
			message, _ := m["message"].(string)
			reason, _ := m["reason"].(string)
			why = firstNonEmpty(message, reason, "no reason given")
		}
	}
	if !ready {
		return Fail, "not Ready: " + why
	}
	if s, _, _ := unstructured.NestedString(c.Object, "status", "renewalTime"); s != "" {
		renew, err := time.Parse(time.RFC3339, s)
		if err != nil {
			return Fail, "unreadable renewalTime " + s
		}
		if !renew.After(now) {
			return Fail, "renewal overdue since " + renew.Format("2006-01-02")
		}
		return OK, ""
	}
	if s, _, _ := unstructured.NestedString(c.Object, "status", "notAfter"); s != "" {
		end, _ := time.Parse(time.RFC3339, s)
		if end.Sub(now) < certExpiry {
			return Fail, "ends " + end.Format("2006-01-02")
		}
	}
	return OK, ""
}
