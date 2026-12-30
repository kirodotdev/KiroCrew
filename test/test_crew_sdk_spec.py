"""The bundled Crew API spec in packages/crew-sdk is what the OpenAPI on this commit gives.

A change to docs/request-for-change/assets/crew-api/ that alters an available
operation changes the bundled spec, and this test then fails until
`packages/crew-sdk/tools/regenerate.sh` is run and its output committed. The
`crew-sdk-drift` job in ci.yml regenerates the clients too and compares every
file byte for byte; the last test here pins that the job runs whenever an input
or an output of the generators changes.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import yaml
from yaml_helpers import load_yaml_file

_ROOT = Path(__file__).resolve().parents[1]
_SDK = _ROOT / "packages" / "crew-sdk"
_SPEC = _SDK / "spec" / "crew-api.openapi.json"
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


def test_only_available_operations_are_bundled() -> None:
    build_spec = _build_spec()
    doc = build_spec.build()
    ops = [op for item in doc["paths"].values() for op in item.values()]
    assert ops, "the bundled spec holds no operation"
    assert {op["x-crew-status"] for op in ops} == {"available"}
    assert all(build_spec.NAME_RULE.match(op["operationId"]) for op in ops)


def test_ci_regenerates_the_clients_when_an_input_or_output_changes() -> None:
    # The paths come from the generators' own scripts, so a new client or a moved
    # OpenAPI folder fails here until the job's filter names it.
    script = (_SDK / "tools" / "regenerate.sh").read_text(encoding="utf-8")
    outputs = dict(re.findall(r'^(\w+)_REL="(.+)"$', script, re.MULTILINE))
    assert {"SPEC", "TS", "PY", "RS"} <= set(outputs)
    needed = {
        f"{_build_spec().SPEC_DIR.relative_to(_ROOT).as_posix()}/**",
        "packages/crew-sdk/tools/**",
        ".github/workflows/ci.yml",
    }
    for name, path in outputs.items():
        root = "packages/kirocrew-client-py" if name == "PY" else "packages/crew-sdk"
        assert (_ROOT / root / path).exists(), path
        needed.add(f"{root}/{path}" + ("" if name == "SPEC" else "/**"))

    ci = load_yaml_file(_ROOT / ".github" / "workflows" / "ci.yml")
    changes = ci["jobs"]["changes"]
    (filters,) = (s["with"]["filters"] for s in changes["steps"] if s.get("id") == "filter")
    assert set(yaml.safe_load(filters)["crew_sdk_drift"]) == needed
    assert changes["outputs"]["crew_sdk_drift"] == "${{ steps.filter.outputs.crew_sdk_drift }}"
    job = ci["jobs"]["crew-sdk-drift"]
    assert "needs.changes.outputs.crew_sdk_drift == 'true'" in job["if"]
    assert "continue-on-error" not in job
    runs = [step["run"] for step in job["steps"] if "run" in step]
    assert "packages/crew-sdk/tools/regenerate.sh --check" in runs
