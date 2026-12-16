#!/usr/bin/env python3
"""Build the one OpenAPI document the SDK generators read.

The Crew API spec is several files that point at each other. Generators want one
file. This script merges the source files, keeps only the operations the spec
marks `x-crew-status: available` (the ones the gateway serves today), drops
every component nothing reaches, and writes one JSON document with sorted keys,
so the same input always gives the same bytes.

    python build_spec.py --out spec/crew-api.openapi.json
    python build_spec.py --out ... --check     # exit 1 when the file on disk differs

It changes nothing in the meaning of the spec. The edits it makes: the short
operation names, the server-only notes dropped, and `allOf` of plain objects
written as the one object it means (see `_flatten_all_of`).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

import yaml

SOURCE_FILES = ("crew-public.yaml", "crew-owner.yaml")
COMPONENT_FILE = "components.yaml"
# The Crew API spec in this repository, from packages/crew-sdk/tools/.
SPEC_DIR = (
    Path(__file__).resolve().parents[3] / "docs" / "request-for-change" / "assets" / "crew-api"
)
METHODS = ("get", "post", "put", "patch", "delete")
# Extensions that only help the people writing the server. They name files and
# lines of the gateway, so they stay out of what ships in a client.
DROP_EXTENSIONS = ("x-crew-reuses", "x-crew-coverage", "x-crew-depends-on", "x-crew-reused-routes")
# The short name each operation gets in the clients: verb + noun.
NAMES_FILE = Path(__file__).resolve().parent / "operation_names.json"
VERBS = (
    "list",
    "get",
    "create",
    "update",
    "delete",
    "decide",
    "revoke",
    "cancel",
    "resume",
    "run",
    "search",
    "archive",
)
NAME_RULE = re.compile(rf"^({'|'.join(VERBS)})[A-Z][A-Za-z]+$")


def _rename_operations(paths: dict) -> None:
    """Give every operation its short operationId; the spec's own id stays beside it."""
    names: dict[str, str] = json.loads(NAMES_FILE.read_text(encoding="utf-8"))
    used: dict[str, str] = {}
    for path, item in paths.items():
        for method, op in item.items():
            old = op["operationId"]
            new = names.get(old)
            if new is None:
                raise SystemExit(
                    f"{method.upper()} {path}: {old} has no short name in {NAMES_FILE.name}"
                )
            if not NAME_RULE.match(new):
                raise SystemExit(
                    f"{old} -> {new}: a name is a verb from the list, then a noun, in camelCase"
                )
            if new in used:
                raise SystemExit(f"{old} and {used[new]} both become {new}")
            used[new] = old
            op["x-crew-spec-operation-id"] = old
            op["operationId"] = new
    unused = sorted(set(names) - set(used.values()))
    if unused:
        raise SystemExit(f"{NAMES_FILE.name} names operations the bundle does not hold: {unused}")


