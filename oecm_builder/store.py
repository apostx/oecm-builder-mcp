from __future__ import annotations
import json
import sqlite3
import os
import re
import zlib
from collections import defaultdict
from copy import deepcopy
from .identity import fold, split_target, entities
from hashlib import sha256
from pathlib import Path
from contextlib import contextmanager
from datetime import datetime, timezone

COLLECTIONS = """relationships domains groups people systems components actors interfaces interactions environments resources deployments logSources repositories dataStores tables dataSnapshots types operations messages channels securitySchemes sources glossaries topics terms documents flows views styles aiResources""".split()
KINDS = (
    "project",
    "observation",
    "evidence",
    "question",
    "claim",
    "checkpoint",
    "coverage",
    "quality_review",
)


def now():
    return datetime.now(timezone.utc).isoformat()


def dump(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def load(value):
    return json.loads(value)


def history_data(data):
    # SQLite's TEXT affinity also supports BLOBs. Keep small records as JSON
    # and compress larger snapshots only when it reduces their size.
    raw = data.encode("utf-8")
    if len(raw) >= 4096:
        compressed = zlib.compress(raw, 1)
        if len(compressed) < len(raw):
            return compressed
    return data


def history_load(value):
    return load(zlib.decompress(value) if isinstance(value, bytes) else value)


def json_equal(a, b):
    # RFC 6902 numeric equality, with JSON booleans distinct from numbers.
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(json_equal(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(json_equal(x, y) for x, y in zip(a, b))
    return type(a) is type(b) and a == b


def pointer(path):
    if path == "":
        return []
    if (
        not isinstance(path, str)
        or not path.startswith("/")
        or re.search(r"~(?![01])", path)
    ):
        raise ValueError("Expected RFC 6901 JSON pointer")
    return [p.replace("~1", "/").replace("~0", "~") for p in path[1:].split("/")]


def index(part, size, append=False):
    if append and part == "-":
        return size
    if not re.fullmatch(r"0|[1-9][0-9]*", part):
        raise ValueError("Invalid array index")
    n = int(part)
    if n >= size + int(append):
        raise ValueError("Array index out of bounds")
    return n


def get(node, path):
    for key in pointer(path):
        if isinstance(node, list):
            node = node[index(key, len(node))]
        elif isinstance(node, dict):
            node = node[key]
        else:
            raise ValueError("Cannot traverse scalar")
    return node


def patch(root, operations):
    for op in operations:
        path = op["path"]
        parts = pointer(path)
        action = op["op"]
        if not parts or parts[0] == "oecm":
            raise ValueError("Use import or migration to replace root/version")
        if action == "test":
            if not json_equal(get(root, path), op["value"]):
                raise ValueError("JSON test failed: " + path)
            continue
        parent = (
            get(root, "/" + "/".join(path.split("/")[1:-1])) if len(parts) > 1 else root
        )
        key = parts[-1]
        if isinstance(parent, list):
            i = index(key, len(parent), action == "add")
            if action == "add":
                parent.insert(i, deepcopy(op["value"]))
            elif action == "remove":
                del parent[i]
            elif action == "replace":
                parent[i] = deepcopy(op["value"])
            else:
                raise ValueError("Unknown patch operation")
        elif isinstance(parent, dict):
            if action == "add":
                parent[key] = deepcopy(op["value"])
            elif action == "remove":
                del parent[key]
            elif action == "replace":
                if key not in parent:
                    raise ValueError("Missing member: " + path)
                parent[key] = deepcopy(op["value"])
            else:
                raise ValueError("Unknown patch operation")
        else:
            raise ValueError("Cannot edit scalar parent")
    return root


def check_model(model):
    if (
        not isinstance(model, dict)
        or not isinstance(model.get("oecm"), str)
        or not re.fullmatch(r"\d+\.\d+", model["oecm"])
    ):
        raise ValueError("Expected bundled OECM object with MAJOR.MINOR version")

    def walk(v):
        if isinstance(v, dict):
            if "$include" in v or "$includeText" in v:
                raise ValueError(
                    "Resolve includes using trusted OECM CLI before import"
                )
            for item in v.values():
                walk(item)
        elif isinstance(v, list):
            for item in v:
                walk(item)

    def check_nested(v):
        # OECM also permits a model filename as shorthand for an include.
        # Interpret this only at model boundaries, not in extension data.
        if not isinstance(v, dict):
            return
        children = v.get("models")
        if isinstance(children, list):
            for child in children:
                if isinstance(child, str):
                    raise ValueError(
                        "Resolve nested model file references before import"
                    )
                check_nested(child)

    check_nested(model)
    walk(model)
    return dump(model)


def entity_index(model):
    index = defaultdict(list)
    for entry in entities(model, COLLECTIONS):
        index[entry["id"]].append(entry)
    return index


def member_baseline(index, ref, member):
    """The draft state of one claim target, small enough to keep per decision."""
    matches = index.get(ref, [])
    if len(matches) != 1:
        return {"found": False}
    try:
        return {"found": True, "value": get(matches[0]["value"], member)}
    except (KeyError, ValueError, IndexError, TypeError):
        return {"found": True, "absent": True}


def parsed_target(target):
    try:
        return split_target(target)
    except ValueError:
        return None


class Conflict(ValueError):
    pass


_MISSING = object()


def guard_member(base, current, path):
    """Conservative path guard for rebasing edits from an older revision.

    Object siblings may change. Generic arrays must remain identical because
    their indices are positional. A models array may contain independent edits
    if all its unique, explicit namespace identities remain in the same order.
    """
    parts = pointer(path)
    previous = None
    for part in parts:
        if isinstance(base, dict) and isinstance(current, dict):
            for key in ("oecm", "namespace"):
                if not json_equal(base.get(key), current.get(key)):
                    raise Conflict("Model identity changed at " + path)
            base, current = base.get(part, _MISSING), current.get(part, _MISSING)
        elif isinstance(base, list) and isinstance(current, list):
            def namespaces(items):
                ids = [v.get("namespace") if isinstance(v, dict) else None for v in items]
                return ids if all(isinstance(v, str) and v for v in ids) and len(set(ids)) == len(ids) else None
            stable_models = previous == "models" and namespaces(base) is not None and namespaces(base) == namespaces(current)
            if not json_equal(base, current) and not stable_models:
                raise Conflict("Array changed at " + path + "; reread positional targets")
            if part == "-":
                base, current = _MISSING, _MISSING
            else:
                i = int(part) if re.fullmatch(r"0|[1-9][0-9]*", part) else -1
                if i < 0:
                    raise ValueError("Invalid array index")
                base = base[i] if i < len(base) else _MISSING
                current = current[i] if i < len(current) else _MISSING
        else:
            raise Conflict("Target parent changed or is missing at " + path)
        previous = part
    equal = base is current if base is _MISSING or current is _MISSING else json_equal(base, current)
    if not equal:
        raise Conflict("Target changed at " + path + "; reread and reconcile")


def escape(key):
    return str(key).replace("~", "~0").replace("/", "~1")


def differences(before, after, path=""):
    """The smallest JSON pointers at which two models differ: objects are compared member by
    member, arrays and scalars as a whole, because array positions are not stable identities."""
    if isinstance(before, dict) and isinstance(after, dict):
        found = []
        for key in sorted(set(before) | set(after)):
            found += differences(
                before.get(key, _MISSING), after.get(key, _MISSING), path + "/" + escape(key)
            )
        return found
    if before is _MISSING and after is _MISSING:
        return []
    if before is _MISSING or after is _MISSING or not json_equal(before, after):
        return [path]
    return []


def same(a, b):
    return a is b if a is _MISSING or b is _MISSING else json_equal(a, b)


def overlaps(a, b):
    """Whether one pointer is the other or lies inside it."""
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def value_at(model, path):
    try:
        return get(model, path)
    except (KeyError, IndexError, ValueError):
        return _MISSING


def restored(value, path, inside):
    """A value with the members inside it that were changed before set back to what they were,
    from (pointer, value) pairs. A member whose object is gone stays as it is: whoever removed
    the object changed what is around it, which the caller reports as a conflict."""
    if value is _MISSING or not inside:
        return value
    value = deepcopy(value)
    for child, before in inside:
        parts = pointer(child[len(path) :])
        node = value
        for part in parts[:-1]:
            node = node.get(part) if isinstance(node, dict) else None
        if not isinstance(node, dict):
            continue
        if before is _MISSING:
            node.pop(parts[-1], None)
        else:
            node[parts[-1]] = deepcopy(before)
    return value


class Store:
    def __init__(self, path):
        path = Path(path).expanduser().resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        # Private by default on POSIX; pre-existing file permissions are owner's responsibility.
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        self.db = sqlite3.connect(path, timeout=15, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.create_function("unicode_fold", 1, fold, deterministic=True)
        self.db.execute("PRAGMA busy_timeout=15000")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA foreign_keys=ON")
        with self.tx():
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if version > 4:
                raise ValueError("Database schema newer than builder")
            if version == 0:
                for sql in [
                    "CREATE TABLE model (singleton INTEGER PRIMARY KEY CHECK(singleton=1), revision INTEGER NOT NULL, data TEXT NOT NULL)",
                    "CREATE TABLE history (revision INTEGER PRIMARY KEY, actor TEXT NOT NULL, reason TEXT NOT NULL, at TEXT NOT NULL, kind TEXT NOT NULL, previous_version TEXT, version TEXT NOT NULL, data TEXT NOT NULL)",
                    "CREATE TABLE records (id TEXT PRIMARY KEY, kind TEXT NOT NULL, scope TEXT NOT NULL, revision INTEGER NOT NULL, status TEXT NOT NULL, data TEXT NOT NULL, actor TEXT NOT NULL, at TEXT NOT NULL, model_revision INTEGER NOT NULL)",
                    "CREATE INDEX records_filter ON records(kind,scope,status,id)",
                    "CREATE TABLE record_history (id TEXT NOT NULL, revision INTEGER NOT NULL, data TEXT NOT NULL, actor TEXT NOT NULL, at TEXT NOT NULL, status TEXT NOT NULL, model_revision INTEGER NOT NULL, PRIMARY KEY(id,revision))",
                    "CREATE TABLE decisions (id TEXT PRIMARY KEY, target TEXT NOT NULL, selected TEXT, claims TEXT NOT NULL, rationale TEXT NOT NULL, actor TEXT NOT NULL, at TEXT NOT NULL, model_revision INTEGER NOT NULL)",
                    "CREATE TABLE requests (id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, result TEXT NOT NULL)",
                ]:
                    self.db.execute(sql)
                self.db.execute(
                    "INSERT INTO model VALUES(1,0,?)", (dump({"oecm": "1.0"}),)
                )
                self.db.execute(
                    "INSERT INTO history VALUES(?,?,?,?,?,?,?,?)",
                    (
                        0,
                        "system",
                        "initial model",
                        now(),
                        "init",
                        None,
                        "1.0",
                        dump({"oecm": "1.0"}),
                    ),
                )
            if version < 2:
                # v1 rows remain readable; only new large model history snapshots
                # use compressed BLOBs. No destructive data rewrite is needed.
                self.db.execute(
                    "CREATE INDEX IF NOT EXISTS claims_target ON records(json_extract(data,'$.target')) WHERE kind='claim'"
                )
                self.db.execute(
                    "CREATE INDEX IF NOT EXISTS decisions_target ON decisions(target)"
                )
            if version < 3:
                self.db.execute(
                    "CREATE TABLE IF NOT EXISTS history_deltas (revision INTEGER PRIMARY KEY REFERENCES history(revision), operations TEXT NOT NULL)"
                )
                self.db.execute(
                    "CREATE TABLE IF NOT EXISTS claim_withdrawals (claim_id TEXT PRIMARY KEY REFERENCES records(id), actor TEXT NOT NULL, reason TEXT NOT NULL, at TEXT NOT NULL)"
                )
                self.db.execute(
                    "CREATE TABLE IF NOT EXISTS target_bindings (provisional TEXT PRIMARY KEY, target TEXT NOT NULL, actor TEXT NOT NULL, reason TEXT NOT NULL, at TEXT NOT NULL)"
                )
                self.db.execute(
                    "CREATE INDEX IF NOT EXISTS target_binding_target ON target_bindings(target)"
                )
            if version < 4:
                # The draft member state at decision time, so projection need
                # not rebuild a historical model per decision. Older rows stay
                # NULL and are reconstructed on demand.
                columns = {
                    r["name"] for r in self.db.execute("PRAGMA table_info(decisions)")
                }
                if "baseline" not in columns:
                    self.db.execute("ALTER TABLE decisions ADD COLUMN baseline TEXT")
                self.db.execute("PRAGMA user_version=4")

    @contextmanager
    def tx(self, write=True):
        self.db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def snapshot(self):
        r = self.db.execute(
            "SELECT revision,data FROM model WHERE singleton=1"
        ).fetchone()
        return {"revision": r["revision"], "model": load(r["data"])}

    def revision(self):
        return self.db.execute(
            "SELECT revision FROM model WHERE singleton=1"
        ).fetchone()[0]

    def read(self, path="", revision=None):
        s = self.snapshot() if revision is None else self.historical(revision)
        value = get(s["model"], path)
        return {"revision": s["revision"], "path": path, "value": value}

    def historical(self, revision):
        exists = self.db.execute(
            "SELECT revision FROM history WHERE revision=?", (revision,)
        ).fetchone()
        if not exists:
            raise ValueError("Unknown revision")
        base = self.db.execute(
            "SELECT h.revision,h.data FROM history h LEFT JOIN history_deltas d ON h.revision=d.revision WHERE h.revision<=? AND d.revision IS NULL ORDER BY h.revision DESC LIMIT 1",
            (revision,),
        ).fetchone()
        if base is None:
            raise ValueError("History checkpoint missing")
        model = history_load(base["data"])
        rows = self.db.execute(
            "SELECT revision,operations FROM history_deltas WHERE revision>? AND revision<=? ORDER BY revision",
            (base["revision"], revision),
        ).fetchall()
        if len(rows) != revision - base["revision"]:
            raise ValueError("History delta missing")
        for row in rows:
            patch(model, history_load(row["operations"]))
        return {"revision": revision, "model": model}

    def change(self, expected, model, actor, reason, kind, operations=None):
        # Caller holds write transaction. Store bounded delta chains for patch edits.
        current = self.db.execute(
            "SELECT model.revision, history.version FROM model JOIN history ON history.revision=model.revision WHERE model.singleton=1"
        ).fetchone()
        if current["revision"] != expected:
            raise Conflict(
                f"Model revision conflict: current={current['revision']}, expected={expected}; reread and reconcile"
            )
        rev = expected + 1
        data = check_model(model)
        snapshot = history_data(data)
        delta = None
        if operations is not None and kind in ("patch", "resolution") and rev % 32 != 0:
            encoded = history_data(dump(operations))
            size = lambda x: len(x.encode("utf-8")) if isinstance(x, str) else len(x)
            if size(encoded) < size(snapshot):
                delta = encoded
        self.db.execute(
            "UPDATE model SET revision=?,data=? WHERE singleton=1", (rev, data)
        )
        self.db.execute(
            "INSERT INTO history VALUES(?,?,?,?,?,?,?,?)",
            (
                rev,
                actor,
                reason,
                now(),
                kind,
                current["version"],
                model["oecm"],
                "{}" if delta is not None else snapshot,
            ),
        )
        if delta is not None:
            self.db.execute("INSERT INTO history_deltas VALUES(?,?)", (rev, delta))
        return {"revision": rev, "oecm": model["oecm"]}

    def changes(self, author, after):
        """What an author's model revisions since a revision changed.

        Each change is the smallest member that the author's revisions changed, with the
        revision that first did, and the later revisions of other actors that changed the same
        member, something inside it or around it. A model imported or migrated since cannot be
        traced across.
        """
        current = self.revision()
        if after > current:
            raise Conflict("Revision is newer than the model")
        self.historical(after)
        if self.db.execute(
            "SELECT 1 FROM history WHERE revision>? AND kind IN ('import','migration') LIMIT 1",
            (after,),
        ).fetchone():
            raise Conflict(
                "The model was imported or migrated since that revision; its changes cannot be traced across it"
            )
        rows = self.db.execute(
            "SELECT h.revision,h.actor,h.reason,h.at,h.kind,h.data,d.operations FROM history h "
            "LEFT JOIN history_deltas d ON h.revision=d.revision WHERE h.revision>? ORDER BY h.revision",
            (after,),
        ).fetchall()
        model = self.historical(after)["model"]
        touched = {}  # pointer -> {"first": revision, "before": value}
        foreign = []
        revisions = []
        for row in rows:
            before = model
            if row["operations"] is not None:
                model = patch(deepcopy(before), history_load(row["operations"]))
            else:
                model = history_load(row["data"])
            paths = differences(before, model)
            if row["actor"] != author:
                foreign.append((row["revision"], row["actor"], paths))
                continue
            revisions.append(
                {"revision": row["revision"], "reason": row["reason"], "at": row["at"], "kind": row["kind"]}
            )
            for path in paths:
                if path in touched or any(path.startswith(known + "/") for known in touched):
                    continue
                inside = [(known, entry) for known, entry in touched.items() if known.startswith(path + "/")]
                first = min([row["revision"], *(entry["first"] for _, entry in inside)])
                value = restored(
                    value_at(before, path), path, [(known, entry["before"]) for known, entry in inside]
                )
                for known, _ in inside:
                    del touched[known]
                touched[path] = {"first": first, "before": value}
        # A member the author changed and changed back is no change.
        for path in [p for p, entry in touched.items() if same(entry["before"], value_at(model, p))]:
            del touched[path]
        changes = []
        for path in sorted(touched):
            entry = touched[path]
            later = [
                {"revision": revision, "actor": actor}
                for revision, actor, paths in foreign
                if revision > entry["first"] and any(overlaps(path, other) for other in paths)
            ]
            changes.append(
                {
                    "path": path,
                    "firstRevision": entry["first"],
                    "existedBefore": entry["before"] is not _MISSING,
                    "changedLaterBy": later,
                }
            )
        return {
            "revision": current,
            "author": author,
            "after": after,
            "revisions": revisions,
            "changes": changes,
            "records": self.author_records(author, after),
            "_before": {path: entry["before"] for path, entry in touched.items()},
        }

    def author_records(self, author, after):
        """The claims and coverage records an author wrote while the model was at or after a
        revision, and whether another actor wrote the same coverage record later."""
        rows = self.db.execute(
            "SELECT h.id,r.kind,MIN(h.revision) AS first FROM record_history h JOIN records r ON r.id=h.id "
            "WHERE h.actor=? AND h.model_revision>=? AND r.kind IN ('claim','coverage') GROUP BY h.id ORDER BY h.id",
            (author, after),
        ).fetchall()
        found = []
        for row in rows:
            entry = {"id": row["id"], "kind": row["kind"]}
            if row["kind"] == "claim":
                entry["withdrawn"] = bool(
                    self.db.execute(
                        "SELECT 1 FROM claim_withdrawals WHERE claim_id=?", (row["id"],)
                    ).fetchone()
                )
            else:
                entry["changedLaterBy"] = [
                    r["actor"]
                    for r in self.db.execute(
                        "SELECT actor FROM record_history WHERE id=? AND revision>? AND actor!=? ORDER BY revision",
                        (row["id"], row["first"], author),
                    )
                ]
                entry["createdByAuthor"] = row["first"] == 1
            found.append(entry)
        return found

    def revert(self, author, after, expected, writer, reason):
        """Undoes an author's changes since a revision in one new revision: the model members
        are set back to what they were, the author's claims are withdrawn, and the coverage
        records the author wrote go back to their previous version (or, when the author
        created them, to not_applicable). Evidence, questions and other records stay. Nothing
        changes if another actor changed the same members or coverage records later."""
        found = self.changes(author, after)
        current = found["revision"]
        if current != expected:
            raise Conflict(
                f"Model revision conflict: current={current}, expected={expected}; reread and reconcile"
            )
        blocked = [change["path"] for change in found["changes"] if change["changedLaterBy"]] + [
            record["id"]
            for record in found["records"]
            if record["kind"] == "coverage" and record["changedLaterBy"]
        ]
        if blocked:
            raise Conflict(
                "Other actors changed these since; reconcile them by hand: " + ", ".join(blocked)
            )
        operations = []
        for change in found["changes"]:
            before = found["_before"][change["path"]]
            if before is _MISSING:
                operations.append({"op": "remove", "path": change["path"]})
            else:
                operations.append({"op": "add", "path": change["path"], "value": before})
        result = {"revision": current, "reverted": len(operations)}
        if operations:
            model = patch(self.snapshot()["model"], operations)
            result = {**self.change(current, model, writer, reason, "patch", operations), "reverted": len(operations)}
        withdrawn = 0
        restored_records = 0
        for record in found["records"]:
            if record["kind"] == "claim":
                if not record["withdrawn"]:
                    self.withdraw_claim(record["id"], writer, reason)
                    withdrawn += 1
                continue
            current_record = self.record(record["id"])
            previous = self.db.execute(
                "SELECT data,status FROM record_history WHERE id=? AND revision<(SELECT MIN(revision) FROM record_history WHERE id=? AND actor=? AND model_revision>=?) ORDER BY revision DESC LIMIT 1",
                (record["id"], record["id"], author, after),
            ).fetchone()
            if previous:
                data, status = load(previous["data"]), previous["status"]
            else:
                data = {**current_record["data"], "note": "Reverted: " + reason}
                status = "not_applicable"
            self.put_record(
                record["id"],
                current_record["kind"],
                current_record["scope"],
                status,
                data,
                writer,
                current_record["revision"],
            )
            restored_records += 1
        return {**result, "withdrawnClaims": withdrawn, "restoredCoverage": restored_records}

    def rebase_base(self, expected, current):
        if expected > current:
            raise Conflict("Expected revision is newer than the model")
        if self.db.execute(
            "SELECT 1 FROM history WHERE revision>? AND revision<=? AND kind IN ('import','migration') LIMIT 1",
            (expected, current),
        ).fetchone():
            raise Conflict("Model was imported or migrated; reread before editing")
        return self.historical(expected)["model"]

    def apply_patch(self, expected, operations):
        """Return the edited current model and revision under the write lock."""
        snap = self.snapshot()
        current = snap["revision"]
        model = snap["model"]
        if expected == current:
            return patch(model, operations), current
        base = self.rebase_base(expected, current)
        for operation in operations:
            guard_member(base, model, operation["path"])
            # Check each operation against both evolving states. This also
            # preserves batch-local dependencies and explicit test assertions.
            patch(base, [operation])
            patch(model, [operation])
        return model, current

    def mutate(self, request_id, arguments, action, prepare=None):
        fp = sha256(dump(arguments).encode()).hexdigest()

        def replay():
            old = self.db.execute(
                "SELECT * FROM requests WHERE id=?", (request_id,)
            ).fetchone()
            if old:
                if old["fingerprint"] != fp:
                    raise Conflict("Request ID reused with different arguments")
                return True, load(old["result"])
            return False, None

        if prepare is not None:
            # Slow external validation/migration must not block other agents'
            # writes. The action rechecks revisions under the write lock.
            hit, result = replay()
            if hit:
                return result
            try:
                prepared = prepare()
            except Exception:
                hit, result = replay()
                if hit:
                    return result
                raise
        with self.tx():
            hit, result = replay()
            if hit:
                return result
            result = action(prepared) if prepare is not None else action()
            self.db.execute(
                "INSERT INTO requests VALUES(?,?,?)", (request_id, fp, dump(result))
            )
            return result

    def put_record(self, id, kind, scope, status, data, actor, expected):
        if kind not in KINDS:
            raise ValueError("Unknown record kind")
        if kind in ("claim", "evidence") and expected != 0:
            raise ValueError("Claims/evidence are immutable; create a new record")
        if kind == "claim":
            if not isinstance(data.get("target"), str) or not data["target"]:
                raise ValueError("Claim needs stable target key")
            if not split_target(data["target"]) and not (
                data["target"].startswith("pending:") and data["target"][8:].strip()
            ):
                raise ValueError(
                    "New claims need a canonical oecm: target or a pending: provisional key"
                )
            if "value" not in data and data.get("absent") is not True:
                raise ValueError("Claim needs value or absent=true")
            if "value" in data and data.get("absent") is True:
                raise ValueError("Claim cannot have both value and absent=true")
            refs = data.get("evidenceIds", [])
            if not isinstance(refs, list) or not all(isinstance(x, str) for x in refs):
                raise ValueError("evidenceIds must be string IDs")
            for ref in refs:
                if self.record(ref)["kind"] != "evidence":
                    raise ValueError("Invalid evidence ID: " + ref)
        if kind == "coverage" and status not in (
            "unexamined",
            "uncovered",
            "partial",
            "covered",
            "not_applicable",
        ):
            raise ValueError("Invalid coverage status")
        old = self.db.execute("SELECT * FROM records WHERE id=?", (id,)).fetchone()
        current = old["revision"] if old else 0
        if current != expected:
            raise Conflict(
                f"Record revision conflict: current={current}, expected={expected}"
            )
        if old and (old["kind"] != kind or old["scope"] != scope):
            raise ValueError("Record kind and scope are immutable")
        rev = current + 1
        at = now()
        body = dump(data)
        model_revision = self.revision()
        self.db.execute(
            "INSERT INTO records VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET revision=excluded.revision,status=excluded.status,data=excluded.data,actor=excluded.actor,at=excluded.at,model_revision=excluded.model_revision",
            (id, kind, scope, rev, status, body, actor, at, model_revision),
        )
        self.db.execute(
            "INSERT INTO record_history VALUES(?,?,?,?,?,?,?)",
            (id, rev, body, actor, at, status, model_revision),
        )
        return {"id": id, "revision": rev}

    @staticmethod
    def decoded(r):
        d = dict(r)
        d["data"] = load(d["data"])
        return d

    def record(self, id):
        r = self.db.execute("SELECT * FROM records WHERE id=?", (id,)).fetchone()
        if not r:
            raise ValueError("Unknown record: " + id)
        return self.decoded(r)

    def records(
        self,
        kind=None,
        scope=None,
        status=None,
        search=None,
        after="",
        limit=50,
        include_data=True,
        withdrawn=None,
    ):
        # A claim says whether it was withdrawn, and withdrawn=False lists the live ones only.
        where = ["r.id > ?"]
        args = [after]
        for k, v in [("kind", kind), ("scope", scope), ("status", status)]:
            if v is not None:
                where.append("r." + k + " = ?")
                args.append(v)
        if search is not None:
            where.append(
                "(instr(unicode_fold(r.data),unicode_fold(?)) > 0 OR instr(unicode_fold(r.id),unicode_fold(?)) > 0 OR instr(unicode_fold(r.scope),unicode_fold(?)) > 0)"
            )
            args += [search] * 3
        if withdrawn is not None:
            where.append("r.kind = 'claim' AND (w.claim_id IS NOT NULL) = ?")
            args.append(int(withdrawn))
        columns = (
            "r.*"
            if include_data
            else "r.id,r.kind,r.scope,r.revision,r.status,r.actor,r.at,r.model_revision"
        )
        rows = self.db.execute(
            "SELECT "
            + columns
            + ", w.claim_id IS NOT NULL AS withdrawn"
            + " FROM records r LEFT JOIN claim_withdrawals w ON w.claim_id = r.id WHERE "
            + " AND ".join(where)
            + " ORDER BY r.id LIMIT ?",
            (*args, limit + 1),
        ).fetchall()

        def listed(r):
            entry = (
                self.decoded(r)
                if include_data
                else {k: v for k, v in dict(r).items() if k != "data"}
            )
            if entry["kind"] == "claim":
                entry["withdrawn"] = bool(entry["withdrawn"])
            else:
                entry.pop("withdrawn")
            return entry

        return {
            "records": [listed(r) for r in rows[:limit]],
            "nextAfter": rows[limit - 1]["id"] if len(rows) > limit else None,
        }

    def canonical_target(self, target):
        seen = set()
        while True:
            if target in seen:
                raise ValueError("Claim target binding cycle")
            seen.add(target)
            row = self.db.execute(
                "SELECT target FROM target_bindings WHERE provisional=?", (target,)
            ).fetchone()
            if not row:
                return target
            target = row[0]

    def bind_target(self, provisional, target, actor, reason):
        if not split_target(target):
            raise ValueError("Bind to a canonical OECM target")
        if provisional.startswith("oecm:"):
            split_target(provisional)
        target = self.canonical_target(target)
        if provisional == target:
            raise ValueError("Target binding must not create a cycle")
        self.db.execute(
            "INSERT INTO target_bindings VALUES(?,?,?,?,?)",
            (provisional, target, actor, reason, now()),
        )
        return {"provisional": provisional, "target": target}

    def withdraw_claim(self, claim_id, actor, reason):
        if self.record(claim_id)["kind"] != "claim":
            raise ValueError("Only claims can be withdrawn")
        self.db.execute(
            "INSERT INTO claim_withdrawals VALUES(?,?,?,?)",
            (claim_id, actor, reason, now()),
        )
        return {"id": claim_id, "withdrawn": True}

    def claims(self, target, withdrawn=False):
        target = self.canonical_target(target)
        rows = self.db.execute(
            """WITH RECURSIVE bound(key) AS (SELECT ? UNION SELECT b.provisional FROM target_bindings b JOIN bound ON b.target=bound.key) SELECT r.*,w.reason AS withdrawal_reason,w.actor AS withdrawal_actor,w.at AS withdrawal_at
          FROM records r LEFT JOIN claim_withdrawals w ON w.claim_id=r.id
          WHERE r.kind='claim' AND json_extract(r.data,'$.target') IN (SELECT key FROM bound)
          AND (w.claim_id IS NOT NULL)=? ORDER BY r.id""",
            (target, int(withdrawn)),
        ).fetchall()
        return [self.decoded(r) for r in rows]

    def decide(
        self,
        id,
        target,
        selected,
        claim_ids,
        rationale,
        actor,
        expected,
        operations=None,
    ):
        # Snapshot all currently known alternatives: cannot accidentally decide over a stale set.
        target = self.canonical_target(target)
        claims = self.claims(target)
        actual = {c["id"] for c in claims}
        if not actual or actual != set(claim_ids):
            raise Conflict("Claim set changed or incomplete; reread target claims")
        if selected is not None and selected not in actual:
            raise ValueError("Selected claim is not a candidate")
        current = self.revision()
        latest = None
        if expected != current:
            base = self.rebase_base(expected, current)
            parsed = split_target(target)
            if parsed:
                ref, member = parsed
                latest = self.snapshot()["model"]
                old_matches = [e for e in entities(base, COLLECTIONS) if e["id"] == ref]
                new_matches = [e for e in entities(latest, COLLECTIONS) if e["id"] == ref]
                if len(old_matches) != 1 or len(new_matches) != 1 or old_matches[0]["collection"] != new_matches[0]["collection"]:
                    raise Conflict("Claim entity changed or is ambiguous; reread target")
                guard_member(old_matches[0]["value"], new_matches[0]["value"], member)
        if operations and selected is None:
            raise ValueError("Cannot promote an unresolved decision")
        if operations:
            latest, current = self.apply_patch(expected, operations)
            result = self.change(
                current, latest, actor, rationale, "resolution", operations
            )
            rev = result["revision"]
        else:
            rev = current
        # Keep the member's draft state at revision `rev` with the decision,
        # so export can tell an untouched member from an independent edit.
        baseline = None
        parsed = parsed_target(target)
        if parsed:
            if latest is None:
                latest = self.snapshot()["model"]
            baseline = dump(member_baseline(entity_index(latest), *parsed))
        self.db.execute(
            "INSERT INTO decisions(id,target,selected,claims,rationale,actor,at,model_revision,baseline) VALUES(?,?,?,?,?,?,?,?,?)",
            (
                id,
                target,
                selected,
                dump(sorted(actual)),
                rationale,
                actor,
                now(),
                rev,
                baseline,
            ),
        )
        return {"decisionId": id, "revision": rev, "selected": selected}

    @staticmethod
    def decision(row):
        d = dict(row, claims=load(row["claims"]))
        if d.get("baseline") is not None:
            d["baseline"] = load(d["baseline"])
        return d

    def target(self, target):
        target = self.canonical_target(target)
        claims = self.claims(target)
        rows = self.db.execute(
            "SELECT * FROM decisions WHERE target=? ORDER BY rowid DESC", (target,)
        ).fetchall()
        decisions = [self.decision(r) for r in rows]
        prior_bound = [
            self.decision(r)
            for r in self.db.execute(
                "WITH RECURSIVE bound(key) AS (SELECT ? UNION SELECT b.provisional FROM target_bindings b JOIN bound ON b.target=bound.key) SELECT d.* FROM decisions d JOIN bound ON d.target=bound.key WHERE d.target<>? ORDER BY d.rowid DESC",
                (target, target),
            )
        ]
        current = decisions[0] if decisions else None
        values = []
        for c in claims:
            value = (
                {"absent": True}
                if c["data"].get("absent") is True
                else {"value": c["data"]["value"]}
            )
            if not any(json_equal(value, existing) for existing in values):
                values.append(value)
        # A decision holds while its selected claim is active and no claim has
        # joined since. Withdrawing a rejected candidate leaves it standing.
        active = {c["id"] for c in claims}
        resolved = bool(
            current
            and current["selected"]
            and current["selected"] in active
            and active <= set(current["claims"])
        )
        return {
            "target": target,
            "claims": claims,
            "withdrawnClaims": self.claims(target, withdrawn=True),
            "decisions": decisions,
            "priorBoundDecisions": prior_bound,
            "contradiction": len(values) > 1,
            "resolved": resolved,
        }

    def full_context(self):
        # Explicit local diagnostic/report export; the SQLite DB remains canonical.
        return {
            "records": [
                self.decoded(r)
                for r in self.db.execute("SELECT * FROM records ORDER BY id")
            ],
            "recordHistory": [
                self.decoded(r)
                for r in self.db.execute(
                    "SELECT * FROM record_history ORDER BY id,revision"
                )
            ],
            "decisions": [
                self.decision(r)
                for r in self.db.execute("SELECT * FROM decisions ORDER BY rowid")
            ],
            "withdrawals": [
                dict(r)
                for r in self.db.execute(
                    "SELECT * FROM claim_withdrawals ORDER BY claim_id"
                )
            ],
            "targetBindings": [
                dict(r)
                for r in self.db.execute(
                    "SELECT * FROM target_bindings ORDER BY provisional"
                )
            ],
        }

    def report(self, snapshot=None):
        s = self.snapshot() if snapshot is None else snapshot
        counts = {c: 0 for c in COLLECTIONS}

        def visit(m):
            for c in counts:
                if isinstance(m.get(c), dict):
                    counts[c] += len(m[c])
            for child in (
                m.get("models", []) if isinstance(m.get("models", []), list) else []
            ):
                if isinstance(child, dict):
                    visit(child)

        visit(s["model"])
        by_status = [
            dict(r)
            for r in self.db.execute(
                "SELECT kind,scope,status,count(*) AS count FROM records GROUP BY kind,scope,status"
            )
        ]
        targets = sorted(
            {
                self.canonical_target(r[0])
                for r in self.db.execute(
                    "SELECT DISTINCT json_extract(data,'$.target') FROM records WHERE kind='claim'"
                )
            }
        )
        unresolved = []
        for t in targets:
            result = self.target(t)
            if not result["resolved"] and result["contradiction"]:
                unresolved.append(t)
        return {
            "revision": s["revision"],
            "oecm": s["model"]["oecm"],
            "collectionCounts": counts,
            "recordCounts": by_status,
            "unresolvedContradictionTargets": unresolved,
            "note": "Counts are not proof of completeness. Use explicit coverage records; missing coverage means unknown.",
        }
