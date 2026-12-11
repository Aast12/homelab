package lab

import (
	"bytes"
	"context"
	"fmt"
	"io"
	"os"
	"regexp"
	"strings"
	"time"

	"github.com/spf13/cobra"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/util/httpstream"
	utilyaml "k8s.io/apimachinery/pkg/util/yaml"
	"k8s.io/cli-runtime/pkg/genericclioptions"
	"k8s.io/cli-runtime/pkg/genericiooptions"
	"k8s.io/client-go/kubernetes"
	"k8s.io/client-go/kubernetes/scheme"
	"k8s.io/client-go/tools/remotecommand"
	"k8s.io/kubectl/pkg/cmd/apply"
	"k8s.io/kubectl/pkg/cmd/delete"
	"k8s.io/kubectl/pkg/cmd/rollout"
	cmdutil "k8s.io/kubectl/pkg/cmd/util"

	corev1 "k8s.io/api/core/v1"
)

const runOnApplySelector = "lab.alamst.me/run-on-apply=true"

var (
	crdRetries       = 30
	crdRetryInterval = 10 * time.Second
	crdMissing       = regexp.MustCompile(`ensure CRDs are installed|could not find the requested resource`)
)

// Kube talks to the cluster the way kubectl does: --kubeconfig, --context,
// KUBECONFIG and the default kubeconfig choose it.
type Kube struct {
	Flags   *genericclioptions.ConfigFlags
	Out     io.Writer
	Err     io.Writer
	factory cmdutil.Factory
}

// NewKube returns a client for the cluster the kubeconfig flags select.
func NewKube(flags *genericclioptions.ConfigFlags, out, errOut io.Writer) *Kube {
	return &Kube{Flags: flags, Out: out, Err: errOut, factory: cmdutil.NewFactory(flags)}
}

func (k *Kube) inNamespace(ns string) *Kube {
	flags := genericclioptions.NewConfigFlags(true)
	flags.KubeConfig, flags.Context, flags.Namespace = k.Flags.KubeConfig, k.Flags.Context, &ns
	return &Kube{Flags: flags, Out: k.Out, Err: k.Err, factory: cmdutil.NewFactory(flags)}
}

// forgetResourceTypes makes the next calls discover the cluster's resource
// types anew, so types installed since the last discovery are found.
func (k *Kube) forgetResourceTypes() {
	flags := genericclioptions.NewConfigFlags(false)
	flags.KubeConfig, flags.Context = k.Flags.KubeConfig, k.Flags.Context
	k.factory = cmdutil.NewFactory(flags)
}

// Clientset returns a typed client for the cluster.
func (k *Kube) Clientset() (kubernetes.Interface, error) {
	return k.factory.KubernetesClientSet()
}

func (k *Kube) streams(out, errOut io.Writer) genericiooptions.IOStreams {
	return genericiooptions.IOStreams{In: strings.NewReader(""), Out: out, ErrOut: errOut}
}

func writeTemp(manifest []byte) (string, error) {
	f, err := os.CreateTemp("", "lab-manifest-*.yaml")
	if err != nil {
		return "", err
	}
	defer f.Close()
	if _, err := f.Write(manifest); err != nil {
		os.Remove(f.Name())
		return "", err
	}
	return f.Name(), nil
}

// Apply applies the manifest client-side, like `kubectl apply -f`, and
// retries while resource types that the manifest itself installs are not
// there yet. Each line kubectl prints goes to out, indented.
func (k *Kube) Apply(manifest []byte, out io.Writer) error {
	for tries := 0; ; tries++ {
		printed, err := k.applyOnce(manifest)
		if err == nil {
			printIndented(out, printed)
			return nil
		}
		printed += err.Error()
		if crdMissing.MatchString(printed) && tries < crdRetries {
			fmt.Fprintln(k.Err, "  waiting for resource types to be installed...")
			time.Sleep(crdRetryInterval)
			k.forgetResourceTypes()
			continue
		}
		fmt.Fprintln(k.Err, strings.TrimRight(printed, "\n"))
		return fmt.Errorf("apply failed")
	}
}

func printIndented(w io.Writer, text string) {
	for _, line := range strings.Split(strings.TrimRight(text, "\n"), "\n") {
		if line != "" {
			fmt.Fprintln(w, "  "+line)
		}
	}
}

func (k *Kube) applyOnce(manifest []byte) (string, error) {
	file, err := writeTemp(manifest)
	if err != nil {
		return "", err
	}
	defer os.Remove(file)
	var buf bytes.Buffer
	flags := apply.NewApplyFlags(k.streams(&buf, &buf))
	cmd := &cobra.Command{Use: "apply"}
	flags.AddFlags(cmd)
	*flags.DeleteFlags.FileNameFlags.Filenames = []string{file}
	opts, err := flags.ToOptions(k.factory, cmd, "lab", nil)
	if err != nil {
		return buf.String(), err
	}
	if err := opts.Validate(); err != nil {
		return buf.String(), err
	}
	err = opts.Run()
	return buf.String(), err
}

