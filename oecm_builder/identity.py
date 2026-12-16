"""Stable OECM identities independent of the physical nested-model array order."""

import re
import unicodedata

_ID = r"[a-z0-9]+(?:[._-][a-z0-9]+)*"
REF = re.compile(rf"(?:(?:{_ID})?/){_ID}\Z")
KNOWLEDGE = {"citations", "alternatives", "reliability", "coverage", "formerIds"}


def fold(text):
    return unicodedata.normalize("NFKC", str(text)).casefold()


def escape(value):
    return str(value).replace("~", "~0").replace("/", "~1")


def entity_ref(namespace, local_id):
    return f"{namespace}/{local_id}"


def validate_ref(value):
    if not isinstance(value, str) or not REF.fullmatch(value):
        raise ValueError(
            "Use an absolute OECM entity ID: /local-id or namespace/local-id"
        )
    namespace, local = value.split("/")
    if len(namespace) > 63 or len(local) > 100:
        raise ValueError("OECM entity identifier is too long")
    return value


def split_target(target):
    """Return canonical entity and member, or None for a provisional/legacy target."""
    if not isinstance(target, str) or not target.startswith("oecm:"):
        return None
    ref, sep, member = target[5:].partition("#")
    validate_ref(ref)
    if not sep or not member.startswith("/") or re.search(r"~(?![01])", member):
        raise ValueError(
            "Use oecm:/entity-id#/member or oecm:namespace/entity-id#/member"
        )
    first = member.split("/")[1].replace("~1", "/").replace("~0", "~")
    if first in KNOWLEDGE or not first:
        raise ValueError(
            "Claim target must identify a factual member, not knowledge metadata"
        )
    return ref, member


def entities(model, collections, prefix="", inherited=""):
    if not isinstance(model, dict):
        return
    namespace = model.get("namespace", inherited)
    if not isinstance(namespace, str):
        return
    for collection in collections:
        values = model.get(collection, {})
        if not isinstance(values, dict):
            continue
        for local, value in values.items():
            if isinstance(value, dict):
                yield {
                    "id": entity_ref(namespace, local),
                    "collection": collection,
                    "path": f"{prefix}/{escape(collection)}/{escape(local)}",
                    "value": value,
                    "namespace": namespace,
                }
    nested = model.get("models", [])
    if isinstance(nested, list):
        for i, child in enumerate(nested):
            yield from entities(child, collections, f"{prefix}/models/{i}", namespace)


def search(model, collections, query="", collection=None, offset=0, limit=50):
    query = fold(query)
    matches = []
    items = list(entities(model, collections))
    repos = {
        i["id"]: i["value"].get("url", "")
        for i in items
        if i["collection"] == "repositories"
    }
    for item in items:
        if collection and item["collection"] != collection:
            continue
        v = item["value"]
        metadata = {
            k: v[k]
            for k in (
                "name",
                "title",
                "url",
                "repository",
                "repositories",
                "aliases",
                "formerIds",
            )
            if k in v
        }
        refs = v.get("repositories", [])
        refs = list(refs) if isinstance(refs, list) else []
        if isinstance(v.get("repository"), str):
            refs.append(v["repository"])
        loc = v.get("source")
        if isinstance(loc, dict) and isinstance(loc.get("repository"), str):
            refs.append(loc["repository"])
        urls = []
        for ref in refs:
            if not isinstance(ref, str):
                continue
            candidates = (
                [ref]
                if "/" in ref
                else [entity_ref(item["namespace"], ref), entity_ref("", ref)]
            )
            urls.extend(repos[c] for c in candidates if c in repos)
        if query and not any(
            query in fold(x)
            for x in (item["id"], item["collection"], *metadata.values(), *refs, *urls)
        ):
            continue
        # Return locators and capped display strings, never entire entities.
        result = {k: item[k] for k in ("id", "collection", "path")}
        for k, value in metadata.items():
            if isinstance(value, str):
                result[k] = value[:300]
            elif isinstance(value, list):
                result[k] = [str(x)[:150] for x in value[:10]]
        result["targetPrefix"] = "oecm:" + item["id"] + "#"
        matches.append(result)
    matches.sort(key=lambda i: (i["id"], i["path"]))
    return {
        "entities": matches[offset : offset + limit],
        "total": len(matches),
        "nextOffset": offset + limit if offset + limit < len(matches) else None,
    }
