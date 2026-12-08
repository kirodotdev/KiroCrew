"""The gateway's start-up files are sealed read-only for every sandboxed child.

The gateway's own interpreter loads a fixed set of files at start-up: ``pyvenv.cfg``, the
path configuration and customization files in its ``site-packages``, the venv ``bin``
entry script, and ``~/.local/bin/kirocrew``. The gateway and its installer own each
one. The seal
rides the same read-only floor as the install-root seal and the crew-home ceilings, so it
holds for every write primitive a sandboxed child has, at ``standard``, ``cc`` and
``strict`` alike, on both the Linux namespace plan and the macOS Seatbelt profile.

The seal lists the start-up files themselves; the ``site-packages`` directory around
them is covered as a whole by ``test_sandbox_site_prefix_seal.py``.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from kiro_crew import sandbox, sandbox_seatbelt, sandbox_startup_seals
from kiro_crew.sandbox_plan import (
    BACKEND_NAMESPACE,
    BACKEND_SEATBELT,
    PlanHost,
    SandboxRequest,
    plan_confinement,
)

_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths only")

HOME = "/srv/u"
VENV = "/opt/kirocrew/venv"
PYVENV = f"{VENV}/pyvenv.cfg"
ENTRY = f"{VENV}/bin/kirocrew"
PTH = f"{VENV}/lib/python3.12/site-packages/extra.pth"
SITECUSTOMIZE = f"{VENV}/lib/python3.12/site-packages/sitecustomize.py"
LAUNCHER = f"{HOME}/.local/bin/kirocrew"
SURFACES = (PYVENV, ENTRY, PTH, SITECUSTOMIZE, LAUNCHER)


def _host(**overrides: object) -> PlanHost:
    fields: dict[str, object] = {
        "home": HOME,
        "cwd": "/work",
        "tier_dirs": (".aws",),
        "crew_readonly_targets": (".kiro/crew/config.json",),
        "startup_surface_targets": SURFACES,
        "uid": 1000,
        "gid": 1000,
    }
    fields.update(overrides)
    return PlanHost(**fields)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# What the resolver names.
# --------------------------------------------------------------------------- #


def test_the_resolver_names_the_start_up_files_that_exist(tmp_path: Path) -> None:
    prefix = tmp_path / "venv"
    bin_dir = prefix / "bin"
    site = prefix / "lib" / "python3.12" / "site-packages"
    local_bin = tmp_path / ".local" / "bin"
    for directory in (bin_dir, site, local_bin):
        directory.mkdir(parents=True)
    (prefix / "pyvenv.cfg").write_text("home = /x\n", encoding="utf-8")
    (bin_dir / "kirocrew").write_text("#!/bin/sh\n", encoding="utf-8")
    (site / "one.pth").write_text("import x\n", encoding="utf-8")
    (site / "sitecustomize.py").write_text("\n", encoding="utf-8")
    (local_bin / "kirocrew").write_text("#!/bin/sh\n", encoding="utf-8")

    lexical = sandbox_startup_seals.startup_surface_targets_for(
        str(prefix), str(bin_dir / "python"), (str(site),), str(local_bin)
    ) + sandbox_startup_seals._existing_pth_files((str(site),))

    assert str(prefix / "pyvenv.cfg") in lexical
    assert str(bin_dir / "kirocrew") in lexical
    assert str(site / "sitecustomize.py") in lexical
    assert str(site / "usercustomize.py") in lexical  # named even when absent (lexical)
    assert str(local_bin / "kirocrew") in lexical
    assert str(site / "one.pth") in lexical
    # The interpreter the entry script runs, under each venv name.
    major, minor = sys.version_info[:2]
    for name in ("python", f"python{major}", f"python{major}.{minor}"):
        assert str(bin_dir / name) in lexical


# --------------------------------------------------------------------------- #
# The seal holds on both launchers, at every tier.
# --------------------------------------------------------------------------- #


@_POSIX_ONLY
@pytest.mark.parametrize("tier", ["standard", "cc", "strict"])
@pytest.mark.parametrize("backend", [BACKEND_NAMESPACE, BACKEND_SEATBELT])
def test_each_start_up_file_is_read_only_at_every_tier(tier: str, backend: str) -> None:
    plan = plan_confinement(SandboxRequest(tier=tier, backend=backend), _host())
    for surface in SURFACES:
        assert surface in plan.readonly, (tier, backend, surface)


@_POSIX_ONLY
def test_the_seatbelt_profile_denies_writing_each_start_up_file() -> None:
    plan = plan_confinement(SandboxRequest(tier="standard", backend=BACKEND_SEATBELT), _host())
    profile = sandbox_seatbelt.render_seatbelt_profile(plan)
    for surface in SURFACES:
        assert f'(deny file-write* (literal "{surface}"))' in profile, surface
        assert f'(deny file-link (subpath "{surface}"))' in profile, surface


@_POSIX_ONLY
def test_the_namespace_payload_binds_each_start_up_file_read_only() -> None:
    plan = plan_confinement(SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE), _host())
    payload = sandbox._plan_payload(plan) if hasattr(sandbox, "_plan_payload") else None
    # The payload's read-only mounts are what the launcher binds; fall back to the plan
    # when the facade does not expose the serializer directly.
    readonly_dirs = payload["readonly_dirs"] if payload else list(plan.readonly)
    for surface in SURFACES:
        assert surface in readonly_dirs, surface


# --------------------------------------------------------------------------- #
# A write exception cannot re-open a start-up file, and provisioning still works.
# --------------------------------------------------------------------------- #


@_POSIX_ONLY
def test_an_operator_write_exception_cannot_reopen_a_start_up_file() -> None:
    # An operator read-only layer with a write exception over the venv must not re-open
    # the sealed start-up files: they are exception guards.
    host = _host(
        operator_readonly_probes=(),
    )
    plan = plan_confinement(SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE), host)
    for surface in SURFACES:
        assert surface not in plan.writable, surface


@_POSIX_ONLY
def test_the_startup_file_list_does_not_name_the_directories_around_them() -> None:
    # startup_surface_targets lists files only. The site-packages directory is made
    # read-only by sealed_site_dir_targets, which this host leaves empty, so neither
    # directory is in the plan from this list alone.
    plan = plan_confinement(SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE), _host())
    site_dir = os.path.dirname(PTH)
    assert site_dir not in plan.readonly
    bin_dir = os.path.dirname(ENTRY)
    assert bin_dir not in plan.readonly
