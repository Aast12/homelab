package lab

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"regexp"
	"strings"
	"time"

	"github.com/spf13/cobra"
	corev1 "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	"k8s.io/apimachinery/pkg/api/meta"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/cli-runtime/pkg/genericclioptions"
	"k8s.io/cli-runtime/pkg/genericiooptions"
	"k8s.io/client-go/kubernetes"
	"k8s.io/client-go/kubernetes/scheme"
	"k8s.io/kubectl/pkg/cmd/apply"
	"k8s.io/kubectl/pkg/cmd/delete"
	kexec "k8s.io/kubectl/pkg/cmd/exec"
	"k8s.io/kubectl/pkg/cmd/rollout"
	cmdutil "k8s.io/kubectl/pkg/cmd/util"
)

const (
	runOnApplySelector = "lab.alamst.me/run-on-apply=true"
	callTimeout        = 30 * time.Second
	apiTimeout         = 10 * time.Second
)

var (
	crdRetries       = 30
	crdRetryInterval = 10 * time.Second
	crdMissing       = regexp.MustCompile(`ensure CRDs are installed|could not find the requested resource`)

	errNotThere = errors.New("not there")
)

// Kube talks to the cluster the way kubectl does: --kubeconfig, --context,
// KUBECONFIG and the default kubeconfig choose it.
type Kube struct {
	flags *genericclioptions.ConfigFlags
	// watch and call make requests without a timeout.
	watch cmdutil.Factory
	call  cmdutil.Factory
	// lookup makes requests that time out after callTimeout.
	lookup cmdutil.Factory
}

// NewKube returns a client for the cluster the kubeconfig flags select.
func NewKube(flags *genericclioptions.ConfigFlags) *Kube {
	return &Kube{flags: flags, watch: cmdutil.NewFactory(flags), call: factoryFor(flags, "", true, 0), lookup: factoryFor(flags, "", true, callTimeout)}
}

// factoryFor returns a factory for the cluster and kubeconfig of src, scoped
// to a namespace and, when timeout is not zero, limiting every request to it.
func factoryFor(src *genericclioptions.ConfigFlags, namespace string, persistent bool, timeout time.Duration) cmdutil.Factory {
	flags := genericclioptions.NewConfigFlags(persistent)
	flags.KubeConfig, flags.Context, flags.Namespace = src.KubeConfig, src.Context, &namespace
	if src.CacheDir != nil {
		flags.CacheDir = src.CacheDir
	}
	if timeout > 0 {
		t := timeout.String()
		flags.Timeout = &t
	}
	return cmdutil.NewFactory(flags)
}

func (k *Kube) inNamespace(ns string) cmdutil.Factory {
	return factoryFor(k.flags, ns, true, 0)
}

func (k *Kube) forgetResourceTypes() {
	k.call = factoryFor(k.flags, "", false, 0)
	k.lookup = factoryFor(k.flags, "", false, callTimeout)
}

func (k *Kube) clientset() (kubernetes.Interface, error) {
	return k.watch.KubernetesClientSet()
}

// Kubeconfig returns the kubeconfig files and the context in use, failing when
// there is no usable configuration.
func (k *Kube) Kubeconfig() (files, kubeContext string, err error) {
	loader := k.lookup.ToRawKubeConfigLoader()
	if _, err := loader.ClientConfig(); err != nil {
		return "", "", err
	}
	raw, err := loader.RawConfig()
	if err != nil {
		return "", "", err
	}
	kubeContext = raw.CurrentContext
	if k.flags.Context != nil && *k.flags.Context != "" {
		kubeContext = *k.flags.Context
	}
	if kubeContext == "" {
		return "", "", errors.New("no kubeconfig with a current context: set KUBECONFIG, --kubeconfig or --context")
	}
	files = loader.ConfigAccess().GetDefaultFilename()
	if precedence := loader.ConfigAccess().GetLoadingPrecedence(); len(precedence) > 1 {
		files = strings.Join(precedence, string(os.PathListSeparator))
	}
	return files, kubeContext, nil
}

// ServerVersion asks the API server for its version, waiting up to apiTimeout.
func (k *Kube) ServerVersion() (string, error) {
	info, err := factoryFor(k.flags, "", false, apiTimeout).ToDiscoveryClient()
	if err != nil {
		return "", err
	}
	v, err := info.ServerVersion()
	if err != nil {
		return "", err
	}
	return v.GitVersion, nil
}

func streams(in io.Reader, out, errOut io.Writer) genericiooptions.IOStreams {
	return genericiooptions.IOStreams{In: in, Out: out, ErrOut: errOut}
}

func withTimeout() (context.Context, context.CancelFunc) {
	return context.WithTimeout(context.Background(), callTimeout)
}

// withStdin runs fn with os.Stdin reading manifest.
func withStdin(manifest []byte, fn func() error) error {
	r, w, err := os.Pipe()
	if err != nil {
		return err
	}
	saved := os.Stdin
	os.Stdin = r
	defer func() {
		os.Stdin = saved
		r.Close()
	}()
	go func() {
		w.Write(manifest)
		w.Close()
	}()
	return fn()
}

