"""Which facts a complete OECM model would hold, and which of them this one leaves out.

A model is valid with nearly every fact left out, so validation never says that something was
forgotten. The rules here are the checklist of the builder skill in a form that can be checked.
A fact that is missing is an open gap until the model holds it or a coverage record explains it.
"""

from collections import Counter, defaultdict
from collections.abc import Callable
from typing import NamedTuple

from .identity import entity_ref, split_target
from .store import COLLECTIONS, entity_index

# The collections that nearly every analysed landscape fills. An empty one is a gap of the model.
AREAS = {
    "systems": "Which systems are there, and which external ones do they use?",
    "components": "Which services, applications, jobs, data stores and queues are they made of?",
    "interactions": "Who calls, publishes to or reads from whom?",
    "groups": "Which teams own the systems and components?",
    "domains": "Which business domains do they serve?",
    "repositories": "Where is the code?",
    "documents": "Which API and event contracts are there?",
    "environments": "Where does it run: production, staging, test?",
    "deployments": "Which component runs where, on which resources?",
    "dataStores": "Which databases and other stores are there?",
    "tables": "Which tables or collections do the stores hold?",
    "flows": "Which business processes run through the components?",
}
# Values of the open sets `kind`, `format` and `protocol` that decide which facts apply.
STORAGE = set(
    "broker bucket cache channel data-store database event-bus exchange message-broker queue "
    "search-index storage stream topic".split()
)
LIBRARIES = {"library", "module", "package", "sdk"}
CONTRACTS = {"openapi", "asyncapi", "graphql", "protobuf", "grpc", "wsdl"}
REQUEST_PROTOCOLS = {"http", "https", "rest", "grpc", "graphql", "soap"}
UNSTRUCTURED = {"object", "file", "key-value"}
MODEL = "model"


def filled(value):
    return value is not None and value != "" and value != [] and value != {}


def listed(value):
    return value if isinstance(value, list) else []


def objects(value):
    return [item for item in listed(value) if isinstance(item, dict)]


class View:
    """A model with its references resolved, and what each entity is named by."""

    def __init__(self, model):
        self.entries = {
            ref: found[0]
            for ref, found in entity_index(model).items()
            if len(found) == 1
        }
        self.collections = defaultdict(list)
        self.former = {}
        for ref, entry in sorted(self.entries.items()):
            self.collections[entry["collection"]].append(entry)
            for old in listed(entry["value"].get("formerIds")):
                if isinstance(old, str):
                    old = old if "/" in old else entity_ref(entry["namespace"], old)
                    self.former[old] = ref
        self.deployed = set()
        for entry in self.collections["deployments"]:
            self.deployed.update(self.refs(entry, "component", "system"))
        self.measured = {
            self.resolve(entry, item.get("table"))
            for entry in self.collections["dataSnapshots"]
            for item in objects(entry["value"].get("tables"))
            if filled(item.get("columns"))
        }
        self.stores = {
            ref
            for entry in self.collections["tables"]
            for ref in self.refs(entry, "store")
        }
        self.parts = {
            ref
            for name in ("systems", "components")
            for entry in self.collections[name]
            for ref in self.refs(entry, "parent", "system")
        }
        self.interacting = set()
        self.requested = set()
        self.accessed = set()
        self.described = set()
        for entry in self.collections["interactions"]:
            self.read_interaction(entry)
        for entry in self.collections["relationships"]:
            if entry["value"].get("type") in ("reads", "writes"):
                self.accessed.update(self.refs(entry, "target"))
        for entry in self.collections["interfaces"]:
            self.described.update(self.refs(entry, "provider"))
        self.operated = {
            ref
            for entry in self.collections["operations"]
            for ref in self.refs(entry, "interface")
        }
        self.documented = {
            ref for entry in self.entries.values() for ref in self.documents(entry)
        }

    def read_interaction(self, entry):
        value = entry["value"]
        source = self.resolve(entry, value.get("source"))
        target = self.resolve(entry, value.get("target"))
        if self.collection(target) == "interfaces":
            target = self.resolve(
                self.entries[target], self.entries[target]["value"].get("provider")
            )
        for end in (source, target):
            self.interacting.update(self.chain(end))
        # A person opens a website; only what other software calls has a contract.
        if (
            str(value.get("protocol", "")).lower() in REQUEST_PROTOCOLS
            and self.collection(source) != "actors"
        ):
            self.requested.add(target)
        if self.contracts(entry) or filled(value.get("uses")):
            self.described.add(target)
        for access in objects(value.get("dataAccess")):
            self.accessed.add(self.resolve(entry, access.get("table")))

    def resolve(self, entry, ref):
        """The entity a reference names: in the namespace of its model, else the root one."""
        if not isinstance(ref, str) or not ref:
            return None
        names = (
            [ref]
            if "/" in ref
            else [entity_ref(entry["namespace"], ref), entity_ref("", ref)]
        )
        for name in names:
            if name in self.entries:
                return name
            if name in self.former:
                return self.former[name]
        return None

    def refs(self, entry, *members):
        found = (self.resolve(entry, entry["value"].get(member)) for member in members)
        return [ref for ref in found if ref]

    def collection(self, ref):
        return self.entries[ref]["collection"] if ref in self.entries else None

    def documents(self, entry):
        found = (
            self.resolve(entry, item.get("document"))
            for item in objects(entry["value"].get("documentation"))
        )
        return [ref for ref in found if ref]

    def contracts(self, entry):
        return [
            ref for ref in self.documents(entry) if is_contract(self, self.entries[ref])
        ]

    def chain(self, ref):
        """An entity and what it is part of: parent components, then systems."""
        found = []
        waiting = [ref]
        while waiting:
            ref = waiting.pop(0)
            if ref not in self.entries or ref in found:
                continue
            found.append(ref)
            waiting.extend(self.refs(self.entries[ref], "parent", "system"))
        return found

    def inherits(self, entry, *members):
        return any(
            filled(self.entries[ref]["value"].get(member))
            for ref in self.chain(entry["id"])
            for member in members
        )

    def placed(self, entry):
        """Whether a deployment says its environment itself or through its resources."""
        if filled(entry["value"].get("environment")):
            return True
        resources = (
            self.resolve(entry, ref) for ref in listed(entry["value"].get("resources"))
        )
        return any(
            self.inherits(self.entries[ref], "environment") for ref in resources if ref
        )


