package lab

import (
	"bytes"
	"context"
	"fmt"
	"net/netip"
	"os"
	"regexp"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/moby/moby/api/types/container"
	"github.com/moby/moby/api/types/network"
	"github.com/testcontainers/testcontainers-go"
	"github.com/testcontainers/testcontainers-go/modules/k3s"
	appsv1 "k8s.io/api/apps/v1"
	corev1 "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/cli-runtime/pkg/genericclioptions"
)

const k3sImage = "rancher/k3s:v1.37.2-k3s1"

var (
	clusterOnce       sync.Once
	clusterErr        error
	clusterKubeconfig string
	clusterContainer  *k3s.K3sContainer
	clusterDir        string
)

func TestMain(m *testing.M) {
	code := m.Run()
	if clusterContainer != nil {
		_ = clusterContainer.Terminate(context.Background())
	}
	if clusterDir != "" {
		os.RemoveAll(clusterDir)
	}
	os.Exit(code)
}

func startCluster() error {
	ctx := context.Background()
	provider, err := testcontainers.ProviderDefault.GetProvider()
	if err != nil {
		return fmt.Errorf("docker unavailable: %w", err)
	}
	defer provider.Close()
	if err := provider.Health(ctx); err != nil {
		return fmt.Errorf("docker unavailable: %w", err)
	}
	loopback := netip.MustParseAddr("127.0.0.1")
	c, err := k3s.Run(ctx, k3sImage,
		testcontainers.WithName(fmt.Sprintf("lab-cli-it-k3s-%d", os.Getpid())),
		testcontainers.WithHostConfigModifier(func(hc *container.HostConfig) {
			hc.PortBindings = network.PortMap{}
			for _, p := range []string{"6443/tcp", "8443/tcp"} {
				hc.PortBindings[network.MustParsePort(p)] = []network.PortBinding{{HostIP: loopback, HostPort: "0"}}
			}
		}),
	)
	clusterContainer = c
	if err != nil {
		return err
	}
	cfg, err := c.GetKubeConfig(ctx)
	if err != nil {
		return err
	}
	clusterDir, err = os.MkdirTemp("", "lab-cli-it-")
	if err != nil {
		return err
	}
	clusterKubeconfig = clusterDir + "/kubeconfig"
	return os.WriteFile(clusterKubeconfig, cfg, 0o600)
}

func newTestKube(t *testing.T) *Kube {
	t.Helper()
	if testing.Short() {
		t.Skip("starts a k3s container")
	}
	clusterOnce.Do(func() { clusterErr = startCluster() })
	if clusterErr != nil {
		if strings.HasPrefix(clusterErr.Error(), "docker unavailable") {
			skipUnlessCI(t, clusterErr.Error())
		}
		t.Fatal(clusterErr)
	}
	flags := genericclioptions.NewConfigFlags(true)
	kc, cache := clusterKubeconfig, t.TempDir()
	flags.KubeConfig, flags.CacheDir = &kc, &cache
	return NewKube(flags)
}

func newClusterLab(t *testing.T) (*Lab, *bytes.Buffer, *bytes.Buffer) {
	t.Helper()
	l, errOut := testLab(t)
	l.Kube = newTestKube(t)
	return l, l.Out.(*bytes.Buffer), errOut
}

func ensureNamespace(t *testing.T, k *Kube, name string) {
	t.Helper()
	cs, err := k.clientset()
	if err != nil {
		t.Fatal(err)
	}
	_, err = cs.CoreV1().Namespaces().Create(context.Background(), &corev1.Namespace{ObjectMeta: metav1.ObjectMeta{Name: name}}, metav1.CreateOptions{})
	if err != nil && !apierrors.IsAlreadyExists(err) {
		t.Fatal(err)
	}
}

func secretValue(t *testing.T, k *Kube, ns, name, key string) string {
	t.Helper()
	v, err := k.SecretValue(ns, name, key)
	if err != nil {
		t.Fatal(err)
	}
	return string(v)
}

func passwordEnv(secret string) []corev1.EnvVar {
	ref := func(key string) []corev1.EnvVar {
		return []corev1.EnvVar{{Name: key, ValueFrom: &corev1.EnvVarSource{SecretKeyRef: &corev1.SecretKeySelector{LocalObjectReference: corev1.LocalObjectReference{Name: secret}, Key: key}}}}
	}
	return append(ref("POSTGRES_USER"), ref("POSTGRES_PASSWORD")...)
}

