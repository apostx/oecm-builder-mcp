# Integration verification

Tested with [oecm-tools](https://github.com/oecm-org/oecm-tools) at `d45e6e429e1a8e0d0f378453e15aac1ab1e474bc`, the state of its main branch after 1.1.0, which implements OECM 1.1 and reads 1.0, with Node.js 22 and Python 3.13. The previous reference revision was `ab26bec86b438a7817a01fd79ccf718b37865f1a` of the OECM repository, which held the reference tooling until it got a repository of its own.

| Gate | Result |
|---|---|
| OECM collection inventory vs official schema metadata | 31/31 collections, exact match |
| Official OECM reference CLI fixtures | 23 models (20 exporter fixtures, two example roots, one core fixture) |
| Strict import, strict export, incremental rebuild, normalized semantic equality | All 23 passed |
| OECM 0.1 → 1.1 migration, and projection of the result | Passed: nested models, default and explicit data flow, old model revision and shared records preserved |
| OECM 1.0 → 1.1 migration of an analysed workspace | Passed: evidence, claims, decision, coverage, question and pending claim preserved; export, projection issues, diagnostics and reliability differ only in the version; a member of 1.1 can be added afterwards |
| Invalid references | Strict import/export refused; invalid draft retained |
| Python MCP SDK 1.29.0 (2025-11-25) | Passed: two processes, concurrent context writes, revision/replay, resource reads, restart |
| TypeScript MCP client SDK 2.5.0 (2026-07-28) | Passed: pinned and auto negotiation, 24 tools, 2 skills, all 4 files verified with the SDK's SkillsClient |
| Claude Code 2.1.350 | Local isolated configuration, `claude mcp list` reports Connected; database created |
 
The fixture suite derives the collection inventory from the official schema metadata instead of trusting the builder's collection list. Every collection has at least one populated instance in the tested models. The same models are imported, exported, rebuilt one root section at a time using MCP tool implementations, revalidated and compared with the OECM CLI's normalized original.

## Upstream schema issue resolved

[OECM issue #1](https://github.com/oecm-org/open-enterprise-context-model/issues/1) has been fixed on main. The 1.0 model schema now has the correct title and version constraint, and the 1.0 index schema has also been corrected. The builder's direct Draft 2020-12 regression test accepts 1.0 roots and nested 1.0 models and rejects explicit 0.1 models against the 1.0 schema. This check is independent of the reference CLI.

## Local storage benchmarks (0.2.0)

Reproduce from repository root with `PYTHONPATH=. python benchmarks/storage.py`. The deterministic synthetic dataset has 5,000 components (~4 MB JSON), 200 checkpoint writes split across four concurrent workers with independent SQLite connections, 600 claims across 300 conflicting targets and 10 small model edits. The benchmark measures storage mechanics, not OECM conformance or actual AI generation.

| Operation | 0.1.0 | 0.2.0 |
|---|---:|---:|
| Checkpoint writes | 1.646 s | 0.013 s |
| Claim writes (one transaction) | 5.775 s | 0.008 s |
| Coverage report | 0.075 s | 0.024 s |
| Ten model patches | 0.573 s | 0.428 s |
| Database size after WAL checkpoint | 47.65 MB | 12.41 MB |

A second run with `--entities 20000 --workers 8 --writes 100 --targets 2000 --patches 10` used a ~15.88 MB model, with 800 concurrent checkpoint writes (0.093 s), 4,000 claims (0.062 s in one transaction), coverage report (0.114 s), ten patches (2.168 s) and a 50.03 MB database after WAL checkpoint. Both runs verified historical model equality and current revision content. Sample local timings are not performance guarantees; hardware, data compressibility and concurrent workload affect results. No LLM, MCP transport or CLI validation time is included.

Regression tests exercise the v1-to-v2 migration with legacy TEXT and compressed BLOB history, preserved context and decisions, historical equality after reopen, database integrity, and concurrent context/model writes during deliberately paused import/migration. A stale prepared model is rejected; replayed prepared requests do not repeat validation.

## Review hardening (0.3.0)

- Native OECM projection tested against the reference CLI: selected and unresolved claims, source deduplication, citations, normal and deprecated alternatives, entity coverage, reliability, stale decisions, and unknown targets.
- Canonical identity search, Unicode case-folded record search, provisional bindings and claim withdrawal; complete working-context report retains original records.
- Mixed legacy/checkpoint/delta history, JSON numeric equality, immutable patch inputs, bounded reads, structured tool errors, and harmless skill metadata files.
- Same 5,000-entity benchmark in 0.3.0: 9.00 MB after ten patches versus 12.41 MB in 0.2.0 and 47.65 MB in 0.1.0 (single synthetic run; data and hardware affect results). Checkpoints are retained, and historical revisions are reconstructed exactly.

## Boundaries

Collection coverage is not exhaustive testing of every field, allowed value, constraint, possible model combination, or factual correctness. This test does not run DomainMap conversion, an authenticated Claude/Codex model session, or assess generated explanation quality. The real Claude Code connection was tested from a temporary local configuration without using an authenticated AI session; native automatic skill activation in Claude Code was not verified. The modern SDK test verifies skill delivery and integrity, not model compliance. No enterprise-scale performance guarantee is implied.

## 0.4.0 follow-up gates

CI exercises the official Python SDK 2.3.0 as the default server with the legacy Python 1.29.0 client in a separate environment and the TypeScript 2.5.0 client in both negotiation modes. The old wire transport is explicitly tested as a fallback. Path-level rebase tests cover disjoint edits, conflicting edits, atomicity, positional arrays, namespace identity, import barriers, decisions, and reconstructed history. The OECM validator remains the authoritative offline CLI. Decisions store the decided member's draft state, so projection no longer rebuilds a historical model per decision: with 200 decisions at distinct revisions on a 1.2 MB synthetic model, `knowledge_preview` went from 4.3 s and about 885 MB of extra memory to 0.1 s and 2 MB (single local run). Tests check that new decisions read no history, that schema 3 decisions rebuild each revision once, and that withdrawing a rejected candidate keeps the decision. A promoted decision exports its rejected candidates as deprecated alternatives, which the reference `oecm reliability` no longer reports as contradictions; a stale or unpromoted decision leaves them normal. A persistent Node worker or a language rewrite is not required for correctness and should be justified by measured validation overhead rather than used to force intermediate drafts to be valid.

## 0.4.1

Bundles Explanation Planning v0.3.0 from the guard repository's `main` branch and requires it for every text a person reads to understand an element. A test pins the bundled files to the blob IDs in GUARD_PROVENANCE.md. No storage, protocol or tool changes; the SQLite schema stays at 4.

## 0.5.0

Adds `gap_report` and the checklist of the skill. No storage or protocol changes; the SQLite schema stays at 4, and existing workspaces need no migration. `tests/test_gaps.py` starts from a model in which every rule applies and every fact is known, removes one fact at a time, and checks that exactly the entities concerned are named. It also covers facts that do not apply, facts stated in another way, explanations, claims that are not in the model yet, malformed drafts, and that the skill names every fact that is checked. On a synthetic workspace of 5,000 components and 2,000 claims (single run), `gap_report` took 5.5 s, of which the knowledge projection takes most, and a coverage record with its list of open gaps 0.1 s.
