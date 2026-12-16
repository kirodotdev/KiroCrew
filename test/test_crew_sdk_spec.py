"""The Crew API client in packages/crew-sdk was generated from the OpenAPI on this commit.

A change to docs/request-for-change/assets/crew-api/ that alters an available
operation changes the bundled spec, and this test then fails until
`packages/crew-sdk/tools/regenerate.sh` is run and its output committed. The
workflow `.github/workflows/crew-sdk.yml` regenerates the clients itself and
compares them byte for byte; this test is the part that runs in every PR.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.util
from pathlib import Path

_SDK = Path(__file__).parents[1] / "packages" / "crew-sdk"
_SPEC = _SDK / "spec" / "crew-api.openapi.json"
_STAMPS = (
    _SDK / "typescript" / "src" / "generated" / "spec.sha256",
    _SDK / "rust" / "src" / "generated" / "spec.sha256",
    _SDK.parent / "kirocrew-client-py" / "kirocrew_client" / "_generated" / "spec.sha256",
)
_FIX = "run packages/crew-sdk/tools/regenerate.sh and commit the result"


def _build_spec():
    spec = importlib.util.spec_from_file_location(
        "crew_sdk_build_spec", _SDK / "tools" / "build_spec.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_bundled_spec_is_what_the_openapi_gives() -> None:
    build_spec = _build_spec()
    want = build_spec.render(build_spec.build())
    got = _SPEC.read_text(encoding="utf-8")
    assert got == want, f"{_SPEC.name} is not what the OpenAPI gives now: {_FIX}"


def test_every_generated_client_was_made_from_the_bundled_spec() -> None:
    # Hashed as text, so a Windows checkout's CRLF endings give the LF bytes the
    # generator hashed.
    digest = hashlib.sha256(_SPEC.read_text(encoding="utf-8").encode("utf-8")).hexdigest()
    for stamp_file in _STAMPS:
        stamp = stamp_file.read_text(encoding="utf-8").strip()
        assert stamp == digest, f"{stamp_file.parent} is older than {_SPEC.name}: {_FIX}"


def test_only_available_operations_are_bundled() -> None:
    build_spec = _build_spec()
    doc = build_spec.build()
    ops = [op for item in doc["paths"].values() for op in item.values()]
    assert ops, "the bundled spec holds no operation"
    assert {op["x-crew-status"] for op in ops} == {"available"}
    assert all(build_spec.NAME_RULE.match(op["operationId"]) for op in ops)


def test_chat_creation_keeps_existing_python_crew_model_names() -> None:
    models = _SDK.parent / "kirocrew-client-py" / "kirocrew_client" / "_generated" / "models.py"
    classes = {
        node.name: {
            field.target.id
            for field in node.body
            if isinstance(field, ast.AnnAssign) and isinstance(field.target, ast.Name)
        }
        for node in ast.parse(models.read_text(encoding="utf-8")).body
        if isinstance(node, ast.ClassDef)
    }
    # These names already ship. An anonymous request object must not renumber them.
    assert classes["Crew1"] == {"description", "kind", "name"}
    assert classes["Crew2"] == {"ignored_parameters", "omitted_tool_items"}
    assert classes["ConversationWorkspace"] == {"chat", "workdir"}
    schemas = _build_spec().build()["components"]["schemas"]
    assert schemas["CreateConversationRequest"]["properties"]["crew"] == {
        "$ref": "#/components/schemas/ConversationWorkspace"
    }