func statefulSet(name, image string, replicas int32, env []corev1.EnvVar, ready *corev1.Probe) *appsv1.StatefulSet {
	labels := map[string]string{"app": name}
	return &appsv1.StatefulSet{
		ObjectMeta: metav1.ObjectMeta{Name: name},
		Spec: appsv1.StatefulSetSpec{
			Replicas:    &replicas,
			ServiceName: name,
			Selector:    &metav1.LabelSelector{MatchLabels: labels},
			Template: corev1.PodTemplateSpec{
				ObjectMeta: metav1.ObjectMeta{Labels: labels},
				Spec:       corev1.PodSpec{Containers: []corev1.Container{{Name: "db", Image: image, Env: env, ReadinessProbe: ready}}},
			},
		},
	}
}

func deployment(name string, env []corev1.EnvVar) *appsv1.Deployment {
	labels := map[string]string{"app": name}
	replicas := int32(1)
	return &appsv1.Deployment{
		ObjectMeta: metav1.ObjectMeta{Name: name},
		Spec: appsv1.DeploymentSpec{
			Replicas: &replicas,
			Selector: &metav1.LabelSelector{MatchLabels: labels},
			Template: corev1.PodTemplateSpec{
				ObjectMeta: metav1.ObjectMeta{Labels: labels},
				Spec:       corev1.PodSpec{Containers: []corev1.Container{{Name: "app", Image: "busybox:1.37", Command: []string{"sleep", "3600"}, Env: env}}},
			},
		},
	}
}

func TestEnsureDBPasswordCreatesOnceAndAdoptsExisting(t *testing.T) {
	l, _, _ := newClusterLab(t)
	cs, _ := l.Kube.clientset()

	ensureNamespace(t, l.Kube, "litellm")
	if err := l.ensureDBPassword("litellm"); err != nil {
		t.Fatal(err)
	}
	first := secretValue(t, l.Kube, "litellm", "litellm-db", "POSTGRES_PASSWORD")
	if !regexp.MustCompile(`^[0-9a-f]{48}$`).MatchString(first) {
		t.Fatalf("password is not 48 hex characters: %d chars", len(first))
	}
	if user := secretValue(t, l.Kube, "litellm", "litellm-db", "POSTGRES_USER"); user != "litellm" {
		t.Fatalf("user = %q", user)
	}
	if err := l.ensureDBPassword("litellm"); err != nil {
		t.Fatal(err)
	}
	if again := secretValue(t, l.Kube, "litellm", "litellm-db", "POSTGRES_PASSWORD"); again != first {
		t.Fatal("a second run changed the password")
	}

	ensureNamespace(t, l.Kube, "windmill")
	if err := l.Kube.CreateSecret("windmill", "old-pg", map[string]string{"POSTGRES_PASSWORD": "from-the-old-install"}); err != nil {
		t.Fatal(err)
	}
	sts := statefulSet("windmill-postgres", "postgres:16-alpine", 0, []corev1.EnvVar{{Name: "POSTGRES_PASSWORD", ValueFrom: &corev1.EnvVarSource{SecretKeyRef: &corev1.SecretKeySelector{LocalObjectReference: corev1.LocalObjectReference{Name: "old-pg"}, Key: "POSTGRES_PASSWORD"}}}}, nil)
	if _, err := cs.AppsV1().StatefulSets("windmill").Create(context.Background(), sts, metav1.CreateOptions{}); err != nil {
		t.Fatal(err)
	}
	if err := l.ensureDBPassword("windmill"); err != nil {
		t.Fatal(err)
	}
	if got := secretValue(t, l.Kube, "windmill", "windmill-db", "POSTGRES_PASSWORD"); got != "from-the-old-install" {
		t.Fatal("the existing StatefulSet's password was not adopted")
	}
}

func TestGenerateSecretIsIdempotent(t *testing.T) {
	l, out, _ := newClusterLab(t)
	ensureNamespace(t, l.Kube, "gen")
	if err := l.generateSecret("gen", "admin", "SECRET"); err != nil {
		t.Fatal(err)
	}
	first := secretValue(t, l.Kube, "gen", "admin", "SECRET")
	if !regexp.MustCompile(`^[0-9a-f]{64}$`).MatchString(first) {
		t.Fatalf("secret is not 64 hex characters: %d chars", len(first))
	}
	if err := l.generateSecret("gen", "admin", "SECRET"); err != nil {
		t.Fatal(err)
	}
	if again := secretValue(t, l.Kube, "gen", "admin", "SECRET"); again != first {
		t.Fatal("a second run changed the secret")
	}
	if strings.Count(out.String(), "secret/admin created") != 1 {
		t.Fatalf("output: %q", out.String())
	}
}

