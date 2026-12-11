// Command lab sets up and deploys the homelab k3s cluster from a laptop.
package main

import (
	"errors"
	"fmt"
	"os"
	"slices"

	"github.com/Aast12/homelab/internal/lab"
	"github.com/spf13/cobra"
	"k8s.io/cli-runtime/pkg/genericclioptions"
)

type usageError struct{ error }

func usage(args cobra.PositionalArgs) cobra.PositionalArgs {
	return func(cmd *cobra.Command, a []string) error {
		if err := args(cmd, a); err != nil {
			return usageError{err}
		}
		return nil
	}
}

func group(cmd *cobra.Command) *cobra.Command {
	cmd.Args = cobra.ArbitraryArgs
	cmd.RunE = func(c *cobra.Command, args []string) error {
		if len(args) > 0 {
			return usageError{fmt.Errorf("unknown command %q for %q", args[0], c.CommandPath())}
		}
		return c.Help()
	}
	return cmd
}

func main() {
	root := newRoot()
	cmd, err := root.ExecuteC()
	if err == nil {
		return
	}
	var ue usageError
	var ee *lab.ExitError
	switch {
	case errors.As(err, &ue):
		fmt.Fprintf(os.Stderr, "lab: %v\n\n%s", err, cmd.UsageString())
		os.Exit(2)
	case errors.As(err, &ee):
		os.Exit(ee.Code)
	default:
		fmt.Fprintf(os.Stderr, "lab: %v\n", err)
		os.Exit(1)
	}
}

func newRoot() *cobra.Command {
	flags := genericclioptions.NewConfigFlags(true)
	newLab := func() (*lab.Lab, error) {
		wd, err := os.Getwd()
		if err != nil {
			return nil, err
		}
		root, err := lab.FindRepo(wd)
		if err != nil {
			return nil, err
		}
		return &lab.Lab{Root: root, Kube: lab.NewKube(flags, os.Stdout, os.Stderr), Out: os.Stdout, Err: os.Stderr}, nil
	}

	root := &cobra.Command{
		Use:           "lab",
		Short:         "Set up and deploy the homelab k3s cluster",
		Long:          "Sets up and deploys the k3s cluster. Runs from your laptop, reads k8s/cluster.env,\nreaches nodes over SSH and the cluster with the kubeconfig kubectl would use.",
		SilenceUsage:  true,
		SilenceErrors: true,
	}
	group(root)
	root.PersistentFlags().StringVar(flags.KubeConfig, "kubeconfig", "", "Path to the kubeconfig file to use")
	root.PersistentFlags().StringVar(flags.Context, "context", "", "The name of the kubeconfig context to use")
	root.SetFlagErrorFunc(func(_ *cobra.Command, err error) error { return usageError{err} })
	root.CompletionOptions.HiddenDefaultCmd = false

	node := group(&cobra.Command{Use: "node", Short: "Manage the machines of the cluster"})
	media := false
	add := &cobra.Command{
		Use:   "add <server|agent> <ssh-target>",
		Short: "Install k3s on a machine, or update it",
		Long: "Install k3s on a machine (or update it). `server` is the control-plane node, the\n" +
			"machine at K3S_SERVER; `agent` is a worker node, every other machine.",
		Args: usage(func(cmd *cobra.Command, args []string) error {
			if err := cobra.ExactArgs(2)(cmd, args); err != nil {
				return err
			}
			if args[0] != "server" && args[0] != "agent" {
				return fmt.Errorf("node type must be server or agent, not %q", args[0])
			}
			return nil
		}),
		ValidArgs: []string{"server", "agent"},
		RunE: func(_ *cobra.Command, args []string) error {
			l, err := newLab()
			if err != nil {
				return err
			}
			return l.AddNode(args[0], media, args[1])
		},
	}
	add.Flags().BoolVar(&media, "media", false, "mark the node as one that holds the media library at /data")
	node.AddCommand(add)

	strict := false
	apply := &cobra.Command{
		Use:   "apply [app ...]",
		Short: "Apply namespaces, infrastructure and apps",
		Long: "Apply namespaces, infrastructure and the apps in k8s/apps (all of them, or the ones\n" +
			"named). Anything whose secrets.env is missing or incomplete is skipped, and so is\n" +
			"an app that reads secrets from Infisical while infra/infisical-operator is not\n" +
			"configured or Infisical has not yet provided them; --strict stops instead.",
		Args: usage(cobra.ArbitraryArgs),
		ValidArgsFunction: func(*cobra.Command, []string, string) ([]string, cobra.ShellCompDirective) {
			l, err := newLab()
			if err != nil {
				return nil, cobra.ShellCompDirectiveNoFileComp
			}
			apps, _ := l.ListApps()
			return apps, cobra.ShellCompDirectiveNoFileComp
		},
		RunE: func(_ *cobra.Command, args []string) error {
			l, err := newLab()
			if err != nil {
				return err
			}
			return l.Apply(strict, args)
		},
	}
	apply.Flags().BoolVar(&strict, "strict", false, "stop if anything is not configured")

	db := group(&cobra.Command{Use: "db", Short: "Manage the apps' databases"})
	rotate := &cobra.Command{
		Use:   "rotate <" + "sure|windmill|litellm" + ">",
		Short: "Give an app's database a new password",
		Long:  "Give the app's database a new random password and restart the app's workloads\nthat read it.",
		Args: usage(func(cmd *cobra.Command, args []string) error {
			if err := cobra.ExactArgs(1)(cmd, args); err != nil {
				return err
			}
			if !slices.Contains(lab.DatabaseApps(), args[0]) {
				return fmt.Errorf("%q has no database; use one of %v", args[0], lab.DatabaseApps())
			}
			return nil
		}),
		ValidArgs: lab.DatabaseApps(),
		RunE: func(_ *cobra.Command, args []string) error {
			l, err := newLab()
			if err != nil {
				return err
			}
			return l.RotateDB(args[0])
		},
	}
	db.AddCommand(rotate)

	root.AddCommand(node, apply, db)
	return root
}