def has(*members):
    return lambda view, entry: any(filled(entry["value"].get(m)) for m in members)


def inherits(*members):
    return lambda view, entry: view.inherits(entry, *members)


def kind(entry):
    return str(entry["value"].get("kind", "")).lower()


def always(view, entry):
    return True


def is_contract(view, entry):
    return str(entry["value"].get("format", "")).lower() in CONTRACTS


def is_ours(view, entry):
    """Neither outside the organisation nor beside the architecture."""
    return not entry["value"].get("peripheral") and not any(
        view.entries[ref]["value"].get("external") for ref in view.chain(entry["id"])
    )


def has_code(view, entry):
    return is_ours(view, entry) and kind(entry) not in STORAGE


def is_deployable(view, entry):
    # An inner module is deployed with its parent, so only the parent is asked for.
    return (
        is_ours(view, entry)
        and kind(entry) not in LIBRARIES
        and not view.refs(entry, "parent")
    )


def is_requested(view, entry):
    return has_code(view, entry) and entry["id"] in view.requested


class Rule(NamedTuple):
    collection: str
    fact: str
    asks: str
    known: Callable
    applies: Callable = always
    # The members in which a claim would state the fact.
    members: tuple = ()


RULES = [
    Rule(
        "systems",
        "summary",
        "What is it for?",
        has("summary", "description"),
        members=("summary", "description"),
    ),
    Rule(
        "systems",
        "owner",
        "Which group or person is responsible?",
        inherits("owner"),
        is_ours,
        ("owner",),
    ),
    Rule(
        "systems",
        "domain",
        "Which business domain does it belong to?",
        inherits("domain"),
        is_ours,
        ("domain",),
    ),
    Rule(
        "systems",
        "parts",
        "Which components or systems is it made of?",
        lambda view, entry: entry["id"] in view.parts,
        is_ours,
    ),
    Rule(
        "components",
        "summary",
        "What does it do?",
        has("summary", "description"),
        members=("summary", "description"),
    ),
    Rule(
        "components",
        "technologies",
        "Which languages, runtimes, frameworks and products, in which version?",
        has("technologies"),
        is_ours,
        ("technologies",),
    ),
    Rule(
        "components",
        "owner",
        "Which group or person is responsible? The owner of its parent or system counts.",
        inherits("owner"),
        is_ours,
        ("owner",),
    ),
    Rule(
        "components",
        "domain",
        "Which business domain does it serve? The domain of its parent or system counts.",
        inherits("domain"),
        is_ours,
        ("domain",),
    ),
    Rule(
        "components",
        "code",
        "In which repository is its code? Those of its parent or system count.",
        inherits("source", "repositories"),
        has_code,
        ("source", "repositories"),
    ),
    Rule(
        "components",
        "interactions",
        "What uses it, and what does it use?",
        lambda view, entry: entry["id"] in view.interacting,
    ),
    Rule(
        "components",
        "contract",
        "Which contract describes the API that other components call?",
        lambda view, entry: (
            entry["id"] in view.described or bool(view.contracts(entry))
        ),
        is_requested,
        ("documentation",),
    ),
    Rule(
        "components",
        "deployment",
        "Where does it run? A deployment of its system as a whole counts.",
        lambda view, entry: any(
            ref in view.deployed for ref in view.chain(entry["id"])
        ),
        is_deployable,
    ),
    Rule(
        "interactions",
        "protocol",
        "Over which protocol?",
        has("protocol"),
        members=("protocol",),
    ),
    Rule(
        "interfaces",
        "contract",
        "Which contract or operations describe it?",
        lambda view, entry: (
            entry["id"] in view.operated or bool(view.contracts(entry))
        ),
        members=("documentation",),
    ),
    Rule(
        "documents",
        "content",
        "What does the contract say? Viewers show its text, not a link to it.",
        has("content"),
        is_contract,
        ("content",),
    ),
    Rule(
        "documents",
        "used",
        "Whose contract is it? The provider and the interactions name it in documentation.",
        lambda view, entry: entry["id"] in view.documented,
        is_contract,
    ),
    Rule(
        "deployments",
        "environment",
        "In which environment? The environment of its resources counts.",
        lambda view, entry: view.placed(entry),
        members=("environment",),
    ),
    Rule(
        "deployments",
        "resources",
        "On which servers, clusters or cloud resources?",
        has("resources"),
        members=("resources",),
    ),
    Rule(
        "dataStores",
        "engine",
        "Which database product?",
        has("engine"),
        members=("engine",),
    ),
    Rule(
        "dataStores",
        "provider",
        "Which component runs or offers it?",
        has("provider"),
        members=("provider",),
    ),
    Rule(
        "dataStores",
        "tables",
        "Which tables or collections does it hold?",
        lambda view, entry: entry["id"] in view.stores,
        lambda view, entry: kind(entry) not in UNSTRUCTURED,
    ),
    Rule(
        "tables",
        "summary",
        "What does a row stand for?",
        has("summary", "description"),
        members=("summary", "description"),
    ),
    Rule(
        "tables",
        "columns",
        "Which columns, of which types? Those of a data snapshot count.",
        lambda view, entry: (
            filled(entry["value"].get("columns")) or entry["id"] in view.measured
        ),
        members=("columns",),
    ),
    Rule(
        "tables",
        "access",
        "Which component reads or writes it? Say it in dataAccess, reads or writes.",
        lambda view, entry: any(
            ref in view.accessed for ref in [entry["id"], *view.refs(entry, "store")]
        ),
    ),
    Rule(
        "flows",
        "trigger",
        "What or who starts it?",
        has("trigger", "startedBy"),
        members=("trigger", "startedBy"),
    ),
]
FACTS = {rule.fact for rule in RULES}


