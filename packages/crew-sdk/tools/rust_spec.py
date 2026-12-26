#!/usr/bin/env python3
"""Write the JSON Schema the Rust types are generated from.

typify (cargo-typify) reads JSON Schema, not OpenAPI, so this script takes the
component schemas of the bundled spec and writes them as the ``definitions`` of
one JSON Schema document.

A serde type checks at run time, as a Python model does, so the schemas start
from the Python variant (python_spec.py): an enum or a closed object in a
response becomes open, and a request points at a strict ``<Name>Input`` copy.
Two more edits, for Rust only:

- ``pattern`` is dropped: typify turns each patterned string into a newtype that
  a caller has to build and parse, and the gateway checks the pattern anyway;
- ``default`` is dropped: typify writes a default function per field, which adds
  nothing a client sends or reads, and the server applies its own defaults;
- ``format`` is dropped: a ``date`` would pull in chrono for one field, and a
  string carries the same value.

An optional array may also be null here, so the Rust field tells "left out"
(``None``) from "empty" (``Some(vec![])``); null itself is never sent. So may an
optional free-form object in a closed (request) object, so ``{}`` can be sent.

    python rust_spec.py --spec spec/crew-api.openapi.json --out <temp>.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from python_spec import python_variant

PREFIX = "#/components/schemas/"
DROPPED = ("pattern", "default", "format")
# Keywords whose value maps names to schemas: the names are not keywords.
NAMED_SCHEMAS = ("properties", "patternProperties", "definitions", "$defs")


def _absent_or_empty(schema: Any, closed: bool) -> Any:
    """An optional array that may also be null, so typify writes ``Option<Vec<_>>``.

    Left alone, typify writes a ``Vec`` that is skipped when empty, so a caller
    cannot send ``[]``: and ``[]`` often means something else than leaving the
    field out (no scopes, clear the tags, expect no key results).

    The same for a free-form object (no ``properties``) in a *closed* object, the
    strict copy a request points at, so typify writes ``Option<Map>`` and ``{}``
    can be sent (an avatar reset). shortcut: open objects keep ``Map``, which is
    what their callers already build; widen this when a response needs it.
    """
    if not isinstance(schema, dict):
        return schema
    if schema.get("type") == "array":
        return {**schema, "type": ["array", "null"]}
    if closed and schema.get("type") == "object" and "properties" not in schema:
        return {**schema, "type": ["object", "null"]}
    return schema


def _convert(node: Any) -> Any:
    """One schema, with refs repointed and the DROPPED keywords removed."""
    if isinstance(node, list):
        return [_convert(v) for v in node]
    if not isinstance(node, dict):
        return node
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key in DROPPED:
            continue
        if key == "$ref" and isinstance(value, str):
            if not value.startswith(PREFIX):
                raise SystemExit(f"a schema points outside components/schemas: {value}")
            out[key] = "#/definitions/" + value.removeprefix(PREFIX)
        elif key == "properties" and isinstance(value, dict):
            required = set(node.get("required") or [])
            closed = node.get("additionalProperties") is False
            out[key] = {
                name: _convert(schema if name in required else _absent_or_empty(schema, closed))
                for name, schema in value.items()
            }
        elif key in NAMED_SCHEMAS and isinstance(value, dict):
            out[key] = {name: _convert(schema) for name, schema in value.items()}
        elif key in ("enum", "const", "examples", "example", "required"):
            out[key] = value  # data, not schemas
        else:
            out[key] = _convert(value)
    return out


def rust_schema(doc: dict) -> dict:
    variant = python_variant(doc)
    return {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "title": f"{doc['info']['title']} {doc['info']['version']}",
        "definitions": {
            name: _convert(schema) for name, schema in variant["components"]["schemas"].items()
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--spec", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    schema = rust_schema(json.loads(args.spec.read_text(encoding="utf-8")))
    args.out.write_text(
        json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
