import json
import tempfile
import unittest
from pathlib import Path
from oecm_builder.store import Store, Conflict
from oecm_builder.server import Server
from oecm_builder.validation import Validator, diagnostics
from oecm_builder.skills import Skills


class FakeValidator(Validator):
    def validate(self, model):
        found = [
            {
                "code": "missing-name",
                "severity": "error",
                "message": f"{key} has no name",
                "path": f"/components/{key}",
            }
            for key, value in model.get("components", {}).items()
            if "name" not in value
        ]
        return {
            "valid": not found,
            "exitCode": 1 if found else 0,
            "stdout": json.dumps({"valid": not found, "results": [{"diagnostics": found}]}),
            "stderr": "",
        }


class ChangesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "test.sqlite")
        self.s = self.server()
        self.n = 0

    def server(self, actor=None):
        return Server(Store(self.db), FakeValidator(), Skills(), actor=actor)

    def tearDown(self):
        self.s.store.db.close()
        self.tmp.cleanup()

    def write(self, name, actor, server=None, **kwargs):
        self.n += 1
        return (server or self.s).call(
            name, {"actor": actor, "request_id": f"r{self.n}", **kwargs}
        )

    def patch(self, actor, operations, server=None):
        revision = self.s.store.revision()
        return self.write(
            "patch_model",
            actor,
            server,
            expected_revision=revision,
            operations=operations,
            reason=f"edit by {actor}",
        )

    def model(self):
        return self.s.call("read_model", {})["value"]

    def changes(self, author, after):
        return self.s.call("list_changes", {"author": author, "after_revision": after})

    def revert(self, author, after):
        return self.write(
            "revert_changes",
            "gate",
            author=author,
            after_revision=after,
            expected_revision=self.s.store.revision(),
            reason=f"the work of {author} did not pass",
        )

    def start(self):
        self.patch(
            "setup",
            [
                {
                    "op": "add",
                    "path": "/components",
                    "value": {
                        "ledger": {"name": "Ledger", "coverage": {"level": "uncovered"}},
                        "wallet": {"name": "Wallet"},
                    },
                }
            ],
        )
        return self.s.store.revision()

    def test_lists_the_smallest_members_an_author_changed(self):
        after = self.start()
        self.patch("unit", [{"op": "add", "path": "/components/ledger/summary", "value": "Books."}])
        self.patch("other", [{"op": "add", "path": "/components/wallet/summary", "value": "Keeps."}])
        self.patch("unit", [{"op": "add", "path": "/components/fx", "value": {"name": "FX"}}])
        found = self.changes("unit", after)
        self.assertEqual([r["revision"] for r in found["revisions"]], [after + 1, after + 3])
        self.assertEqual(
            [(c["path"], c["firstRevision"], c["existedBefore"], c["changedLaterBy"]) for c in found["changes"]],
            [
                ("/components/fx", after + 3, False, []),
                ("/components/ledger/summary", after + 1, False, []),
            ],
        )

    def test_reverts_an_authors_changes_and_keeps_the_others(self):
        after = self.start()
        self.patch("unit", [{"op": "replace", "path": "/components/ledger/name", "value": "Books"}])
        self.patch("other", [{"op": "add", "path": "/components/wallet/summary", "value": "Keeps."}])
        self.patch("unit", [{"op": "remove", "path": "/components/wallet/name"}])
        self.patch("unit", [{"op": "add", "path": "/components/fx", "value": {"name": "FX"}}])
        result = self.revert("unit", after)
        self.assertEqual(result["reverted"], 3)
        self.assertEqual(
            self.model()["components"],
            {
                "ledger": {"name": "Ledger", "coverage": {"level": "uncovered"}},
                "wallet": {"name": "Wallet", "summary": "Keeps."},
            },
        )
        history = self.s.call("list_history", {"after": result["revision"] - 1})["history"]
        self.assertEqual(history[0]["actor"], "gate")
        self.assertEqual(self.changes("unit", after)["changes"], [])

    def test_an_entity_changed_then_replaced_goes_back_to_what_it_was_first(self):
        after = self.start()
        self.patch("unit", [{"op": "add", "path": "/components/ledger/summary", "value": "Books."}])
        self.patch("unit", [{"op": "add", "path": "/components/ledger", "value": {"name": "L2"}}])
        found = self.changes("unit", after)
        # The summary it added is gone again; what the replacement changed is what is left.
        self.assertEqual(
            [c["path"] for c in found["changes"]],
            ["/components/ledger/coverage", "/components/ledger/name"],
        )
        self.revert("unit", after)
        self.assertEqual(
            self.model()["components"]["ledger"],
            {"name": "Ledger", "coverage": {"level": "uncovered"}},
        )

    def test_a_change_made_and_undone_is_no_change(self):
        after = self.start()
        self.patch("unit", [{"op": "add", "path": "/components/fx", "value": {"name": "FX"}}])
        self.patch("unit", [{"op": "remove", "path": "/components/fx"}])
        self.assertEqual(self.changes("unit", after)["changes"], [])
        self.assertEqual(self.revert("unit", after)["reverted"], 0)

    def test_refuses_when_another_actor_changed_the_same_member_since(self):
        after = self.start()
        self.patch("unit", [{"op": "add", "path": "/components/ledger/summary", "value": "Books."}])
        self.patch("other", [{"op": "replace", "path": "/components/ledger/summary", "value": "Posts."}])
        found = self.changes("unit", after)
        self.assertEqual(
            found["changes"][0]["changedLaterBy"], [{"revision": after + 2, "actor": "other"}]
        )
        before = self.model()
        with self.assertRaises(Conflict) as raised:
            self.revert("unit", after)
        self.assertIn("/components/ledger/summary", str(raised.exception))
        self.assertEqual(self.model(), before)

    def test_refuses_when_another_actor_replaced_what_is_around_the_member(self):
        after = self.start()
        self.patch("unit", [{"op": "add", "path": "/components/ledger/summary", "value": "Books."}])
        self.patch(
            "other",
            [{"op": "add", "path": "/components/ledger", "value": {"name": "New", "summary": "Theirs."}}],
        )
        with self.assertRaises(Conflict):
            self.revert("unit", after)

    def test_leaves_alone_what_another_actor_already_overwrote(self):
        after = self.start()
        self.patch("unit", [{"op": "add", "path": "/components/ledger/summary", "value": "Books."}])
        self.patch("other", [{"op": "remove", "path": "/components/ledger/summary"}])
        self.assertEqual(self.changes("unit", after)["changes"], [])

    def test_traces_changes_across_checkpoint_revisions(self):
        after = self.start()
        for i in range(40):
            actor = "unit" if i % 2 == 0 else "other"
            self.patch(actor, [{"op": "add", "path": f"/components/c{i}", "value": {"name": f"C{i}"}}])
        found = self.changes("unit", after)
        self.assertEqual(len(found["changes"]), 20)
        self.revert("unit", after)
        names = sorted(self.model()["components"])
        self.assertEqual(names, sorted(["ledger", "wallet", *(f"c{i}" for i in range(1, 40, 2))]))

    def test_withdraws_the_authors_claims_and_sets_coverage_back(self):
        after = self.start()
        self.write(
            "put_record", "setup", id="coverage-ledger", kind="coverage", scope="ledger",
            status="uncovered", data={"entity": "ledger", "note": "Not described yet."},
            expected_revision=0,
        )
        self.write(
            "put_record", "unit", id="e1", kind="evidence", scope="ledger", status="recorded",
            data={"locator": "Ledger.kt"}, expected_revision=0,
        )
        self.write(
            "put_record", "unit", id="c1", kind="claim", scope="ledger", status="open",
            data={"target": "oecm:/ledger#/summary", "value": "Books.", "evidenceIds": ["e1"]},
            expected_revision=0,
        )
        self.write(
            "put_record", "unit", id="coverage-ledger", kind="coverage", scope="ledger",
            status="covered", data={"entity": "ledger", "note": "Read in full."},
            expected_revision=1,
        )
        self.write(
            "put_record", "unit", id="coverage-fx", kind="coverage", scope="ledger",
            status="covered", data={"entity": "fx", "note": "New."}, expected_revision=0,
        )
        listed = {r["id"]: r for r in self.changes("unit", after)["records"]}
        self.assertEqual(sorted(listed), ["c1", "coverage-fx", "coverage-ledger"])
        result = self.revert("unit", after)
        self.assertEqual((result["withdrawnClaims"], result["restoredCoverage"]), (1, 2))
        store = self.s.store
        self.assertEqual(store.claims("oecm:/ledger#/summary"), [])
        ledger = store.record("coverage-ledger")
        self.assertEqual((ledger["status"], ledger["data"]["note"]), ("uncovered", "Not described yet."))
        self.assertEqual(store.record("coverage-fx")["status"], "not_applicable")
        self.assertEqual(store.record("e1")["kind"], "evidence")

    def test_lists_whether_a_claim_was_withdrawn(self):
        self.start()
        self.write(
            "put_record", "unit", id="e1", kind="evidence", scope="ledger", status="recorded",
            data={"locator": "Ledger.kt"}, expected_revision=0,
        )
        for id, value in [("c1", "Books."), ("c2", "Books twice.")]:
            self.write(
                "put_record", "unit", id=id, kind="claim", scope="ledger", status="open",
                data={"target": "oecm:/ledger#/summary", "value": value, "evidenceIds": ["e1"]},
                expected_revision=0,
            )
        self.write("withdraw_claim", "unit", id="c2", reason="the code books once")

        def listed(**filters):
            records = self.s.call("list_records", filters)["records"]
            return {r["id"]: r.get("withdrawn") for r in records}

        self.assertEqual(listed(), {"c1": False, "c2": True, "e1": None})
        self.assertEqual(listed(withdrawn=False), {"c1": False})
        self.assertEqual(listed(withdrawn=True), {"c2": True})
        self.assertEqual(listed(kind="claim", include_data=False), {"c1": False, "c2": True})
        self.assertNotIn("withdrawn", self.s.call("list_records", {"kind": "evidence"})["records"][0])

    def test_refuses_coverage_another_actor_wrote_since(self):
        after = self.start()
        self.write(
            "put_record", "unit", id="coverage-ledger", kind="coverage", scope="ledger",
            status="covered", data={"entity": "ledger"}, expected_revision=0,
        )
        self.write(
            "put_record", "other", id="coverage-ledger", kind="coverage", scope="ledger",
            status="partial", data={"entity": "ledger"}, expected_revision=1,
        )
        with self.assertRaises(Conflict) as raised:
            self.revert("unit", after)
        self.assertIn("coverage-ledger", str(raised.exception))

    def test_refuses_to_trace_across_an_import(self):
        after = self.start()
        self.write(
            "import_model", "other", expected_revision=self.s.store.revision(),
            model={"oecm": "1.0"}, reason="fresh", draft=True,
        )
        with self.assertRaises(Conflict):
            self.changes("unit", after)

    def test_a_fixed_actor_records_every_write_under_it(self):
        fixed = self.server(actor="unit-ledger")
        self.patch("agent-picked-name", [{"op": "add", "path": "/name", "value": "Wallet"}], fixed)
        self.write(
            "put_record", "someone", fixed, id="q1", kind="question", scope="ledger",
            status="open", data={"text": "Who calls it?"}, expected_revision=0,
        )
        entry = self.s.call("list_history", {"after": 0})["history"][0]
        self.assertEqual(entry["actor"], "unit-ledger")
        self.assertIn("named agent-picked-name", entry["reason"])
        self.assertEqual(self.s.store.record("q1")["actor"], "unit-ledger")
        self.assertEqual(len(self.changes("unit-ledger", 0)["changes"]), 1)
        fixed.store.db.close()

    def test_validation_gives_structured_diagnostics(self):
        self.patch("unit", [{"op": "add", "path": "/components", "value": {"fx": {"kind": "service"}}}])
        result = self.s.call("validate_model", {})
        self.assertFalse(result["valid"])
        self.assertEqual(
            result["diagnostics"],
            [{"code": "missing-name", "severity": "error", "message": "fx has no name", "path": "/components/fx"}],
        )
        self.assertEqual(diagnostics({"stdout": "not json"}), [])


if __name__ == "__main__":
    unittest.main()