const staticSecretCRD = `apiVersion: apiextensions.k8s.io/v1
kind: CustomResourceDefinition
metadata:
  name: infisicalstaticsecrets.secrets.infisical.com
spec:
  group: secrets.infisical.com
  scope: Namespaced
  names: {kind: InfisicalStaticSecret, plural: infisicalstaticsecrets, singular: infisicalstaticsecret}
  versions:
    - name: v1beta1
      served: true
      storage: true
      schema:
        openAPIV3Schema: {type: object, x-kubernetes-preserve-unknown-fields: true}
`

func staticSecret(name, keys string) string {
	annotations := ""
	if keys != "" {
		annotations = "\n  annotations:\n    lab.alamst.me/required-keys: " + keys
	}
	return fmt.Sprintf(`apiVersion: secrets.infisical.com/v1beta1
kind: InfisicalStaticSecret
metadata:
  name: %s
  namespace: synced%s
spec:
  targets:
    - {kind: Secret, name: %s-keys, namespace: synced, creationPolicy: Orphan}
`, name, annotations, name)
}

func TestAwaitSyncedSecrets(t *testing.T) {
	l, _, _ := newClusterLab(t)
	ensureNamespace(t, l.Kube, "synced")
	if err := l.Kube.Apply([]byte(staticSecretCRD), &bytes.Buffer{}, &bytes.Buffer{}); err != nil {
		t.Fatal(err)
	}
	savedTimeout, savedPoll, savedInterval := awaitTimeout, awaitPoll, crdRetryInterval
	awaitTimeout, awaitPoll, crdRetryInterval = 2*time.Second, time.Second, time.Second
	t.Cleanup(func() { awaitTimeout, awaitPoll, crdRetryInterval = savedTimeout, savedPoll, savedInterval })

	await := func(name, keys string) string {
		dir := l.k8s("apps", name)
		write(t, l.Root, "k8s/apps/"+name+"/infisical-secret.yaml", staticSecret(name, keys))
		return l.awaitSyncedSecrets(dir, nil)
	}

	if got := await("none", "A B"); got != "Infisical has not provided none-keys/A none-keys/B" {
		t.Fatalf("no secret: %q", got)
	}
	if err := l.Kube.CreateSecret("synced", "partial-keys", map[string]string{"A": "1"}); err != nil {
		t.Fatal(err)
	}
	if got := await("partial", "A B"); got != "Infisical has not provided partial-keys/B" {
		t.Fatalf("one key missing: %q", got)
	}
	if err := l.Kube.CreateSecret("synced", "full-keys", map[string]string{"A": "1", "B": "2"}); err != nil {
		t.Fatal(err)
	}
	if got := await("full", "A B"); got != "" {
		t.Fatalf("all keys present: %q", got)
	}
	if got := await("nokeys", ""); got != "its infisical-secret.yaml lists no required-keys" {
		t.Fatalf("no required-keys: %q", got)
	}
}

func TestApplyRetriesWhileItsOwnResourceTypeIsInstalled(t *testing.T) {
	k := newTestKube(t)
	saved := crdRetryInterval
	crdRetryInterval = time.Second
	t.Cleanup(func() { crdRetryInterval = saved })

	manifest := `apiVersion: apiextensions.k8s.io/v1
kind: CustomResourceDefinition
metadata:
  name: widgets.race.example.test
spec:
  group: race.example.test
  scope: Namespaced
  names: {kind: Widget, plural: widgets, singular: widget}
  versions:
    - name: v1
      served: true
      storage: true
      schema:
        openAPIV3Schema: {type: object, x-kubernetes-preserve-unknown-fields: true}
---
apiVersion: race.example.test/v1
kind: Widget
metadata:
  name: w1
  namespace: default
spec: {size: 1}
`
	var out, errOut bytes.Buffer
	if err := k.Apply([]byte(manifest), &out, &errOut); err != nil {
		t.Fatalf("%v\n%s", err, errOut.String())
	}
	if !strings.Contains(errOut.String(), "waiting for resource types to be installed") {
		t.Fatalf("the apply did not race the resource type: %q", errOut.String())
	}
	dyn, err := k.watch.DynamicClient()
	if err != nil {
		t.Fatal(err)
	}
	gvr := schema.GroupVersionResource{Group: "race.example.test", Version: "v1", Resource: "widgets"}
	if _, err := dyn.Resource(gvr).Namespace("default").Get(context.Background(), "w1", metav1.GetOptions{}); err != nil {
		t.Fatal(err)
	}
	out.Reset()
	if err := k.Apply([]byte(manifest), &out, &errOut); err != nil || !strings.Contains(out.String(), "unchanged") {
		t.Fatalf("second apply: %v %q", err, out.String())
	}
}