// DeleteRunOnApply deletes the objects of the manifest labelled
// lab.alamst.me/run-on-apply=true and waits until they are gone. A Job can't
// be changed in place, so these are created again by the apply that follows.
func (k *Kube) DeleteRunOnApply(manifest []byte) error {
	file, err := writeTemp(manifest)
	if err != nil {
		return err
	}
	defer os.Remove(file)
	flags := delete.NewDeleteFlags("The files that contain the objects to delete.")
	selector, ignore, wait := runOnApplySelector, true, true
	*flags.FileNameFlags.Filenames = []string{file}
	flags.LabelSelector, flags.IgnoreNotFound, flags.Wait = &selector, &ignore, &wait
	f := k.factory
	dyn, err := f.DynamicClient()
	if err != nil {
		return err
	}
	opts, err := flags.ToOptions(dyn, k.streams(io.Discard, io.Discard))
	if err != nil {
		return err
	}
	cmd := &cobra.Command{Use: "delete"}
	cmdutil.AddDryRunFlag(cmd)
	if err := opts.Complete(f, nil, cmd); err != nil {
		return err
	}
	if err := opts.Validate(); err != nil {
		return err
	}
	return opts.RunDelete(f)
}

// SecretValue returns the value of key in a Secret, ok false when the Secret
// or the key is not there.
func (k *Kube) SecretValue(ns, name, key string, timeout time.Duration) (value []byte, ok bool) {
	cs, err := k.Clientset()
	if err != nil {
		return nil, false
	}
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	s, err := cs.CoreV1().Secrets(ns).Get(ctx, name, metav1.GetOptions{})
	if err != nil {
		return nil, false
	}
	v := s.Data[key]
	return v, len(v) > 0
}

// SecretExists reports whether the Secret is there.
func (k *Kube) SecretExists(ns, name string) (bool, error) {
	cs, err := k.Clientset()
	if err != nil {
		return false, err
	}
	_, err = cs.CoreV1().Secrets(ns).Get(context.Background(), name, metav1.GetOptions{})
	if apierrors.IsNotFound(err) {
		return false, nil
	}
	return err == nil, err
}

// CreateSecret creates a Secret holding the given values.
func (k *Kube) CreateSecret(ns, name string, data map[string]string) error {
	cs, err := k.Clientset()
	if err != nil {
		return err
	}
	_, err = cs.CoreV1().Secrets(ns).Create(context.Background(), secretOf(ns, name, data), metav1.CreateOptions{})
	return err
}

// ReplaceSecret replaces an existing Secret with the given values.
func (k *Kube) ReplaceSecret(ns, name string, data map[string]string) error {
	cs, err := k.Clientset()
	if err != nil {
		return err
	}
	_, err = cs.CoreV1().Secrets(ns).Update(context.Background(), secretOf(ns, name, data), metav1.UpdateOptions{})
	return err
}

func secretOf(ns, name string, data map[string]string) *corev1.Secret {
	return &corev1.Secret{
		ObjectMeta: metav1.ObjectMeta{Name: name, Namespace: ns},
		Type:       corev1.SecretTypeOpaque,
		StringData: data,
	}
}

// StatefulSetPasswordSecret returns the name of the Secret that the first
// container of a StatefulSet reads POSTGRES_PASSWORD from, "" when there is
// none or the StatefulSet does not exist.
func (k *Kube) StatefulSetPasswordSecret(ns, name string) (string, error) {
	cs, err := k.Clientset()
	if err != nil {
		return "", err
	}
	sts, err := cs.AppsV1().StatefulSets(ns).Get(context.Background(), name, metav1.GetOptions{})
	if apierrors.IsNotFound(err) {
		return "", nil
	}
	if err != nil {
		return "", err
	}
	containers := sts.Spec.Template.Spec.Containers
	if len(containers) == 0 {
		return "", nil
	}
	for _, e := range containers[0].Env {
		if e.Name == "POSTGRES_PASSWORD" && e.ValueFrom != nil && e.ValueFrom.SecretKeyRef != nil {
			return e.ValueFrom.SecretKeyRef.Name, nil
		}
	}
	return "", nil
}

