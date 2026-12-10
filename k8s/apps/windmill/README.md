# Windmill

The official Helm chart runs the Community server and one worker. PostgreSQL holds the workspaces,
encrypted variables, script versions, queued inputs and run history; it is the only volume.
`k8s/lab.sh apply windmill` installs it, creates the database password and the `windmill-superadmin`
Secret once, and runs the `windmill-publish` job, which creates the `homelab` workspace, copies the values of the
`nubank-import` and `briq-import` Secrets into variables, publishes the scripts of `f/finance` and keeps the Secret
`sure-import-token`: a token that can only run `f/finance/sure_import` and read its runs, which the `sure-import`
upload service uses (`kubectl -n windmill logs job/windmill-publish`).

The first dashboard login is `admin@windmill.dev` / `changeme`: replace it.

## Back up and restore

```bash
umask 077
kubectl -n windmill exec windmill-postgres-0 -- pg_dumpall -U windmill > windmill-$(date +%F).sql
```

Restore into a fresh PostgreSQL 17 initialised with `POSTGRES_USER=windmill` and
`POSTGRES_DB=postgres`, with the workers stopped, skipping the role the image already created:

```bash
read -rp 'Dump file: ' dump
read -rp 'New PostgreSQL pod: ' pod
grep -vx 'CREATE ROLE windmill;' "$dump" |
  kubectl -n windmill exec -i "$pod" -- psql -X -v ON_ERROR_STOP=1 -U windmill -d postgres >/dev/null
```

Check pending imports against Sure before starting the workers again.
