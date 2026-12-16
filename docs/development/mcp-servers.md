# MCP Servers for AI-Assisted Development

This document describes the Model Context Protocol (MCP) servers configured for
OpenCode in this repository, how to (re)install them, their security posture,
and how they were validated.

Audit/initial setup: 2026-11-16, OpenCode v2.2.5. Updated 2026-11-17 (`github` server added).
Updated 2026-11-19 (the local override is merged, not rewritten — #1637).

Current policy: controller-managed coding workers use Grounded Docs for versioned documentation, ORM Lens for static analysis and Playwright for browser interaction. Context7 and MUI MCP are retired from the shared configuration. The authenticated GitHub, database and SonarQube integrations below remain for authorized local development only; the controller excludes them from delegated jobs. Existing local overrides that explicitly configure retired documentation servers must be cleaned up by their owner.

## Summary

| Server | Version | Transport | Config scope | Purpose |
|--------|---------|-----------|--------------|---------|
| `playwright` | `@playwright/mcp@0.0.85` | stdio (npx) | global + repo base | Browser automation: UI smoke tests, console/network inspection |
| `grounded_docs` | Deployment-managed exact-version index | internal MCP | runner system policy / explicit local opt-in | Read-only framework and standards documentation; no arbitrary URL fetching |
| `orm-lens` | `orm-lens[mcp]==1.18.0` | stdio (venv) | repo base + local venv | Static Django ORM analysis: models, relations, N+1, indexes — no DB, no Django boot |
| `github` | official `github-mcp-server` `v2.2.0` (GHCR image) | stdio (Docker) | repo base (committed) | GitHub issues, PRs, commits, code search, releases; auth via the local `gh` CLI token |
| `postgres` | `@yawlabs/postgres-mcp@0.13.13` | stdio (npx) | local override (DSN) | Dev-database schema inspection, read-only SQL, EXPLAIN, index/health checks |
| `sonarqube` | SonarQube Cloud hosted service | remote HTTPS (user token header) | repo base (committed) + per-host token file | Quality gates, issues, rules and measures for MrMap (read-only) |

Pinned versions match the installed stack: `backend/.requirements/base.txt`
(Django 6.0.8) and `frontend/package-lock.json` (react-admin 5.15.5,
@mui/material 9.5.0, @mui/x-data-grid 9.16.0). Note: the stack currently runs
**Django 6.0.8**, not 5.2.

## Configuration locations (two-tier model)

- **Committed base — `opencode.json` (repo root)**: every secret-free server:
  the hosted `sonarqube` integration (its entry
  only *references* `~/.config/opencode/sonar-token` through `{file:…}`, the
  token itself is not in the file), the `github` server, `orm-lens`,
  `playwright`, and a *disabled*
  `postgres` stub that reads `{env:MRMAP_MCP_DATABASE_URL}`. Because it is a
  tracked file, **every clone, worktree and host gets these servers
  automatically**. Controller-managed agents use a filtered configuration; authenticated integrations are not available to them. Grounded Docs is injected by the deployment, not hardcoded here.
- **Local per-host override — `.opencode/opencode.json`**: mode 600, matched by
  the committed `.gitignore` (`/.opencode/`), and *the host's own file*: model
  and provider selection, the context and output limits of a locally served
  model, compaction, permissions and the MCP servers someone switched off on
  purpose all live here. `scripts/mcp-setup.sh` **merges** the one enabled
  `postgres` entry with the dev-only read-only DSN into it and carries every
  other setting over — see "The local override is merged, not rewritten".
  OpenCode merges this file over the base and a same-named server entry is
  *replaced wholesale* by the local one — that is how the stub gets enabled, and
  why the script replaces that one entry wholesale too. Never put credentials
  into the tracked `opencode.json`.
- **Global**: `~/.config/opencode/opencode.jsonc` → `mcp.servers.playwright`
  (backup `…bak-20261116`). Optional convenience for sessions *outside* the
  repo; inside the repo the project entry wins (same name → no duplicate).
- `/etc/opencode/opencode.jsonc` is OTA-managed (provides the `gedaechtnis`
  memory MCP) — do not edit; OTA rewrites it.
- Cline/Agent-Orchestrator settings (`~/.cline/...cline_mcp_settings.json`)
  were left untouched (empty, as found).

OpenCode merges configs root-down: global `<` repo `opencode.json` `<` repo
`.opencode/opencode.json`. Config changes are hot-reloaded; force with
`/reload` in the TUI. Verify with `/mcps` (authoritative; the CLI
`opencode mcp list` only shows the servers of the *current* directory's
config layers) or the service log
((`grep 'mcp connected' ~/.local/share/opencode/log/opencode.log`).

### SonarQube Cloud token (per host, outside Git)

The hosted SonarQube MCP server authenticates with a **SonarQube Cloud user
token** in the `Authorization` header. OAuth is not an option for this client:
Sonar accepts it only from clients that send a Client ID Metadata Document and
that are on its own allowlist (ChatGPT, Claude, Claude Code, Codex, Cursor,
Copilot desktop, VS Code, Zed). OpenCode is not on that list, so every OAuth
attempt stops before a sign-in is possible:

```text
WARN mcp http authentication rejected status=401 origin=https://api.sonarcloud.io
WARN mcp connect failed server=sonarqube status=needs_auth
     error="MCP server \"https://api.sonarcloud.io/mcp\" requires a login before it can register a client"
```

Create the token in SonarQube Cloud (user icon → *My Account* → *Security* →
*Generate New Token*; a **user** token, not a project/analysis token — the
`SONAR_TOKEN` the pre-push Sonar launcher injects is an analysis token and does
not work here) and store it as one file per host and user:

```bash
umask 077 && printf '%s' '<token>' > ~/.config/opencode/sonar-token
```

`printf '%s'` on purpose: a trailing newline would be sent inside the header.
`opencode.json` reads the file through `{file:…}`, so the tracked config stays
secret-free and every worktree and agent on the host shares one token. A missing
file is harmless — the value substitutes to empty, the endpoint answers `401`
and `/mcps` shows the server as not connected; the other servers are unaffected.
`scripts/mcp-setup.sh` reports the file (and a trailing newline in it) but never
writes token material.

The organization is not pinned with `SONARQUBE_ORG`: `list_organizations` answers
`mrmap-community` for this account, and the org-aware tools take `organization` as
an argument — `search_sonar_issues_in_projects` refuses with `Organization is
required` without it, while `get_project_quality_gate_status` answers from the
`projectKey` alone. Leaving the header out keeps the base config valid for other
Sonar organizations.
`SONARQUBE_READ_ONLY: "true"` keeps the write tools refused server-side
independent of the token's own permissions. US-region organizations need
`https://api.sonarqube.us/mcp` — a per-host override in `.opencode/opencode.json`
(repeat `type` and `url`: a same-named entry replaces the base entry wholesale).

## Installation / reproduction

**New host / new checkout — one command:**

```bash
cd <checkout> && ./scripts/mcp-setup.sh
```

It installs orm-lens (`orm-lens[mcp]==1.18.0` into `~/.venvs/orm-lens`),
checks node and the SonarQube token file (it never writes token material),
ensures the read-only DB role, (re)starts the loopback forwarder for the
slot's postgis container and merges the `postgres` entry into the local
override, keeping whatever else that file holds. It reads the slot **by key
name and never sources `.env`**: that file is written for django-environ, whose
documented list separator `;` is a command separator for bash, so sourcing it
died on every slot which set `DJANGO_ALLOWED_HOST_DEFAULTS` the documented way
(#1434). `COMPOSE_PROJECT_NAME`, `DB_USER` and the database name (`POSTGRES_DB`,
the key `docker-compose.yml` uses) come from that file where it declares them and
from the postgis container's own environment where it does not — a deployment
keeps the user in `docker/backend/.mrmap.env` and no slot carries a database key
beyond `POSTGRES_DB`. Idempotent: a re-run updates that entry and changes no
other byte of it. Options:
`MRMAP_MCP_NO_DB=1` (host without the dev stack: the DB steps are skipped and
an existing override is left exactly as it is), `MRMAP_MCP_PORT=NNN`
(forwarder port). Requirements: `python3`, Docker + running slot stack for
the postgres part; Node >= 18 for `playwright`/`postgres` (npx); Docker + an
authenticated `gh` CLI for `github` (nothing to install — the pinned GHCR
image pulls on first use, the token comes from the gh keyring). ORM Lens requires only Python/venv. Grounded Docs requires an operator-provided MCP endpoint.

<details>
<summary>What the script does, step by step (manual reproduction)</summary>

```bash
# 1. Grounded Docs: provision the approved endpoint in local config if available. GitHub needs no
#    install: Docker image ghcr.io/github/github-mcp-server:v2.2.0 is pulled
#    on first use and needs only `gh auth login` on the host.

# 2. ORM Lens (isolated venv; static analyzer, does not touch the repo venv)
python3 -m venv ~/.venvs/orm-lens
~/.venvs/orm-lens/bin/pip install "orm-lens[mcp]==1.18.0"

# 3. Playwright MCP + Postgres MCP need no install: `npx -y <pkg>@<pinned>`
#    fetches on first use. Node.js >= 18 required (nvm node 22.23.3 here).
#    Playwright uses the cached Chromium in ~/.cache/ms-playwright
#    (chromium-1254); refresh with:
npx -y @playwright/mcp@0.0.85 --version   # probe only

# 4. Dev PostgreSQL access (read-only role + loopback proxy)
#    Read the slot by key name instead of sourcing it: .env is written for
#    django-environ, whose documented list separator ";" is a command separator
#    for bash, so `set -a; . ./.env` dies on the values the backend parses
#    correctly (#1434). Where the slot declares nothing, the container answers.
PG=mrmap-postgis-1
DB_USER=$(grep -m1 '^DB_USER=' .env | cut -d= -f2-)
DB_NAME=$(grep -m1 '^POSTGRES_DB=' .env | cut -d= -f2-)
: "${DB_USER:=$(docker exec "$PG" printenv POSTGRES_USER)}"
: "${DB_NAME:=$(docker exec "$PG" printenv POSTGRES_DB)}"
RO_PW=$(openssl rand -hex 16); echo "$RO_PW" > ~/.mrmap_mcp_ro_pw; chmod 600 ~/.mrmap_mcp_ro_pw
docker exec -i -e RO_PW="$RO_PW" "$PG" psql -v ON_ERROR_STOP=1 -v ro_pw="$RO_PW" \
  -U "$DB_USER" -d "$DB_NAME" <<'SQL'
DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='mcp_readonly') THEN
    CREATE ROLE mcp_readonly LOGIN;
  END IF;
END $$;
ALTER ROLE mcp_readonly PASSWORD :'ro_pw';
ALTER ROLE mcp_readonly SET statement_timeout = '30s';
ALTER ROLE mcp_readonly SET idle_in_transaction_session_timeout = '30s';
GRANT pg_read_all_data TO mcp_readonly;
DO $$ BEGIN  -- the database psql is connected to, whatever this slot calls it
  EXECUTE format('GRANT CONNECT ON DATABASE %I TO mcp_readonly', current_database());
END $$;
SQL

# Postgres is not published on a host port by docker-compose.yml; a small
# loopback-only TCP forwarder bridges host:127.0.0.1:15432 -> postgis:5432:
docker rm -f mrmap-mcp-dbproxy 2>/dev/null
docker run -d --name mrmap-mcp-dbproxy --network mrmap_mrmap-internal \
  -p 127.0.0.1:15432:5432 --restart unless-stopped --read-only --memory 64m \
  node:26-alpine node -e '
const net=require("net");
const srv=net.createServer(c=>{const up=net.connect(5432,"postgis");
  c.pipe(up); up.pipe(c);
  c.on("error",()=>up.destroy()); up.on("error",()=>c.destroy());});
srv.listen(5432,"0.0.0.0");'

# 5. The local override .opencode/opencode.json gets the enabled postgres
#    entry (DATABASE_URL=postgresql://mcp_readonly:<RO_PW>@127.0.0.1:15432/mrmap,
#    mode 600) merged into it by scripts/mcp-setup.sh through
#    scripts/mcp_config_merge.py; .gitignore keeps the file out of git on every
#    host and the settings already in it survive.
```
</details>

### The local override is merged, not rewritten

Step 4 of `scripts/mcp-setup.sh` used to answer with a heredoc which wrote
`.opencode/opencode.json` from scratch. One run of the setup script therefore
cost the host everything it kept in that file. On the run where this was
reported (#1434), the script was followed by a hot reload which brought back MCP
servers the host had switched off, connected `postgres`, and showed the context
limit as about 256K instead of the configured 32K — behaviour consistent with the
unconditional rewrite. The behaviour is reproduced deterministically in
`scripts/test_mcp_config_merge.py` rather than relied on from a live session
(#1637).

Step 4 now delegates to `scripts/mcp_config_merge.py`, which is narrow on
purpose:

- **What it replaces**: `mcp.servers.postgres`, wholesale — the one entry the
  script is being run for. That is also what re-enables a `postgres` entry which
  was disabled in the local file: in OpenCode a same-named entry replaces the
  base entry wholesale, so "enabled" means the entry carries no `disabled` key.
- **What it keeps**: everything else, unchanged in meaning — the top-level
  settings of the host (`model`, `provider`, `compaction`, `permission`),
  settings OpenCode does not know yet, the `mcp` settings beside `servers`, and
  every other server entry *including* their `disabled: true`. An existing
  `$comment` stays as the host wrote it; `$schema` and the script's note are
  added only when the file is created. Formatting is the one thing which is not
  preserved: a rewritten file is serialised as 2-space JSON rather than patched.
- **How the DSN travels**: on stdin to the merger. It is never an argument (so
  not world-readable in `ps`), never part of an error message, and never printed
  by the merger or by the script.
- **How it is written**: a temp file in `.opencode/` then `os.replace`, so an
  interrupted run cannot leave a half-written config, and the result is mode
  0600 — which also tightens a file something else left at 0644.
- **When it refuses**: a config it cannot preserve is left byte for byte as it
  is and the setup script fails its step (the merger exits 2, the script exits
  2). Refused: invalid JSON, a JSONC comment or a trailing comma, a top level
  which is not an object, and an `mcp` or `mcp.servers` which is not an object.
  The message names the file and the reason, never its content — the content may
  hold a DSN. An empty file, which is what an interrupted rewrite of the old
  script left behind, holds no settings to lose and is written afresh.

Recovering from a refused config, in the order which loses the least:

```bash
cd <checkout>
python3 -m json.tool .opencode/opencode.json   # what the parser takes issue with
# fix it (drop the comment or the trailing comma, make the top level an object)
./scripts/mcp-setup.sh
# or, when the file was not worth keeping: start it from clean
mv .opencode/opencode.json /tmp/opencode.json.bak && ./scripts/mcp-setup.sh
```

Testing this touches nothing real. `python3 scripts/test_mcp_config_merge.py`
(which `scripts/check_repo_tooling.sh` runs) merges inside temp directories with
synthetic credentials, and runs the setup script against a throw-away checkout
whose `HOME` sits in the same temp tree and whose `git`, `docker`, `openssl` and
`gh` are stubs on `PATH`: no container is started, no database is asked, no
credential is read from a keyring, and neither the host's `.opencode/` nor
`~/.config/opencode` is ever an argument. No shell tracing is involved, so real
credentials are never in what a test could print.

For git **worktrees** (mrp slots): `opencode.json` is a tracked file, so every
worktree automatically gets `orm-lens` (resolves its own
tree from the session cwd), `playwright` and `sonarqube` (its token file is per
host, not per checkout) — nothing to copy. Only the
`postgres` override is per-checkout, because each slot has its own database:
run `./scripts/mcp-setup.sh` inside the worktree (it reads that slot's `.env`)
or skip it, or use `MRMAP_MCP_PORT` if the 15432 forwarder is already taken
by slot 0 (one forwarder can only serve one DB).

The `github` server needs nothing per checkout either: the committed entry
resolves the token from the *host's* `gh` keyring at startup, so worktrees and
slots share it. `./scripts/mcp-setup.sh` only checks that `gh` is installed
and authenticated and prints a note if it is not.

## Startup / shutdown behavior

- OpenCode starts local stdio servers lazily on first connection per project
  directory and closes them when the OpenCode service shuts down. No
  permanently running MCP processes are started by us.
- `playwright` launches headless Chromium only while a browser tool is in
  use; `--isolated` means a fresh profile per session; the browser closes
  with `browser_close` or after the idle timeout (1 h by default for
  headless).
- `postgres` and `orm-lens` are single stdio processes started by OpenCode;
  `postgres` connects to the DB per tool call.
- `github` runs `docker run -i --rm` (one short-lived, 256 MB-capped
  container per OpenCode project session, `--init` so shutdown signals reach
  the server). The PAT env var is filled from `gh auth token` at container
  start; nothing token-related is persisted.
- The only always-running component is the loopback DB forwarder container
  `mrmap-mcp-dbproxy` (node, ~64 MB limit, restartable by docker). Remove it
  with `docker rm -f mrmap-mcp-dbproxy` when the postgres MCP is not needed;
  the MCP server then simply fails its connection until the proxy is back.
- Grounded Docs and the hosted SonarQube Cloud MCP are deployment-managed/remote endpoints; they are not started by this script.

## Available tools (verified counts)

- `playwright_*` (29): navigation, snapshots (accessibility tree),
  screenshots, clicks/typing, `--caps=network` adds network request
  inspection + routing; console messages returned per navigation/action
  (`--console-level=warning`).
- `grounded_docs`: version discovery, search and page retrieval. Require an exact full-version match and avoid arbitrary URL fetching. Missing coverage is handled with installed source/tests or approved official documentation.
- `orm-lens` (14, all read-only): `list_apps`, `list_models`,
  `describe_model`, `find_relations`, `cascade_preview`, `er_diagram`,
  `describe_migration_dependency`, `suggest_indexes`, `signal_graph`,
  `migration_risk`, `blast_radius`, `drift`, `impact`, `nplusone_scan`.
- `github` (46, default toolsets `context,copilot,issues,pull_requests,
  repos,users`): reads — `get_me`, `list_issues`, `issue_read`,
  `list_pull_requests`, `pull_request_read`, `list_commits`, `get_commit`,
  `get_file_contents`, `search_code`/`_issues`/`_pull_requests`/`_commits`/
  `_repositories`/`_users`, releases/tags/branches, teams; writes —
  `issue_write`, `add_issue_comment`, `create_pull_request`,
  `update_pull_request`, `merge_pull_request`, `create_branch`,
  `create_or_update_file`, `push_files`, `delete_file`, Copilot review
  assignment. `--toolsets`/`--read-only` server flags narrow this down.
- `sonarqube` (17, read-only through `SONARQUBE_READ_ONLY`): verified live through
  OpenCode — `list_organizations`, `get_project_quality_gate_status`,
  `search_sonar_issues_in_projects`. The exact list follows the Cloud service and
  the token's account permissions. Needs `~/.config/opencode/sonar-token` on the
  host — see "SonarQube Cloud token" above.
- `postgres` (23): `pg_readonly` (always read-only), `pg_query` (read-only
  since `ALLOW_WRITES` is unset), `pg_list_schemas/tables/views/functions/
  extensions`, `pg_describe_table`, `pg_search_columns`, `pg_explain`,
  `pg_index_advisor`, `pg_health`, `pg_top_queries`, `pg_seq_scan_tables`,
  `pg_unused_indexes`, `pg_io_stats`, `pg_inspect_locks`, `pg_list_roles`,
  `pg_table_privileges`, `pg_replication_status`, `pg_advisor`, `pg_kill`
  (inert: requires `ALLOW_WRITES=1`, which is never set).

## Security posture

- **Postgres**: dev DB only. The `mcp_readonly` role is enforced *at the
  database level*: `pg_read_all_data` + no schema/table write grants
  (verified: `CREATE TABLE` → `permission denied for schema public`),
  30 s `statement_timeout` (also caps `EXPLAIN ANALYZE` damage), and the
  server runs without `ALLOW_WRITES`, so `pg_query` uses `BEGIN READ ONLY` +
  single-statement extended protocol. The DSN is in a 600-mode file that is
  `.git/info/exclude`d; the proxy binds **127.0.0.1 only**. Never put
  production credentials into these files.
- **Playwright MCP** is explicitly "not a security barrier": we run it
  `--headless --isolated`, keep its default file-access restriction (workspace
  roots only), and its output files (`.playwright-mcp/`, screenshots) land in
  the workspace — clean them up (they are untracked repo noise).
- **Documentation services**: queries leave the host. Send public framework questions only; never send credentials, private code or user data. Do not use external code generation.
- **SonarQube Cloud** is Sonar's hosted service; only the tool calls and their
  queries leave the machine, no source is uploaded through this connection. It
  authenticates with a **user** token, so its reach is that user's Cloud
  permissions — `SONARQUBE_READ_ONLY: "true"` closes the write tools
  server-side on top of that, and the token itself lives in
  `~/.config/opencode/sonar-token` (mode 600, outside the repo, outside every
  tracked config). Revoking the token in SonarQube Cloud ends access without any
  repository change.
- **orm-lens** is static, read-only, sandboxable (`ORM_LENS_ALLOWED_ROOTS` is
  set to `/home/ota/git/mrmap`), zero runtime deps. Third-party single-
  maintainer project (MIT, on the MCP registry) — pinned to 1.18.0.
- **github** runs the official server from GitHub's own GHCR org, image tag
  pinned (`v2.2.0`), not floating. No token ever touches a config file: the
  entry shells out to `gh auth token` at startup, so it inherits whatever
  scopes the gh login has (here: `repo`, `read:org`, `workflow`, `gist` — no
  `admin:org`, no SSO bypass). Write tools (create/merge PRs, push files,
  edit issues) are *enabled*; they act as the gh user on every repo that user
  can reach — treat them like `git push` and let the agent ask before
  write-operation tool calls. Add `--read-only` to the server args for a
  hard server-side restriction. The container is `--rm --init`, no volumes,
  no published ports, 256 MB memory cap.
- All Node servers are pinned to exact npm versions (no floating `@latest`);
  packages are from official publishers (`microsoft-oss-releases`,
  `@mui` team, `yawlabs`). npx caches packages per version.
- Python servers are pinned inside an isolated venv (`~/.venvs/orm-lens`);
  the repo's `.venv` is untouched.

## Historical test results (2026-11-16, before documentation MCP replacement)

The original seven servers below were verified by **real MCP tool invocations through
OpenCode** (`opencode run` sessions in this project directory), not by HTTP
probing or install checks alone. The `sonarqube` row is its 2026-11-17 re-test
after the authentication switched from OAuth to a user token — see the addendum
under the table.

| Server | Connected | Functional test via OpenCode | Result |
|--------|-----------|------------------------------|--------|
| playwright 0.0.85 | yes (29 tools) | navigate to `npm run dev` frontend (vite 5173), snapshot React-Admin "Connection failed" page, screenshot, console-error listing (20 errors incl. `ERR_CONNECTION_REFUSED` to :8001/api/schema), network-request list, click | **PASS** |
| mui-docs | yes (4 tools) | fetched Tabs + Alert docs (frontmatter `title: React Tabs component` / `React Alert component` returned) | **PASS** |
| mui-x-docs | yes (4 tools) | `search_mui_x_documentation("DataGrid")` → sources from `mui/mui-x` docs returned | **PASS** |
| react-admin-docs | yes (4 tools) | searches for Resource / useGetList / ReferenceField / DataProvider all returned relevant react-admin v5 docs | **PASS** |
| django-docs | yes (4 tools) | searches for select_related / prefetch_related / Prefetch / QuerySet evaluation all fulfilled (`docs/ref/models/querysets.txt` content); first burst of 4 concurrent calls hit GitMCP rate-limit on 2 queries, sequential retry succeeded → call GitMCP sequentially | **PASS** |
| orm-lens 1.18.0 | yes (14 tools) | `describe_model("registry.WebMapService")` → real metadata (backend/registry/models/service.py:235); `find_relations` → real inbound FKs; `nplusone_scan` → genuine static finding at `registry/models/service.py:293` (`for layer in self.layers.all(): for style in layer.styles.all()` — a real N+1 loop, self-acknowledged in a code comment) | **PASS** |
| postgres 0.13.13 | yes (23 tools) | `pg_health` → PostgreSQL 18.6 on dev DB `mrmap`; `pg_list_schemas` → public; `pg_list_tables` → spatial_ref_sys; `pg_describe_table` → column `srid`; `pg_explain` (no ANALYZE) → "Index Only Scan using spatial_ref_sys_pkey" | **PASS** |
| sonarqube (hosted) | yes (17 tools, token header) | live `opencode run` session: `list_organizations` → the one key `mrmap-community`; `get_project_quality_gate_status(mrmap-community_mrmap, branch develop)` → `status OK`, five conditions OK, `new_violations` 0; `search_sonar_issues_in_projects` → `paging.total` 34 open issues, oldest `python:S125` in `backend/registry/models/metadata.py` (2021-09-30) | **PASS** (2026-11-17, after the switch to token auth — see addendum) |
| gedaechtnis (pre-existing, OTA) | yes | untouched, still connected | preserved |

**Addendum 2026-11-17 (`github`):** verified via direct stdio handshake
against the exact config command line (initialize → `github-mcp-server
v2.2.0`, `tools/list` → 46 tools, `tools/call get_me` → correct user over the
live API) and via `opencode mcp list` in the repo directory.

Raw JSON traces of the OpenCode test sessions: `/tmp/opencode/mcp-test/`
(session output format includes the actual tool calls and their results).

**Addendum 2026-11-17 (`sonarqube`, #1493):** the OAuth entry could never reach a
sign-in — `opencode mcp list` kept answering `needs authentication` and the service
log showed `401 … requires a login before it can register a client`, because Sonar
accepts OAuth only from CIMD clients on its allowlist. With the user token in
`~/.config/opencode/sonar-token` the same worktree connect reports `mcp connected
server=sonarqube tools=17`, and the row above is the live tool run against the real
project. `SONARQUBE_READ_ONLY: "true"` held: the session stayed read-only without
needing any write tool.

Notes:

- The Playwright smoke test intentionally ran **without** the backend stack:
  the frontend dev server renders the React-Admin app shell and the app's
  "Connection failed" state, which is enough to prove page load, element
  inspection, screenshots, console + failed-network-request detection, and a
  click. A deeper authenticated UI walkthrough requires the full stack
  (`mrp up` — builds the backend image, ~minutes) and is left as a user
  action; no application data was modified.
- The slot-0 dev database currently contains only the PostGIS baseline
  (`spatial_ref_sys`); Django migrations have not been applied to it yet, so
  table inspection examples use that table. Apply migrations with the normal
  workflow to inspect MrMap tables.

## Agent assignment (recommended)

OpenCode exposes each server's tools as `<server>_<tool>`; grant per-agent by
permission patterns (see "Suggested assignment" below). This also works for
Cline/AO via its own MCP settings file if you choose to mirror the entries
(not done in this audit — AO config was left as-is).

| Agent / task | Servers | Permission pattern |
|--------------|---------|--------------------|
| Backend development | grounded_docs, orm-lens | Exact-version documentation and static analysis |
| Frontend development | grounded_docs, react-admin skill | Exact-version documentation |
| ORM performance | orm-lens, postgres | `orm_lens_*`, `postgres_*` (never set `ALLOW_WRITES`) |
| UI testing | playwright | `playwright_*` |
| Integration testing | grounded_docs, react-admin skill, playwright | Documentation and browser checks |
| Local maintainer code quality audit | sonarqube, grounded_docs, react-admin skill | `sonarqube_*` (server keeps it read-only via `SONARQUBE_READ_ONLY`); not delegated |

Example (add under an entry in `agents` in the respective config):

```jsonc
"agents": {
  "frontend": {
    "permission": [
      { "action": "*", "resource": "*", "effect": "allow" },
      { "action": "postgres_*", "resource": "*", "effect": "deny" },
      { "action": "playwright_*", "resource": "*", "effect": "deny" }
    ]
  }
}
```

(No second orchestration layer was introduced; AO/Cline configs untouched.)

## Excluded candidates (and why)

| Candidate | Reason |
|-----------|--------|
| `crystaldba/postgres-mcp` (Postgres MCP Pro) | `uvx postgres-mcp` uninstallable since 2026-10 (yanked `pglast` pin, upstream #237); maintained fork (`postgres-mcp2`) adds indirection; index advisor needs `hypopg`/`pg_stat_statements` extensions not present in the MrMap image. YawLabs server covers schema/EXPLAIN/health read-only-first out of the box. Re-evaluate if workload-based index tuning becomes a regular need. |
| `@microsoft/postgres-mcp` | Microsoft-official but "Preview"; lacks first-class EXPLAIN/index tooling we require. Valid alternative; revisit at GA. |
| `modelcontextprotocol/server-postgres` | Archived/unmaintained reference server. |
| GitHub MCP remote endpoint (`api.githubcopilot.com/mcp`) | Still excluded: needs per-host OAuth/PAT handling. The **official ghcr stdio server** was added on 2026-11-17 after all (see the `github` row above): the earlier "redundant with the gh CLI" verdict held for a shell-capable agent, but structured MCP tools are usable by agent runtimes without shell access and keep GitHub calls out of arbitrary command execution. |
| Playwright **CLI** + skills (microsoft/playwright-cli) | Deliberately not installed alongside the MCP: one browser-automation path only. MCP was chosen because OpenCode/AO consume MCP config natively and Code Mode already bounds tool-schema token cost; CLI+skills would double the browser stack and favor a different agent runtime. |
| OpenAPI/drf-spectacular, Celery, Docker, Python-lint MCPs | No capability beyond existing tools (repo `openapi-audit` assets, docker CLI, `mrp flake8`/pre-commit, LSPs). Per task rule: don't install redundant servers. |
| Generic "Django ORM inspection" MCPs | Most require a **booted Django app or live DB connection** (contradicts the static-analysis requirement) or only introspect models — conflated with N+1 detection. `orm-lens` does static model analysis *and* genuine static N+1 findings (`nplusone_scan`), no boot, no DB. |


## SonarQube Cloud hosted MCP (added to PR #1431)

The SonarQube Cloud-hosted MCP is configured in the committed `opencode.json`:

```json
"sonarqube": {
  "type": "remote",
  "url": "https://api.sonarcloud.io/mcp",
  "oauth": false,
  "headers": {
    "Authorization": "Bearer {file:~/.config/opencode/sonar-token}",
    "SONARQUBE_READ_ONLY": "true"
  }
}
```

- Authentication is **per user / per OpenCode host** through a SonarQube Cloud **user
  token** in `~/.config/opencode/sonar-token`, never in Git — see "SonarQube Cloud token
  (per host, outside Git)" above for how to create it. `/mcps` or `opencode mcp list`
  show the result; OAuth is not an option for this client.
- This endpoint targets the SonarQube Cloud global/EU environment. If MrMap is hosted in SonarQube Cloud US, configure a **local override** pointing to `https://api.sonarqube.us/mcp` rather than changing the shared entry.
- `SONARQUBE_READ_ONLY: "true"` keeps the write tools refused server-side, whatever the token may do. Do not remove it or manage issue status through this integration unless explicitly approved.
- The live calls this section used to ask for (organizations, MrMap's project, its quality gate, open issues) were completed on 2026-11-17 — see "Test results".
- The hosted service has a reduced tool set compared with the locally hosted official container. If a required capability is missing, document it; do not automatically deploy an additional SonarQube server.
- Official references: https://github.com/SonarSource/sonarqube-mcp-server and https://mcp.sonarqube.com/ .
- The entry needs **no changes** to the database steps of `scripts/mcp-setup.sh` or the
  local override: the script only checks the token file.

## Troubleshooting

- **Server missing from `opencode mcp list` inside the repo**: the CLI may
  not show project-scope servers in every invocation — the authoritative
  source is the service log: `grep 'mcp connected' ~/.local/share/opencode/log/opencode.log`;
  in the TUI use `/mcps`, or `/reload` after config edits.
- **postgres "connection refused 127.0.0.1:15432"**: the stack or the
  forwarder is down. Start DB: `mrp up postgis` (or `docker start
  mrmap-postgis-1`); forwarder: `docker start mrmap-mcp-dbproxy` (or the
  docker run command above). Verify: `ss -tln | grep 15432`.
- **postgres "password authentication failed for mcp_readonly"**: the role
  password in `.opencode/opencode.json` must match `~/.mrmap_mcp_ro_pw`;
  recreate via the SQL above and update both.
- **`mcp-setup: could not update .opencode/opencode.json`**: the merger refused a
  local config it cannot preserve, so the file is untouched and the run stopped
  before that step did anything (`python3 -m json.tool` on it names the line).
  Fix it or move it aside and re-run — see "The local override is merged, not
  rewritten" above. It is a refusal, not a partial write: nothing is truncated.
- **Documentation MCP unavailable**: retry once after startup, then use official versioned documentation or installed source. Never infer availability solely from `opencode mcp list` or resource listings.
- **playwright browser not found**: `npx -y playwright@<bundled> install
  chromium` or use system Chrome via `--browser chrome` (chrome binary
  exists here). `--isolated` prevents profile locks between parallel agents.
- **npx cold start > startup timeout**: pins are cached after first run;
  global `mcp.timeout.startup` is raised to 90 s. Check `~/.npm/_npx`.
- **Proxy**: this environment uses no HTTP(S) proxy (`NO_PROXY` set for
  docker-internal hosts only). If a corporate proxy is enabled later, pass it
  to Playwright via `--proxy-server` and ensure npm/documentation service TLS goes through it.
- **Repo pollution from playwright**: delete `.playwright-mcp/` and stray
  `*.png` in the workspace root after sessions (untracked; never commit).

## Recommendations (future)

1. Apply Django migrations on slot 0 (or point the MCP at a migrated dev DB)
   so MrMap tables/EXPLAIN become exercisable.
2. Mirror the doc-server MCP entries into Cline/AO's `mcpServers` if AO
   agents should use them (kept out of scope here per "preserve AO config").
3. Have `mrp init` call `scripts/mcp-setup.sh` (or add a `mrp mcp` wrapper) so
   each new worktree slot gets its postgres override automatically.
4. If upstream `crystaldba/postgres-mcp` releases again, evaluate switching
   for workload index tuning (`hypopg` + `pg_stat_statements`), adding those
   extensions to the dev PostGIS image.
5. Consider `--caps=testing` for playwright (assertion tools) once UI smoke
   tests move into CI; keep the MCP out of CI, use plain Playwright there.

## Documentation MCP rollout (historical before Grounded Docs)

In the original rollout, Context7 replaced the four GitMCP documentation endpoints. MUI MCP was pinned to 0.1.11 with only documentation tools permitted. Both are now retired. Never commit keys. The official React Admin skill is vendored at `.agents/skills/react-admin/SKILL.md` (upstream blob `bb76b33d9c5026f4d29b193e62ca3bf8196ac280`, https://github.com/marmelab/react-admin/blob/master/.agents/skills/react-admin/SKILL.md). Project-specific instructions and installed dependency versions take precedence. The pilot and issue #745 A/B run (mrmap-agent Actions run 47630541442) exercised actual documentation calls and skill discovery on runner01/runner02. MUI startup sometimes required a retry; returned MUI 9.6.0 documentation did not match installed 9.5.0. Treat installed source as authoritative. Node.js 24 was used in the pilot; provision it for every regular work and repair job before rollout. The other three runners still need a smoke test. Do not give delegated runners authenticated GitHub CLI credentials or database credentials; publication belongs to the trusted workflow. Do not run the database provisioning script on shared runners.

### Current Grounded Docs rollout

The read-only index is provided by the operator; see the [production runbook](https://github.com/mrmap-community/mrmap-agent/blob/main/docker/grounded-docs/RUNBOOK.md). Determine versions from the checked-out lockfiles, use exact matching, and never query a different version to fill a coverage gap. The latest evaluation includes MUI Core, MUI X Charts and Tree View; this is not a guarantee of all MUI X modules (e.g. Data Grid) or every version. Use installed package source/tests and authorized upstream documentation for missing coverage. Avoid external MCP fallbacks. Keep ORM Lens and Playwright for non-documentation tasks.
