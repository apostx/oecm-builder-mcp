"""Native knowledge, repair, search, bounded reads, and durable history."""

import os
from pathlib import Path
import tempfile
import unittest

from oecm_builder.server import Server, ResponseTooLarge
from oecm_builder.skills import Skills
from oecm_builder.store import Store, patch
from oecm_builder.validation import Validator


class KnowledgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name) / "db.sqlite")
        self.addCleanup(self.store.db.close)
        self.server = Server(
            self.store, Validator(os.environ.get("OECM_CHECKOUT")), Skills()
        )
        self.counter = 0

    def write(self, name, **args):
        self.counter += 1
        return self.server.call(
            name, dict(actor="test", request_id=f"r-{self.counter}", **args)
        )

    def record(self, id, kind, data, status="open", scope="shared"):
        return self.write(
            "put_record",
            id=id,
            kind=kind,
            data=data,
            status=status,
            scope=scope,
            expected_revision=0,
        )

    def seed(self, model):
        return self.write(
            "import_model", expected_revision=0, reason="test", model=model, draft=True
        )["revision"]

    def test_native_knowledge_and_withdrawal(self):
        base = {
            "oecm": "1.0",
            "models": [
                {
                    "oecm": "1.0",
                    "namespace": "orders",
                    "components": {
                        "api": {
                            "name": "RENDELÉS API",
                            "description": "Old description",
                        }
                    },
                }
            ],
        }
        self.seed(base)
        target = "oecm:orders/api#/description"
        self.record(
            "code",
            "evidence",
            {
                "source": {
                    "kind": "repository",
                    "url": "https://example.com/orders",
                    "path": "api.ts",
                    "revision": "abc",
                },
                "basis": "declared",
                "locator": "line 4",
            },
        )
        self.record(
            "wiki",
            "evidence",
            {
                "source": {"kind": "document", "url": "https://example.com/wiki"},
                "basis": "documented",
            },
        )
        self.record(
            "claim-a",
            "claim",
            {"target": target, "value": "Provider contract", "evidenceIds": ["code"]},
        )
        self.record(
            "claim-b",
            "claim",
            {
                "target": "pending:order-description",
                "value": "Wiki contract",
                "evidenceIds": ["wiki"],
            },
        )
        self.write(
            "bind_target",
            provisional="pending:order-description",
            target=target,
            reason="same entity",
        )
        self.record(
            "coverage",
            "coverage",
            {"entity": "orders/api", "note": "Own code analysed"},
            status="covered",
        )
        state = self.server.call("get_claims", {"target": target})
        self.assertTrue(state["contradiction"])
        self.assertEqual(len(state["claims"]), 2)
        result = self.server.call("export_model", {"draft": True})
        api = result["model"]["models"][0]["components"]["api"]
        self.assertEqual(api["description"], "Old description")  # no invented winner
        self.assertEqual(len(api["alternatives"]), 2)
        self.assertEqual(len(result["model"]["sources"]), 2)
        self.assertEqual(api["coverage"]["level"], "covered")
        self.write(
            "resolve_claims",
            id="decision",
            target=target,
            selected="claim-a",
            claim_ids=["claim-a", "claim-b"],
            rationale="provider code",
            expected_revision=1,
        )
        result = self.server.call("export_model", {"draft": True})
        api = result["model"]["models"][0]["components"]["api"]
        self.assertEqual(api["description"], "Provider contract")
        self.assertEqual(api["citations"][0]["about"], ["/description"])
        self.assertEqual(api["citations"][0]["basis"], "declared")
        self.assertEqual(api["alternatives"][0]["value"], "Wiki contract")
        # The decision settles the contradiction: the rejected candidate is
        # kept for history with the rationale, not left as an open one.
        self.assertEqual(api["alternatives"][0]["rank"], "deprecated")
        self.assertEqual(
            api["alternatives"][0]["note"],
            "Rejected by decision decision: provider code",
        )
        self.assertEqual(result, self.server.call("export_model", {"draft": True}))
        self.assertEqual(self.server.call("read_model", {})["value"], base)
        self.assertEqual(
            self.server.call(
                "read_model",
                {"view": "projected", "path": "/models/0/components/api/description"},
            )["value"],
            "Provider contract",
        )
        if os.getenv("OECM_CHECKOUT"):
            result = self.server.call("export_model", {})
            self.assertTrue(result["validation"]["valid"])
            report = self.server.call("reliability_report", {})["reliability"]
            entry = next(e for e in report["entities"] if e["id"] == "orders/api")
            self.assertEqual(entry["contradictions"], [])
        # A new claim reopens authority. Withdrawal is audit history, not deletion.
        self.record(
            "claim-c",
            "claim",
            {"target": target, "value": "Another contract", "basis": "inferred"},
        )
        self.assertFalse(self.server.call("get_claims", {"target": target})["resolved"])
        self.write("withdraw_claim", id="claim-a", reason="incorrect revision")
        state = self.server.call("get_claims", {"target": target})
        self.assertFalse(state["resolved"])
        self.assertEqual([x["id"] for x in state["withdrawnClaims"]], ["claim-a"])
        result = self.server.export(draft=True, full_context=True)
        api = result["model"]["models"][0]["components"]["api"]
        self.assertEqual(api["description"], "Old description")
        self.assertTrue(
            any(
                x["rank"] == "deprecated" and x["value"] == "Provider contract"
                for x in api["alternatives"]
            )
        )
        # With the decision reopened, the earlier rejection no longer holds.
        self.assertTrue(
            any(
                x["rank"] == "normal" and x["value"] == "Wiki contract"
                for x in api["alternatives"]
            )
        )
        self.assertEqual(len(result["workingContext"]["withdrawals"]), 1)
        self.assertEqual(len(result["workingContext"]["targetBindings"]), 1)
        self.assertEqual(len(result["workingContext"]["records"]), 6)

    def test_unknown_and_stale_target_and_search(self):
        self.seed(
            {
                "oecm": "1.0",
                "components": {"api": {"name": "RENDELÉS", "description": "base"}},
            }
        )
        hits = self.server.call("search_model", {"query": "rendelés"})
        self.assertEqual(hits["entities"][0]["id"], "/api")
        self.record("q", "question", {"question": "RENDELÉS? Does it exist?"})
        self.assertEqual(
            self.server.call("list_records", {"search": "rendelés"})["records"][0][
                "id"
            ],
            "q",
        )
        self.record(
            "missing",
            "claim",
            {"target": "oecm:/future#/name", "value": "Unknown service"},
        )
        self.record(
            "a", "claim", {"target": "oecm:/api#/description", "value": "resolved"}
        )
        self.write(
            "resolve_claims",
            id="d",
            target="oecm:/api#/description",
            selected="a",
            claim_ids=["a"],
            rationale="verified",
            expected_revision=1,
        )
        self.write(
            "patch_model",
            expected_revision=1,
            reason="later discovery",
            operations=[
                {
                    "op": "replace",
                    "path": "/components/api/description",
                    "value": "new independent fact",
                }
            ],
        )
        projected = self.server.call("export_model", {"draft": True})
        self.assertEqual(
            projected["model"]["components"]["api"]["description"],
            "new independent fact",
        )
        self.assertEqual(len(projected["knowledgeProjection"]["issues"]), 2)

    def test_source_deduplication(self):
        self.seed({"oecm": "1.0", "components": {"api": {"name": "API"}}})
        source = {
            "kind": "repository",
            "url": "https://example.com/repo",
            "path": "api.ts",
            "revision": "abc",
        }
        self.record(
            "a", "evidence", {"source": source, "basis": "declared"}, scope="one"
        )
        self.record(
            "b", "evidence", {"source": source, "basis": "declared"}, scope="two"
        )
        self.record(
            "a-claim",
            "claim",
            {"target": "oecm:/api#/name", "value": "API", "evidenceIds": ["a", "b"]},
        )
        exported = self.server.call("export_model", {"draft": True})["model"]
        self.assertEqual(len(exported["sources"]), 1)
        self.assertEqual(len(exported["components"]["api"]["citations"]), 1)

    def test_imported_native_source_and_derived_source(self):
        source = {
            "kind": "repository",
            "url": "https://example.com/repo",
            "path": "api.ts",
            "revision": "abc",
        }
        self.seed(
            {
                "oecm": "1.0",
                "sources": {"native": source},
                "components": {"api": {"name": "API"}},
            }
        )
        self.record("a", "evidence", {"source": source, "basis": "declared"})
        self.record(
            "copy",
            "evidence",
            {
                "source": {"kind": "document", "url": "https://example.com/wiki"},
                "derivedFromEvidenceId": "a",
                "basis": "documented",
            },
        )
        self.record(
            "fact",
            "claim",
            {"target": "oecm:/api#/name", "value": "API", "evidenceIds": ["a", "copy"]},
        )
        model = self.server.call("export_model", {"draft": True})["model"]
        self.assertEqual(len(model["sources"]), 2)
        self.assertIn(
            "/native", [c["source"] for c in model["components"]["api"]["citations"]]
        )
        derived = next(s for k, s in model["sources"].items() if k != "native")
        self.assertEqual(derived["derivedFrom"], "/native")
        if os.getenv("OECM_CHECKOUT"):
            self.assertTrue(self.server.call("export_model", {})["validation"]["valid"])

    def test_transitive_target_binding_after_rename(self):
        self.seed({"oecm": "1.0", "components": {"new": {"name": "Service"}}})
        self.record("a", "claim", {"target": "pending:service", "value": "Service"})
        self.write(
            "bind_target",
            provisional="pending:service",
            target="oecm:/old#/name",
            reason="identified",
        )
        self.write(
            "resolve_claims",
            id="old-decision",
            target="oecm:/old#/name",
            selected="a",
            claim_ids=["a"],
            rationale="first decision",
            expected_revision=1,
        )
        self.write(
            "bind_target",
            provisional="oecm:/old#/name",
            target="oecm:/new#/name",
            reason="renamed",
        )
        result = self.server.call("get_claims", {"target": "oecm:/new#/name"})
        self.assertEqual(result["claims"][0]["id"], "a")
        self.assertFalse(result["resolved"])
        self.assertEqual(result["priorBoundDecisions"][0]["id"], "old-decision")
        with self.assertRaises(ValueError):
            self.write(
                "bind_target",
                provisional="oecm:/new#/name",
                target="oecm:/old#/name",
                reason="cycle",
            )

    def test_delta_history_and_rfc_numbers(self):
        self.seed({"oecm": "1.0", "x-content": "large context " * 10000, "x-num": 1})
        original = self.server.call("read_model", {})["value"]
        models = {1: original}
        for rev in range(1, 36):
            operations = [
                {"op": "test", "path": "/x-num", "value": 1.0},
                {"op": "add", "path": "/x-array", "value": []},
                {"op": "add", "path": "/x-array/-", "value": rev},
            ]
            self.write(
                "patch_model",
                expected_revision=rev,
                reason="delta",
                operations=operations,
            )
            self.assertEqual(operations[1]["value"], [])  # no mutation of request
            models[rev + 1] = self.store.snapshot()["model"]
        for rev, model in models.items():
            self.assertEqual(self.store.historical(rev)["model"], model)
        deltas = self.store.db.execute(
            "SELECT count(*) FROM history_deltas"
        ).fetchone()[0]
        self.assertGreater(deltas, 30)
        with self.assertRaises(ValueError):
            patch({"x": 1}, [{"op": "test", "path": "/x", "value": True}])

    def test_bounded_read_and_typed_error(self):
        self.seed({"oecm": "1.0", "x-big": "x" * 300000})
        with self.assertRaises(ResponseTooLarge):
            self.server.call("read_model", {})
        self.assertEqual(
            self.server.call("read_model", {"path": "/oecm"})["value"], "1.0"
        )
        error = self.server.dispatch_method(
            "tools/call", {"name": "read_model", "arguments": {"path": "/missing"}}
        )
        self.assertTrue(error["isError"])
        self.assertEqual(error["structuredContent"]["error"]["code"], "NOT_FOUND")

    def decide_contested(self, count):
        """One contested description per component, each decided at its own revision."""
        self.seed(
            {
                "oecm": "1.0",
                "components": {f"c{i}": {"description": "old"} for i in range(count)},
            }
        )
        for i in range(count):
            target = f"oecm:/c{i}#/description"
            self.record(f"a{i}", "claim", {"target": target, "value": "A"})
            self.record(f"b{i}", "claim", {"target": target, "value": "B"})
            self.write(
                "resolve_claims",
                id=f"d{i}",
                target=target,
                selected=f"a{i}",
                claim_ids=[f"a{i}", f"b{i}"],
                rationale="provider code",
                expected_revision=self.store.revision(),
            )
            self.write(
                "patch_model",
                expected_revision=self.store.revision(),
                reason="unrelated edit",
                operations=[
                    {"op": "add", "path": f"/components/c{i}/title", "value": "T"}
                ],
            )

    def count_historical_reads(self):
        calls = []
        original = self.store.historical

        def counted(revision):
            calls.append(revision)
            return original(revision)

        self.store.historical = counted
        self.addCleanup(setattr, self.store, "historical", original)
        return calls

    def test_withdrawn_rejected_candidate_keeps_decision(self):
        self.seed(
            {"oecm": "1.0", "components": {"api": {"description": "Old text"}}}
        )
        target = "oecm:/api#/description"
        self.record("win", "claim", {"target": target, "value": "Winner"})
        self.record("lose", "claim", {"target": target, "value": "Loser"})
        self.write(
            "resolve_claims",
            id="d",
            target=target,
            selected="win",
            claim_ids=["win", "lose"],
            rationale="provider code",
            expected_revision=1,
        )
        self.write("withdraw_claim", id="lose", reason="outdated wiki")
        self.assertTrue(self.server.call("get_claims", {"target": target})["resolved"])
        result = self.server.call("export_model", {"draft": True})
        api = result["model"]["components"]["api"]
        self.assertEqual(api["description"], "Winner")
        self.assertEqual(
            [(x["value"], x["rank"]) for x in api["alternatives"]],
            [("Loser", "deprecated")],
        )
        self.assertEqual(result["knowledgeProjection"]["issues"], [])
        report = self.server.call("coverage_report", {})
        self.assertEqual(report["unresolvedContradictionTargets"], [])
        # Withdrawing the selected claim does make the decision stale.
        self.write("withdraw_claim", id="win", reason="wrong revision")
        self.assertFalse(self.server.call("get_claims", {"target": target})["resolved"])
        result = self.server.call("export_model", {"draft": True})
        api = result["model"]["components"]["api"]
        self.assertEqual(api["description"], "Old text")
        self.assertIn(
            "stale",
            result["knowledgeProjection"]["issues"][0]["reason"],
        )

    def test_unpromoted_decision_leaves_candidates_open(self):
        self.seed({"oecm": "1.0", "components": {"api": {"description": "Old"}}})
        target = "oecm:/api#/description"
        self.record("win", "claim", {"target": target, "value": "Winner"})
        self.record("lose", "claim", {"target": target, "value": "Loser"})
        self.write(
            "resolve_claims",
            id="d",
            target=target,
            selected="win",
            claim_ids=["win", "lose"],
            rationale="provider code",
            expected_revision=1,
        )
        self.write(
            "patch_model",
            expected_revision=1,
            reason="independent finding",
            operations=[
                {"op": "replace", "path": "/components/api/description", "value": "New"}
            ],
        )
        # The export cannot carry the decision, so nothing is settled in it.
        result = self.server.call("export_model", {"draft": True})
        api = result["model"]["components"]["api"]
        self.assertEqual(api["description"], "New")
        self.assertEqual(
            sorted((x["value"], x["rank"]) for x in api["alternatives"]),
            [("Loser", "normal"), ("Winner", "normal")],
        )
        self.assertEqual(len(result["knowledgeProjection"]["issues"]), 1)

    def test_projection_reads_no_history_for_new_decisions(self):
        self.decide_contested(20)
        calls = self.count_historical_reads()
        preview = self.server.call("knowledge_preview", {})
        self.assertEqual(calls, [])
        self.assertEqual(preview["selectedFacts"], 20)
        self.assertEqual(preview["issueCount"], 0)
        decision = self.server.call("get_claims", {"target": "oecm:/c0#/description"})[
            "decisions"
        ][0]
        self.assertEqual(decision["baseline"], {"found": True, "value": "old"})

    def test_schema_3_decisions_without_baseline(self):
        self.decide_contested(5)
        expected = self.server.call("export_model", {"draft": True})["model"]
        # Recreate the schema 3 shape: decisions without the baseline column.
        with self.store.tx():
            self.store.db.execute("ALTER TABLE decisions DROP COLUMN baseline")
            self.store.db.execute("PRAGMA user_version=3")
        self.store.db.close()
        self.store = Store(Path(self.temp.name) / "db.sqlite")
        self.addCleanup(self.store.db.close)
        self.server = Server(self.store, Validator(), Skills())
        version = self.store.db.execute("PRAGMA user_version").fetchone()[0]
        self.assertEqual(version, 4)
        revisions = {
            r[0] for r in self.store.db.execute("SELECT model_revision FROM decisions")
        }
        self.assertEqual(len(revisions), 5)
        calls = self.count_historical_reads()
        exported = self.server.call("export_model", {"draft": True})["model"]
        self.assertEqual(exported, expected)
        # Each needed revision is rebuilt once, not once per target and kept.
        self.assertEqual(sorted(calls), sorted(revisions))
        # An independent edit after a legacy decision still blocks promotion.
        self.write(
            "patch_model",
            expected_revision=self.store.revision(),
            reason="later discovery",
            operations=[
                {"op": "replace", "path": "/components/c0/description", "value": "new"}
            ],
        )
        result = self.server.call("export_model", {"draft": True})
        self.assertEqual(result["model"]["components"]["c0"]["description"], "new")
        self.assertEqual(
            [i["target"] for i in result["knowledgeProjection"]["issues"]],
            ["oecm:/c0#/description"],
        )

    def test_skill_metadata_file_ignored(self):
        root = Path(self.temp.name) / "guard"
        root.mkdir()
        (root / "SKILL.md").write_text(
            "---\nname: explanation-planning\ndescription: Test\n---\nText"
        )
        (root / ".DS_Store").write_bytes(b"\x00")
        self.assertEqual(len(Skills(root).entries), 2)
