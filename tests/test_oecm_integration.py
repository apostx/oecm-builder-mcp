"""Round-trip against the official OECM examples and reference CLI.

Set OECM_CHECKOUT to a trusted checkout of oecm-tools with its npm dependencies installed.
"""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from oecm_builder.server import Server
from oecm_builder.skills import Skills
from oecm_builder.store import Store, COLLECTIONS
from oecm_builder.validation import Validator


@unittest.skipUnless(os.getenv("OECM_CHECKOUT"), "OECM_CHECKOUT not set")
class ReferenceIntegration(unittest.TestCase):
    def setUp(self):
        self.checkout = Path(os.environ["OECM_CHECKOUT"]).resolve()
        self.cli = self.checkout / "packages/cli/src/main.ts"
        self.specification = self.checkout / "packages/specification"
        # The version of the specification that the tooling implements: the latest it has.
        self.version = max(
            (p.name for p in (self.specification / "schemas").iterdir() if p.is_dir()),
            key=lambda name: [int(part) for part in name.split(".")],
        )
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.server = Server(
            Store(Path(self.temp.name) / "model.sqlite"),
            Validator(self.checkout),
            Skills(),
        )
        self.addCleanup(self.server.store.db.close)
        self.serial = 0

    def write(self, name, **args):
        self.serial += 1
        return self.server.call(
            name, {"actor": "integration-test", "request_id": str(self.serial), **args}
        )

    def cli_json(self, command, path):
        result = subprocess.run(
            [
                "node",
                str(self.cli),
                command,
                str(path),
                "--format",
                "json",
                "--offline",
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def test_published_schema_version(self):
        from jsonschema import Draft202012Validator
        from referencing import Registry, Resource

        directory = self.specification / "schemas/1.0"
        schemas = [json.loads(p.read_text()) for p in directory.rglob("*.json")]
        registry = Registry().with_resources(
            (s["$id"], Resource.from_contents(s)) for s in schemas if "$id" in s
        )
        schema = json.loads((directory / "model.schema.json").read_text())
        self.assertEqual(schema["title"], "OECM model 1.0")
        validator = Draft202012Validator(schema, registry=registry)
        self.assertTrue(validator.is_valid({"oecm": "1.0"}))
        self.assertFalse(validator.is_valid({"oecm": "0.1"}))
        self.assertTrue(
            validator.is_valid(
                {"oecm": "1.0", "models": [{"oecm": "1.0", "namespace": "a"}]}
            )
        )
        self.assertFalse(
            validator.is_valid(
                {"oecm": "1.0", "models": [{"oecm": "0.1", "namespace": "a"}]}
            )
        )

    def test_schemas_of_the_checkout(self):
        files = self.server.call("list_schema", {"version": self.version})["files"]
        self.assertIn("model.schema.json", files)
        schema = self.server.call(
            "list_schema", {"version": self.version, "path": "model.schema.json"}
        )
        self.assertEqual(schema["title"], f"OECM model {self.version}")

    def test_reference_fixtures(self):
        schema_dir = self.specification / "schemas" / self.version
        schema = json.loads((schema_dir / "model.schema.json").read_text())
        collections = set()
        for key, prop in schema["$defs"]["model"]["properties"].items():
            ref = prop.get("$ref", "")
            if ref and not ref.startswith("#"):
                file, pointer = ref.split("#")
                definition = json.loads((schema_dir / file).read_text())
                for part in pointer.strip("/").split("/"):
                    definition = definition[part]
                if "x-oecm-collection" in definition:
                    collections.add(key)
        self.assertEqual(set(COLLECTIONS), collections)

        seen = set()

        def visit(model):
            seen.update(k for k in collections if model.get(k))
            for child in model.get("models", []):
                visit(child)

        fixtures = sorted(
            self.checkout.glob("packages/export/test/fixtures/*/oecm.yaml")
        )
        fixtures += [
            self.checkout / file
            for file in (
                "packages/specification/examples/platform/oecm.yaml",
                "packages/specification/examples/online-boutique/oecm.yaml",
                "packages/core/test/fixtures/platform.single.yaml",
            )
        ]
        self.assertGreaterEqual(len(fixtures), 20)
        revision = 0
        for path in fixtures:
            with self.subTest(fixture=str(path.relative_to(self.checkout))):
                model = self.cli_json("bundle", path)
                visit(model)
                imported = self.write(
                    "import_model",
                    expected_revision=revision,
                    model=model,
                    reason="reference fixture",
                )
                revision = imported["revision"]
                exported = self.server.call("export_model", {})["model"]
                self.assertEqual(exported, model)
                # Reconstruct the model using incremental edits, including nested
                # models and any native/extension properties present.
                cleared = self.write(
                    "import_model",
                    expected_revision=revision,
                    model={"oecm": model["oecm"]},
                    reason="start incremental build",
                    draft=True,
                )
                revision = cleared["revision"]
                for key, value in model.items():
                    if key == "oecm":
                        continue
                    revision = self.write(
                        "patch_model",
                        expected_revision=revision,
                        reason="incremental build",
                        operations=[
                            {
                                "op": "add",
                                "path": "/" + key.replace("~", "~0").replace("/", "~1"),
                                "value": value,
                            }
                        ],
                    )["revision"]
                rebuilt = self.server.call("export_model", {})["model"]
                self.assertEqual(rebuilt, model)
                exported_path = Path(self.temp.name) / "export.json"
                exported_path.write_text(json.dumps(rebuilt), encoding="utf-8")
                self.assertEqual(
                    self.cli_json("resolve", exported_path),
                    self.cli_json("resolve", path),
                )
        print(
            f"Reference models: {len(fixtures)}; populated collections: {len(seen)}/{len(collections)}"
        )
        self.assertEqual(
            seen, collections, "Missing fixture coverage: " + str(collections - seen)
        )

    def test_real_migration_and_history(self):
        old = {
            "oecm": "0.1",
            "name": "Shop",
            "components": {"api": {"name": "API"}, "db": {"name": "Database"}},
            "interactions": {
                "api-uses-db": {"source": "api", "target": "db"},
                "db-answers-api": {"source": "db", "target": "api", "dataFlow": "both"},
            },
            "models": [
                {
                    "oecm": "0.1",
                    "namespace": "team",
                    "components": {"worker": {"name": "Worker"}},
                    "interactions": {
                        "worker-calls-api": {"source": "worker", "target": "/api"}
                    },
                }
            ],
        }
        self.write(
            "import_model",
            expected_revision=0,
            model=old,
            reason="older version",
            draft=True,
        )
        self.write(
            "put_record",
            id="q",
            kind="question",
            scope="team",
            status="open",
            data={"question": "Which services use this API?"},
            expected_revision=0,
        )
        self.write("migrate_model", expected_revision=1, reason="0.1 to the latest")
        # The projection takes the version that the tooling migrates to.
        self.assertEqual(self.server.call("knowledge_preview", {})["issues"], [])
        migrated = self.server.call("export_model", {})["model"]
        self.assertEqual(migrated["oecm"], self.version)
        self.assertEqual(migrated["models"][0]["oecm"], self.version)
        self.assertEqual(
            migrated["interactions"]["api-uses-db"]["dataFlow"], "to-target"
        )
        self.assertEqual(migrated["interactions"]["db-answers-api"]["dataFlow"], "both")
        self.assertEqual(
            migrated["models"][0]["interactions"]["worker-calls-api"]["dataFlow"],
            "to-target",
        )
        self.assertEqual(self.server.call("read_model", {"revision": 1})["value"], old)
        self.assertEqual(
            self.server.call("get_record", {"id": "q"})["model_revision"], 1
        )
        history = self.server.call("list_history", {})["history"]
        self.assertEqual(
            (history[-1]["kind"], history[-1]["previous_version"]), ("migration", "0.1")
        )

    def test_an_analysed_workspace_moves_from_1_0(self):
        """MIGRATION.md: the working records outlive the migration, and the export says the same."""
        model = self.cli_json(
            "bundle", self.specification / "examples/platform/oecm.yaml"
        )
        self.assertEqual(model["oecm"], "1.0")
        self.write("import_model", expected_revision=0, model=model, reason="analysed")

        def record(id, kind, status, data):
            self.write(
                "put_record",
                id=id,
                kind=kind,
                scope="orders",
                status=status,
                data=data,
                expected_revision=0,
            )

        entity = self.server.call("search_model", {"query": "Orders API"})["entities"][0]
        target = entity["targetPrefix"] + "/summary"
        for name in ("contract", "code"):
            record(
                name,
                "evidence",
                "recorded",
                {
                    "source": {
                        "kind": "repository",
                        "url": "https://example.com/orders",
                        "path": name + ".yaml",
                        "revision": "abc",
                    },
                    "basis": "declared",
                },
            )
        record(
            "claim-a",
            "claim",
            "recorded",
            {"target": target, "value": "Takes orders.", "evidenceIds": ["contract"]},
        )
        record(
            "claim-b",
            "claim",
            "recorded",
            {"target": target, "value": "Takes and tracks orders.", "evidenceIds": ["code"]},
        )
        record(
            "claim-open",
            "claim",
            "recorded",
            {"target": "pending:invoice-service", "value": "Sends invoices", "evidenceIds": ["code"]},
        )
        record("question", "question", "open", {"question": "Who bills the orders?"})
        record(
            "coverage",
            "coverage",
            "partial",
            {"entity": entity["id"], "note": "Billing is open."},
        )
        self.write(
            "resolve_claims",
            id="decision",
            target=target,
            selected="claim-b",
            claim_ids=["claim-a", "claim-b"],
            rationale="The code shows the tracking.",
            expected_revision=1,
        )

        def state():
            exported = self.server.call("export_model", {})
            preview = self.server.call("knowledge_preview", {})
            return {
                "model": exported["model"],
                "issues": preview["issues"],
                "claims": self.server.call("get_claims", {"target": target}),
                "records": self.server.call("list_records", {})["records"],
                "diagnostics": self.server.call("validate_model", {})["diagnostics"],
                "reliability": self.server.call("reliability_report", {}),
            }

        def versions(value, version):
            if isinstance(value, dict):
                return {
                    k: version if k == "oecm" else versions(v, version)
                    for k, v in value.items()
                }
            return [versions(v, version) for v in value] if isinstance(value, list) else value

        before = state()
        revision = self.server.call("model_overview", {})["revision"]
        self.assertIn("Takes and tracks orders.", json.dumps(before["model"]))
        moved = self.write("migrate_model", expected_revision=revision, reason="1.0 to the latest")
        self.assertEqual(moved, {"revision": revision + 1, "oecm": self.version})
        after = state()
        self.assertNotEqual(after["model"], before["model"])
        for key in before:
            with self.subTest(key):
                a, b = (versions(each[key], "") for each in (before, after))
                for each in (a, b):
                    if isinstance(each, dict):
                        each.pop("revision", None)
                self.assertEqual(a, b)

        # The export goes back to 1.0 by its version alone, until it uses what 1.1 adds.
        validator = self.server.validator
        self.assertTrue(validator.validate(versions(after["model"], "1.0"))["valid"])
        self.write(
            "patch_model",
            expected_revision=revision + 1,
            reason="what 1.1 adds",
            operations=[
                {
                    "op": "add",
                    "path": "/aiResources",
                    "value": {"review": {"name": "Code review", "kind": "skill"}},
                }
            ],
        )
        exported = self.server.call("export_model", {})["model"]
        self.assertEqual(exported["aiResources"]["review"]["kind"], "skill")
        self.assertFalse(validator.validate(versions(exported, "1.0"))["valid"])

    def test_invalid_export_and_import(self):
        invalid = {
            "oecm": "1.0",
            "components": {"api": {"name": "API"}},
            "interactions": {"missing": {"source": "api", "target": "nonexistent"}},
        }
        with self.assertRaises(ValueError):
            self.write(
                "import_model",
                expected_revision=0,
                model=invalid,
                reason="unresolved dependency",
            )
        self.write(
            "import_model",
            expected_revision=0,
            model=invalid,
            reason="draft",
            draft=True,
        )
        self.assertFalse(self.server.call("validate_model", {})["valid"])
        with self.assertRaises(ValueError):
            self.server.call("export_model", {})
        self.assertEqual(
            self.server.call("export_model", {"draft": True})["model"], invalid
        )