def _load(spec_dir: Path, name: str) -> dict:
    with open(spec_dir / name, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _localize_refs(node: Any) -> Any:
    """Rewrite './components.yaml#/x' to '#/x'; every file ends up in one document."""
    if isinstance(node, dict):
        out = {}
        for key, value in node.items():
            if key in DROP_EXTENSIONS:
                continue
            if key == "$ref" and isinstance(value, str) and "#" in value:
                out[key] = "#" + value.split("#", 1)[1]
            else:
                out[key] = _localize_refs(value)
        return out
    if isinstance(node, list):
        return [_localize_refs(item) for item in node]
    return node


def _merge_components(into: dict, src: dict, origin: str) -> None:
    for section, entries in (src or {}).items():
        bucket = into.setdefault(section, {})
        for name, body in entries.items():
            if name in bucket and bucket[name] != body:
                raise SystemExit(
                    f"component {section}/{name} differs between files (seen again in {origin})"
                )
            bucket[name] = body


def _refs(node: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "$ref" and isinstance(value, str):
                found.add(value)
            else:
                found |= _refs(value)
    elif isinstance(node, list):
        for item in node:
            found |= _refs(item)
    return found


def _prune(doc: dict) -> None:
    """Keep only the components reachable from paths and from security."""
    components = doc["components"]
    keep: set[tuple[str, str]] = set()
    todo = list(_refs(doc["paths"]))
    for path_item in doc["paths"].values():
        for method in METHODS:
            for requirement in path_item.get(method, {}).get("security", []):
                keep.update(("securitySchemes", name) for name in requirement)
    while todo:
        ref = todo.pop()
        parts = ref.removeprefix("#/").split("/")
        if parts[0] != "components" or len(parts) < 3:
            raise SystemExit(f"cannot follow $ref {ref}")
        key = (parts[1], parts[2])
        if key in keep:
            continue
        if parts[2] not in components.get(parts[1], {}):
            raise SystemExit(f"$ref {ref} points at nothing")
        keep.add(key)
        todo.extend(_refs(components[parts[1]][parts[2]]))
    for section in list(components):
        components[section] = {n: b for n, b in components[section].items() if (section, n) in keep}
        if not components[section]:
            del components[section]


def _plain_object(schema: dict) -> bool:
    return (
        isinstance(schema, dict)
        and schema.get("type", "object") == "object"
        and not any(
            k in schema for k in ("oneOf", "anyOf", "allOf", "not", "$ref", "discriminator")
        )
    )


def _merge_property(old: dict, new: dict) -> dict | None:
    """One property named in two allOf members. None means: cannot say, keep allOf."""
    if old == new:
        return old
    # "an array of anything" and "an array of X" together mean "an array of X".
    if old.get("type") == new.get("type") == "array":
        loose, tight = (old, new) if old.get("items") in ({}, None, True) else (new, old)
        if loose.get("items") in ({}, None, True):
            return {**loose, **tight}
    return None


def _flatten_all_of(schemas: dict) -> list[str]:
    """Write `allOf` of plain objects as the one object it means.

    `allOf: [ListEnvelope, {properties: {data: {items: X}}}]` says "a ListEnvelope
    whose data holds X". Three of the generators tried could not read that and
    typed data as a list of anything, or dropped the schema. The merged object
    validates the same documents. A schema this cannot merge safely is left alone.
    """
    done: list[str] = []
    progress = True
    while progress:
        progress = False
        for name, schema in schemas.items():
            members = schema.get("allOf")
            if not members or any(k in schema for k in ("oneOf", "anyOf", "properties")):
                continue
            resolved = [
                schemas[m["$ref"].rsplit("/", 1)[1]] if set(m) == {"$ref"} else m for m in members
            ]
            if not all(_plain_object(m) for m in resolved):
                continue
            merged: dict = {"type": "object", "properties": {}}
            required: list[str] = []
            ok = True
            for member in resolved:
                for key, value in member.items():
                    if key == "properties":
                        for prop, body in value.items():
                            if prop in merged["properties"]:
                                both = _merge_property(merged["properties"][prop], body)
                                if both is None:
                                    ok = False
                                    break
                                body = both
                            merged["properties"][prop] = body
                    elif key == "required":
                        required += [r for r in value if r not in required]
                    elif key == "type":
                        continue
                    elif (
                        key in merged
                        and merged[key] != value
                        and key not in ("description", "title", "example")
                    ):
                        ok = False
                    else:
                        merged[key] = value
                if not ok:
                    break
            if not ok:
                continue
            if required:
                merged["required"] = required
            for key, value in schema.items():
                if key != "allOf":
                    merged[key] = value
            schemas[name] = merged
            done.append(name)
            progress = True
    return sorted(done)


def build(spec_dir: Path = SPEC_DIR) -> dict:
    sources = {
        name: _localize_refs(_load(spec_dir, name)) for name in (*SOURCE_FILES, COMPONENT_FILE)
    }
    versions = {src["info"]["version"] for src in sources.values()}
    if len(versions) != 1:
        raise SystemExit(f"the source files disagree on info.version: {sorted(versions)}")

    components: dict = {}
    for name, src in sources.items():
        _merge_components(components, src.get("components", {}), name)

    paths: dict = {}
    for name in SOURCE_FILES:
        for path, item in sources[name]["paths"].items():
            for method, op in item.items():
                if method not in METHODS:
                    continue
                # Kept: only what the gateway serves today. A planned operation
                # enters the clients when the spec marks it available.
                if op.get("x-crew-status") != "available":
                    continue
                if method in paths.get(path, {}):
                    raise SystemExit(f"{method.upper()} {path} is defined twice")
                paths.setdefault(path, {})[method] = op

    _rename_operations(paths)
    count = sum(len(item) for item in paths.values())

    doc = {
        "openapi": "3.1.0",
        "info": {
            "title": "Crew API",
            "version": versions.pop(),
            "description": f"The {count} Crew API operations the gateway serves today. "
            "Built from docs/request-for-change/assets/crew-api/ by packages/crew-sdk/tools/build_spec.py; "
            "do not edit.",
            "license": {"name": "Apache-2.0", "identifier": "Apache-2.0"},
        },
        "servers": [
            {
                "url": "http://127.0.0.1:{port}",
                "description": "The gateway on this machine",
                "variables": {"port": {"default": "5476"}},
            }
        ],
        "paths": paths,
        "components": components,
    }
    _prune(doc)
    doc["x-crew-sdk-flattened"] = _flatten_all_of(doc["components"].get("schemas", {}))
    return doc


def render(doc: dict) -> str:
    return json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--spec-dir", type=Path, default=SPEC_DIR)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument(
        "--check", action="store_true", help="do not write; fail when the file differs"
    )
    args = parser.parse_args()

    text = render(build(args.spec_dir))
    if args.check:
        if not args.out.is_file() or args.out.read_text(encoding="utf-8") != text:
            print(f"DRIFT: {args.out} is not what the spec gives now", file=sys.stderr)
            return 1
        return 0
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
