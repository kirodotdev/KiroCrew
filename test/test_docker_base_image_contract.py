"""The gateway and crew images start from one pinned, canonical base.

``docker/Dockerfile`` and the crew runtime recipes in
``src/kiro_crew/crew_image/runtime/`` start every stage from Amazon Linux 2023 as
published by its own registry, ``public.ecr.aws/amazonlinux``, pinned by
manifest-list digest. A ``FROM`` that names any other registry (a Docker Hub
short name such as ``python:3.12-slim`` included) or that drops the digest still
builds, so nothing else notices it. ``Dockerfile.crew`` is a layer whose
``FROM ${BASE}`` is the digest-pinned crew base its producer passes in, and
``Dockerfile.microvm`` has no ``FROM``: it is appended to the base recipe.

tini has no AL2023 package, so the gateway image builds it from a pinned source
archive in a throwaway stage. The entrypoint execs it after the credential
scrub, so an image without it fails at start; the pin is checked here so the
source cannot change without a reviewed sha256 change.

Static and offline: it reads only the Dockerfile text, through the same
instruction reader ``test_docker_wheel_layer_contract.py`` uses.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from test_docker_wheel_layer_contract import _ids, _instructions

ROOT = Path(__file__).resolve().parents[1]

GATEWAY_DOCKERFILE = ROOT / "docker" / "Dockerfile"
CREW_RUNTIME = ROOT / "src" / "kiro_crew" / "crew_image" / "runtime"
CREW_DOCKERFILE = CREW_RUNTIME / "Dockerfile"
CREW_LAYER = CREW_RUNTIME / "Dockerfile.crew"
CREW_FRAGMENT = CREW_RUNTIME / "Dockerfile.microvm"

#: The gateway recipe and every recipe in the crew runtime tree, found rather
#: than listed so a recipe added there is checked too.
RECIPES: list[Path] = [GATEWAY_DOCKERFILE, *sorted(CREW_RUNTIME.glob("Dockerfile*"))]

#: The ``FROM`` operand of the crew layer recipe, and of no other recipe: the
#: digest-pinned crew base image its producer passes in.
_LAYER_BASE = "${BASE}"

_PINNED_BASE = re.compile(r"public\.ecr\.aws/amazonlinux/amazonlinux:2023@sha256:[0-9a-f]{64}")


def _from_images(dockerfile: Path) -> list[str]:
    """The image operand of every ``FROM``, skipping ``--platform``-style flags."""
    images = []
    for inst in _instructions(dockerfile):
        if not inst.upper().startswith("FROM "):
            continue
        operands = [t for t in inst.split()[1:] if not t.startswith("--")]
        images.append(operands[0])
    return images


def test_the_crew_recipes_are_found() -> None:
    """Guard the guard: a moved crew tree would leave only the gateway checked."""
    assert {CREW_DOCKERFILE, CREW_LAYER, CREW_FRAGMENT} <= set(RECIPES), RECIPES
    assert _from_images(GATEWAY_DOCKERFILE), f"{GATEWAY_DOCKERFILE} has no FROM"
    assert _from_images(CREW_DOCKERFILE), f"{CREW_DOCKERFILE} has no FROM"


@pytest.mark.parametrize("dockerfile", RECIPES, ids=_ids(RECIPES))
def test_every_stage_starts_from_the_pinned_al2023_base(dockerfile: Path) -> None:
    images = _from_images(dockerfile)
    allowed = {_LAYER_BASE} if dockerfile == CREW_LAYER else set()
    stray = [i for i in images if i not in allowed and not _PINNED_BASE.fullmatch(i)]
    assert not stray, (
        f"{dockerfile.relative_to(ROOT)} starts a stage from {stray}: every stage must "
        "start from public.ecr.aws/amazonlinux/amazonlinux:2023 pinned by digest"
    )
    if dockerfile == CREW_FRAGMENT:
        assert not images, f"{dockerfile.relative_to(ROOT)} is appended to a recipe: {images}"
        return
    # One digest per file, so a bump cannot leave one stage behind.
    assert len(set(images)) == 1, images


@pytest.mark.parametrize("dockerfile", RECIPES, ids=_ids(RECIPES))
def test_no_layer_calls_a_debian_package_tool(dockerfile: Path) -> None:
    """AL2023 has no apt-get or dpkg, so a layer still calling one fails to build."""
    offenders = [
        inst
        for inst in _instructions(dockerfile)
        if inst.upper().startswith("RUN ") and re.search(r"\b(apt-get|apt|dpkg)\s", inst)
    ]
    assert (
        not offenders
    ), f"{dockerfile.relative_to(ROOT)} still calls a Debian package tool: {offenders}"


def test_tini_is_built_from_a_verified_pinned_source() -> None:
    text = GATEWAY_DOCKERFILE.read_text(encoding="utf-8")
    assert re.search(r"^ARG\s+TINI_VERSION=\d+\.\d+\.\d+\s*$", text, re.MULTILINE)
    assert re.search(r"^ARG\s+TINI_SRC_SHA256=[0-9a-f]{64}\s*$", text, re.MULTILINE)

    (build,) = [inst for inst in _instructions(GATEWAY_DOCKERFILE) if "tini.tar.gz" in inst]
    checked = build.index('echo "${TINI_SRC_SHA256}  /tmp/tini.tar.gz" | sha256sum -c -')
    assert checked < build.index(
        "tar -xzf /tmp/tini.tar.gz"
    ), "the archive is unpacked before it is verified"

    copies = [
        inst
        for inst in _instructions(GATEWAY_DOCKERFILE)
        if inst.startswith("COPY --from=tini-builder /usr/local/bin/tini /usr/local/bin/tini")
    ]
    assert copies, "the final stage never copies tini in, so the entrypoint's exec fails"


@pytest.mark.parametrize(
    ("dockerfile", "pip_install"),
    [
        (GATEWAY_DOCKERFILE, "pip install --no-cache-dir --prefix /usr /tmp/wheels/*.whl"),
        (
            CREW_DOCKERFILE,
            "pip install --no-cache-dir --prefix /usr -r container/requirements.txt "
            "/tmp/wheels/*.whl",
        ),
    ],
    ids=_ids([GATEWAY_DOCKERFILE, CREW_DOCKERFILE]),
)
def test_the_wheel_is_importable_by_isolated_mode_python(
    dockerfile: Path, pip_install: str
) -> None:
    """AL2023 drops /usr/local site-packages under ``python -I``, which both images run."""
    (install,) = [inst for inst in _instructions(dockerfile) if "/tmp/wheels/*.whl" in inst]
    assert pip_install in install
    assert "python -I -c 'import kiro_crew'" in install
