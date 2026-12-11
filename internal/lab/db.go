package lab

import (
	"errors"
	"fmt"
	"maps"
	"slices"
	"strings"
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
func DatabaseApps() []string { return slices.Sorted(maps.Keys(databases)) }

func dbSecretData(app, pw string) map[string]string {
	return map[string]string{"POSTGRES_USER": app, "POSTGRES_PASSWORD": pw}
}

// ensureDBPassword creates the secret holding an app's database login unless
// it exists. The password is the one the app's StatefulSet already reads from
// a secret, else a random one.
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
		v, err := l.Kube.SecretValue(db.Namespace, old, "POSTGRES_PASSWORD")
		if errors.Is(err, errNotThere) {
			return fmt.Errorf("cannot read the database password of %s from secret %s", db.StatefulSet, old)
		}
		if err != nil {
			return err
		}
		pw = string(v)
	} else {
		pw = randomHex(24)
	}
	if err := l.Kube.CreateSecret(db.Namespace, app+"-db", dbSecretData(app, pw)); err != nil {
		return err
	}
	fmt.Fprintf(l.Out, "  created secret %s-db\n", app)
	return nil
}

const psqlScript = `exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres`

// RotateDB sets a new random password in an app's database and in its secret,
// then restarts the app's workloads and waits for them.
func (l *Lab) RotateDB(app string) error {
	db, ok := databases[app]
	if !ok {
		return fmt.Errorf("no database for %q", app)
	}
	pw := randomHex(24)
	stmt := fmt.Sprintf("ALTER USER CURRENT_USER PASSWORD '%s';\n", pw)
	if err := l.Kube.Exec(db.Namespace, "sts/"+db.StatefulSet, []string{"sh", "-c", psqlScript}, strings.NewReader(stmt), l.Err); err != nil {
		return fmt.Errorf("could not change the password in %s; nothing was changed: %w", db.StatefulSet, err)
	}
	if err := l.Kube.ReplaceSecret(db.Namespace, app+"-db", dbSecretData(app, pw)); err != nil {
		return fmt.Errorf("the password in %s changed but secret %s-db did not: run `lab db rotate %s` again: %w", db.StatefulSet, app, app, err)
	}
	for _, w := range db.Rollouts {
		if err := l.Kube.RolloutRestart(db.Namespace, w, l.Out, l.Err); err != nil {
			return err
		}
	}
	for _, w := range db.Rollouts {
		if err := l.Kube.RolloutStatus(db.Namespace, w, 10*time.Minute, l.Out, l.Err); err != nil {
			return err
		}
	}
	return nil
}
