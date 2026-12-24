"""What a model leaves out is said, by entity, until it is filled or explained."""

import json
import os
from pathlib import Path
import random
import tempfile
import unittest

from jsonschema import ValidationError

from oecm_builder.gaps import AREAS, MODEL, RULES, View, find_gaps
from oecm_builder.server import Server
from oecm_builder.skills import Skills
from oecm_builder.store import COLLECTIONS, Store
from oecm_builder.validation import Validator

# A shop in which every rule applies to something and every fact is known.
COMPLETE = {
    "oecm": "1.0",
    "groups": {"web-team": {"name": "Web team"}},
    "domains": {"commerce": {"name": "Commerce"}},
    "repositories": {"shop-code": {"url": "https://example.com/shop"}},
    "environments": {"production": {"name": "Production"}},
    "systems": {
        "shop": {
            "name": "Shop",
            "summary": "Sells books.",
            "owner": "web-team",
            "domain": "commerce",
            "repositories": ["shop-code"],
        },
        "bank": {"name": "Bank", "summary": "Charges cards.", "external": True},
    },
    "components": {
        "storefront": {
            "name": "Storefront",
            "kind": "website",
            "summary": "Shows the books.",
            "system": "shop",
            "technologies": [{"name": "PHP", "kind": "language", "version": "8.3"}],
        },
        "orders": {
            "name": "Orders",
            "kind": "service",
            "summary": "Takes orders.",
            "system": "shop",
            "technologies": ["Go"],
            "documentation": [{"document": "orders-api"}],
        },
        "orders-db": {
            "name": "Orders database",
            "kind": "database",
            "summary": "Keeps the orders.",
            "system": "shop",
            "technologies": ["PostgreSQL"],
        },
    },
    "interfaces": {
        "orders-http": {
            "name": "Orders API",
            "provider": "orders",
            "protocol": "https",
            "documentation": [{"document": "orders-api"}],
        }
    },
    "interactions": {
        "place-order": {
            "source": "storefront",
            "target": "orders-http",
            "protocol": "https",
        },
        "store-order": {
            "source": "orders",
            "target": "orders-db",
            "protocol": "postgresql",
            "dataAccess": [{"table": "order-rows", "mode": "write"}],
        },
    },
    "documents": {
        "orders-api": {
            "title": "Orders API",
            "format": "openapi",
            "content": "openapi: 3.1.0",
        }
    },
    "resources": {
        "cluster": {"name": "Cluster", "environment": "production"},
        "shop-namespace": {"name": "Namespace", "parent": "cluster"},
    },
    "deployments": {
        "shop-in-production": {"system": "shop", "resources": ["shop-namespace"]}
    },
    "dataStores": {
        "orders-store": {
            "name": "Orders",
            "engine": "PostgreSQL",
            "provider": "orders-db",
        }
    },
    "tables": {
        "order-rows": {
            "name": "orders",
            "summary": "One order of a customer.",
            "store": "orders-store",
            "columns": [{"name": "id", "type": "uuid"}],
        }
    },
    "flows": {
        "buy": {
            "name": "Buy a book",
            "trigger": "A customer pays.",
            "steps": [
                {"id": "place", "kind": "interaction", "interaction": "place-order"}
            ],
        }
    },
}