// ExecStdin runs `sh -c script` in the first pod of a StatefulSet with stdin
// as input. The command's output is discarded and its errors go to Err.
func (k *Kube) ExecStdin(ns, sts, script, stdin string) error {
	cs, err := k.Clientset()
	if err != nil {
		return err
	}
	set, err := cs.AppsV1().StatefulSets(ns).Get(context.Background(), sts, metav1.GetOptions{})
	if err != nil {
		return err
	}
	pods, err := cs.CoreV1().Pods(ns).List(context.Background(), metav1.ListOptions{LabelSelector: metav1.FormatLabelSelector(set.Spec.Selector)})
	if err != nil {
		return err
	}
	if len(pods.Items) == 0 {
		return fmt.Errorf("no pod for statefulset %s", sts)
	}
	pod := pods.Items[0]
	for _, p := range pods.Items {
		if p.Name < pod.Name {
			pod = p
		}
	}
	container := pod.Spec.Containers[0].Name
	if c := pod.Annotations["kubectl.kubernetes.io/default-container"]; c != "" {
		container = c
	}
	req := cs.CoreV1().RESTClient().Post().Resource("pods").Namespace(ns).Name(pod.Name).SubResource("exec").
		VersionedParams(&corev1.PodExecOptions{
			Container: container, Command: []string{"sh", "-c", script},
			Stdin: true, Stdout: true, Stderr: true,
		}, scheme.ParameterCodec)
	cfg, err := k.factory.ToRESTConfig()
	if err != nil {
		return err
	}
	spdy, err := remotecommand.NewSPDYExecutor(cfg, "POST", req.URL())
	if err != nil {
		return err
	}
	ws, err := remotecommand.NewWebSocketExecutor(cfg, "GET", req.URL().String())
	if err != nil {
		return err
	}
	exec, err := remotecommand.NewFallbackExecutor(ws, spdy, httpstream.IsUpgradeFailure)
	if err != nil {
		return err
	}
	return exec.StreamWithContext(context.Background(), remotecommand.StreamOptions{
		Stdin: strings.NewReader(stdin), Stdout: io.Discard, Stderr: k.Err,
	})
}

// RolloutRestart restarts a workload such as "deploy/sure-web", like
// `kubectl rollout restart`.
func (k *Kube) RolloutRestart(ns, workload string) error {
	nk := k.inNamespace(ns)
	opts := rollout.NewRolloutRestartOptions(nk.streams(k.Out, k.Err))
	if err := opts.Complete(nk.factory, &cobra.Command{}, []string{workload}); err != nil {
		return err
	}
	if err := opts.Validate(); err != nil {
		return err
	}
	return opts.RunRestart()
}

// RolloutStatus waits for a rollout to finish, like `kubectl rollout status`.
func (k *Kube) RolloutStatus(ns, workload string, timeout time.Duration) error {
	nk := k.inNamespace(ns)
	opts := rollout.NewRolloutStatusOptions(nk.streams(k.Out, k.Err))
	opts.Timeout = timeout
	if err := opts.Complete(nk.factory, []string{workload}); err != nil {
		return err
	}
	if err := opts.Validate(); err != nil {
		return err
	}
	return opts.Run()
}

// NodeExists reports whether the cluster has a node of that name.
func (k *Kube) NodeExists(name string) bool {
	cs, err := k.Clientset()
	if err != nil {
		return false
	}
	_, err = cs.CoreV1().Nodes().Get(context.Background(), name, metav1.GetOptions{})
	return err == nil
}

// LabelNode sets a label on a node, replacing any value.
func (k *Kube) LabelNode(name, label, value string) error {
	cs, err := k.Clientset()
	if err != nil {
		return err
	}
	patch := fmt.Sprintf(`{"metadata":{"labels":{%q:%q}}}`, label, value)
	_, err = cs.CoreV1().Nodes().Patch(context.Background(), name, "application/merge-patch+json", []byte(patch), metav1.PatchOptions{})
	return err
}

// SyncedTarget describes what an InfisicalStaticSecret needs to have synced.
type SyncedTarget struct {
	Keys    []string
	Targets []string
}

// LiveSyncTargets reads the objects of the manifest from the cluster and
// returns each one's required keys and target Secrets (as namespace/name).
func (k *Kube) LiveSyncTargets(manifest []byte, timeout time.Duration) ([]SyncedTarget, error) {
	f := k.factory
	dyn, err := f.DynamicClient()
	if err != nil {
		return nil, err
	}
	mapper, err := f.ToRESTMapper()
	if err != nil {
		return nil, err
	}
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	var rows []SyncedTarget
	dec := utilyaml.NewYAMLOrJSONDecoder(bytes.NewReader(manifest), 4096)
	for {
		var obj unstructured.Unstructured
		if err := dec.Decode(&obj.Object); err == io.EOF {
			break
		} else if err != nil {
			return nil, err
		}
		if len(obj.Object) == 0 {
			continue
		}
		gvk := obj.GroupVersionKind()
		mapping, err := mapper.RESTMapping(gvk.GroupKind(), gvk.Version)
		if err != nil {
			return nil, err
		}
		live, err := dyn.Resource(mapping.Resource).Namespace(obj.GetNamespace()).Get(ctx, obj.GetName(), metav1.GetOptions{})
		if err != nil {
			return nil, err
		}
		row := SyncedTarget{Keys: strings.Fields(live.GetAnnotations()["lab.alamst.me/required-keys"])}
		targets, _, _ := unstructured.NestedSlice(live.Object, "spec", "targets")
		for _, t := range targets {
			if m, ok := t.(map[string]any); ok {
				ns, _ := m["namespace"].(string)
				name, _ := m["name"].(string)
				row.Targets = append(row.Targets, ns+"/"+name)
			}
		}
		rows = append(rows, row)
	}
	return rows, nil
}
