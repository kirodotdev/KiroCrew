"""The shared crew image stages the pinned KAS engine, so a fresh crew needs no download.

Every Fargate and MicroVM crew starts on an empty data home, and every chat runs
Kiro Crew's own KAS engine. Without a staged engine its first turn downloads the
engine and Node, and fails while the artifact host is unreachable. The crew base
recipe stages the engine the way ``docker/Dockerfile`` does with ``BUNDLE_KAS=1``,
and names the root in ``KIROCREW_BUNDLED_KAS_DIR``, which the bundle resolver
reads (``acp.kas_bundle.engine_roots``). Static: these read the recipe text and
the assembled MicroVM recipe, with no Docker daemon.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from test_docker_wheel_layer_contract import _load_build_plan

from kiro_crew.acp import kas_bundle
from kiro_crew.cloud.microvm import recipe
from kiro_crew.constants import BUNDLED_KAS_DIR_ENV
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "src" / "kiro_crew" / "crew_image" / "runtime"
BASE = RUNTIME / "Dockerfile"
CREW = RUNTIME / "Dockerfile.crew"
STAGED_ROOT = "/usr/local/share/kirocrew/kas"


def _instructions(text: str) -> list[tuple[str, str]]:
    """``(OP, body)`` per logical instruction, through the repository's one reader."""
    out = []
    for inst in _load_build_plan().logical_instructions(text):
        op, _, body = inst.partition(" ")
        out.append((op.upper(), body))
    return out


def _final_stage(text: str) -> list[tuple[str, str]]:
    instructions = _instructions(text)
    last_from = max(i for i, (op, _) in enumerate(instructions) if op == "FROM")
    return instructions[last_from:]


def _staging_index(stage: list[tuple[str, str]]) -> int:
    hits = [
        i
        for i, (op, body) in enumerate(stage)
        if op == "RUN" and "kas_bundle.install_bundle(" in body
    ]
    assert len(hits) == 1, "the final stage stages the KAS engine exactly once"
    return hits[0]


def test_the_base_names_the_staged_root_for_the_resolver() -> None:
    stage = _final_stage(BASE.read_text(encoding="utf-8"))
    envs = [body for op, body in stage if op == "ENV" and BUNDLED_KAS_DIR_ENV in body]
    assert envs, "the image must name the staged root in its environment"
    assert re.search(rf"{BUNDLED_KAS_DIR_ENV}={re.escape(STAGED_ROOT)}\b", envs[0])


def test_the_engine_is_the_pinned_checksum_verified_one() -> None:
    stage = _final_stage(BASE.read_text(encoding="utf-8"))
    body = stage[_staging_index(stage)][1]
    # The manifest is fetched by the release's pin, version and sha256 both, and
    # installed by the verifying installer, never by a bare download.
    assert "KAS_PIN_VERSION" in body and "KAS_PIN_MANIFEST_SHA256" in body
    assert "sha256=KAS_PIN_MANIFEST_SHA256" in body
    assert "curl" not in body and "wget" not in body
    assert "installed_bundle(root=dest" in body, "the staged tree is read back"


def test_the_engine_is_staged_after_the_wheel_install_and_read_as_crew() -> None:
    stage = _final_stage(BASE.read_text(encoding="utf-8"))
    staging = _staging_index(stage)
    wheel = next(i for i, (op, body) in enumerate(stage) if op == "RUN" and ".whl" in body)
    assert wheel < staging, "the installer comes from the wheel, so it must be installed first"
    user = max(i for i, (op, body) in enumerate(stage) if op == "USER" and body.strip() == "crew")
    readback = [
        i
        for i, (op, body) in enumerate(stage)
        if op == "RUN" and i > user and "installed_bundle(" in body
    ]
    assert readback, "the crew user must read the staged engine back"


def test_the_crew_layer_builds_on_the_base_and_installs_nothing() -> None:
    # The crew layer inherits the staged engine and its ENV from the base; by its
    # own contract it has no RUN, so it cannot drop or replace them.
    instructions = _instructions(CREW.read_text(encoding="utf-8"))
    assert ("FROM", "${BASE}") in [(op, body.strip()) for op, body in instructions]
    assert not [op for op, _ in instructions if op == "RUN"]


def test_the_microvm_recipe_carries_the_staged_engine() -> None:
    assembled = recipe.assemble_dockerfile("sha256:" + "0" * 64)
    stage = _final_stage(assembled)
    _staging_index(stage)
    assert any(op == "ENV" and BUNDLED_KAS_DIR_ENV in body for op, body in stage)


@pytest.mark.parametrize("value", [STAGED_ROOT, f"  {STAGED_ROOT}  "])
def test_the_resolver_reads_the_image_root(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv(BUNDLED_KAS_DIR_ENV, value)
    assert kas_bundle.engine_roots()[2] == Path(STAGED_ROOT)


def test_the_microvm_supervisor_receives_the_staged_engine() -> None:
    """The guest filters the image environment before it starts the supervisor.

    Run the way the guest runs it: the image copies only the ``container`` package,
    so ``microvm.hooks`` is imported from that directory in a child interpreter.
    That keeps guest-only code out of this process, as the other guest tests do by
    reading its text.
    """
    env = {**os.environ, BUNDLED_KAS_DIR_ENV: STAGED_ROOT, "KC_TEST_NOT_ALLOWED": "x"}
    probe = (
        "import json; from microvm.hooks import inherited_env; "
        "print(json.dumps(inherited_env()))"
    )
    done = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=RUNTIME / "container",
        env=env,
        capture_output=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    passed = json.loads(done.stdout)
    assert passed[BUNDLED_KAS_DIR_ENV] == STAGED_ROOT
    assert "KC_TEST_NOT_ALLOWED" not in passed
