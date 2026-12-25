# Application shell (REST + MCP) — slice record

- Date: 2026-12-21
- Status: implemented on `feature/app-shell`
- Base: `feature/knowledge-platform` (content core, media, site projections,
  identity adapters)
- Related: `knowledge-platform.md`, `../acceptance/p1-acceptance.md`

## 1. What this slice is

A vertical shell, not a feature-complete CMS: typed settings, one composition
root, one agentplane application per protocol surface, and a representative
action slice that is identity-gated and typed on both REST and MCP.

```
Settings (CMS_* env)
      │
      ▼
Container ──────────────► storage (PostgreSQL pool | test SQLite)
      │                   identity (local | agentplane)
      │                   media registry, site config
      │                   repositories → services
      ▼
CmsApplications ───────► AsyncApplication("rest")  → FastAPI routes
                         AsyncApplication("mcp")   → MCP tools
                         AsyncApplication("web")   → Jinja pages mounted alongside
      │
      ▼
serve.create_app()        zero-argument uvicorn factory
serve.create_mcp_asgi()   MCP transport factory
```

## 2. Settings

`src/rhosocial/cms/settings.py` keeps the existing identity selector
(`CMS_IDENTITY_SYSTEM`, exactly one system) and adds:

| Group | Variables |
|---|---|
| Identity | `CMS_IDENTITY_SYSTEM` (`local` \| `agentplane`); `local`: `CMS_IDENTITY_SESSION_COOKIE`, `CMS_IDENTITY_SESSION_SECRET` (required), `CMS_IDENTITY_SESSION_TTL/SECURE/SAMESITE/DOMAIN`; `agentplane`: `CMS_IDENTITY_OAUTH_ISSUER/AUDIENCE/JWKS_URI`, `CMS_IDENTITY_RESOURCE` |
| Surfaces | `CMS_ENABLE_WEB` (default 0), `CMS_ENABLE_REST` (default 1), `CMS_ENABLE_MCP` (default 1) — at least one must be on |
| Public address | `CMS_PUBLIC_URL` (absolute http(s); its path is the deployment prefix), `CMS_BIND_HOST`, `CMS_BIND_PORT` |
| Database | `CMS_DB_HOST/PORT/NAME/USER/PASSWORD/SCHEMA` (existing) |
| Pool | `CMS_POOL_MIN_SIZE`, `CMS_POOL_MAX_SIZE`, `CMS_POOL_TIMEOUT` |
| Media | `CMS_MEDIA_PROVIDERS` (csv), `CMS_MEDIA_LOCAL_ROOT`, `CMS_MEDIA_LOCAL_URL_BASE`, `CMS_MEDIA_S3_BUCKET/PREFIX/REGION/ENDPOINT`, `CMS_MEDIA_CDN_BASE_URL` |
| Site | `CMS_SITE_TITLE`, `CMS_SITE_DESCRIPTION`, `CMS_SITE_LANGUAGE` |

`Settings.base_path` is the one place the URL prefix is derived; REST routes and
site links use it, so a `/cms` deployment never drops the prefix.

## 3. Composition root

`src/rhosocial/cms/container.py` is the only module that branches on a
deployment choice:

- `Container.from_settings` selects PostgreSQL storage, the identity adapter,
  the MCP credential source, the media registry, the site config and the
  repository/service set. Every override is a keyword for tests or embedding.
- `AsyncContainer` owns what must be opened and closed: the storage pool
  (`PostgresStorage`, an `AsyncBackendPool` of `AsyncPostgresBackend`
  connections) and, in `local` identity mode, the identity models' own
  connections (`LocalIdentityBootstrap`). The standalone identity tables
  (`users`, `password_auths`, `local_tokens`) are CMS tables: the same database
  and the same schema as the content tables, created by the same provisioning
  plan.
- No domain module knows the identity system's name. The local/agentplane
  switch exists only here; `adapters/identity/access.py` converts the CMS
  principal to agentplane's two shapes (Access resolver and MCP
  `CredentialSource`) without naming a system either. In `local` mode the MCP
  and REST surfaces verify the library's opaque local tokens; in `agentplane`
  mode they verify Keycloak JWTs.

Media: `local` is always registered; `s3` and `cdn` only when enabled. `cdn` is
a delivery layer over the same keys, and only `s3` receives replicas.

## 4. Action slice

Declared once per action in `controllers/*.py`; REST and MCP are generated from
the same `ActionSpec`.

