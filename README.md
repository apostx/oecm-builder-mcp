# OECM Builder MCP

A local, model-independent MCP server for building, extending and maintaining [OECM](https://github.com/oecm-org/open-enterprise-context-model) datasets across many repositories, agents and sessions. It builds data; it does not coordinate discovery agents or draw the model. For that there is [DomainMap](https://github.com/oecm-org/domain-map), and [OECM Prism](https://github.com/oecm-org/oecm-prism), which runs it with the viewers of the other export formats.

## Setup

Requires Python 3.11+ and, for official validation/migration, a trusted checkout of [oecm-tools](https://github.com/oecm-org/oecm-tools), the reference tooling of OECM, with its npm dependencies installed (Node.js 22.18+). Use absolute paths and a private local directory outside the repositories being documented. Do not put the database or its WAL files in Git, a cloud-sync folder, or on a network filesystem.

```sh
python -m venv .venv
. .venv/bin/activate
pip install -e .
git clone https://github.com/oecm-org/oecm-tools /absolute/path/oecm-tools
npm ci --prefix /absolute/path/oecm-tools
export OECM_BUILDER_DB=/absolute/private/workspace/model.sqlite
export OECM_CHECKOUT=/absolute/path/oecm-tools
export OECM_BUILDER_EXPORT=/absolute/private/workspace/model.oecm.json
export OECM_BUILDER_REPORT=/absolute/private/workspace/model.working.json
python -m oecm_builder
```

`OECM_CHECKOUT` names a reviewed or pinned revision of `oecm-tools`. It used to name a checkout of the OECM specification, whose repository no longer holds the tooling; checkouts from before that still work. The bundled guard skill needs no separate runtime or model. Runtime is local; package installation and acquiring the OECM checkout may require Internet access.

Example Claude Code setup (use the absolute venv executable):

```sh
claude mcp add --scope user oecm-builder \
  -e OECM_BUILDER_DB=/absolute/private/workspace/model.sqlite \
  -e OECM_CHECKOUT=/absolute/path/oecm-tools \
  -e OECM_BUILDER_EXPORT=/absolute/private/workspace/model.oecm.json \
  -e OECM_BUILDER_REPORT=/absolute/private/workspace/model.working.json \
  -- /absolute/path/oecm-builder-mcp/.venv/bin/oecm-builder-mcp
```

An orchestrator that starts a server process for one agent session can set `OECM_BUILDER_ACTOR` for it: every write of that process is then recorded under that actor, whatever actor the client names (model history keeps the named one in the reason). `list_changes` then shows what the session changed since a revision, and `revert_changes` undoes it in one new revision when no other actor changed the same members since: members go back to what they were, the session's claims are withdrawn and its coverage records go back to their previous version, while its evidence and questions stay.

Every agent can launch its own stdio server process using **the same database path**. The SQLite database is the shared workspace, not a particular process. Use a separate database for unrelated enterprises or security boundaries. There is no exposed network server, discovery scheduler, model provider, or requirement to use any particular AI client.

### Upgrading from 0.1.x, 0.2.x or 0.3.x

Stop all agents using the database, make a consistent SQLite backup, then upgrade all their builder installations together. Version 0.3.0 automatically upgrades local SQLite schemas 1 or 2 to schema 3. It retains all previous records and snapshots, adds durable target bindings and claim withdrawals, and uses bounded lossless delta history for small patches. Version 0.4.0 then upgrades schema 3 to schema 4, which keeps the draft state of the decided member with each new decision; decisions recorded earlier keep working and are checked against reconstructed history. Older builder versions cannot open a newer schema; retain the backup for rollback. This is separate from OECM specification migrations.

### OECM 1.0 and 1.1

The builder works with models of both versions. A new workspace starts at 1.0, which every reader of OECM takes, and an existing one stays at the version it has. `migrate_model` takes the draft to the version of the configured oecm-tools: from 1.0 to 1.1 it changes only the version, and keeps all working records. [MIGRATION.md](MIGRATION.md) is a plan for a workspace whose systems are analysed already, with what has to be checked first and what to look for afterwards.

## Workflow

1. Read `model_overview`, `search_model` and the relevant JSON Pointer slice. Search shared records and open questions using `list_records`. Read the builder and explanation-planning skills.
2. Save evidence, candidate claims, questions, coverage and checkpoints with `put_record`. For claims use a qualified OECM entity/member target, e.g. `oecm:/orders-api#/description` or `oecm:orders/api#/description`; the search result gives the canonical prefix. For unknown facts use `pending:shared-key` and later `bind_target` to the canonical target. Existing legacy arbitrary keys are still readable and bindable; new claims require one of the two formats. Never store credentials.
3. Use `get_claims`, `resolve_claims` and `withdraw_claim` to compare scoped evidence, select an explicitly justified candidate or leave it unresolved. The builder projects native OECM knowledge automatically at export. A new claim, a binding that adds claims, or withdrawing the selected claim makes an earlier decision stale; withdrawing a rejected candidate does not. It never automatically chooses the strongest source.
4. Edit the raw draft with `patch_model` and the revision originally read. Disjoint edits can rebase safely; overlapping edits, changed positional arrays and imports/migrations require a reread. Use `test` assertions, never blindly replace an old expected revision, retry identical requests with the original request ID, and checkpoint often. Reference IDs should remain stable through renames and reordering; explicitly bind old targets if a canonical ID changes, and review index-based member pointers after array changes.
5. Use the guard to write clear explanations. Record entity coverage as `covered`, `partial` or `uncovered`, with `data.entity` and note. Working-only statuses `unexamined` and `not_applicable` remain available. Use `knowledge_preview`, `validate_model` and `reliability_report` to inspect the native projection.
6. Read `gap_report` and fill or explain every open gap ([What a model leaves out](#what-a-model-leaves-out)).
7. Export projected OECM and the complete working-context report. Raw reads show the editable draft; use `read_model` with `view: "projected"` for a current projected slice. The export adds native sources, citations, alternatives, coverage and explicitly selected facts. Unmappable information remains in SQLite and the working report. Keep a database backup to preserve raw drafts and all history; reimporting a materialized export is not a workspace restore.

### Knowledge projection

Evidence data accepts native source fields under `source`, a citation `basis` (observed, declared, documented, asserted, inferred), `locator`, `capturedAt`, and `derivedFromEvidenceId`. For example:

```json
{"source":{"kind":"repository","url":"https://example.com/orders","path":"api.ts","revision":"commit-sha"},"basis":"declared","locator":"createOrder handler"}
```

A claim can be `{"target":"oecm:orders/api#/description","value":"Creates orders","evidenceIds":["source-1"]}`. An authority decision promotes its selected fact when the entity/member can be safely edited. While no current decision is carried by the export, a competing claim is a native `normal` alternative, an open contradiction. Once a current decision is promoted, its rejected candidates become `deprecated` alternatives whose note gives the decision and its rationale, so OECM reliability no longer counts them as contradictions; a withdrawn conflicting claim is deprecated as well. The projection preserves imported native knowledge, reports stale decisions and unresolved targets, and does not invent entities or parents. Identical source locations are deduplicated; explicit derivation links are used by the official OECM reliability calculation. Scoped uncertainty, questions, coverage areas and withdrawn audit records remain in the working context.

`validate_model` returns the reference CLI's diagnostics as a structured `diagnostics` list (code, severity, message and JSON Pointer), beside its raw output. Read `knowledge_preview` for projection issues and `reliability_report` for the official calculation. A selected absence is represented by omission when safely possible; its evidence remains in the report because OECM citations cannot cite an absent member. Existing native citations may prevent replacing a fact until manually reconciled. The current projection supports OECM 1.0 and 1.1; migrate older models first. No fact is guaranteed correct merely because the model validates.

### What a model leaves out

A model is valid with nearly every fact left out: validation finds what is wrong, not what is missing. The builder skill therefore has a [checklist](oecm_builder/SKILL.md#checklist) of the facts to look for and the files that usually state them, and `gap_report` checks the model against it:

```json
{"open": 2, "explained": 1, "claimedOnly": 1,
 "facts": [{"collection": "components", "fact": "technologies", "asks": "Which languages, runtimes, frameworks and products, in which version?", "known": 40, "open": 1, "explained": 1}],
 "gaps": [{"id": "/webshop", "collection": "components", "name": "Webshop", "open": ["technologies", "deployment"], "claimed": {"technologies": ["webshop-composer"]}}]}
```

- **Open** gaps are missing facts that nobody has explained. A fact that does not apply is not asked for, such as the code of a queue, the owner of an external system or a contract for a page that only people open. What a component has from its parent or system counts, such as the owner.
- **Explained** gaps have their reason in a coverage record: `{"entity": "/webshop", "missing": {"deployment": "Its infrastructure repository is not accessible."}}`. Without `entity`, the reason is for a collection that is empty: `{"missing": {"flows": "Nobody could describe the processes yet."}}`. A claim with `absent: true` that nothing contradicts explains a gap as well.
- **Claimed** facts are known, but only in the working records. They reach the model when `resolve_claims` selects the claim or the draft is edited.

`validate_model` and `export_model` say how many gaps are open, and the answer to a coverage record lists those of its entity, so that `covered` is not mistaken for complete. Open gaps never stop an export. Counts of known facts do not say that the facts are right.

To complete a model that was analysed earlier, import it if it is not in a workspace yet, and give the agent only this task:

```text
Read the builder skill and gap_report. Work through the open gaps, components first: read the
sources that the checklist names, and fill each fact with its evidence. Do not analyse again what
the model already holds. When a fact cannot be found or does not apply, record the reason under
missing in the coverage record of the entity. Finish with the gaps that are still open.
```

### Large files without using the agent context

```sh
# Import a resolved, bundled OECM JSON model. Revision 0 is an empty database.
python -m oecm_builder --import existing.oecm.json --expected-revision 0
# Import an invalid or older draft explicitly (then migrate/repair/validate).
python -m oecm_builder --import old.oecm.json --expected-revision 0 --draft
# Export valid OECM and a separate working-state report.
python -m oecm_builder --export model.oecm.json --report working-report.json
```

The `export_model` tool accepts `write_file: true` to write the configured `OECM_BUILDER_EXPORT` file without returning the full model. If `OECM_BUILDER_REPORT` is set, file export also writes the complete working-context report by default; use `write_report: true` to request just the report alongside an inline export. The report includes all current working records, their history, decisions, withdrawals and target bindings, but is not a complete SQLite backup. Inline reads are byte-limited; use small pointers or local files. The MCP client cannot supply an arbitrary file path. For a draft export pass `draft: true` (CLI: `--draft`); it is explicitly not validated. Strict export is refused if the official validator cannot run or returns a failure. Resolve YAML/includes using the OECM CLI first; this builder deliberately imports resolved JSON rather than following potentially unsafe include references. Original file layout, formatting and comments are not preserved, only model data. DomainMap reads models of OECM 1.0 and 1.1 from the version that replaced its own dataset format; earlier versions need a converter. It shows a model the same in both versions, and does not show yet what 1.1 adds.

## Tools

| Area | Tools |
|---|---|
| Model | `model_overview`, `search_model`, `list_members`, `read_model`, `patch_model` |
| Import / export | `import_model`, `export_model`, `validate_model`, `migrate_model` |
| Schema | `list_schema` |
| Context | `put_record`, `get_record`, `list_records`, `record_history` |
| Evidence & contradictions | `get_claims`, `resolve_claims`, `bind_target`, `withdraw_claim` |
| Reports / history | `gap_report`, `coverage_report`, `list_history`, `knowledge_preview`, `reliability_report` |
| Review / undo | `list_changes`, `revert_changes` |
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

Create a `claim` record with canonical `data.target`, `data.value` (or `data.absent: true`), and `data.evidenceIds`. Another agent may record a different value for the same target. Use an environment-specific target if environments can legitimately differ. Work records are revisioned, and evidence/claims are immutable; record corrected evidence as a new entry. `list_records` says of each claim whether it was withdrawn, and `withdrawn: false` lists only the live ones. To create a model member, `patch_model` accepts an expected model revision, reason, and operations such as `[{"op":"add","path":"/name","value":"Order platform"}]`. Supported JSON Patch operations are `add`, `remove`, `replace`, `test`; root replacement/version changes use import/migration. Array edits use JSON Pointer indices; a stale positional array is rejected rather than risking a shifted-index write. Explicitly named nested models can be edited independently when their namespace order is unchanged.

## Skills and Text Quality Guard

The sole builder skill source is [oecm_builder/SKILL.md](oecm_builder/SKILL.md), packaged with the server.

The server serves the bundled builder skill and the original **Explanation Planning** skill, v0.3.0 from the `main` branch of `apostx/text-quality-guard-mcp`, for every text a person reads to understand an element. See `GUARD_PROVENANCE.md` for verified source blob IDs. Files and references are published through MCP resources and the SEP-2640 Skills extension (`skills/list`, `skills/get`, SHA-256 manifests). The protocol supports modern `2026-07-28` requests and legacy `2025-11-25`/`2025-06-18` handshakes. Use `list_skills` / `get_skill` if a client does not load skills natively. The client controls activation and approval. The default stdio transport uses the pinned official Python MCP SDK 2.3.0, with its public request-handler hooks for the Skills extension. The previous transport remains available explicitly via `--transport builtin`. OpenTelemetry export is disabled in the local SDK process.

Set `OECM_GUARD_SKILL_DIR` to an operator-reviewed directory containing a replacement `SKILL.md` and text references to use another guard revision. The builder snapshots the files at startup, rejects symlinks and non-text files, and never executes skill scripts. A companion Text Quality Guard validator MCP can also be installed separately, but this project does not invoke it automatically. The bundled first-pass writing skill is the default, not an obligatory multi-pass text validator.

## Design and limits

See [DESIGN.md](DESIGN.md) for storage, concurrency, migration, safety and known limitations.

```sh
python -m unittest discover -s tests -v
```

The optional integration tests use the official OECM CLI and MCP SDKs:

```sh
pip install -e .
OECM_CHECKOUT=/absolute/path/oecm-tools python -m unittest discover -s tests -v
cd tests/mcp-client
npm ci
npm test
MCP_NEGOTIATION=auto npm test
```

See [TESTING.md](TESTING.md) for the verified reference revision, coverage and remaining limits.

## License

Apache-2.0, matching the OECM reference project. See [LICENSE](LICENSE).
