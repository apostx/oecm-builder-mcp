"""Project durable investigation records onto native OECM 1.x knowledge.

Projection is rebuilt from the stored draft each time; it never duplicates
generated citations or leaves a withdrawn claim's generated assertion behind.
"""

from collections import defaultdict
from copy import deepcopy
from hashlib import sha256
from .identity import entity_ref, split_target, validate_ref
from .store import (
    COLLECTIONS,
    dump,
    entity_index,
    get,
    json_equal,
    member_baseline,
    pointer,
    patch,
)

BASIS = {"observed", "declared", "documented", "asserted", "inferred"}
SOURCE_FIELDS = {
    "name",
    "title",
    "kind",
    "url",
    "repository",
    "path",
    "revision",
    "version",
    "document",
    "author",
    "derivedFrom",
}
# The versions whose knowledge module this projection writes: 1.1 did not change that of 1.0.
PROJECTED_VERSIONS = ("1.0", "1.1")
MISSING = object()


def value_at(entity, member):
    try:
        return get(entity, member)
    except (KeyError, ValueError, IndexError, TypeError):
        return MISSING


def same(a, b):
    return a is b if a is MISSING or b is MISSING else json_equal(a, b)


def claim_value(claim):
    data = claim["data"]
    return MISSING if data.get("absent") is True else data["value"]


def add_unique(array, value):
    if not any(json_equal(value, item) for item in array):
        array.append(value)


