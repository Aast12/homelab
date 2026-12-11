package lab

import (
	"fmt"
	"time"
)

// Database says where an app's database runs.
type Database struct {
	Namespace   string
	StatefulSet string
	Rollouts    []string
}

var databases = map[string]Database{
	"sure":     {"finance", "sure-postgres", []string{"deploy/sure-web", "deploy/sure-worker"}},
	"windmill": {"windmill", "windmill-postgres", []string{"deploy/windmill-app", "deploy/windmill-workers-default"}},
	"litellm":  {"litellm", "postgres", []string{"deploy/litellm-proxy-backend", "deploy/litellm-proxy-gateway"}},
}

// DatabaseApps returns the apps that have a database, sorted.
func DatabaseApps() []string { return []string{"litellm", "sure", "windmill"} }

func storeDBPassword(app, pw string) map[string]string {
	return map[string]string{"POSTGRES_USER": app, "POSTGRES_PASSWORD": pw}
}

// ensureDBPassword makes an app's database password once, at random, and
// never changes it. An install that predates this keeps the password its
// running database uses.
func (l *Lab) ensureDBPassword(app string) error {
	db, ok := databases[app]
	if !ok {
		return nil
	}
	if exists, err := l.Kube.SecretExists(db.Namespace, app+"-db"); err != nil || exists {
		return err
	}
	old, err := l.Kube.StatefulSetPasswordSecret(db.Namespace, db.StatefulSet)
	if err != nil {
		return err
	}
	var pw string
	if old != "" {
		v, found := l.Kube.SecretValue(db.Namespace, old, "POSTGRES_PASSWORD", 30*time.Second)
		if !found {
			return fmt.Errorf("cannot read the database password of %s from secret %s", db.StatefulSet, old)
		}
		pw = string(v)
	} else {
		pw = randomHex(24)
	}
	if pw == "" {
		return fmt.Errorf("empty database password for %s", db.StatefulSet)
	}
	if err := l.Kube.CreateSecret(db.Namespace, app+"-db", storeDBPassword(app, pw)); err != nil {
		return err
	}
	fmt.Fprintf(l.Out, "  created secret %s-db\n", app)
	return nil
}

const psqlScript = `exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres`

// RotateDB gives an app's database a new password. The database changes
// first, so a failure there leaves everything as it was; the app's workloads
// read the new secret when they restart.
func (l *Lab) RotateDB(app string) error {
	db, ok := databases[app]
	if !ok {
		return fmt.Errorf("no database for %q", app)
	}
	pw := randomHex(24)
	stmt := fmt.Sprintf("ALTER USER CURRENT_USER PASSWORD '%s';\n", pw)
	if err := l.Kube.ExecStdin(db.Namespace, db.StatefulSet, psqlScript, stmt); err != nil {
		return fmt.Errorf("could not change the password in %s; nothing was changed", db.StatefulSet)
	}
	if err := l.Kube.ReplaceSecret(db.Namespace, app+"-db", storeDBPassword(app, pw)); err != nil {
		return fmt.Errorf("the password in %s changed but secret %s-db did not: run `lab db rotate %s` again", db.StatefulSet, app, app)
	}
	for _, w := range db.Rollouts {
		if err := l.Kube.RolloutRestart(db.Namespace, w); err != nil {
			return err
		}
	}
	for _, w := range db.Rollouts {
		if err := l.Kube.RolloutStatus(db.Namespace, w, 10*time.Minute); err != nil {
			return err
		}
	}
	return nil
}