| Action | REST | MCP tool | Scope |
|---|---|---|---|
| `collection.create` | `POST /collections` (201) | `cms_collections_create` | `cms.collections:write` |
| `collection.list` | `GET /collections` | `cms_collections_list` | `cms.collections:read` |
| `document.create` | `POST /documents` (201) | `cms_documents_create` | `cms.documents:write` |
| `document.get` | `GET /documents/{document_id}` | `cms_documents_get` | `cms.documents:read` |
| `document.list` | `GET /documents` | `cms_documents_list` | `cms.documents:read` |
| `document.autosave` | `PUT /documents/{document_id}/draft` | `cms_documents_autosave` | `cms.drafts:write` |
| `document.save` | `POST /documents/{document_id}/versions` (201) | — | `cms.documents:write` |
| `document.version` | `GET /documents/{document_id}/versions/{version}` | — | `cms.documents:read` |
| `document.section` | — | `cms_documents_section` | `cms.documents:read` |
| `document.create_draft` | — | `cms_documents_create_draft` | `cms.documents:write` |
| `suggestion.create` | `POST /documents/{document_id}/suggestions` (201) | `cms_suggestions_create` | `cms.suggestions:write` |
| `document.publish` | `POST /documents/{document_id}/publications` (201) | — | `cms.publications:write` |
| `document.unpublish` | `DELETE /documents/{document_id}/publications/{channel}` | — | `cms.publications:write` |

REST routes live below `<base path>/api/v1`. No input model has a
`user_id`/`subject` field: the actor is `ctx.require_identity().subject`, stamped
by the action.

Reads are audience-filtered: `document.get`, `document.list`,
`document.version` and `document.section` evaluate the document's visibility
against the verified principal (subject plus the group claim) and answer an
invisible document as absent. Audience is not authorization: the scope check
still runs first, and no request field can widen either.

Autosave never creates a version. `document.save` promotes the current working
copy into one immutable version, refusing a draft whose base is no longer the
head (`409 stale_version`) or a stale document revision
(`409 revision_conflict`).

Publishing is REST-only on purpose: binding a version to a public channel is a
management decision, and the MCP face is for drafts and reads. Asking for it on
MCP raises `UnsupportedSurfaceError` (`code = "unsupported"`), never a 404 or an
unknown tool; the same refusal covers the REST-only `document.save` and
`document.version` names.

## 5. Errors

`app/errors.py` maps CMS domain errors to agentplane's semantic errors once
(404 / 409 / 422 / 503), preserving the CMS stable code
(`document_not_found`, `autosave_conflict`, `metadata_invalid`, ...). The
`ErrorMappingFeature` / `AsyncErrorMappingFeature` applies it outermost on every
surface, so adapters stay dumb translators.

## 6. Serving

`src/rhosocial/cms/serve.py`:

- `create_app()` — zero-argument uvicorn factory (`--factory`) reading `CMS_*`,
  mounting REST under the deployment prefix, with a lifespan that opens and
  closes `AsyncContainer`.
- `create_mcp_server()` / `create_mcp_asgi()` — the MCP kernel and its transport.
  MCP is served separately from the REST app because its RFC 9728 metadata must
  live at the origin root.
- `configure_event_loop()` sets the selector loop on Windows (psycopg's async
  driver needs it); it is idempotent and a no-op elsewhere.

## 7. Tests

`tests/test_app_settings.py` and `tests/test_app_shell.py` (22 tests) cover:

- settings: surface flags, at least one surface, base path, media provider
  validation, pool bounds;
- assembly: production storage selection, per-surface inventories, every
  declared binding present as a FastAPI route / MCP tool;
- the same action answering through REST and MCP;
- unauthenticated REST → 401;
- unbound surface → `unsupported`;
- MCP tool schemas carrying no credential/identity field;
- publication pointer switching and deactivation through REST;
- base-URL prefix handling (prefixed route works, bare route is 404, site links
  keep the prefix);
- a real SQLite storage backend: collection and document create/read through
  the REST surface, using the same ActiveRecord repositories as production.

The SQLite fixture (`tests/sqlite_support.py`) applies two test-only model
adaptations (unqualified table names and native JSON handling); production
code is untouched. No live database and no Keycloak are used.

## 8. What remains for the Web editor

The Web surface is mounted when ``CMS_ENABLE_WEB=1``: document list, reading
page, and a single-document editor (text blocks, add/remove/reorder, autosave,
explicit save, publish/unpublish) with browser identity, CSRF-protected forms
and post/redirect/get. Six-language catalogues, RTL support and Babel
formatting are in place. Remaining work:

- The full block editor (WYSIWYG, block palette, drag/drop, undo/redo),
  autosave conflict display.
- Version timeline/diff, suggestion review and accept/reject, visibility
  sharing, preview by language/visibility.
- Read-only public site extras (canonical URL is the document page today; OG,
  JSON-LD and feeds exist, but sitemap/robots/analytics injection do not).
- Media serving for the local provider (the registry is built; the HTTP mount
  is not).
- The copilot panel.

