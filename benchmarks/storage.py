"""Reproducible, synthetic local storage benchmark, not an OECM validity test.

Run from repository root: PYTHONPATH=. python benchmarks/storage.py
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import random
import tempfile
from time import perf_counter
import json
from oecm_builder.store import Store, patch


def run(entities, writes, workers, targets, patches):
    rng = random.Random(42)
    words = "service request response customer billing queue event exchange metadata routing validation business contract dispatch subscriber provider consumer cache source repository application payload transaction session environment operation platform document integration schema retry state deployment notification relationship".split()
    model = {
        "oecm": "1.0",
        "components": {
            f"component-{n}": {
                "name": f"Component {n}",
                "description": " ".join(rng.choices(words, k=80)),
            }
            for n in range(entities)
        },
    }
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "benchmark.sqlite"
        db = Store(path)
        with db.tx():
            db.change(0, model, "benchmark", "seed model", "import")

        def writer(worker):
            other = Store(path)
            try:
                for i in range(writes):
                    id = f"checkpoint-{worker}-{i}"
                    args = {"id": id, "worker": worker, "index": i}
                    other.mutate(
                        id,
                        args,
                        lambda: other.put_record(
                            id,
                            "checkpoint",
                            str(worker),
                            "open",
                            {"next": "resume"},
                            str(worker),
                            0,
                        ),
                    )
            finally:
                other.db.close()

        start = perf_counter()
        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(writer, range(workers)))
        write_seconds = perf_counter() - start
        start = perf_counter()
        with db.tx():
            for n in range(targets):
                for candidate in (1, 2):
                    db.put_record(
                        f"claim-{n}-{candidate}",
                        "claim",
                        "shared",
                        "open",
                        {"target": f"pending:target-{n}", "value": candidate},
                        "benchmark",
                        0,
                    )
        claim_seconds = perf_counter() - start
        start = perf_counter()
        with db.tx(write=False):
            report = db.report()
        report_seconds = perf_counter() - start
        assert len(report["unresolvedContradictionTargets"]) == targets
        start = perf_counter()
        for n in range(patches):
            with db.tx():
                snap = db.snapshot()
                operations = [
                    {"op": "add", "path": "/x-benchmark-revision", "value": n}
                ]
                changed = patch(snap["model"], operations)
                db.change(
                    snap["revision"],
                    changed,
                    "benchmark",
                    "small edit",
                    "patch",
                    operations,
                )
        patch_seconds = perf_counter() - start
        assert db.historical(1)["model"] == model
        assert db.snapshot()["model"]["x-benchmark-revision"] == patches - 1
        db.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        result = {
            "entities": entities,
            "record_writes": workers * writes,
            "claim_targets": targets,
            "patches": patches,
            "model_json_bytes": len(json.dumps(model, ensure_ascii=False).encode()),
            "record_write_seconds": round(write_seconds, 3),
            "claim_write_seconds": round(claim_seconds, 3),
            "report_seconds": round(report_seconds, 3),
            "patch_seconds": round(patch_seconds, 3),
            "database_bytes": path.stat().st_size,
        }
        db.db.close()
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--entities", type=int, default=5000)
    parser.add_argument(
        "--writes", type=int, default=50, help="checkpoint writes per worker"
    )
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--targets", type=int, default=300)
    parser.add_argument("--patches", type=int, default=10)
    args = parser.parse_args()
    if min(vars(args).values()) < 1:
        parser.error("all arguments must be positive")
    print(json.dumps(run(**vars(args)), indent=2))
