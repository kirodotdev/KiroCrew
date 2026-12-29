"""What ``gen_rust_ops.py`` writes for the Rust client.

A struct holding a credential must not keep the Debug typify derives, whatever shape
typify gives it, and the JSON-only read of a Response sends no stream cursor, which
only its stream reads.
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

SDK = Path(__file__).resolve().parents[1] / "packages" / "crew-sdk"


def _load_gen_rust_ops() -> ModuleType:
    # The generator imports its sibling tools by bare name; the path entry stays only
    # for that import.
    tools = str(SDK / "tools")
    sys.path.insert(0, tools)
    try:
        return importlib.import_module("gen_rust_ops")
    finally:
        sys.path.remove(tools)


gen_rust_ops = _load_gen_rust_ops()


@pytest.mark.parametrize(
    "attrs",
    [
        "#[derive(Clone, Debug, PartialEq)]\n#[serde(deny_unknown_fields)]\n",
        "#[derive(Clone, Debug)]\n",
    ],
    ids=["attribute-before-struct", "debug-last"],
)
def test_a_credential_struct_left_deriving_debug_fails_the_generation(attrs: str) -> None:
    fields = "    pub client_id: String,\n    pub client_secret: String,\n"
    types_text = f"{attrs}pub struct Login {{\n{fields}}}\n"
    with pytest.raises(SystemExit, match="Login"):
        gen_rust_ops.redact_debug(types_text)


def test_the_json_only_response_read_sends_no_stream_cursor() -> None:
    doc = json.loads((SDK / "spec" / "crew-api.openapi.json").read_text(encoding="utf-8"))
    types = gen_rust_ops._type_names(SDK / "rust" / "src" / "generated" / "types.rs")
    ops = gen_rust_ops.emit(doc, types)

    def params(name: str) -> str:
        return ops.split(f"pub struct {name} {{", 1)[1].split("\n}", 1)[0]

    assert "starting_after" not in params("GetResponseParams")
    # The chat stream answers only as a stream: there the cursor stays.
    assert "pub starting_after: Option<i64>," in params("GetChatStreamParams")