func TestRotateDB(t *testing.T) {
	l, out, errOut := newClusterLab(t)
	cs, _ := l.Kube.clientset()
	const ns, oldPW = "finance", "old-password"
	ensureNamespace(t, l.Kube, ns)
	if err := l.Kube.CreateSecret(ns, "sure-db", dbSecretData("sure", oldPW)); err != nil {
		t.Fatal(err)
	}
	env := passwordEnv("sure-db")
	ready := &corev1.Probe{
		ProbeHandler:  corev1.ProbeHandler{Exec: &corev1.ExecAction{Command: []string{"pg_isready", "-h", "127.0.0.1", "-U", "sure"}}},
		PeriodSeconds: 2,
	}
	if _, err := cs.AppsV1().StatefulSets(ns).Create(context.Background(), statefulSet("sure-postgres", "postgres:16-alpine", 1, env, ready), metav1.CreateOptions{}); err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"sure-web", "sure-worker"} {
		if _, err := cs.AppsV1().Deployments(ns).Create(context.Background(), deployment(name, env), metav1.CreateOptions{}); err != nil {
			t.Fatal(err)
		}
	}
	wait := func(workload string) {
		if err := l.Kube.RolloutStatus(ns, workload, 5*time.Minute, &bytes.Buffer{}, &bytes.Buffer{}); err != nil {
			t.Fatalf("%s: %v", workload, err)
		}
	}
	wait("sts/sure-postgres")
	wait("deploy/sure-web")
	wait("deploy/sure-worker")

	login := func(pw string) error {
		script := fmt.Sprintf(`PGPASSWORD='%s' psql -h "$(hostname -i)" -U sure -d postgres -tAc 'select 1'`, pw)
		return l.Kube.Exec(ns, "sts/sure-postgres", []string{"sh", "-c", script}, strings.NewReader(""), &bytes.Buffer{})
	}
	if err := login(oldPW); err != nil {
		t.Fatalf("the stand-in database does not accept its own password: %v", err)
	}

	if err := l.RotateDB("sure"); err != nil {
		t.Fatalf("%v\n%s", err, errOut.String())
	}
	newPW := secretValue(t, l.Kube, ns, "sure-db", "POSTGRES_PASSWORD")
	if !regexp.MustCompile(`^[0-9a-f]{48}$`).MatchString(newPW) || newPW == oldPW {
		t.Fatalf("secret was not given a new password (%d chars)", len(newPW))
	}
	if err := login(newPW); err != nil {
		t.Fatalf("the new password does not log in: %v", err)
	}
	if err := login(oldPW); err == nil {
		t.Fatal("the old password still logs in")
	}
	for _, name := range []string{"sure-web", "sure-worker"} {
		d, err := cs.AppsV1().Deployments(ns).Get(context.Background(), name, metav1.GetOptions{})
		if err != nil {
			t.Fatal(err)
		}
		if d.Spec.Template.Annotations["kubectl.kubernetes.io/restartedAt"] == "" {
			t.Fatalf("%s was not restarted", name)
		}
	}
	if strings.Contains(out.String()+errOut.String(), newPW) {
		t.Fatal("the new password was printed")
	}
}

func sectionChecks(t *testing.T, sections []Section, title string) []Check {
	t.Helper()
	for _, s := range sections {
		if s.Title == title {
			return s.Checks
		}
	}
	t.Fatalf("no section %q in %+v", title, sections)
	return nil
}

