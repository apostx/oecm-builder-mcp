from contextlib import contextmanager
from pathlib import Path
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

from oecm_builder.server import Server
from oecm_builder.skills import Skills
from oecm_builder.store import Store, dump
from oecm_builder.validation import Validator


class FastValidator(Validator):
    def validate(self, model):
        return {"valid": True, "stdout": "", "stderr": "", "exitCode": 0}

    def migrate(self, model):
        return {**model, "oecm": "1.0"}


class StorageScalingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "shared.sqlite"

    def test_v1_database_upgrade_and_mixed_history(self):
        model = {"oecm": "1.0", "x-context": "Árvíztűrő tükörfúrógép " * 1000}
        # Simulate the published v1 on-disk format: only TEXT history,
        # no new indexes. Include real records, decisions, requests.
        with self.open_store() as store:
            with store.tx():
                store.db.execute("UPDATE model SET revision=1,data=?", (dump(model),))
                store.db.execute(
                    "INSERT INTO history VALUES(?,?,?,?,?,?,?,?)",
                    (
                        1,
                        "old",
                        "old import",
                        "2026-01-01",
                        "import",
                        "1.0",
                        "1.0",
                        dump(model),
                    ),
                )
                store.put_record(
                    "q",
                    "question",
                    "shared",
                    "open",
                    {"question": "Which API?"},
                    "old",
                    0,
                )
                store.put_record(
                    "a",
                    "claim",
                    "shared",
                    "open",
                    {"target": "pending:api", "value": "A"},
                    "old",
                    0,
                )
                store.decide("d", "pending:api", "a", ["a"], "source", "old", 1)
                store.db.execute(
                    "INSERT INTO requests VALUES(?,?,?)",
                    ("old-request", "old-fingerprint", '{"ok":true}'),
                )
                store.db.execute("DROP INDEX claims_target")
                store.db.execute("DROP INDEX decisions_target")
                store.db.execute("PRAGMA user_version=1")
        with self.open_store() as store:
            self.assertEqual(store.db.execute("PRAGMA user_version").fetchone()[0], 3)
            self.assertEqual(store.snapshot()["model"], model)
            self.assertEqual(store.historical(1)["model"], model)
            self.assertEqual(store.record("q")["data"], {"question": "Which API?"})
            self.assertTrue(store.target("pending:api")["resolved"])
            self.assertEqual(
                store.db.execute(
                    "SELECT result FROM requests WHERE id='old-request'"
                ).fetchone()[0],
                '{"ok":true}',
            )
            with store.tx():
                store.change(
                    1, {**model, "name": "New version"}, "new", "edit", "patch"
                )
            types = dict(store.db.execute("SELECT revision,typeof(data) FROM history"))
            self.assertEqual(types, {0: "text", 1: "text", 2: "blob"})
            self.assertEqual(
                store.historical(2)["model"], {**model, "name": "New version"}
            )
            self.assertEqual(store.historical(1)["model"], model)
        with self.open_store() as reopened:
            self.assertEqual(
                reopened.historical(2)["model"], {**model, "name": "New version"}
            )
            self.assertEqual(
                reopened.db.execute("PRAGMA integrity_check").fetchone()[0], "ok"
            )

    def test_prepared_operations_do_not_block_write_and_recheck_revision(self):
        for tool in ("import_model", "migrate_model"):
            with self.subTest(tool=tool):
                path = Path(self.temp.name) / (tool + ".sqlite")
                entered, release = threading.Event(), threading.Event()

                class SlowValidator(FastValidator):
                    def pause(self):
                        entered.set()
                        if not release.wait(5):
                            raise TimeoutError("Other writer could not proceed")

                    def validate(self, model):
                        self.pause()
                        return super().validate(model)

                    def migrate(self, model):
                        self.pause()
                        return super().migrate(model)

                args = dict(
                    actor="slow",
                    request_id="slow-op",
                    expected_revision=0,
                    reason="test",
                )
                if tool == "import_model":
                    args["model"] = {"oecm": "1.0", "name": "stale"}

                def slow():
                    store = Store(path)
                    try:
                        return Server(store, SlowValidator(), Skills()).call(tool, args)
                    finally:
                        store.db.close()

                with ThreadPoolExecutor(max_workers=1) as pool:
                    pending = pool.submit(slow)
                    try:
                        self.assertTrue(entered.wait(5))
                        other = Store(path)
                        try:
                            server = Server(other, FastValidator(), Skills())
                            server.call(
                                "put_record",
                                dict(
                                    actor="b",
                                    request_id="q",
                                    id="q",
                                    kind="question",
                                    scope="shared",
                                    status="open",
                                    expected_revision=0,
                                    data={"question": "Still writing?"},
                                ),
                            )
                            server.call(
                                "patch_model",
                                dict(
                                    actor="b",
                                    request_id="p",
                                    expected_revision=0,
                                    reason="concurrent edit",
                                    operations=[
                                        {"op": "add", "path": "/name", "value": "new"}
                                    ],
                                ),
                            )
                            self.assertFalse(pending.done())
                        finally:
                            other.db.close()
                    finally:
                        release.set()
                    with self.assertRaisesRegex(ValueError, "revision conflict"):
                        pending.result(timeout=5)
                reconnected = Store(path)
                try:
                    self.assertEqual(reconnected.snapshot()["model"]["name"], "new")
                    self.assertEqual(reconnected.record("q")["revision"], 1)
                    self.assertEqual(
                        len(reconnected.db.execute("SELECT * FROM history").fetchall()),
                        2,
                    )
                finally:
                    reconnected.db.close()

    def test_prepared_operation_replay_does_not_repeat_validation(self):
        calls = []

        class CountingValidator(FastValidator):
            def validate(self, model):
                calls.append(model)
                return super().validate(model)

        with self.open_store() as store:
            server = Server(store, CountingValidator(), Skills())
            args = dict(
                actor="a",
                request_id="import",
                expected_revision=0,
                reason="test",
                model={"oecm": "1.0", "name": "new"},
            )
            first = server.call("import_model", args)
            self.assertEqual(first, server.call("import_model", args))
            self.assertEqual(len(calls), 1)
            with self.assertRaisesRegex(ValueError, "Request ID reused"):
                server.call("import_model", {**args, "reason": "different"})
            self.assertEqual(len(calls), 1)

    def test_record_metadata_and_summary(self):
        with self.open_store() as store:
            with store.tx():
                store.put_record(
                    "big",
                    "observation",
                    "shared",
                    "open",
                    {"raw": "x" * 100000},
                    "a",
                    0,
                )
            row = store.records(include_data=False)["records"][0]
            self.assertNotIn("data", row)
            self.assertEqual(row["model_revision"], 0)
            self.assertEqual(store.record("big")["data"]["raw"], "x" * 100000)

    @contextmanager
    def open_store(self):
        store = Store(self.path)
        try:
            yield store
        finally:
            store.db.close()