def project(store, raw_model, revision):
    model = deepcopy(raw_model)
    issues = []
    stats = {
        "sources": 0,
        "citations": 0,
        "alternatives": 0,
        "coverage": 0,
        "selectedFacts": 0,
    }

    def issue(target, reason):
        issues.append({"target": target, "reason": reason})

    if model.get("oecm") not in PROJECTED_VERSIONS:
        return model, {
            **stats,
            "issues": [
                {
                    "target": "model",
                    "reason": "Native projection requires OECM 1.0 or 1.1; migrate first",
                }
            ],
        }

    index = entity_index(model)

    def locate(ref):
        return index[ref][0] if len(index[ref]) == 1 else None

    records = [
        store.decoded(row)
        for row in store.db.execute(
            "SELECT * FROM records WHERE kind IN ('evidence','coverage') ORDER BY id"
        )
    ]
    evidence = {r["id"]: r for r in records if r["kind"] == "evidence"}
    source_ids, source_bodies = {}, {}
    root_ns = model.get("namespace", "")
    # Source identity is independent of evidence capture and citation basis.
    for eid, rec in evidence.items():
        data = rec["data"]
        source = data.get("source", data)
        if not isinstance(source, dict):
            issue(eid, "Evidence source must be an object")
            continue
        body = {
            k: v
            for k, v in source.items()
            if k in SOURCE_FIELDS and isinstance(v, str) and v
        }
        identity = {k: v for k, v in body.items() if k not in ("name", "title")}
        if not any(body.get(k) for k in ("repository", "url", "document", "author")):
            identity["scope"] = rec["scope"]
        if not any(
            body.get(k) for k in ("repository", "url", "document", "author", "path")
        ):
            identity["evidence"] = eid
        if data.get("derivedFromEvidenceId"):
            identity["derivedFromEvidenceId"] = data["derivedFromEvidenceId"]
        sid = "builder-source-" + sha256(dump(identity).encode()).hexdigest()[:32]
        source_ids[eid] = entity_ref(root_ns, sid)
        source_bodies[eid] = (sid, body)
    valid_sources = set()
    visiting = set()
    checked = set()

    def resolve_existing_ref(ref, allowed):
        if not isinstance(ref, str):
            return None
        candidates = (
            [ref] if "/" in ref else [entity_ref(root_ns, ref), entity_ref("", ref)]
        )
        for candidate in candidates:
            entry = locate(candidate)
            if entry and entry["collection"] in allowed:
                return candidate
        return None

    def source_signature(body, namespace):
        signature = {
            k: v
            for k, v in body.items()
            if k in SOURCE_FIELDS and k not in ("name", "title")
        }
        if not any(
            signature.get(k) for k in ("url", "repository", "document", "author")
        ):
            return None  # a relative filename alone cannot identify an existing native source
        for key in ("repository", "document", "author", "derivedFrom"):
            ref = signature.get(key)
            if isinstance(ref, str) and "/" not in ref:
                local = entity_ref(namespace, ref)
                signature[key] = local if locate(local) else entity_ref("", ref)
        return dump(signature)

    signatures = defaultdict(list)
    for ref, entries in index.items():
        if len(entries) == 1 and entries[0]["collection"] == "sources":
            entry = entries[0]
            key = source_signature(entry["value"], entry["namespace"])
            if key:
                signatures[key].append(ref)

    def add_source(eid):
        if eid in checked:
            return eid in valid_sources
        if eid in visiting or len(visiting) >= 100:
            issue(eid, "Evidence derivation cycle; source kept in working context")
            return False
        if eid not in source_bodies:
            return False
        visiting.add(eid)
        try:
            sid, body = source_bodies[eid]
            data = evidence[eid]["data"]
            parent = data.get("derivedFromEvidenceId")
            if parent:
                if (
                    not isinstance(parent, str)
                    or parent not in source_ids
                    or source_ids[parent] == source_ids[eid]
                    or not add_source(parent)
                ):
                    issue(
                        eid,
                        "Unresolved or cyclic evidence derivation; source not cited",
                    )
                    return False
                body["derivedFrom"] = source_ids[parent]
            elif "derivedFrom" in body:
                ref = resolve_existing_ref(body["derivedFrom"], {"sources"})
                if not ref:
                    issue(eid, "Unresolved native derivedFrom source; source not cited")
                    return False
                body["derivedFrom"] = ref
            for key, allowed in (
                ("repository", {"repositories"}),
                ("document", {"documents"}),
                ("author", {"people", "groups"}),
            ):
                if key not in body:
                    continue
                ref = resolve_existing_ref(body[key], allowed)
                if ref:
                    body[key] = ref
                else:
                    issue(
                        eid,
                        f"Source {key} reference missing; retained in working context",
                    )
                    del body[key]
            signature = source_signature(body, root_ns)
            if signature and signatures.get(signature):
                matches = signatures[signature]
                if len(matches) == 1:
                    source_ids[eid] = matches[0]
                    valid_sources.add(eid)
                    return True
                issue(
                    eid,
                    "Multiple native sources match evidence; review duplicate sources before citation",
                )
                return False
            ref = source_ids[eid]
            if ref in index:
                current = locate(ref)
                if (
                    not current
                    or current["collection"] != "sources"
                    or not json_equal(current["value"], body)
                ):
                    issue(
                        eid, "Generated source identifier collides with existing entity"
                    )
                    return False
            sources = model.setdefault("sources", {})
            if not isinstance(sources, dict):
                issue(eid, "Draft sources is not an object")
                return False
            if sid in sources and not json_equal(sources[sid], body):
                comparable = lambda x: {
                    k: v for k, v in x.items() if k not in ("name", "title")
                }
                if not isinstance(sources[sid], dict) or not json_equal(
                    comparable(sources[sid]), comparable(body)
                ):
                    issue(eid, "Conflicting evidence source metadata")
                    return False
            if sid not in sources:
                sources[sid] = body
                stats["sources"] += 1
            if signature and ref not in signatures[signature]:
                signatures[signature].append(ref)
            valid_sources.add(eid)
            return True
        finally:
            visiting.discard(eid)
            checked.add(eid)

    for eid in source_bodies:
        add_source(eid)

    def citations(claim, member_present=False, member=None):
        data = claim["data"]
        result = []
        for eid in data.get("evidenceIds", []):
            rec = evidence.get(eid)
            if rec is None or eid not in valid_sources:
                issue(claim["id"], f"Evidence {eid} could not be projected")
                continue
            ed = rec["data"]
            citation = {"source": source_ids[eid]}
            basis = ed.get("basis", data.get("basis"))
            if isinstance(basis, str) and basis in BASIS:
                citation["basis"] = basis
            captured = ed.get("capturedAt") or (
                ed.get("source", {}).get("capturedAt")
                if isinstance(ed.get("source"), dict)
                else None
            )
            if isinstance(captured, str) and captured:
                citation["capturedAt"] = captured
            note = ed.get("locator") or ed.get("note")
            if isinstance(note, str) and note:
                citation["note"] = note
            if member_present:
                citation["about"] = [member]
            add_unique(result, citation)
        if (
            not result
            and not data.get("evidenceIds")
            and isinstance(data.get("basis"), str)
            and data["basis"] in BASIS
        ):
            citation = {"basis": data["basis"]}
            if member_present:
                citation["about"] = [member]
            result.append(citation)
        return result

    targets = sorted(
        {
            store.canonical_target(row[0])
            for row in store.db.execute(
                "SELECT DISTINCT json_extract(data,'$.target') FROM records WHERE kind='claim'"
            )
        }
    )
    parsed_targets = {}
    for target in targets:
        try:
            parsed_targets[target] = split_target(target)
        except ValueError:
            parsed_targets[target] = None
    # Overlapping member claims must not independently replace each other's values.
    overlapping = set()
    by_entity = defaultdict(list)
    for target, parsed in parsed_targets.items():
        if parsed:
            by_entity[parsed[0]].append((parsed[1], target))
    for group in by_entity.values():
        group.sort()
        for i, (member, target) in enumerate(group):
            for other, other_target in group[i + 1 :]:
                if not other.startswith(member):
                    break
                if other.startswith(member + "/"):
                    overlapping.update((target, other_target))
    states = {target: store.target(target) for target in targets}
    # Decisions recorded before SQLite schema 4 carry no baseline. Rebuild each
    # revision they need once, keep only the members asked for, and drop the
    # model, so memory stays at one model whatever the number of decisions.
    needed = defaultdict(set)
    for target, state in states.items():
        if parsed_targets[target] and state["resolved"]:
            decision = state["decisions"][0]
            if decision.get("baseline") is None:
                needed[decision["model_revision"]].add(parsed_targets[target])
    legacy = {}
    for oldrev, wanted in needed.items():
        old_index = entity_index(
            raw_model if oldrev == revision else store.historical(oldrev)["model"]
        )
        for ref, member in wanted:
            legacy[(oldrev, ref, member)] = member_baseline(old_index, ref, member)
        del old_index
    for target in targets:
        state = states[target]
        if not state["claims"] and not state["withdrawnClaims"]:
            continue
        parsed = parsed_targets[target]
        if not parsed:
            issue(
                target,
                "Unbound provisional/legacy target; bind it to a canonical entity member",
            )
            continue
        ref, member = parsed
        entry = locate(ref)
        if not entry:
            issue(
                target,
                "Target entity is missing or ambiguous; retained in working context",
            )
            continue
        entity = entry["value"]
        if target in overlapping:
            issue(
                target,
                "Overlapping member claims require explicit reconciliation; retained in working context",
            )
            continue
        current = value_at(entity, member)
        decided = None
        if state["resolved"]:
            decision = state["decisions"][0]
            chosen = next(c for c in state["claims"] if c["id"] == decision["selected"])
            selected = claim_value(chosen)
            baseline = decision.get("baseline") or legacy[
                (decision["model_revision"], ref, member)
            ]
            old_value = baseline["value"] if "value" in baseline else MISSING
            if not same(current, selected):
                if not baseline["found"] or not same(current, old_value):
                    issue(
                        target,
                        "Draft member changed after decision; review before promoting selected fact",
                    )
                elif any(
                    isinstance(c, dict)
                    and (
                        not c.get("about")
                        or any(
                            isinstance(p, str)
                            and (
                                p == member
                                or p.startswith(member + "/")
                                or member.startswith(p + "/")
                            )
                            for p in c.get("about", [])
                        )
                    )
                    for c in (
                        entity["citations"]
                        if isinstance(entity.get("citations"), list)
                        else []
                    )
                ):
                    issue(
                        target,
                        "Existing native citations may support the old fact; reconcile the draft before replacing it",
                    )
                else:
                    try:
                        parts = pointer(member)
                        parent = (
                            get(entity, "/" + "/".join(member.split("/")[1:-1]))
                            if len(parts) > 1
                            else entity
                        )
                        if selected is MISSING:
                            if isinstance(parent, list):
                                raise ValueError("Array absence would shift indices")
                            operation = {"op": "remove", "path": member}
                        else:
                            if isinstance(parent, list) and current is MISSING:
                                raise ValueError(
                                    "Array insertion needs an explicit draft edit"
                                )
                            operation = {
                                "op": "replace" if current is not MISSING else "add",
                                "path": member,
                                "value": deepcopy(selected),
                            }
                        patch(entity, [operation])
                        current = value_at(entity, member)
                        stats["selectedFacts"] += 1
                    except (ValueError, KeyError, TypeError, IndexError):
                        issue(
                            target,
                            "Selected member cannot be safely patched; prepare its parent in the draft",
                        )
            # Only a decision the export carries settles the contradiction.
            # Its rejected candidates are then deprecated, not left open.
            if same(current, selected):
                decided = decision
        elif state["decisions"] and state["decisions"][0]["selected"]:
            issue(
                target,
                "Prior authority decision is stale or withdrawn; no selected fact promoted",
            )
        for claim in [*state["claims"], *state["withdrawnClaims"]]:
            candidate = claim_value(claim)
            withdrawn = bool(claim.get("withdrawal_at"))
            if same(current, candidate) and not withdrawn:
                if current is MISSING:
                    issue(
                        target,
                        "Absence cannot carry a member citation; evidence preserved in working context",
                    )
                    continue
                attached = entity.setdefault("citations", [])
                if not isinstance(attached, list):
                    issue(target, "Invalid existing citations member")
                    continue
                for citation in citations(claim, True, member):
                    length = len(attached)
                    add_unique(attached, citation)
                    stats["citations"] += len(attached) - length
                continue
            if same(current, candidate) and withdrawn:
                continue
            if withdrawn:
                rank, note = "deprecated", "Withdrawn: " + claim["withdrawal_reason"]
            elif decided is not None:
                rank = "deprecated"
                note = f"Rejected by decision {decided['id']}: {decided['rationale']}"
            else:
                rank, note = "normal", "Recorded candidate " + claim["id"]
            alternative = {"member": member, "rank": rank, "note": note}
            if candidate is not MISSING:
                alternative["value"] = deepcopy(candidate)
            cited = citations(claim)
            if cited:
                alternative["citations"] = cited
            attached = entity.setdefault("alternatives", [])
            if not isinstance(attached, list):
                issue(target, "Invalid existing alternatives member")
                continue
            length = len(attached)
            add_unique(attached, alternative)
            stats["alternatives"] += len(attached) - length

    coverage = defaultdict(list)
    for rec in records:
        if rec["kind"] != "coverage":
            continue
        ref = rec["data"].get("entity")
        if not ref:
            continue  # Scope/area coverage is not entity knowledge.
        try:
            validate_ref(ref)
        except ValueError:
            issue(rec["id"], "Invalid coverage entity identifier")
            continue
        if rec["status"] == "not_applicable":
            continue
        coverage[ref].append(rec)
    for ref, group in coverage.items():
        entry = locate(ref)
        if not entry:
            issue(ref, "Coverage entity missing or ambiguous")
            continue
        levels = {r["status"] for r in group}
        levels = {"uncovered" if value == "unexamined" else value for value in levels}
        level = next(iter(levels)) if len(levels) == 1 else "partial"
        existing = entry["value"].get("coverage", {})
        if not isinstance(existing, dict):
            issue(ref, "Invalid existing coverage member")
            continue
        notes = [existing.get("note", "")] + [r["data"].get("note", "") for r in group]
        native = {**existing, "level": level}
        note = "\n".join(dict.fromkeys(n for n in notes if isinstance(n, str) and n))
        if note:
            native["note"] = note
        entry["value"]["coverage"] = native
        stats["coverage"] += 1
    return model, {**stats, "issues": issues}