func TestStatusAndDoctorAgainstRealCluster(t *testing.T) {
	l, _, _ := newClusterLab(t)
	cs, err := l.Kube.lookup.KubernetesClientSet()
	if err != nil {
		t.Fatal(err)
	}
	dc, err := l.Kube.lookup.DynamicClient()
	if err != nil {
		t.Fatal(err)
	}
	ctx := context.Background()
	ensureNamespace(t, l.Kube, "status-it")

	if got := byName(sectionChecks(t, l.Status(), "certificates"), "certificates"); got.Result != Warn || !strings.Contains(got.Detail, "not installed") {
		t.Fatalf("certificates without cert-manager = %+v", got)
	}

	crash := &corev1.Pod{ObjectMeta: metav1.ObjectMeta{Name: "crasher"}, Spec: corev1.PodSpec{Containers: []corev1.Container{{Name: "c", Image: "busybox:1.37", Command: []string{"false"}}}}}
	if _, err := cs.CoreV1().Pods("status-it").Create(ctx, crash, metav1.CreateOptions{}); err != nil {
		t.Fatal(err)
	}
	stuck := deployment("stuck", nil)
	stuck.Spec.Template.Spec.Containers[0].ReadinessProbe = &corev1.Probe{ProbeHandler: corev1.ProbeHandler{Exec: &corev1.ExecAction{Command: []string{"false"}}}}
	if _, err := cs.AppsV1().Deployments("status-it").Create(ctx, stuck, metav1.CreateOptions{}); err != nil {
		t.Fatal(err)
	}

	crd := &unstructured.Unstructured{Object: map[string]any{
		"apiVersion": "apiextensions.k8s.io/v1", "kind": "CustomResourceDefinition",
		"metadata": map[string]any{"name": "certificates.cert-manager.io"},
		"spec": map[string]any{
			"group": "cert-manager.io", "scope": "Namespaced",
			"names": map[string]any{"plural": "certificates", "singular": "certificate", "kind": "Certificate", "listKind": "CertificateList"},
			"versions": []any{map[string]any{"name": "v1", "served": true, "storage": true,
				"schema": map[string]any{"openAPIV3Schema": map[string]any{"type": "object", "x-kubernetes-preserve-unknown-fields": true}}}},
		},
	}}
	crds := dc.Resource(schema.GroupVersionResource{Group: "apiextensions.k8s.io", Version: "v1", Resource: "customresourcedefinitions"})
	if _, err := crds.Create(ctx, crd, metav1.CreateOptions{}); err != nil {
		t.Fatal(err)
	}
	soon := certificate("soon", "True", time.Now().Add(3*24*time.Hour).Format(time.RFC3339))
	soon.SetNamespace("status-it")
	deadline := time.Now().Add(time.Minute)
	for {
		_, err := dc.Resource(certificates).Namespace("status-it").Create(ctx, soon, metav1.CreateOptions{})
		if err == nil {
			break
		}
		if time.Now().After(deadline) {
			t.Fatalf("creating the Certificate: %v", err)
		}
		time.Sleep(time.Second)
	}

	// Between restarts the kubelet reports the crasher either waiting in
	// CrashLoopBackOff or terminated with Error (exit 1); both must FAIL, so
	// the test asks only for the container name.
	want := map[string]string{"status-it/crasher": "c: ", "deployment/status-it/stuck": "ready 0 of 1", "status-it/soon": "ends"}
	deadline = time.Now().Add(3 * time.Minute)
	var sections []Section
	for {
		sections = l.Status()
		var all []Check
		for _, s := range sections {
			all = append(all, s.Checks...)
		}
		done := true
		for name, detail := range want {
			if got := byName(all, name); got.Result != Fail || !strings.Contains(got.Detail, detail) {
				done = false
			}
		}
		if done {
			break
		}
		if time.Now().After(deadline) {
			t.Fatalf("not all problems showed: %+v", sections)
		}
		time.Sleep(3 * time.Second)
	}
	for _, c := range sectionChecks(t, sections, "nodes") {
		if c.Result == Fail {
			t.Fatalf("the node failed: %+v", c)
		}
	}

	write(t, l.Root, "k8s/cluster.env", "K3S_VERSION="+strings.Replace(strings.TrimPrefix(k3sImage[strings.Index(k3sImage, ":"):], ":"), "-k3s", "+k3s", 1)+"\nCLUSTER_VIP=127.0.0.1\n")
	checks := Doctor(l.Root, l.Kube)
	for _, name := range []string{"kubeconfig", "api server", "k3s version"} {
		if got := byName(checks, name); got.Result != OK {
			t.Fatalf("%s = %+v", name, got)
		}
	}
}