def check_explanations(data):
    """Refuse a coverage record whose `missing` would silently explain nothing."""
    missing = data.get("missing", {})
    known = FACTS if data.get("entity") else set(AREAS)
    if not all(reason.strip() for reason in missing.values()):
        raise ValueError("Each fact in coverage missing needs a reason")
    unknown = sorted(set(missing) - known)
    if unknown:
        raise ValueError(
            f"Unknown facts in coverage missing: {', '.join(unknown)}. "
            f"Known: {', '.join(sorted(known))}"
        )


def explanations(store, view):
    found = defaultdict(dict)
    for row in store.db.execute(
        "SELECT * FROM records WHERE kind='coverage' ORDER BY id"
    ):
        data = store.decoded(row)["data"]
        missing = data.get("missing")
        ref = data.get("entity") or MODEL
        if not isinstance(missing, dict) or not isinstance(ref, str):
            continue
        ref = view.former.get(ref, ref)
        for fact, reason in missing.items():
            if isinstance(reason, str) and reason.strip():
                found[ref][fact] = reason
    return found


def claimed_members(store, wanted):
    """Live claims about members that the model lacks: {entity: {member: [claim, ...]}}."""
    found = defaultdict(lambda: defaultdict(list))
    targets = store.db.execute(
        "SELECT DISTINCT json_extract(data,'$.target') FROM records WHERE kind='claim'"
    ).fetchall()
    for target in sorted({store.canonical_target(row[0]) for row in targets}):
        try:
            parsed = split_target(target)
        except ValueError:
            continue
        if not parsed:
            continue
        ref, pointer = parsed
        member = pointer.split("/")[1]
        if member in wanted.get(ref, ()):
            found[ref][member].extend(store.claims(target))
    return found


