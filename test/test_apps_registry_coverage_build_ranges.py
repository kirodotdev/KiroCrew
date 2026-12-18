"""The pip constraints the build step passes keep an app inside the gateway's ranges.

``_run_app_build`` hands its pip a constraints file that
``_gateway_dependency_ranges`` composes from the installed gateway distribution's
declared requirements and ``_write_gateway_ranges`` writes. These cases pin which
lines that file holds and that no file stays behind. The installed distributions
are a fake site of ``.dist-info`` directories under ``tmp_path``, and the spawn is
faked at the registry's own chokepoints, so nothing here runs pip.
"""

from __future__ import annotations

import importlib.metadata
import os
import sys
from pathlib import Path
from unittest.mock import ANY

import pytest
from apps_registry_coverage_helpers import _explicit_registry_execution_admission  # noqa: F401
from apps_registry_coverage_helpers import pip_importable_fixture  # noqa: F401
from apps_registry_coverage_helpers import _fake_sandbox, _FakeProc

from kiro_crew.apps import registry
from kiro_crew.apps.manifest import AppManifest


@pytest.mark.asyncio
async def test_the_pip_build_is_held_to_the_ranges_the_gateway_declares(
    tmp_path, monkeypatch, pip_importable
):
    """The build's pip reads a constraints file of the gateway's declared ranges.

    Its lines are the gateway's own requirements and, through the installed
    distributions they reach, theirs. An extra counts only where a requirement asks
    for it, a marker that does not hold here, a line packaging cannot parse or
    compare and a distribution that is not installed constrain nothing, and the
    file is gone once the build ends.
    """
    site = tmp_path / "site"
    for name, version, requires in (
        (
            "kirocrew",
            "1.0",
            (
                "aiohttp<4,>=3.9",
                "httpx[http2]==0.28.1",
                'pytest==9.0.3; extra == "dev"',
                'truststore==0.10.4; sys_platform == "nowhere"',
                "absent>=1",
                "not a requirement (((",
                'anyio>=1; python_version ~= "x"',
            ),
        ),
        ("aiohttp", "3.12.0", ("yarl<2,>=1.17", 'Brotli; extra == "speedups"')),
        ("httpx", "0.28.1", ("anyio", 'h2<5,>=3; extra == "http2"')),
        ("yarl", "1.20.0", ()),
        ("anyio", "4.0.0", ()),
        ("h2", "4.1.0", ()),
        ("pytest", "9.0.3", ()),
        ("Brotli", "1.1.0", ()),
        ("truststore", "0.10.4", ()),
    ):
        info = site / f"{name}-{version}.dist-info"
        info.mkdir(parents=True)
        lines = [f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"]
        lines += [f"Requires-Dist: {requirement}\n" for requirement in requires]
        (info / "METADATA").write_text("".join(lines), encoding="utf-8")
    real_distributions = importlib.metadata.distributions
    monkeypatch.setattr(
        importlib.metadata, "distributions", lambda: real_distributions(path=[str(site)])
    )
    app = tmp_path / "app"
    app.mkdir()
    (app / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    spawned = _fake_sandbox(monkeypatch, [_FakeProc(returncode=0)])
    fake_spawn = registry.create_subprocess_limited
    ranges_read: list[str] = []

    async def _spawn(*argv, **kwargs):
        if "-c" in argv:
            ranges_read.append(Path(argv[argv.index("-c") + 1]).read_text(encoding="utf-8"))
        return await fake_spawn(*argv, **kwargs)

    monkeypatch.setattr(registry, "create_subprocess_limited", _spawn)
    result = await registry._run_app_build(
        app, "demo", [], manifest=AppManifest.from_dict({}), self_managed=False
    )
    assert result == {"ok": True}
    assert spawned == [[sys.executable, "-s", "-m", "pip", "install", "-c", ANY, "."]]
    assert sorted(ranges_read[0].splitlines()) == [
        "aiohttp<4,>=3.9",
        "h2<5,>=3",
        "httpx==0.28.1",
        "yarl<2,>=1.17",
    ]
    assert not os.path.exists(spawned[0][6])


def test_a_constraints_file_that_cannot_be_written_is_removed(tmp_path, monkeypatch):
    monkeypatch.setattr(registry._tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(registry, "_gateway_dependency_ranges", lambda: object())
    with pytest.raises(TypeError):
        registry._write_gateway_ranges()
    assert list(tmp_path.iterdir()) == []
