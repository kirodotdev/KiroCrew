#!/usr/bin/env python3
"""Write the variant of the bundled spec the Python models are generated from.

The Crew API only ever adds: a later server may answer with an enum value this
client has never seen. A TypeScript type is checked at compile time only, so
an old client keeps working. A Python model checks at run time and would raise.
So, for Python:

- an enum anywhere in a RESPONSE becomes a plain string, or string or null when
  it allows null (its known values stay in the description), and an object
  there accepts fields it does not name;
- an enum or a closed object in a REQUEST stays strict, so a typo fails before
  it is sent.

A schema used on both sides is split: the name keeps the relaxed, response
form, and requests point at a strict copy called ``<Name>Input``.

    python python_spec.py --spec spec/crew-api.openapi.json --out <temp>.json
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path
from typing import Any

PREFIX = "#/components/schemas/"


def _schema_refs(node: Any, doc: dict, found: set[str]) -> None:
    """Names of the component schemas *node* points at, through any other component."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "$ref" and isinstance(value, str):
                if value.startswith(PREFIX):
                    found.add(value.removeprefix(PREFIX))
                else:
                    section, name = value.removeprefix("#/components/").split("/", 1)
                    _schema_refs(doc["components"][section][name], doc, found)
            else:
                _schema_refs(value, doc, found)
    elif isinstance(node, list):
        for item in node:
            _schema_refs(item, doc, found)


def _closure(seed: set[str], schemas: dict, doc: dict) -> set[str]:
    done: set[str] = set()
    todo = list(seed)
    while todo:
        name = todo.pop()
        if name in done:
            continue
        done.add(name)
        inner: set[str] = set()
        _schema_refs(schemas[name], doc, inner)
        todo += list(inner)
    return done


def _string_enum(node: dict) -> list[str] | None:
    """The string values of a string enum, which may also allow null; else None."""
    values = node.get("enum")
    if not values:
        return None
    named = [v for v in values if v is not None]
    return named if named and all(isinstance(v, str) for v in named) else None


def _has_strict_part(node: Any) -> bool:
    """A string enum, or an object closed to fields it does not name."""
    if isinstance(node, dict):
        if _string_enum(node) is not None or node.get("additionalProperties") is False:
            return True
        return any(_has_strict_part(v) for k, v in node.items() if k != "$ref")
    if isinstance(node, list):
        return any(_has_strict_part(v) for v in node)
    return False


def _relax(node: Any) -> Any:
    if isinstance(node, dict):
        out = {k: _relax(v) for k, v in node.items()}
        values = _string_enum(out)
        if values is not None:
            nullable = None in out["enum"]
            del out["enum"]
            out["type"] = ["string", "null"] if nullable else "string"
            known = "Known values: " + ", ".join(values) + ". Open set: a later server may send others."
            out["description"] = f"{out['description'].rstrip()} {known}" if out.get("description") else known
        # A later server may add a field to any object it answers with.
        if out.get("additionalProperties") is False:
            del out["additionalProperties"]
        return out
    if isinstance(node, list):
        return [_relax(v) for v in node]
    return node


def _repoint(node: Any, renamed: dict[str, str]) -> Any:
    if isinstance(node, dict):
        return {
            k: (PREFIX + renamed[v.removeprefix(PREFIX)])
            if k == "$ref" and isinstance(v, str) and v.removeprefix(PREFIX) in renamed
            else _repoint(v, renamed)
            for k, v in node.items()
        }
    if isinstance(node, list):
        return [_repoint(v, renamed) for v in node]
    return node


def python_variant(doc: dict) -> dict:
    doc = copy.deepcopy(doc)
    schemas: dict[str, Any] = doc["components"]["schemas"]

    body_seed: set[str] = set()
    response_seed: set[str] = set()
    for item in doc["paths"].values():
        for op in item.values():
            if not isinstance(op, dict):
                continue
            _schema_refs(op.get("requestBody", {}), doc, body_seed)
            _schema_refs(op.get("responses", {}), doc, response_seed)
    in_requests = _closure(body_seed, schemas, doc)
    in_responses = _closure(response_seed, schemas, doc)

    # Schemas on both sides with a strict part somewhere inside get a strict copy.
    shared = {
        name
        for name in in_requests & in_responses
        if any(_has_strict_part(schemas[inner]) for inner in _closure({name}, schemas, doc))
    }
    renamed = {name: f"{name}Input" for name in shared}
    clash = set(renamed.values()) & set(schemas)
    if clash:
        raise SystemExit(f"cannot make strict copies, the names are taken: {sorted(clash)}")
    strict = {renamed[name]: _repoint(schemas[name], renamed) for name in sorted(shared)}
    for name in in_requests - in_responses:
        schemas[name] = _repoint(schemas[name], renamed)
    for name in in_responses:
        schemas[name] = _relax(schemas[name])
    schemas.update(strict)
    doc["x-crew-sdk-strict-input-copies"] = sorted(strict)
    return doc


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--spec", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    doc = python_variant(json.loads(args.spec.read_text(encoding="utf-8")))
    args.out.write_text(json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
