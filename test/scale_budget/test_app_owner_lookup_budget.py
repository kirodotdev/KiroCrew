"""App-owner lookup budget: shipped manifest reads per ``owning_app_for_agent``.

Every session start, and every sub-agent target of one, asks which installed app
owns an agent. The lookup visits each installed app and asks, for each, whether a
shipped builtin has its name. Answering that takes a scan of the shipped builtins,
one ``app.json`` read each, so a lookup that scans per installed app costs
installed apps x builtins reads, on every start.

These tests install ``apps`` apps beside two shipped builtins, ask for the owner of
an agent no app declares (so every installed app is visited), and count the reads
of the shipped ``app.json`` files. The total is pinned at one read per builtin, at
a small and at a larger number of installed apps.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from pin_table_helpers import pin_nothing

from kiro_crew.apps import execution, manager_lookup

from .conftest import harness_fail

pytestmark = pytest.mark.scale_budget

BUILTINS = ("alpha", "beta")
#: Lookups counted, each over every installed app.
LOOKUPS = 10


@pytest.fixture
def installed(tmp_path, monkeypatch, spy, request):
    """``request.param`` installed apps beside two shipped builtins they do not shadow.

    Returns the count of shipped ``app.json`` reads since the apps were installed.
    """
    import kiro_crew.platform as platform_mod
    from kiro_crew.apps.manager import InstalledApp, _write_installed

    core = tmp_path / "core-builtins"
    core.mkdir()
    source = tmp_path / "edition-builtins"
    for name in BUILTINS:
        root = source / name
        root.mkdir(parents=True)
        (root / "app.json").write_text(json.dumps({"name": name}), encoding="utf-8")
    context = SimpleNamespace(apps_loader=SimpleNamespace(manifest_sources=lambda: [source]))
    monkeypatch.setattr(execution, "_BUILTINS_DIR", core)
    pin_nothing(monkeypatch, tmp_path / "pins")
    monkeypatch.setattr(platform_mod, "current_context", lambda: context)
    # Restored after the test, so no scan of these temporary sources outlives it.
    monkeypatch.setattr(execution, "_shipped_cache", None, raising=False)

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    for i in range(request.param):
        name = f"app-{i:02d}"
        _write_installed(name, InstalledApp(name=name, version="1.0.0"))

    shipped = {str((source / name / "app.json").resolve()) for name in BUILTINS}
    seen = {"reads": 0}
    real_read = Path.read_text

    def counting(self, *args, **kwargs):
        if str(self) in shipped:
            seen["reads"] += 1
        return real_read(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counting)
    spy.wrap(manager_lookup, "shipped_builtin_app_root", "root_asks")
    return SimpleNamespace(apps=request.param, seen=seen)


@pytest.mark.parametrize("installed", [2, 12], indirect=True, ids=["2-apps", "12-apps"])
def test_owner_lookups_read_each_shipped_manifest_once(installed, spy) -> None:
    for _ in range(LOOKUPS):
        assert manager_lookup.owning_app_for_agent("an-agent-no-app-declares") is None

    if spy.counts["root_asks"] != LOOKUPS * installed.apps:
        harness_fail(
            f"{LOOKUPS} lookups over {installed.apps} installed apps asked for a shipped "
            f"root {spy.counts['root_asks']} times: the lookup no longer visits every app"
        )
    assert installed.seen["reads"] == len(BUILTINS), (
        f"{LOOKUPS} lookups over {installed.apps} installed apps read the "
        f"{len(BUILTINS)} shipped manifests {installed.seen['reads']} times"
    )


@pytest.mark.parametrize("installed", [12], indirect=True, ids=["12-apps"])
def test_a_warm_lookup_reads_no_shipped_manifest(installed) -> None:
    manager_lookup.owning_app_for_agent("an-agent-no-app-declares")
    installed.seen["reads"] = 0

    manager_lookup.owning_app_for_agent("another-agent-no-app-declares")

    assert installed.seen["reads"] == 0, (
        f"a second lookup over {installed.apps} installed apps read "
        f"{installed.seen['reads']} shipped manifests"
    )
