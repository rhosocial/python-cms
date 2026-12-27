# Deployment

- Date: 2026-12-27
- Scope: schema provisioning
- Related: `src/rhosocial/cms/schema/plan.py` (the ordered plan),
  `scripts/rebuild_schema.py`

## 1. The schema is one ordered plan

The DDL lives in `src/rhosocial/cms/schema/queries/` as named expressions and
its order in `schema/plan.py`. There is **no migration path**: the plan is the
schema, and a deployment applies it with the backend CLI
(`python -m rhosocial.activerecord.backend.impl.postgres named-expression <name>`)
or, for a whole schema at once, with `scripts/rebuild_schema.py`.

The application never issues DDL at runtime.

## 2. Rebuilding a schema

```powershell
$env:PYTHONPATH = "src"
python scripts/rebuild_schema.py                 # prints target and statement counts
python scripts/rebuild_schema.py --print-sql     # prints every statement
python scripts/rebuild_schema.py --confirm       # drops and recreates
```

- Target defaults come from `<BRAND>_CMS_DB_*` (`APP_BRAND` selects the brand);
  every field can be overridden with `--host`, `--port`, `--database`,
  `--user`, `--password`, `--schema`, `--sslmode`.
- The drop walks children first and the create walks the plan order, all in
  **one transaction**: a failure leaves the previous schema untouched.
- `pgvector` is a prerequisite (installing it needs a superuser) and the script
  ensures it; `pg_trgm` is part of the plan.
- `public` and `pg_*` namespaces are refused.

## 3. A rebuild discards content

This project is developed greenfield: a schema change is applied by rebuilding,
and the rows in that schema are discarded by design. There is no upgrade script,
no data migration and no restore step in the deployment.

A deployment that wants a copy of its content can take one with `pg_dump`
where the PostgreSQL client is available; nothing in this repository depends on
it. Media objects live in object storage, not in the schema: a rebuild leaves
them orphaned, and reconciling them is the operator's choice.
