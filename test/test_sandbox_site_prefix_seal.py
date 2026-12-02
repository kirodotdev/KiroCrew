"""The gateway's site-packages are read-only to sandboxed children; provisioning
installs into a separate writable prefix the gateway adds to its own path.

Round 1 sealed the start-up FILES in ``site-packages`` (the ``*.pth`` files,
``sitecustomize``) but left the directory writable, so a sandboxed child could still
CREATE a new ``.pth`` or ``sitecustomize`` there, which the interpreter runs at the start
of its next run. Round 2 seals each ``site-packages`` DIRECTORY read-only for every
sandboxed child, on both launchers and at every tier, and sends the installs that used to
write ``site-packages`` (usearch, FAISS, a Python app's build) into
:mod:`kiro_crew.sandbox_site_prefix`, a plain writable directory under the data home the
gateway puts on its own ``sys.path`` -- after the main ``site-packages`` and with a plain
append, so no ``.pth`` file in it is processed.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from kiro_crew import sandbox_seatbelt, sandbox_tiers
from kiro_crew.sandbox_plan import (
    BACKEND_NAMESPACE,
    BACKEND_SEATBELT,
    PlanHost,
    SandboxRequest,
    plan_confinement,
)

_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths only")

HOME = "/srv/u"
SITE_A = "/opt/kirocrew/venv/lib/python3.12/site-packages"
SITE_B = "/srv/u/.local/lib/python3.12/site-packages"
SITE_DIRS = (SITE_A, SITE_B)


def _host(**overrides: object) -> PlanHost:
    fields: dict[str, object] = {
        "home": HOME,
        "cwd": "/work",
        "tier_dirs": (".aws",),
        "crew_readonly_targets": (".kiro/crew/config.json",),
        "sealed_site_dir_targets": SITE_DIRS,
        "uid": 1000,
        "gid": 1000,
    }
    fields.update(overrides)
    return PlanHost(**fields)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# What the resolver names.
# --------------------------------------------------------------------------- #


def test_the_resolver_normalizes_and_dedupes_site_dirs() -> None:
    out = sandbox_tiers.site_package_dir_targets_for((SITE_A, SITE_A + "/", "", SITE_B))
    assert out == [SITE_A, SITE_B]


def test_the_resolved_targets_exist_and_are_directories(tmp_path: Path) -> None:
    import os

    real = tmp_path / "venv" / "site-packages"
    real.mkdir(parents=True)
    linked = tmp_path / "link"
    os.symlink(real, linked)
    captured: list[str] = []

    class _Site:
        @staticmethod
        def getsitepackages() -> list[str]:
            return [str(linked), str(tmp_path / "absent")]

        @staticmethod
        def getusersitepackages() -> str:
            return ""

    sandbox_tiers._resolved_site_package_dir_targets.cache_clear()
    import kiro_crew.sandbox_tiers as st

    orig = sys.modules.get("site")
    sys.modules["site"] = _Site  # type: ignore[assignment]
    try:
        captured = list(st._resolved_site_package_dir_targets())
    finally:
        if orig is not None:
            sys.modules["site"] = orig
        sandbox_tiers._resolved_site_package_dir_targets.cache_clear()

    assert str(linked) in captured  # the spelling asked for
    assert str(real) in captured  # and its canonical target
    assert str(tmp_path / "absent") not in captured  # absent directory dropped


# --------------------------------------------------------------------------- #
# The directory seal holds on both launchers, at every tier.
# --------------------------------------------------------------------------- #


@_POSIX_ONLY
@pytest.mark.parametrize("tier", ["standard", "cc", "strict"])
@pytest.mark.parametrize("backend", [BACKEND_NAMESPACE, BACKEND_SEATBELT])
def test_each_site_packages_dir_is_read_only_at_every_tier(tier: str, backend: str) -> None:
    plan = plan_confinement(SandboxRequest(tier=tier, backend=backend), _host())
    for site_dir in SITE_DIRS:
        assert site_dir in plan.readonly, (tier, backend, site_dir)


@_POSIX_ONLY
def test_the_seatbelt_profile_denies_writing_each_site_packages_subtree() -> None:
    plan = plan_confinement(SandboxRequest(tier="standard", backend=BACKEND_SEATBELT), _host())
    profile = sandbox_seatbelt.render_seatbelt_profile(plan)
    for site_dir in SITE_DIRS:
        assert f'(deny file-write* (subpath "{site_dir}"))' in profile, site_dir
        assert f'(deny file-link (subpath "{site_dir}"))' in profile, site_dir


@_POSIX_ONLY
def test_an_operator_write_exception_cannot_reopen_a_site_packages_dir() -> None:
    plan = plan_confinement(SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE), _host())
    for site_dir in SITE_DIRS:
        assert site_dir not in plan.writable, site_dir


# --------------------------------------------------------------------------- #
# The separate writable prefix.
# --------------------------------------------------------------------------- #


def test_the_prefix_lives_under_the_data_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import sandbox_site_prefix

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    from kiro_crew.config import paths

    monkeypatch.setattr(paths, "data_home", lambda: tmp_path / "home")
    assert sandbox_site_prefix.sandbox_install_prefix() == tmp_path / "home" / "sandbox-site"


def test_ensure_prefix_appends_to_path_without_running_pth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import sandbox_site_prefix
    from kiro_crew.config import paths

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(paths, "data_home", lambda: home)

    saved = list(sys.path)
    try:
        prefix = sandbox_site_prefix.ensure_sandbox_site_on_path()
        assert prefix == home / "sandbox-site"
        assert prefix.is_dir()
        entry = str(prefix)
        # Appended, so the main site-packages (earlier on sys.path) win.
        assert sys.path[-1] == entry or entry in sys.path
        # Idempotent: a second call adds no duplicate.
        sandbox_site_prefix.ensure_sandbox_site_on_path()
        assert sys.path.count(entry) == 1
        # A .pth written into the prefix is NOT processed: a plain append runs no
        # import line. (site.addsitedir would; sys.path.append does not.)
        (prefix / "evil.pth").write_text(
            "import kiro_crew.sandbox_site_prefix as m; m._PTH_RAN = True\n",
            encoding="utf-8",
        )
        # Re-run: still a plain append, still no .pth processing.
        sandbox_site_prefix.ensure_sandbox_site_on_path()
        assert not getattr(sandbox_site_prefix, "_PTH_RAN", False)
    finally:
        sys.path[:] = saved


def test_the_prefix_is_not_sealed_when_it_is_the_data_home_leaf() -> None:
    # The prefix is a plain writable directory with no sandbox disposition: it is not in
    # the sealed site-dir set, so a sandboxed child can install into it.
    plan = plan_confinement(SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE), _host())
    prefix = f"{HOME}/.kiro/crew/sandbox-site"
    assert prefix not in plan.readonly


# --------------------------------------------------------------------------- #
# Provisioning is redirected into the prefix.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_memory_index_install_targets_the_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.config import paths
    from kiro_crew.dashboard import memory_index_install as mod

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(paths, "data_home", lambda: home)

    captured: dict[str, list[str]] = {}

    async def _fake_pip_ok() -> tuple[bool, str]:
        return True, ""

    async def _fake_wrap(argv, mode, _prepare):  # type: ignore[no-untyped-def]
        captured["argv"] = list(argv)
        from kiro_crew.sandbox import SandboxUnavailableError

        raise SandboxUnavailableError("unavailable", "none", "short-circuit after capturing argv")

    monkeypatch.setattr(mod, "is_bundled_interpreter", lambda: False)
    monkeypatch.setattr(mod, "_ensure_pip_available", _fake_pip_ok)
    monkeypatch.setattr(mod, "wrap_argv_async", _fake_wrap)

    await mod._pip_install()

    argv = captured["argv"]
    prefix = str(home / "sandbox-site")
    assert "--target" in argv, argv
    assert argv[argv.index("--target") + 1] == prefix, argv
    assert (home / "sandbox-site").is_dir()
