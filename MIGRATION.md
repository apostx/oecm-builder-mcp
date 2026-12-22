# Moving a workspace from OECM 1.0 to 1.1

A plan for a workspace whose systems are analysed already. What 1.1 adds, and when a model should move at all, is in the [plan of the specification](https://github.com/apostx/open-enterprise-context-model/blob/main/docs/migrating-to-1.1.md); this page adds what the workspace needs.

## In short

- **The analysis stays.** `migrate_model` changes the version of the draft and nothing else. Evidence, claims, decisions, coverage, questions and history remain, claim targets keep pointing to the same members, and the export differs only in the version. `tests/test_oecm_integration.py` checks this with the official tooling.
- **Nobody has to migrate.** This builder and oecm-tools read and write models of 1.0 and 1.1. A new workspace starts at 1.0, the released version; `migrate_model` takes it to 1.1 at any time, also while it is empty.
- **After the migration, agents look only for what 1.0 had no place for**, not at everything again.

## Before you decide

| Check | Why |
|---|---|
| Every tool that reads the exported model reads 1.1 | A tool for 1.0 refuses a model that states 1.1. DomainMap and its LikeC4 page read both, from the version that replaced DomainMap's own dataset format: update a copy that you host. They show the model as before, and **not yet what 1.1 adds**, such as `aiResources`. Files that oecm-tools exports, such as OpenAPI, Structurizr or Backstage, stay the same. |
| Version 1.1 is released | Until then its schemas can still change. Try the plan on a copy of the database, and keep `OECM_CHECKOUT` at a pinned commit. |
| `OECM_CHECKOUT` can migrate from 1.0 | An older checkout answers `migrate_model` with `"unchanged": true` and leaves the model at 1.0. |
| The model needs something of 1.1 | If not, stay at 1.0: there is nothing to gain. |

## Steps

### 1. Close the open work

Changes cannot be traced, undone or rebased across a migration. So, for each agent session that is still under review, read `list_changes`, and use `revert_changes` where needed. Resolve or note open contradictions (`coverage_report`), then stop all agents.

### 2. Keep a baseline

Back up the database with the SQLite backup API, then export. The backup is the way back.

```sh
python -c "import sqlite3, sys; sqlite3.connect(sys.argv[1]).backup(sqlite3.connect(sys.argv[2]))" \
  /absolute/private/workspace/model.sqlite /absolute/private/workspace/model-1.0.sqlite
python -m oecm_builder --export before.oecm.json --report before.working.json
```

The export is strict: a model that is not valid is refused here, and `migrate_model` would refuse it too. Repair it first.

### 3. Migrate

With one agent, read the revision with `model_overview` and call `migrate_model`:

```json
{"actor": "maintainer", "request_id": "oecm-1.1", "expected_revision": 412, "reason": "Move to OECM 1.1"}
```

The answer has to say `"oecm": "1.1"`. `"unchanged": true` means that the configured checkout had nothing to migrate: see the table above.

### 4. Compare

```sh
python -m oecm_builder --export after.oecm.json --report after.working.json
diff before.oecm.json after.oecm.json
```

Only lines with the version, `"oecm"`, may differ: one for the model and one for each nested model that states it. `reliability_report` and `knowledge_preview` give the same results as before.

### 5. Look for what 1.1 adds

Let one agent write the list of work first: a `coverage` record for each scope and each area that concerns it, with the status `unexamined`. The areas and where to look are in the [table of the specification](https://github.com/apostx/open-enterprise-context-model/blob/main/docs/migrating-to-1.1.md#what-to-look-for); skip those that do not concern your systems, and say so with `not_applicable`.

```json
{
  "actor": "maintainer",
  "request_id": "oecm-1.1-orders-ai-resources",
  "id": "oecm-1.1/orders/ai-resources",
  "kind": "coverage",
  "scope": "orders",
  "status": "unexamined",
  "expected_revision": 0,
  "data": {"area": "aiResources", "note": "Does the repository hold skills, rules or plugins for AI coding tools?"}
}
```

Agents then take these records one by one, with an instruction such as:

> The model moved from OECM 1.0 to 1.1. Do not analyse the systems again. List the coverage records with the status `unexamined` whose ID starts with `oecm-1.1/`, take those of your scope, and look only for what each asks. Read the schema with `list_schema` for version 1.1. Search the model first: the fact may be there already, under a description, an alias or a member starting with `x-`; move it to its new member then, instead of keeping it twice. Record evidence and claims as usual, and set the coverage record to `covered`, `partial` or `not_applicable`.

Agents that worked before the migration have to read the model again: an `expected_revision` from before it is refused.

### 6. Accept

`coverage_report` shows no `unexamined` records of `oecm-1.1/`, `validate_model` reports no errors, and the readers of the export open it. Keep the backup until then.

## The way back

Stop all agents, and put the backup in place of the database, without the `-wal` and `-shm` files of the newer one. This loses what was recorded since the migration.

While the model uses nothing of 1.1, the workspace can also stay as it is: replace the version in the exported file, `"oecm": "1.1"` by `"oecm": "1.0"` wherever it occurs, for a reader that takes only 1.0, and check the file with `oecm validate`. Once the model uses a member of 1.1, the validation refuses that file.