def find_gaps(store, model, only=None):
    """Every missing fact, by entity, and how often each fact is known; or those of one entity."""
    view = View(model)
    explained = explanations(store, view)
    counts = {
        (collection, fact): Counter()
        for collection, fact in [(MODEL, area) for area in AREAS]
        + [(rule.collection, rule.fact) for rule in RULES]
    }
    missing = defaultdict(list)
    for area in AREAS:
        if view.collections[area]:
            counts[MODEL, area]["known"] += 1
        else:
            missing[MODEL].append((area, ()))
    for rule in RULES:
        for entry in view.collections[rule.collection]:
            if not rule.applies(view, entry):
                continue
            if rule.known(view, entry):
                counts[rule.collection, rule.fact]["known"] += 1
            else:
                missing[entry["id"]].append((rule.fact, rule.members))
    if only:
        only = view.former.get(only, only)
        missing = {only: missing[only]} if only in missing else {}
    claims = claimed_members(
        store,
        {
            ref: {m for _, members in facts for m in members}
            for ref, facts in missing.items()
        },
    )
    gaps = []
    for ref, facts in missing.items():
        entry = view.entries.get(ref)
        gap = {
            "id": ref,
            "collection": entry["collection"] if entry else MODEL,
            "open": [],
            "claimed": {},
            "explained": {},
        }
        name = entry and (entry["value"].get("name") or entry["value"].get("title"))
        if isinstance(name, str):
            gap["name"] = name[:300]
        for fact, members in facts:
            about = [claim for m in members for claim in claims[ref][m]]
            valued = [c["id"] for c in about if c["data"].get("absent") is not True]
            reason = explained[ref].get(fact)
            if not reason and about and not valued:
                reason = f"Claimed to be absent: {', '.join(c['id'] for c in about)}"
            state = "explained" if reason else "open"
            counts[gap["collection"], fact][state] += 1
            if reason:
                gap["explained"][fact] = reason
                continue
            gap["open"].append(fact)
            if valued:
                gap["claimed"][fact] = valued
        gaps.append(gap)
    order = {name: i for i, name in enumerate([MODEL, *COLLECTIONS])}
    gaps.sort(key=lambda gap: (order[gap["collection"]], gap["id"]))
    return gaps, counts


def open_facts(store, model, entity):
    """The open facts of one entity, read from the raw draft: projecting every claim of a large
    workspace takes seconds, and this is asked for with each coverage record. A fact counts as
    known when a decision selects a claim about it, as the projection promotes that one.
    """
    gaps, _ = find_gaps(store, model, entity)
    if not gaps:
        return []
    decided = {
        fact
        for fact, ids in gaps[0]["claimed"].items()
        if any(
            store.target(store.record(id)["data"]["target"])["resolved"] for id in ids
        )
    }
    return [fact for fact in gaps[0]["open"] if fact not in decided]


def summary(gaps):
    return {
        "open": sum(len(gap["open"]) for gap in gaps),
        "explained": sum(len(gap["explained"]) for gap in gaps),
        "claimedOnly": sum(len(gap["claimed"]) for gap in gaps),
        "note": "A valid model can still leave out most facts. Read gap_report.",
    }


def gap_report(
    store,
    model,
    collection=None,
    fact=None,
    entity=None,
    explained=False,
    offset=0,
    limit=50,
):
    gaps, counts = find_gaps(store, model)
    asks = {(MODEL, area): text for area, text in AREAS.items()}
    asks.update({(rule.collection, rule.fact): rule.asks for rule in RULES})
    found = []
    for gap in gaps:
        if collection and gap["collection"] != collection:
            continue
        if entity and gap["id"] != entity:
            continue
        shown = {"id": gap["id"], "collection": gap["collection"]}
        if "name" in gap:
            shown["name"] = gap["name"]
        for key in (
            ("open", "claimed", "explained") if explained else ("open", "claimed")
        ):
            facts = gap[key]
            if fact:
                facts = (
                    [f for f in facts if f == fact]
                    if isinstance(facts, list)
                    else {f: v for f, v in facts.items() if f == fact}
                )
            if facts:
                shown[key] = facts
        if "open" in shown or "explained" in shown:
            found.append(shown)
    return {
        **{k: v for k, v in summary(gaps).items() if k != "note"},
        "facts": [
            {
                "collection": key[0],
                "fact": key[1],
                "asks": asks[key],
                **{state: count[state] for state in ("known", "open", "explained")},
            }
            for key, count in counts.items()
            if count
            and (not collection or key[0] == collection)
            and (not fact or key[1] == fact)
        ],
        "gaps": found[offset : offset + limit],
        "total": len(found),
        "nextOffset": offset + limit if offset + limit < len(found) else None,
        "note": "Fill an open fact from its sources, or record why it stays open: a coverage "
        "record whose data.missing maps the fact to the reason (without data.entity for a "
        "whole collection). A claimed fact is known, but not in the model until the claim is "
        "selected with resolve_claims or the draft is edited. Never invent a value to close a gap.",
    }
