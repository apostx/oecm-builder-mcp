# Integration verification

Tested with the trusted OECM main revision `bdba4214d9fe2705a4ebf6cac380dd19139cbb04`, Node.js 24 and Python 3.11+.

| Gate | Result |
|---|---|
| OECM collection inventory vs official schema metadata | 30/30 collections, exact match |
| Official OECM reference CLI fixtures | 22 models (19 exporter fixtures, two example roots, one core fixture) |
| Strict import, strict export, incremental rebuild, normalized semantic equality | All 22 passed |
| OECM 0.1 → 1.0 migration | Passed: nested models, default and explicit data flow, old model revision and shared records preserved |
| Invalid references | Strict import/export refused; invalid draft retained |
| Python MCP SDK 1.29.0 (2025-11-25) | Passed: two processes, concurrent context writes, revision/replay, resource reads, restart |
| TypeScript MCP client SDK 2.5.0 (2026-07-28) | Passed: pinned and auto negotiation, 19 tools, 2 skills, all 4 files verified with the SDK's SkillsClient |
| Claude Code 2.1.350 | Local isolated configuration, `claude mcp list` reports Connected; database created |
 
The fixture suite derives the collection inventory from the official schema metadata instead of trusting the builder's collection list. Every collection has at least one populated instance in the tested models. The same models are imported, exported, rebuilt one root section at a time using MCP tool implementations, revalidated and compared with the OECM CLI's normalized original.

## Known upstream issue

At the tested reference revision, `schemas/1.0/model.schema.json` still declares title OECM model 0.1 and an `oecm` constant of `0.1`. The official CLI correctly handles OECM 1.0, including the version migration. The builder does not modify the upstream schema or use the stale constant as its validity authority; schema browsing returns the original file and validation delegates to the reference CLI.

## Boundaries

Collection coverage is not exhaustive testing of every field, allowed value, constraint, possible model combination, or factual correctness. This test does not run DomainMap conversion, an authenticated Claude/Codex model session, or assess generated explanation quality. The real Claude Code connection was tested from a temporary local configuration without using an authenticated AI session; native automatic skill activation in Claude Code was not verified. The modern SDK test verifies skill delivery and integrity, not model compliance. No enterprise-scale performance guarantee is implied.
