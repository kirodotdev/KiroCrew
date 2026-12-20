"""A host the pinned manifest publishes no build for is unsupported on every surface.

Windows on ARM (``win32-arm64``) has an OS and an architecture the installer knows,
but the release's pin publishes no build for it (``kas_pin.KAS_PIN_*``). One check,
``acp.kas_bundle.require_pinned_build`` inside ``require_loadable_host``, answers
for the backend probe (``backend_install._engine_installable_here``), the bundle
status (``GET /api/kas-bundle`` ``host_unsupported``) and ``kirocrew doctor``, so
none of them offers or recommends an install the download would refuse.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from kiro_crew.acp import kas_bundle as acp_kas_bundle
from kiro_crew.agent_sdk import backend_install, kas_bundle
from kiro_crew.dashboard.handlers import kas_bundle as handler


@pytest.fixture(name="windows_arm")
def windows_arm_fixture(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(acp_kas_bundle.platform, "system", lambda: "Windows")
    monkeypatch.setattr(acp_kas_bundle.platform, "machine", lambda: "ARM64")
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **k: None)


def test_the_one_check_refuses_windows_on_arm(windows_arm) -> None:
    with pytest.raises(acp_kas_bundle.KasHostUnsupported, match="win32-arm64"):
        kas_bundle.require_loadable_host()


@pytest.mark.parametrize(
    ("system", "machine"),
    [("Linux", "x86_64"), ("Linux", "aarch64"), ("Darwin", "arm64"), ("Windows", "AMD64")],
)
def test_every_published_build_passes(system, machine) -> None:
    acp_kas_bundle.require_pinned_build(system, machine)


def test_a_version_override_is_not_judged_by_the_pin(monkeypatch) -> None:
    monkeypatch.setattr(acp_kas_bundle, "pinned_version", lambda: "9.9.9")
    acp_kas_bundle.require_pinned_build("Windows", "ARM64")


def test_the_backend_probe_says_not_installable(windows_arm) -> None:
    assert backend_install._engine_installable_here() is False


class _FakeRequest:
    def __init__(self) -> None:
        self.app = {"state": SimpleNamespace()}
        self.path = "/api/kas-bundle"
        self._items = {"app": "", "user": "local-app"}

    def __getitem__(self, key):
        return self._items[key]

    def __contains__(self, key):
        return key in self._items

    def get(self, key, default=""):
        return self._items.get(key, default)


@pytest.mark.asyncio
async def test_the_bundle_status_says_why_before_any_install(windows_arm, monkeypatch) -> None:
    agent = SimpleNamespace(kas_bundle=False, kas_bundle_url="https://h.test", acp_backend="kas")
    monkeypatch.setattr(
        "kiro_crew.config.loader.KiroCrewConfig.load",
        classmethod(lambda cls: SimpleNamespace(agent=agent)),
    )
    monkeypatch.setattr(handler, "sel", lambda: SimpleNamespace(log_api_access=lambda **k: None))
    body = json.loads((await handler.api_kas_bundle_status(_FakeRequest())).body)
    assert "win32-arm64" in body["host_unsupported"]
    assert "pick another agent harness" in body["host_unsupported"]


def test_doctor_names_the_cause_and_recommends_no_install(windows_arm, capsys) -> None:
    from kiro_crew.cli_doctor_parts import kas_relay

    issues: list[str] = []
    kas_relay._report_kas_bundle(issues)
    out = capsys.readouterr().out
    assert "win32-arm64" in out
    assert "kirocrew kas install" not in out
    assert any("cannot run on this host" in issue for issue in issues)
