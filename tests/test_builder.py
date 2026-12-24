import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
import hashlib
from hashlib import sha256
from pathlib import Path
from oecm_builder.store import Store, COLLECTIONS, Conflict
from oecm_builder.server import INSTRUCTIONS, Server, RPCError
from oecm_builder.validation import Validator
from oecm_builder.skills import Skills


class FakeValidator(Validator):
    def validate(self, model):
        return {
            "valid": model["oecm"] == "1.0",
            "stdout": "",
            "stderr": "",
            "exitCode": 0 if model["oecm"] == "1.0" else 1,
        }

    def migrate(self, model):
        return {**model, "oecm": "1.0"}


class BuilderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "test.sqlite")
        self.s = Server(Store(self.db), FakeValidator(), Skills())

    def tearDown(self):
        self.s.store.db.close()
        self.tmp.cleanup()

    def test_checkout_layouts(self):
        # oecm-tools, and a checkout from before the tooling left the specification's repository.
        for schemas in ("packages/specification/schemas", "schemas"):
            with self.subTest(schemas=schemas), tempfile.TemporaryDirectory() as tmp:
                directory = Path(tmp) / schemas / "1.0"
                directory.mkdir(parents=True)
                (directory / "model.schema.json").write_text('{"title": "Model"}')
                validator = Validator(tmp)
                self.assertEqual(
                    validator.schema("1.0", None), {"files": ["model.schema.json"]}
                )
                self.assertEqual(
                    validator.schema("1.0", "model.schema.json"), {"title": "Model"}
                )
                with self.assertRaisesRegex(ValueError, "Unknown schema file"):
                    validator.schema("1.0", "../../package.json")
                # The specification alone has schemas, but no command.
                with self.assertRaisesRegex(ValueError, "oecm-org/oecm-tools"):
                    validator.validate({"oecm": "1.0"})

    def write(self, name, request_id, **kwargs):
        return self.s.call(
            name, {"actor": "agent-a", "request_id": request_id, **kwargs}
        )

    def patch(self, request_id, expected_revision, operations):
        return self.write(
            "patch_model",
            request_id,
            expected_revision=expected_revision,
            operations=operations,
            reason="test",
        )

    def record(
        self, id, kind, data, scope="shared", status="open", expected_revision=0
    ):
        return self.write(
            "put_record",
            id + str(expected_revision),
            id=id,
            kind=kind,
            data=data,
            scope=scope,
            status=status,
            expected_revision=expected_revision,
        )

    def test_lossless_roundtrip_all_collection_names(self):
        # Synthetic generic values test storage preservation, NOT OECM schema conformance.
        original = {
            "oecm": "1.0",
            "models": [
                {
                    "namespace": "service-a",
                    "components": {
                        "a": {"description": "A", "x-example": {"a/b": [None, True, 3]}}
                    },
                }
            ],
            "x-custom": {"value": "é"},
            "formats": {"custom": {"hello": [1, 2]}},
        }
        original.update(
            {
                c: {
                    f"{c.lower()}-id": {
                        "name": c,
                        "x-test": {"nested": [1, 2, {"test": False}]},
                    }
                }
                for c in COLLECTIONS
            }
        )
        self.write(
            "import_model",
            "import",
            expected_revision=0,
            model=original,
            reason="test",
            draft=True,
        )
        self.assertEqual(
            self.s.call("export_model", {"draft": True})["model"], original
        )
        self.assertEqual(
            self.s.call(
                "read_model", {"path": "/models/0/components/a/x-example/a~1b/0"}
            )["value"],
            None,
        )
        self.assertEqual(
            self.s.call("coverage_report", {})["collectionCounts"]["components"], 2
        )

    def test_revision_and_replay(self):
        operations = [{"op": "add", "path": "/name", "value": "First"}]
        a = self.patch("a", 0, operations)
        self.assertEqual(a, self.patch("a", 0, operations))
        with self.assertRaises(ValueError):
            self.patch("a", 0, [{"op": "add", "path": "/name", "value": "Second"}])
        with self.assertRaises(ValueError):
            self.patch("b", 0, operations)
        self.assertEqual(
            self.s.call("read_model", {"revision": 0})["value"], {"oecm": "1.0"}
        )

    def test_atomic_patch_failure(self):
        with self.assertRaises(Exception):
            self.patch(
                "a",
                0,
                [
                    {"op": "add", "path": "/name", "value": "A"},
                    {"op": "remove", "path": "/missing"},
                ],
            )
        self.assertEqual(
            self.s.store.snapshot(), {"revision": 0, "model": {"oecm": "1.0"}}
        )

    def test_parallel_workers(self):
        def worker(n):
            other = Server(Store(self.db), FakeValidator(), Skills())
            try:
                for i in range(10):
                    other.call(
                        "put_record",
                        dict(
                            actor=str(n),
                            request_id=f"{n}-{i}",
                            id=f"{n}-{i}",
                            kind="observation",
                            scope=f"project-{n}",
                            status="open",
                            data={"i": i},
                            expected_revision=0,
                        ),
                    )
                try:
                    other.call(
                        "patch_model",
                        dict(
                            actor=str(n),
                            request_id=f"patch-{n}",
                            expected_revision=0,
                            operations=[
                                {"op": "add", "path": "/name", "value": str(n)}
                            ],
                            reason="test",
                        ),
                    )
                    return 1
                except ValueError:
                    return 0
            finally:
                other.store.db.close()

        with ThreadPoolExecutor(max_workers=4) as executor:
            successes = list(executor.map(worker, range(4)))
        self.assertEqual(sum(successes), 1)
        self.assertEqual(
            len(self.s.call("list_records", {"limit": 100})["records"]), 40
        )

    def test_evidence_and_unresolved_conflicts(self):
        self.record(
            "source-a",
            "evidence",
            {"path": "api.ts", "revision": "commit-a", "basis": "declared"},
            "a",
        )
        self.record(
            "a",
            "claim",
            {
                "target": "pending:contract:orders/create",
                "value": "POST",
                "evidenceIds": ["source-a"],
            },
            "a",
        )
        self.record(
            "b",
            "claim",
            {"target": "pending:contract:orders/create", "value": "PUT"},
            "b",
        )
        target = "pending:contract:orders/create"
        self.assertTrue(self.s.call("get_claims", {"target": target})["contradiction"])
        self.assertEqual(
            self.s.call("coverage_report", {})["unresolvedContradictionTargets"],
            [target],
        )
        self.write(
            "resolve_claims",
            "d1",
            id="d1",
            target=target,
            selected="a",
            claim_ids=["a", "b"],
            rationale="provider code declares POST",
            expected_revision=0,
            operations=[{"op": "add", "path": "/x-test", "value": "POST"}],
        )
        self.assertTrue(self.s.call("get_claims", {"target": target})["resolved"])
        self.record(
            "c", "claim", {"target": target, "value": "PATCH"}, "unknown-project"
        )
        self.assertFalse(self.s.call("get_claims", {"target": target})["resolved"])
        self.assertEqual(
            len(self.s.call("get_claims", {"target": target})["claims"]), 3
        )
        with self.assertRaises(ValueError):
            self.write(
                "resolve_claims",
                "d2",
                id="d2",
                target=target,
                selected="b",
                claim_ids=["a", "b"],
                rationale="stale",
                expected_revision=1,
            )

    def test_checkpoint_and_pagination(self):
        self.record(
            "question-a",
            "question",
            {"question": "Which system calls this?"},
            "unknown-project",
        )
        self.record("checkpoint-a", "checkpoint", {"remaining": ["question-a"]}, "a")
        self.record(
            "checkpoint-a", "checkpoint", {"remaining": []}, "a", expected_revision=1
        )
        s = Server(Store(self.db), FakeValidator(), Skills())
        self.assertEqual(s.call("get_record", {"id": "checkpoint-a"})["revision"], 2)
        self.assertEqual(
            len(s.call("record_history", {"id": "checkpoint-a"})["history"]), 2
        )
        page = s.call("list_records", {"limit": 1})
        self.assertIsNotNone(page["nextAfter"])
        self.assertEqual(
            len(s.call("list_records", {"after": page["nextAfter"]})["records"]), 1
        )
        s.store.db.close()

    def test_migration_history(self):
        self.write(
            "import_model",
            "old",
            expected_revision=0,
            model={"oecm": "0.1", "name": "A"},
            reason="old",
            draft=True,
        )
        self.record("q", "question", {"question": "What does A do?"})
        self.write("migrate_model", "migrate", expected_revision=1, reason="upgrade")
        self.assertEqual(
            self.s.call("read_model", {"revision": 1})["value"]["oecm"], "0.1"
        )
        self.assertEqual(self.s.call("get_record", {"id": "q"})["model_revision"], 1)
        self.assertEqual(
            self.s.call("list_history", {})["history"][-1]["previous_version"], "0.1"
        )

    def test_migration_of_a_current_model_changes_nothing(self):
        self.write(
            "patch_model",
            "name",
            expected_revision=0,
            reason="name",
            operations=[{"op": "add", "path": "/name", "value": "A"}],
        )
        result = self.write("migrate_model", "migrate", expected_revision=1, reason="upgrade")
        self.assertEqual(
            (result["revision"], result["oecm"], result["unchanged"]), (1, "1.0", True)
        )
        # No barrier: an edit from before still rebases, and changes can be traced.
        self.assertEqual(self.s.call("list_history", {})["history"][-1]["kind"], "patch")
        self.s.call("list_changes", {"author": "test", "after_revision": 0})
        with self.assertRaises(Conflict):
            self.write("migrate_model", "stale", expected_revision=0, reason="upgrade")

    def test_invalid_export_and_includes(self):
        s = Server(Store(self.db), Validator(), Skills())
        with self.assertRaises(ValueError):
            s.call("export_model", {})
        self.assertTrue(s.call("export_model", {"draft": True})["draft"])
        s.store.db.close()
        with self.assertRaises(ValueError):
            self.patch(
                "a",
                0,
                [
                    {
                        "op": "add",
                        "path": "/description",
                        "value": {"$includeText": "/etc/passwd"},
                    }
                ],
            )
        with self.assertRaises(ValueError):
            self.patch(
                "b", 0, [{"op": "add", "path": "/models", "value": ["/etc/passwd"]}]
            )
        with self.assertRaises(ValueError):
            self.patch(
                "c",
                0,
                [
                    {
                        "op": "add",
                        "path": "/models",
                        "value": [{"oecm": "1.0", "models": ["../private.json"]}],
                    }
                ],
            )
        self.patch(
            "d",
            0,
            [
                {
                    "op": "add",
                    "path": "/x-extension",
                    "value": {"models": ["not-an-include"]},
                }
            ],
        )

    def test_bundled_guard_matches_provenance(self):
        root = Path(__file__).resolve().parents[1]
        provenance = (root / "GUARD_PROVENANCE.md").read_text(encoding="utf-8")
        vendor = root / "oecm_builder/vendor/explanation-planning"
        files = sorted(p for p in vendor.rglob("*") if p.is_file())
        self.assertEqual(len(files), 3)
        for path in files:
            data = path.read_bytes()
            blob = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
            name = path.relative_to(vendor).as_posix()
            self.assertIn(f"| `{name}` | `{blob}` |", provenance)
        # Agents are pointed at the guard for every human-readable text.
        uri = "skill://oecm-builder/explanation-planning/SKILL.md"
        self.assertIn(uri, INSTRUCTIONS)
        self.assertIn(uri, (root / "oecm_builder/SKILL.md").read_text(encoding="utf-8"))
        served = {e["frontmatter"]["name"] for e in Skills().entries.values()}
        self.assertEqual(served, {"build-oecm", "explanation-planning"})

    def test_skills_manifest_and_guard(self):
        root = Path(self.tmp.name) / "guard"
        root.mkdir()
        (root / "SKILL.md").write_text(
            "---\nname: explanation-planning\ndescription: Test guard\n---\nInstructions.\n"
        )
        (root / "refs.md").write_text("More instructions.")
        self.s.skills = Skills(root)
        meta = {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}}
        self.assertEqual(
            self.s.dispatch("server/discover", meta)["resultType"], "complete"
        )
        entries = self.s.dispatch("skills/list", meta)["skills"]
        self.assertEqual(len(entries), 2)
        for entry in entries:
            response = self.s.dispatch("skills/get", {**meta, "uri": entry["uri"]})
            self.assertEqual(response["skill"], entry)
            self.assertEqual(response["ttlMs"], 0)
            self.assertEqual(response["cacheScope"], "private")
            for f in entry["resources"]:
                text = self.s.dispatch("resources/read", {**meta, "uri": f["uri"]})[
                    "contents"
                ][0]["text"]
                self.assertEqual(
                    f["digest"], "sha256:" + sha256(text.encode()).hexdigest()
                )
        with self.assertRaises(RPCError):
            self.s.dispatch("resources/read", {**meta, "uri": "file:///etc/passwd"})

    def test_stdio_restart_and_protocol(self):
        meta = {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}}

        def invoke(messages):
            proc = subprocess.run(
                [sys.executable, "-m", "oecm_builder", "--transport", "builtin", "--db", self.db],
                input="".join(json.dumps(m) + "\n" for m in messages),
                text=True,
                capture_output=True,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return [json.loads(l) for l in proc.stdout.splitlines()]

        def msg(i, method, params):
            return {"jsonrpc": "2.0", "id": i, "method": method, "params": params}

        args = dict(
            actor="worker",
            request_id="durable",
            id="work",
            kind="checkpoint",
            scope="project",
            status="open",
            data={"next": "inspect code"},
            expected_revision=0,
        )
        replies = invoke(
            [
                msg(1, "server/discover", meta),
                msg(2, "tools/call", {**meta, "name": "put_record", "arguments": args}),
            ]
        )
        self.assertEqual(replies[1]["result"]["structuredContent"]["revision"], 1)
        replies = invoke(
            [
                msg(
                    1,
                    "initialize",
                    {
                        "protocolVersion": "2025-11-25",
                        "capabilities": {},
                        "clientInfo": {"name": "test", "version": "1"},
                    },
                ),
                msg(
                    2, "tools/call", {"name": "get_record", "arguments": {"id": "work"}}
                ),
            ]
        )
        self.assertEqual(
            replies[1]["result"]["structuredContent"]["data"]["next"], "inspect code"
        )
        replies = invoke(
            [
                msg(
                    1,
                    "server/discover",
                    {
                        "_meta": {
                            "io.modelcontextprotocol/protocolVersion": "1900-01-01"
                        }
                    },
                )
            ]
        )
        self.assertEqual(replies[0]["error"]["code"], -32022)


if __name__ == "__main__":
    unittest.main()
