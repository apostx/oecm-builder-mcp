# OECM Builder MCP

A local, model-independent MCP server for building, extending and maintaining [OECM](https://github.com/apostx/open-enterprise-context-model) datasets across many repositories, agents and sessions. It builds data; it does not coordinate discovery agents or render DomainMap.

## Setup

Requires Python 3.11+ and, for official validation/migration, a trusted checkout of OECM 1.0 or a compatible later version with its npm dependencies installed (Node.js 22.18+ for OECM 1.0). Use absolute paths and a private local directory outside the repositories being documented. Do not put the database or its WAL files in Git, a cloud-sync folder, or on a network filesystem.

```sh
python -m venv .venv
. .venv/bin/activate
pip install -e .
export OECM_BUILDER_DB=/absolute/private/workspace/model.sqlite
export OECM_CHECKOUT=/absolute/path/open-enterprise-context-model
export OECM_BUILDER_EXPORT=/absolute/private/workspace/model.oecm.json
python -m oecm_builder
```

Set the OECM checkout to the `main` branch or a reviewed/pinned stable release, not its historical draft default branch. The bundled guard skill needs no separate runtime or model. Runtime is local; package installation and acquiring the OECM checkout may require Internet access.

Example Claude Code setup (use the absolute venv executable):

```sh
claude mcp add --scope user oecm-builder \
  -e OECM_BUILDER_DB=/absolute/private/workspace/model.sqlite \
  -e OECM_CHECKOUT=/absolute/path/open-enterprise-context-model \
  -e OECM_BUILDER_EXPORT=/absolute/private/workspace/model.oecm.json \
  -- /absolute/path/oecm-builder-mcp/.venv/bin/oecm-builder-mcp
```

Every agent can launch its own stdio server process using **the same database path**. The SQLite database is the shared workspace, not a particular process. Use a separate database for unrelated enterprises or security boundaries. There is no exposed network server, discovery scheduler, model provider, or requirement to use any particular AI client.

### Upgrading from 0.1.x

Stop all agents using the database, make a consistent SQLite backup, then upgrade all their builder installations together. Version 0.2.0 automatically upgrades the local SQLite schema from 1 to 2 on open. It preserves existing data and history, adds lookup indexes, and losslessly compresses new large model-history snapshots. This is separate from OECM specification migrations. Older builder versions cannot open schema 2; retain the backup if a rollback is needed.

## Workflow

1. Read `model_overview` and `list_members`/`read_model` for the relevant part. Search shared records and open questions using `list_records`. Read the builder and explanation-planning skills.
2. Record repositories/projects, source observations, evidence, candidate claims, questions, coverage and checkpoints using `put_record`. Scope is a project or a shared logical area, not necessarily a known OECM entity. Give each fact a stable target key across repositories. Record source path, commit/revision, locator, basis, observed environment and capture time as applicable. Never store credentials or customer payloads.
3. Decide which evidence is authoritative for the exact fact and scope. `get_claims` shows contradictions and prior decisions. `resolve_claims` records the selected candidate, all known candidates and a reason; `selected: null` explicitly leaves the matter unresolved. Optional model operations commit in the same transaction. New evidence does not erase the old decision, but reopens the target if the candidate set changed. Populate native OECM `sources`, `citations`, `alternatives`, and `coverage` in explicit model patches where valid. The builder does not guess the winning source or force unverified data into the model.
4. Apply small atomic model patches with the latest revision. Every mutation has a caller-generated stable request ID and actor. If the agent disconnects after the commit, retry identical arguments using the same request ID. If the revision changed, reread and reconcile using a new request ID. Use `test` operations for extra assertions. Store checkpoints regularly; work not written to SQLite cannot be recovered.
5. Use the guard to write clear business/technical descriptions for the intended reader. Mark coverage per area, save open questions and a checkpoint. Validate the model. A valid schema does not establish truth or completeness.
6. Export a bundled OECM model, then consume it with the OECM/DomainMap tooling. Keep working reports separate; the model does not include internal checkpoints or claim records unless the agent deliberately maps them to standard OECM knowledge fields.

### Large files without using the agent context

```sh
# Import a resolved, bundled OECM JSON model. Revision 0 is an empty database.
python -m oecm_builder --import existing.oecm.json --expected-revision 0
# Import an invalid or older draft explicitly (then migrate/repair/validate).
python -m oecm_builder --import old.oecm.json --expected-revision 0 --draft
# Export valid OECM and a separate working-state report.
python -m oecm_builder --export model.oecm.json --report working-report.json
```

The `export_model` tool accepts `write_file: true` to write the configured `OECM_BUILDER_EXPORT` file without returning the full model. The MCP client cannot supply an arbitrary file path. For a draft export pass `draft: true` (CLI: `--draft`); it is explicitly not validated. Strict export is refused if the official validator cannot run or returns a failure. Resolve YAML/includes using the OECM CLI first; this builder deliberately imports resolved JSON rather than following potentially unsafe include references. Original file layout, formatting and comments are not preserved, only model data. DomainMap's currently published main branch may require its own compatible format/converter.

## Tools

| Area | Tools |
|---|---|
| Model | `model_overview`, `list_members`, `read_model`, `patch_model` |
| Import / export | `import_model`, `export_model`, `validate_model`, `migrate_model` |
| Schema | `list_schema` |
| Context | `put_record`, `get_record`, `list_records`, `record_history` |
| Evidence & contradictions | `get_claims`, `resolve_claims` |
| Reports / history | `coverage_report`, `list_history` |
| Skills fallback | `list_skills`, `get_skill` |

### Example of shared evidence and model updates

Call `put_record` with a stable request ID and record ID:

```json
{
  "request_id": "orders-agent-observation-1",
  "actor": "orders-agent",
  "id": "orders-contract-source-1",
  "kind": "evidence",
  "scope": "orders-service",
  "status": "recorded",
  "expected_revision": 0,
  "data": {"path": "src/api.ts", "revision": "example-commit", "basis": "declared", "note": "Order creation uses POST"}
}
```

Create a `claim` record with `data.target`, `data.value` (or `data.absent: true`), and `data.evidenceIds`. Another agent may record a different value for the same target. Use an environment-specific target if environments can legitimately differ. Work records are revisioned, and evidence/claims are immutable; record corrected evidence as a new entry. To create a model member, `patch_model` accepts an expected model revision, reason, and operations such as `[{"op":"add","path":"/name","value":"Order platform"}]`. Supported JSON Patch operations are `add`, `remove`, `replace`, `test`; root replacement/version changes use import/migration. Array edits use JSON Pointer indices and the global revision check to prevent stale-index writes.

## Skills and Text Quality Guard

The server serves the bundled builder skill and the original **Explanation Planning** skill from `apostx/text-quality-guard-mcp` branch `skill-only-gpt`. See `GUARD_PROVENANCE.md` for verified source blob IDs. Files and references are published through MCP resources and the SEP-2640 Skills extension (`skills/list`, `skills/get`, SHA-256 manifests). The protocol supports modern `2026-07-28` requests and legacy `2025-11-25`/`2025-06-18` handshakes. Use `list_skills` / `get_skill` if a client does not load skills natively. The client controls activation and approval.

Set `OECM_GUARD_SKILL_DIR` to an operator-reviewed directory containing a replacement `SKILL.md` and text references to use another guard revision. The builder snapshots the files at startup, rejects symlinks and non-text files, and never executes skill scripts. A companion Text Quality Guard validator MCP can also be installed separately, but this project does not invoke it automatically. The bundled first-pass writing skill is the default, not an obligatory multi-pass text validator.

## Design and limits

See [DESIGN.md](DESIGN.md) for storage, concurrency, migration, safety and known limitations.

```sh
python -m unittest discover -s tests -v
```

The optional integration tests use the official OECM CLI and MCP SDKs:

```sh
pip install mcp==1.29.0
OECM_CHECKOUT=/absolute/path/open-enterprise-context-model python -m unittest discover -s tests -v
cd tests/mcp-client
npm ci
npm test
MCP_NEGOTIATION=auto npm test
```

See [TESTING.md](TESTING.md) for the verified reference revision, coverage and remaining limits.