// Apply applies the manifest client-side, like `kubectl apply -f -`, and
// retries while resource types that the manifest itself installs are not
// there yet. Each line kubectl prints goes to out, indented; errors go to
// errOut.
func (k *Kube) Apply(manifest []byte, out, errOut io.Writer) error {
	for tries := 0; ; tries++ {
		printed, err := k.applyOnce(manifest)
		if err == nil {
			printIndented(out, printed)
			return nil
		}
		printed += err.Error()
		if crdMissing.MatchString(printed) && tries < crdRetries {
			fmt.Fprintln(errOut, "  waiting for resource types to be installed...")
			time.Sleep(crdRetryInterval)
			k.forgetResourceTypes()
			continue
		}
		fmt.Fprintln(errOut, strings.TrimRight(printed, "\n"))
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
	var buf bytes.Buffer
	flags := apply.NewApplyFlags(streams(&bytes.Buffer{}, &buf, &buf))
	cmd := &cobra.Command{Use: "apply"}
	flags.AddFlags(cmd)
	*flags.DeleteFlags.FileNameFlags.Filenames = []string{"-"}
	err := withStdin(manifest, func() error {
		opts, err := flags.ToOptions(k.call, cmd, "lab", nil)
		if err != nil {
			return err
		}
		if err := opts.Validate(); err != nil {
			return err
		}
		return opts.Run()
	})
	return buf.String(), err
}

// DeleteRunOnApply deletes the objects of the manifest labelled
// lab.alamst.me/run-on-apply=true and waits until they are gone. Objects or
// resource types that do not exist are not an error.
func (k *Kube) DeleteRunOnApply(manifest []byte) error {
	flags := delete.NewDeleteFlags("The files that contain the objects to delete.")
	selector, ignore, wait := runOnApplySelector, true, true
	*flags.FileNameFlags.Filenames = []string{"-"}
	flags.LabelSelector, flags.IgnoreNotFound, flags.Wait = &selector, &ignore, &wait
	err := withStdin(manifest, func() error {
		dyn, err := k.watch.DynamicClient()
		if err != nil {
			return err
		}
		opts, err := flags.ToOptions(dyn, streams(&bytes.Buffer{}, io.Discard, io.Discard))
		if err != nil {
			return err
		}
		cmd := &cobra.Command{Use: "delete"}
		cmdutil.AddDryRunFlag(cmd)
		if err := opts.Complete(k.watch, nil, cmd); err != nil {
			return err
		}
		if err := opts.Validate(); err != nil {
			return err
		}
		return opts.RunDelete(k.watch)
	})
	if apierrors.IsNotFound(err) || meta.IsNoMatchError(err) {
		return nil
	}
	return err
}

// SecretValue returns the value of key in a Secret. The error wraps
// errNotThere when the Secret or the key is not there, and is any other error
// the API returned otherwise.
func (k *Kube) SecretValue(ns, name, key string) ([]byte, error) {
	cs, err := k.clientset()
	if err != nil {
		return nil, err
	}
	ctx, cancel := withTimeout()
	defer cancel()
	s, err := cs.CoreV1().Secrets(ns).Get(ctx, name, metav1.GetOptions{})
	if apierrors.IsNotFound(err) {
		return nil, fmt.Errorf("secret %s/%s: %w", ns, name, errNotThere)
	}
	if err != nil {
		return nil, err
	}
	if len(s.Data[key]) == 0 {
		return nil, fmt.Errorf("secret %s/%s has no %s: %w", ns, name, key, errNotThere)
	}
	return s.Data[key], nil
}

// SecretExists reports whether the Secret is there.
func (k *Kube) SecretExists(ns, name string) (bool, error) {
	cs, err := k.clientset()
	if err != nil {
		return false, err
	}
	ctx, cancel := withTimeout()
	defer cancel()
	_, err = cs.CoreV1().Secrets(ns).Get(ctx, name, metav1.GetOptions{})
	if apierrors.IsNotFound(err) {
		return false, nil
	}
	return err == nil, err
}

// CreateSecret creates a Secret holding the given values.
func (k *Kube) CreateSecret(ns, name string, data map[string]string) error {
	cs, err := k.clientset()
	if err != nil {
		return err
	}
	ctx, cancel := withTimeout()
	defer cancel()
	_, err = cs.CoreV1().Secrets(ns).Create(ctx, secretOf(ns, name, data), metav1.CreateOptions{})
	return err
}

// ReplaceSecret replaces an existing Secret with the given values.
func (k *Kube) ReplaceSecret(ns, name string, data map[string]string) error {
	cs, err := k.clientset()
	if err != nil {
		return err
	}
	ctx, cancel := withTimeout()
	defer cancel()
	_, err = cs.CoreV1().Secrets(ns).Update(ctx, secretOf(ns, name, data), metav1.UpdateOptions{})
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
	cs, err := k.clientset()
	if err != nil {
		return "", err
	}
	ctx, cancel := withTimeout()
	defer cancel()
	sts, err := cs.AppsV1().StatefulSets(ns).Get(ctx, name, metav1.GetOptions{})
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

// Exec runs a command in a pod of a workload such as "sts/name", like
// `kubectl exec`, with stdin as input. The command's output is discarded and
// its errors go to errOut.
func (k *Kube) Exec(ns, workload string, command []string, stdin io.Reader, errOut io.Writer) error {
	cmd := &cobra.Command{Use: "exec"}
	cmdutil.AddPodRunningTimeoutFlag(cmd, time.Minute)
	opts := &kexec.ExecOptions{
		StreamOptions: kexec.StreamOptions{Stdin: true, Quiet: true, IOStreams: streams(stdin, io.Discard, errOut)},
		Executor:      &kexec.DefaultRemoteExecutor{},
	}
	if err := opts.Complete(k.inNamespace(ns), cmd, append([]string{workload}, command...), 1); err != nil {
		return err
	}
	opts.Config.GroupVersion, opts.Config.APIPath = &corev1.SchemeGroupVersion, "/api"
	opts.Config.NegotiatedSerializer = scheme.Codecs.WithoutConversion()
	if err := opts.Validate(); err != nil {
		return err
	}
	return opts.Run()
}

// RolloutRestart restarts a workload such as "deploy/sure-web", like
// `kubectl rollout restart`.
func (k *Kube) RolloutRestart(ns, workload string, out, errOut io.Writer) error {
	opts := rollout.NewRolloutRestartOptions(streams(&bytes.Buffer{}, out, errOut))
	if err := opts.Complete(k.inNamespace(ns), &cobra.Command{}, []string{workload}); err != nil {
		return err
	}
	if err := opts.Validate(); err != nil {
		return err
	}
	return opts.RunRestart()
}

// RolloutStatus waits for a rollout to finish, like `kubectl rollout status`.
func (k *Kube) RolloutStatus(ns, workload string, timeout time.Duration, out, errOut io.Writer) error {
	opts := rollout.NewRolloutStatusOptions(streams(&bytes.Buffer{}, out, errOut))
	opts.Timeout = timeout
	if err := opts.Complete(k.inNamespace(ns), []string{workload}); err != nil {
		return err
	}
	if err := opts.Validate(); err != nil {
		return err
	}
	return opts.Run()
}

// NodeExists reports whether the cluster has a node of that name.
func (k *Kube) NodeExists(name string) (bool, error) {
	cs, err := k.clientset()
	if err != nil {
		return false, err
	}
	ctx, cancel := withTimeout()
	defer cancel()
	_, err = cs.CoreV1().Nodes().Get(ctx, name, metav1.GetOptions{})
	if apierrors.IsNotFound(err) {
		return false, nil
	}
	return err == nil, err
}

// ClusterNode is what a node of the cluster reports about its machine.
type ClusterNode struct {
	Name, OSImage, Arch string
}

// ClusterNodes lists the nodes of the cluster, waiting up to timeout.
func (k *Kube) ClusterNodes(timeout time.Duration) ([]ClusterNode, error) {
	cs, err := k.lookup.KubernetesClientSet()
	if err != nil {
		return nil, err
	}
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	list, err := cs.CoreV1().Nodes().List(ctx, metav1.ListOptions{})
	if err != nil {
		return nil, err
	}
	nodes := []ClusterNode{}
	for _, n := range list.Items {
		nodes = append(nodes, ClusterNode{n.Name, n.Status.NodeInfo.OSImage, n.Status.NodeInfo.Architecture})
	}
	return nodes, nil
}

// LabelNode sets a label on a node, replacing any value.
func (k *Kube) LabelNode(name, label, value string) error {
	cs, err := k.clientset()
	if err != nil {
		return err
	}
	ctx, cancel := withTimeout()
	defer cancel()
	patch := fmt.Sprintf(`{"metadata":{"labels":{%q:%q}}}`, label, value)
	_, err = cs.CoreV1().Nodes().Patch(ctx, name, "application/merge-patch+json", []byte(patch), metav1.PatchOptions{})
	return err
}

// SyncedTarget describes what an InfisicalStaticSecret needs to have synced.
type SyncedTarget struct {
	Keys    []string
	Targets []string
}

// LiveSyncTargets reads the objects of the manifest from the cluster, like
// `kubectl get -f -`, and returns each one's required keys and target Secrets
// (as namespace/name).
func (k *Kube) LiveSyncTargets(manifest []byte) ([]SyncedTarget, error) {
	k.forgetResourceTypes()
	ns, _, err := k.lookup.ToRawKubeConfigLoader().Namespace()
	if err != nil {
		return nil, err
	}
	infos, err := k.lookup.NewBuilder().Unstructured().
		NamespaceParam(ns).DefaultNamespace().
		Stream(bytes.NewReader(manifest), "manifest").
		Flatten().Latest().Do().Infos()
	if err != nil {
		return nil, err
	}
	var rows []SyncedTarget
	for _, info := range infos {
		live, ok := info.Object.(*unstructured.Unstructured)
		if !ok {
			continue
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
