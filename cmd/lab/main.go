// Command lab sets up and deploys the homelab k3s cluster from a laptop.
package main

import (
	"errors"
	"fmt"
	"os"
	"os/exec"
	"strings"

	"github.com/Aast12/homelab/internal/lab"
	"github.com/spf13/cobra"
	"k8s.io/cli-runtime/pkg/genericclioptions"
)

func main() {
	root := newRoot()
	ran := false
	root.PersistentPreRun = func(*cobra.Command, []string) { ran = true }
	cmd, err := root.ExecuteC()
	if err == nil {
		return
	}
	var exit *exec.ExitError
	switch {
	case errors.As(err, &exit) && exit.ExitCode() > 0:
		os.Exit(exit.ExitCode())
	case !ran:
		fmt.Fprintf(os.Stderr, "lab: %v\n\n%s", err, cmd.UsageString())
		os.Exit(2)
	default:
		fmt.Fprintf(os.Stderr, "lab: %v\n", err)
		os.Exit(1)
	}
}

func group(cmd *cobra.Command) *cobra.Command {
	cmd.Args = cobra.NoArgs
	cmd.RunE = func(c *cobra.Command, _ []string) error { return c.Help() }
	return cmd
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
		return &lab.Lab{Root: root, Kube: lab.NewKube(flags), Out: os.Stdout, Err: os.Stderr}, nil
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

	node := group(&cobra.Command{Use: "node", Short: "Manage the machines of the cluster"})
	media := false
	add := &cobra.Command{
		Use:   "add <server|agent> <ssh-target>",
		Short: "Install k3s on a machine, or update it",
		Long: "Install k3s on a machine (or update it). `server` is the control-plane node, the\n" +
			"machine at K3S_SERVER; `agent` is a worker node, every other machine.",
		Args: func(cmd *cobra.Command, args []string) error {
			if err := cobra.ExactArgs(2)(cmd, args); err != nil {
				return err
			}
			if args[0] != "server" && args[0] != "agent" {
				return fmt.Errorf("node type must be server or agent, not %q", args[0])
			}
			return nil
		},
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

	checkMedia := false
	check := &cobra.Command{
		Use:   "check <ssh-target>",
		Short: "Tell what a new machine still needs before node add",
		Long: "Log in to the machine over SSH with your key and read what k3s needs: sudo, systemd,\n" +
			"curl, cgroup memory, a free address, time sync and more. Changes nothing on the\n" +
			"machine. Exits 1 when something stops node add or k3s from working.",
		Args: cobra.ExactArgs(1),
		RunE: func(_ *cobra.Command, args []string) error {
			l, err := newLab()
			if err != nil {
				return err
			}
			checks, err := l.CheckNode(args[0], checkMedia)
			if err != nil {
				return err
			}
			lab.PrintChecks(os.Stdout, checks)
			if n := lab.CountFailed(checks); n > 0 {
				return fmt.Errorf("checks failed: %d", n)
			}
			return nil
		},
	}
	check.Flags().BoolVar(&checkMedia, "media", false, "also check /data, for a node that holds the media library")
	node.AddCommand(check)

	core := group(&cobra.Command{Use: "core", Short: "Set up the core host (Blocky, Traefik, Glance, Home Assistant)"})
	coreRepo := lab.DefaultCoreRepo
	coreCheck := &cobra.Command{
		Use:   "check <ssh-target>",
		Short: "Tell what a machine still needs before core setup",
		Long: "Log in to the machine over SSH with your key and read what core/setup.sh needs: sudo,\n" +
			"Docker and Compose, the clone and its core/.env, PI_IP, free ports and more. Changes\n" +
			"nothing on the machine. Exits 1 when something stops setup or the core services.",
		Args: cobra.ExactArgs(1),
		RunE: func(_ *cobra.Command, args []string) error {
			l, err := newLab()
			if err != nil {
				return err
			}
			checks, err := l.CheckCore(args[0], coreRepo)
			if err != nil {
				return err
			}
			lab.PrintChecks(os.Stdout, checks)
			if n := lab.CountFailed(checks); n > 0 {
				return fmt.Errorf("checks failed: %d", n)
			}
			return nil
		},
	}
	coreSetup := &cobra.Command{
		Use:   "setup <ssh-target>",
		Short: "Run core/setup.sh on the machine",
		Long: "Run core/setup.sh from the clone on the machine over SSH, interactively so sudo can\n" +
			"ask for a password, and exit with its exit status. Pulls and copies nothing.",
		Args: cobra.ExactArgs(1),
		RunE: func(_ *cobra.Command, args []string) error {
			l, err := newLab()
			if err != nil {
				return err
			}
			return l.SetupCore(args[0], coreRepo)
		},
	}
	for _, c := range []*cobra.Command{coreCheck, coreSetup} {
		c.Flags().StringVar(&coreRepo, "repo", lab.DefaultCoreRepo, "path of the clone on the machine (relative paths start in the ssh user's home)")
		core.AddCommand(c)
	}

	strict := false
	apply := &cobra.Command{
		Use:   "apply [app ...]",
		Short: "Apply namespaces, infrastructure and apps",
		Long: "Apply namespaces, infrastructure and the apps in k8s/apps (all of them, or the ones\n" +
			"named). Anything whose secrets.env is missing or incomplete is skipped, and so is\n" +
			"an app that reads secrets from Infisical while infra/infisical-operator is not\n" +
			"configured or Infisical has not yet provided them; --strict stops instead.",
		Args: cobra.ArbitraryArgs,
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
	dbApps := lab.DatabaseApps()
	rotate := &cobra.Command{
		Use:       "rotate <" + strings.Join(dbApps, "|") + ">",
		Short:     "Give an app's database a new password",
		Long:      "Give the app's database a new random password and restart the app's workloads\nthat read it.",
		Args:      cobra.ExactArgs(1),
		ValidArgs: dbApps,
		RunE: func(_ *cobra.Command, args []string) error {
			l, err := newLab()
			if err != nil {
				return err
			}
			return l.RotateDB(args[0])
		},
	}
	db.AddCommand(rotate)

	doctor := &cobra.Command{
		Use:   "doctor",
		Short: "Check that this machine is ready to run lab against the cluster",
		Args:  cobra.NoArgs,
		RunE: func(*cobra.Command, []string) error {
			wd, err := os.Getwd()
			if err != nil {
				return err
			}
			checks := lab.Doctor(wd, lab.NewKube(flags))
			lab.PrintChecks(os.Stdout, checks)
			if n := lab.CountFailed(checks); n > 0 {
				return fmt.Errorf("checks failed: %d", n)
			}
			return nil
		},
	}

	status := &cobra.Command{
		Use:   "status",
		Short: "Show how the cluster is right now",
		Long:  "Shows the nodes, the pods and workloads that are not healthy, the certificates\nthat are expired, not Ready or overdue for renewal, and the folders apply would skip.\nOnly reads. Exits 1 when anything has failed.",
		Args:  cobra.NoArgs,
		RunE: func(*cobra.Command, []string) error {
			l, err := newLab()
			if err != nil {
				return err
			}
			sections := l.Status()
			lab.PrintSections(os.Stdout, sections)
			if n := lab.StatusFailed(sections); n > 0 {
				return fmt.Errorf("checks failed: %d", n)
			}
			return nil
		},
	}

	root.AddCommand(node, core, apply, db, doctor, status)
	return root
}
