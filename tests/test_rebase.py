"""Path-level optimistic merging: no silent overwrite or shifted-index edit."""
import tempfile
import unittest
from pathlib import Path
from oecm_builder.store import Store, Conflict
from oecm_builder.server import Server
from oecm_builder.skills import Skills
from oecm_builder.validation import Validator


class RebaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        path = Path(self.temp.name) / "db.sqlite"
        self.a = Server(Store(path), Validator(), Skills())
        self.b = Server(Store(path), Validator(), Skills())
        self.addCleanup(self.a.store.db.close)
        self.addCleanup(self.b.store.db.close)
        self.seq = 0

    def call(self, server, name, **args):
        self.seq += 1
        return server.call(name, {"actor": "test", "request_id": str(self.seq), **args})

    def seed(self, model):
        return self.call(self.a, "import_model", expected_revision=0, reason="seed", model=model, draft=True)["revision"]

    def edit(self, server, rev, *ops):
        return self.call(server, "patch_model", expected_revision=rev, reason="edit", operations=list(ops))

    def test_disjoint_edits_and_replayable_history(self):
        rev = self.seed({"oecm":"1.0", "components":{"a":{"name":"A"}, "b":{"name":"B"}}})
        self.edit(self.a, rev, {"op":"replace","path":"/components/a/name","value":"A2"})
        result = self.edit(self.b, rev, {"op":"replace","path":"/components/b/name","value":"B2"})
        self.assertEqual(result["rebasedFrom"], rev)
        self.assertEqual(self.b.store.snapshot()["model"]["components"], {"a":{"name":"A2"},"b":{"name":"B2"}})
        self.assertEqual(self.b.store.historical(result["revision"])["model"], self.b.store.snapshot()["model"])
        with self.assertRaises(Conflict):
            self.edit(self.b, rev, {"op":"replace","path":"/components/a/name","value":"bad"})

    def test_batch_is_atomic_and_uses_evolving_base(self):
        rev = self.seed({"oecm":"1.0","x-a":1,"x-b":2})
        self.edit(self.a, rev, {"op":"replace","path":"/x-a","value":3})
        before = self.a.store.snapshot()
        with self.assertRaises(Conflict):
            self.edit(self.b, rev, {"op":"add","path":"/x-new","value":{}},
                      {"op":"replace","path":"/x-a","value":4})
        self.assertEqual(self.a.store.snapshot(), before)
        self.edit(self.b, rev, {"op":"add","path":"/x-new","value":{}},
                  {"op":"add","path":"/x-new/child","value":5},
                  {"op":"test","path":"/x-b","value":2})
        self.assertEqual(self.a.store.snapshot()["model"]["x-new"], {"child":5})

    def test_arrays_and_named_models(self):
        rev = self.seed({"oecm":"1.0","x-array":[{"name":"A"},{"name":"B"}],
                         "models":[{"namespace":"a","components":{"x":{"name":"X"}}},
                                   {"namespace":"b","components":{"y":{"name":"Y"}}}]})
        self.edit(self.a, rev, {"op":"replace","path":"/models/0/components/x/name","value":"X2"})
        self.edit(self.b, rev, {"op":"replace","path":"/models/1/components/y/name","value":"Y2"})
        self.edit(self.a, 3, {"op":"add","path":"/x-array/0","value":{"name":"new"}})
        with self.assertRaises(Conflict):
            self.edit(self.b, rev, {"op":"replace","path":"/x-array/1/name","value":"bad"})
        self.edit(self.a, 4, {"op":"remove","path":"/models/0"})
        with self.assertRaises(Conflict):
            self.edit(self.b, 4, {"op":"replace","path":"/models/1/components/y/name","value":"bad"})

    def test_import_barrier(self):
        rev = self.seed({"oecm":"1.0","x-a":1})
        self.call(self.a,"import_model",expected_revision=rev,model={"oecm":"1.0","x-a":1},reason="replace",draft=True)
        with self.assertRaises(Conflict):
            self.edit(self.b, rev, {"op":"add","path":"/x-b","value":2})

    def test_decision_with_unrelated_edit_and_changed_target(self):
        rev = self.seed({"oecm":"1.0","components":{"a":{"name":"A"},"b":{"name":"B"}}})
        target = "oecm:/a#/name"
        self.call(self.a,"put_record",id="fact",kind="claim",scope="a",status="open",
                  data={"target":target,"value":"verified"},expected_revision=0)
        self.edit(self.b, rev, {"op":"replace","path":"/components/b/name","value":"B2"})
        args = dict(target=target,selected="fact",claim_ids=["fact"],rationale="verified",expected_revision=rev)
        result = self.call(self.a,"resolve_claims",id="d1",**args)
        self.assertEqual(result["revision"], 2)
        self.assertEqual(self.a.call("read_model",{"view":"projected","path":"/components/a/name"})["value"],"verified")
        self.edit(self.b,2,{"op":"replace","path":"/components/a/name","value":"new"})
        with self.assertRaises(Conflict):
            self.call(self.a,"resolve_claims",id="d2",**args)