class GapTests(unittest.TestCase):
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

    def record(self, id, kind, data, status="partial", expected=0):
        return self.write(
            "put_record",
            id=id,
            kind=kind,
            data=data,
            status=status,
            scope="shared",
            expected_revision=expected,
        )

    def seed(self, **changes):
        """The complete model with some members of `collection/id` replaced or removed."""
        model = json.loads(json.dumps(COMPLETE))
        for path, value in changes.pop("at", {}).items():
            *parents, last = path.split("/")
            target = model
            for part in parents:
                target = target[part]
            if value is None:
                del target[last]
            else:
                target[last] = value
        self.write(
            "import_model",
            expected_revision=self.store.revision(),
            reason="test",
            model=model,
            draft=True,
        )

    def open(self):
        report = self.server.call("gap_report", {})
        return {gap["id"]: gap["open"] for gap in report["gaps"]}

    def test_a_complete_model_has_no_gaps_and_uses_every_rule(self):
        self.seed()
        report = self.server.call("gap_report", {})
        self.assertEqual((report["open"], report["gaps"]), (0, []))
        used = {(row["collection"], row["fact"]) for row in report["facts"]}
        self.assertEqual(
            used,
            {(rule.collection, rule.fact) for rule in RULES}
            | {(MODEL, area) for area in AREAS},
        )

    def test_each_missing_fact_is_named_at_its_entity(self):
        cases = {
            "systems/shop/summary": {"/shop": ["summary"]},
            "components/storefront/summary": {"/storefront": ["summary"]},
            "components/storefront/technologies": {"/storefront": ["technologies"]},
            "interactions/place-order/protocol": {"/place-order": ["protocol"]},
            "interfaces/orders-http/documentation": {"/orders-http": ["contract"]},
            "documents/orders-api/content": {"/orders-api": ["content"]},
            "resources/cluster/environment": {"/shop-in-production": ["environment"]},
            "deployments/shop-in-production/resources": {
                "/shop-in-production": ["environment", "resources"]
            },
            "dataStores/orders-store/engine": {"/orders-store": ["engine"]},
            "dataStores/orders-store/provider": {"/orders-store": ["provider"]},
            "tables/order-rows/summary": {"/order-rows": ["summary"]},
            "tables/order-rows/columns": {"/order-rows": ["columns"]},
            "interactions/store-order/dataAccess": {"/order-rows": ["access"]},
            "flows/buy/trigger": {"/buy": ["trigger"]},
            # What a component has from its system is missing at both.
            "systems/shop/owner": {
                "/shop": ["owner"],
                "/orders": ["owner"],
                "/orders-db": ["owner"],
                "/storefront": ["owner"],
            },
            "systems/shop/domain": {
                "/shop": ["domain"],
                "/orders": ["domain"],
                "/orders-db": ["domain"],
                "/storefront": ["domain"],
            },
            # A database has no code of its own.
            "systems/shop/repositories": {"/orders": ["code"], "/storefront": ["code"]},
            "deployments/shop-in-production": {
                MODEL: ["deployments"],
                "/orders": ["deployment"],
                "/orders-db": ["deployment"],
                "/storefront": ["deployment"],
            },
            "tables/order-rows": {MODEL: ["tables"], "/orders-store": ["tables"]},
            "interactions/place-order": {"/storefront": ["interactions"]},
        }
        for path, expected in cases.items():
            with self.subTest(path):
                self.seed(at={path: None})
                self.assertEqual(self.open(), expected)

    def test_contracts_and_parts(self):
        # An API that others call needs a contract; a page that a person opens does not.
        self.seed(
            at={
                "interfaces/orders-http": None,
                "interactions/place-order/target": "orders",
                "components/orders/documentation": None,
                "actors": {"customer": {"name": "Customer"}},
                "interactions/visit": {
                    "source": "customer",
                    "target": "storefront",
                    "protocol": "https",
                },
            }
        )
        self.assertEqual(
            self.open(), {"/orders": ["contract"], "/orders-api": ["used"]}
        )
        self.seed(
            at={
                "systems/empty": {
                    "summary": "New.",
                    "owner": "web-team",
                    "domain": "commerce",
                }
            }
        )
        self.assertEqual(self.open(), {"/empty": ["parts"]})

    def test_facts_that_do_not_apply_are_not_asked_for(self):
        self.seed(
            at={
                # Part of an external system, beside the architecture, and an inner module.
                "components/card-api": {"summary": "Charges.", "system": "bank"},
                "components/analytics": {"summary": "Counts.", "peripheral": True},
                "components/basket": {
                    "summary": "Holds books.",
                    "parent": "storefront",
                    "technologies": ["PHP"],
                },
                # A library does not run anywhere, nor does an inner module without its parent.
                "components/money": {
                    "summary": "Adds prices.",
                    "kind": "library",
                    "system": "shop",
                    "technologies": ["Go"],
                },
                "components/tax-rules": {
                    "summary": "Knows the tax rates.",
                    "parent": "orders",
                    "technologies": ["Go"],
                },
                "interactions/add": {
                    "source": "tax-rules",
                    "target": "money",
                    "protocol": "in-process",
                },
                "interactions/charge": {
                    "source": "orders",
                    "target": "card-api",
                    "protocol": "https",
                },
                "interactions/count": {
                    "source": "basket",
                    "target": "analytics",
                    "protocol": "https",
                },
                "deployments/shop-in-production": {
                    "component": "storefront",
                    "resources": ["cluster"],
                },
                "dataStores/photos": {
                    "kind": "object",
                    "engine": "MinIO",
                    "provider": "orders",
                },
            }
        )
        # Only the two that the changed deployment no longer covers.
        self.assertEqual(
            self.open(), {"/orders": ["deployment"], "/orders-db": ["deployment"]}
        )

    def test_other_ways_to_state_a_fact(self):
        cases = {
            # The contract is named by the interaction, or by the interface of the component.
            "interaction": {
                "interfaces/orders-http": None,
                "components/orders/documentation": None,
                "interactions/place-order/target": "orders",
                "interactions/place-order/documentation": [{"document": "orders-api"}],
            },
            "interface": {"components/orders/documentation": None},
            "operation": {
                "interfaces/orders-http/documentation": None,
                "operations": {"create": {"interface": "orders-http"}},
            },
            "snapshot": {
                "tables/order-rows/columns": None,
                "dataSnapshots": {
                    "live": {
                        "store": "orders-store",
                        "tables": [
                            {"table": "order-rows", "columns": [{"name": "id"}]}
                        ],
                    }
                },
            },
            "relationship to the table": {
                "interactions/store-order/dataAccess": None,
                "relationships": {
                    "keeps": {
                        "type": "writes",
                        "source": "orders",
                        "target": "order-rows",
                    }
                },
            },
            "relationship to the store": {
                "interactions/store-order/dataAccess": None,
                "relationships": {
                    "keeps": {
                        "type": "reads",
                        "source": "orders",
                        "target": "orders-store",
                    }
                },
            },
        }
        for name, changes in cases.items():
            with self.subTest(name):
                self.seed(at=changes)
                self.assertEqual(self.open(), {})

    def test_references_across_namespaces_and_former_identifiers(self):
        model = {
            "oecm": "1.0",
            "groups": {"web-team": {}},
            "models": [
                {
                    "namespace": "a",
                    "systems": {"shop": {"formerIds": ["store"], "owner": "web-team"}},
                    "components": {"api": {"system": "store"}},
                },
                {"namespace": "b", "components": {"api": {"system": "a/shop"}}},
            ],
        }
        view = View(model)
        for ref in ("a/api", "b/api"):
            self.assertEqual(view.chain(ref), [ref, "a/shop"])
            self.assertTrue(view.inherits(view.entries[ref], "owner"))

    def test_explained_gaps_are_closed_until_the_reason_is_withdrawn(self):
        self.seed(at={"components/storefront/technologies": None, "flows": None})
        self.assertEqual(
            self.open(), {MODEL: ["flows"], "/storefront": ["technologies"]}
        )
        self.record("flows", "coverage", {"missing": {"flows": "Nobody could tell."}})
        answer = self.record(
            "storefront",
            "coverage",
            {"entity": "/storefront", "note": "Read."},
            "covered",
        )
        self.assertEqual(answer["openGaps"], ["technologies"])
        data = {
            "entity": "/storefront",
            "missing": {"technologies": "Its repository is not accessible."},
        }
        self.assertEqual(
            self.record("storefront", "coverage", data, expected=1)["openGaps"], []
        )
        self.assertEqual(self.open(), {})
        report = self.server.call("gap_report", {"explained": True})
        self.assertEqual((report["open"], report["explained"]), (0, 2))
        self.assertEqual(
            [gap["explained"] for gap in report["gaps"]],
            [{"flows": "Nobody could tell."}, data["missing"]],
        )
        self.record("storefront", "coverage", {"entity": "/storefront"}, expected=2)
        self.assertEqual(self.open(), {"/storefront": ["technologies"]})
        # A record that names the entity by an identifier it had before still explains it.
        self.write(
            "patch_model",
            expected_revision=self.store.revision(),
            reason="test",
            operations=[
                {
                    "op": "add",
                    "path": "/components/storefront/formerIds",
                    "value": ["web"],
                }
            ],
        )
        answer = self.record("web", "coverage", {**data, "entity": "/web"})
        self.assertEqual((answer["openGaps"], self.open()), ([], {}))
        self.record("web", "coverage", {"entity": "/web"}, expected=1)
        self.assertEqual(self.open(), {"/storefront": ["technologies"]})

    def test_an_explanation_has_to_name_a_known_fact_and_a_reason(self):
        for data in (
            {"entity": "/shop", "missing": {"technology": "Not found."}},
            {"entity": "/shop", "missing": {"technologies": " "}},
            {"entity": "/shop", "missing": ["technologies"]},
            {"missing": {"technologies": "Not found."}},
        ):
            with self.subTest(data), self.assertRaises((ValueError, ValidationError)):
                self.record("bad", "coverage", data)

    def test_a_claim_alone_does_not_fill_the_model(self):
        self.seed(at={"components/storefront/technologies": None})
        target = "oecm:/storefront#/technologies"
        claim = {"target": target, "value": ["PHP"], "basis": "observed"}
        self.record("php", "claim", claim, "open")
        exported = self.server.export(draft=True)
        self.assertNotIn("technologies", exported["model"]["components"]["storefront"])
        self.assertEqual(exported["workingReport"]["gaps"]["claimedOnly"], 1)
        gap = self.server.call("gap_report", {})["gaps"][0]
        self.assertEqual(gap["open"], ["technologies"])
        self.assertEqual(gap["claimed"], {"technologies": ["php"]})
        self.write(
            "resolve_claims",
            id="decision",
            target=target,
            selected="php",
            claim_ids=["php"],
            rationale="Nothing contradicts it.",
            expected_revision=self.store.revision(),
        )
        self.assertEqual(self.open(), {})
        # The answer to a coverage record reads the draft, and still knows the decision.
        coverage = {"entity": "/storefront"}
        self.assertEqual(self.record("c", "coverage", coverage)["openGaps"], [])
        self.assertEqual(
            self.server.export(draft=True)["model"]["components"]["storefront"][
                "technologies"
            ],
            ["PHP"],
        )

    def test_a_fact_claimed_to_be_absent_is_explained(self):
        self.seed(at={"dataStores/orders-store/provider": None})
        target = "oecm:/orders-store#/provider"
        self.record("none", "claim", {"target": target, "absent": True}, "open")
        self.assertEqual(self.open(), {})
        self.record("some", "claim", {"target": target, "value": "orders-db"}, "open")
        self.assertEqual(self.open(), {"/orders-store": ["provider"]})

    def test_filters_and_pages(self):
        self.seed(at={"systems/shop/owner": None, "flows/buy/trigger": None})
        call = lambda **args: self.server.call("gap_report", args)
        self.assertEqual(
            [gap["id"] for gap in call(collection="components")["gaps"]],
            ["/orders", "/orders-db", "/storefront"],
        )
        self.assertEqual(call(fact="trigger")["total"], 1)
        self.assertEqual(call(entity="/shop")["gaps"][0]["open"], ["owner"])
        first = call(limit=2)
        self.assertEqual((first["total"], first["nextOffset"]), (5, 2))
        rest = call(offset=2, limit=3)
        self.assertEqual((len(rest["gaps"]), rest["nextOffset"]), (3, None))
        # The totals are those of the whole model, whatever is listed.
        self.assertEqual({call(limit=1)["open"], call(fact="trigger")["open"]}, {5})

    def test_reports_and_exports_say_what_is_open(self):
        self.seed(at={"components/storefront/technologies": None})
        result = self.server.export(draft=True, full_context=True)
        self.assertEqual(result["workingReport"]["gaps"]["open"], 1)
        self.assertEqual(result["gaps"][0]["id"], "/storefront")
        self.server.export_path = str(Path(self.temp.name) / "model.json")
        result = self.server.call("export_model", {"write_file": True, "draft": True})
        self.assertEqual(result["workingReport"]["gaps"]["open"], 1)
        self.assertNotIn("gaps", json.loads(Path(result["file"]).read_text()))

    def test_malformed_drafts_do_not_stop_the_report(self):
        rng = random.Random(7)
        odd = [None, 1, True, "", "x", "a/b/c", [], [1], [None], {}, {"a": 1}]

        def spoil(value):
            if rng.random() < 0.15:
                return rng.choice(odd)
            if isinstance(value, dict):
                return {key: spoil(item) for key, item in value.items()}
            if isinstance(value, list):
                return [spoil(item) for item in value]
            return value

        for _ in range(400):
            model = {k: spoil(v) for k, v in COMPLETE.items() if k != "oecm"}
            find_gaps(self.store, {"oecm": "1.0", **model})
        loop = {"components": {"a": {"parent": "b"}, "b": {"parent": "a"}}}
        find_gaps(self.store, {"oecm": "1.0", **loop})

    def test_records_with_an_unusable_entity_are_still_stored(self):
        self.seed()
        for i, entity in enumerate(("not an id", "/unknown")):
            data = {"entity": entity, "note": "Odd."}
            self.assertEqual(self.record(f"odd-{i}", "coverage", data)["revision"], 1)
            data["missing"] = {"summary": "Odd."}
            self.record(f"odd-{i}", "coverage", data, expected=1)
        self.assertEqual(self.open(), {})

    def test_the_skill_names_every_fact(self):
        skill = (Path(__file__).parents[1] / "oecm_builder/SKILL.md").read_text(
            encoding="utf-8"
        )
        checklist = skill.split("## Checklist")[1]
        for fact in {rule.fact for rule in RULES} | set(AREAS):
            with self.subTest(fact):
                self.assertIn(f"`{fact}`", checklist)
        self.assertLessEqual(
            {rule.collection for rule in RULES} | set(AREAS), set(COLLECTIONS)
        )

    @unittest.skipUnless(os.environ.get("OECM_CHECKOUT"), "needs oecm-tools")
    def test_a_valid_model_can_have_gaps(self):
        self.seed()
        result = self.server.call("validate_model", {})
        self.assertTrue(result["valid"], result["diagnostics"])
        self.assertEqual(result["gaps"]["open"], 0)
        self.write(
            "patch_model",
            expected_revision=self.store.revision(),
            reason="test",
            operations=[
                {"op": "remove", "path": "/components/storefront/technologies"}
            ],
        )
        result = self.server.call("validate_model", {})
        self.assertTrue(result["valid"], result["diagnostics"])
        self.assertEqual(result["gaps"]["open"], 1)


if __name__ == "__main__":
    unittest.main()
