"""A ``theme.install`` card's preview passes the install route's admission gate.

The preview stages the agent's source (a local copy, an archive unpack, a
server-side clone), so it is the same third-party ingestion the install route
gates with ``capabilities.theme_install``. These tests install a real governance
ceiling and pin that a denying policy refuses the proposal before any source is
read, with the SEL record the install route writes; that a governance error
fails closed; and that a permitting policy leaves the preview as it was.
"""

from __future__ import annotations

import asyncio
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest
from governance_chokepoints_helpers import _isolate  # noqa: F401
from governance_chokepoints_helpers import _install
from theme_install_helpers import _make_theme

import kiro_crew.dashboard.handlers.themes as theme_handlers
import kiro_crew.platform.governance_profiles as gov_mod
import kiro_crew.sel as sel_mod
from kiro_crew import change_card_catalog as catalog
from kiro_crew.dashboard import change_cards_readers as readers
from kiro_crew.dashboard.change_cards import CardStore
from kiro_crew.dashboard.handlers import change_cards_propose
from kiro_crew.dashboard.state import _ChatSlot

KIND = "theme.install"
SLOT = "chat-1"
SK = f"dashboard:{SLOT}"

_DENY = {
    "version": 1,
    "boot": {"fail_closed": True},
    "capabilities": {"theme_install": {"enabled": False}},
}
_SILENT = {"version": 1, "boot": {"fail_closed": True}}

#: Every function a preview reads its source through. A refused proposal calls none.
_SOURCE_READERS = (
    "preview_theme_install",
    "_stage_theme_source",
    "_resolve_local_source",
    "_resolve_zip_source",
    "_read_zip_bytes",
    "extract_theme_zip",
    "_clone_github",
    "_copy_installed_theme",
)


class _State:
    """The slice of ``DashboardState`` a proposal reads before a card is stored."""

    def __init__(self) -> None:
        slot = _ChatSlot(SLOT)
        slot.color_theme = "custom-matrix"
        self._slots = {SLOT: slot}
        self._change_card_store = CardStore(None)

    def get_slot(self, name: str):
        return self._slots.get(name)


@pytest.fixture
def decisions(monkeypatch) -> list[dict[str, Any]]:
    """The governance decisions written to the SEL while the test runs."""
    rows: list[dict[str, Any]] = []

    class _Recorder:
        def log_governance_decision(self, **kw: Any) -> None:
            rows.append(kw)

    monkeypatch.setattr(sel_mod, "sel", lambda: _Recorder())
    return rows


@pytest.fixture
def themes_root(tmp_path: Path, monkeypatch) -> Path:
    root = tmp_path / "themes"
    root.mkdir()
    monkeypatch.setattr(theme_handlers, "_themes_dir", lambda: root)
    monkeypatch.setattr(theme_handlers, "_installed_theme_dir", lambda slug: root / slug)
    return root


def _no_source_reads(monkeypatch) -> list[str]:
    """Make every source reader record its name and fail; returns the names called."""
    called: list[str] = []

    def _trap(name: str):
        def _fail(*_a: Any, **_k: Any):
            called.append(name)
            raise AssertionError(f"{name} ran for a proposal policy refuses")

        return _fail

    for name in _SOURCE_READERS:
        monkeypatch.setattr(theme_handlers, name, _trap(name))
    return called


def _sources(tmp_path: Path) -> dict[str, dict[str, str]]:
    src = _make_theme(tmp_path / "src", name="Governed Pack")
    archive = tmp_path / "pack.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        for entry in src.rglob("*"):
            zf.write(entry, entry.relative_to(src).as_posix())
    return {
        "local": {"type": "local", "path": str(src)},
        "zip": {"type": "zip", "path": str(archive)},
        "github": {"type": "github", "url": "https://github.com/leozhad/KiroCrew"},
    }


def _build(source: dict[str, str], state: Any = None):
    return asyncio.run(
        readers.build(
            KIND,
            catalog.validate_params(KIND, {"source": source}),
            state=state,
            app=None,
            slot_key=SLOT,
        )
    )


@pytest.mark.parametrize("stype", ["local", "zip", "github"])
def test_a_denying_policy_refuses_the_card_before_any_source_is_read(
    stype, tmp_path, monkeypatch, decisions, themes_root
):
    _install(_DENY)
    called = _no_source_reads(monkeypatch)

    with pytest.raises(catalog.CardCatalogError) as exc:
        _build(_sources(tmp_path)[stype], _State())

    assert exc.value.code == "theme_install_denied"
    assert exc.value.message == (
        "theme installation disabled by policy (policy denies: capability disabled)"
    )
    assert called == []
    assert list(themes_root.iterdir()) == []
    assert [(d["scope"], d["outcome"], d["layer"]) for d in decisions] == [
        ("capabilities.theme_install", "denied", "policy")
    ]


def test_the_refusal_is_the_install_routes_own_decision_and_record(
    tmp_path, monkeypatch, decisions
):
    """One helper decides both: same SEL record, and the route's reason is kept."""
    _install(_DENY)
    _no_source_reads(monkeypatch)

    refused = theme_handlers._theme_install_admission()
    assert refused is not None and refused.status == 403
    route_error = json.loads(refused.text)["error"]
    with pytest.raises(catalog.CardCatalogError) as exc:
        _build(_sources(tmp_path)["local"])

    assert route_error in exc.value.message
    route_record, card_record = decisions
    assert card_record == route_record
    assert card_record["tool_name"] == "api_themes_install"


def test_the_agents_proposal_is_refused_and_no_card_is_stored(
    tmp_path, monkeypatch, decisions, themes_root
):
    _install(_DENY)
    called = _no_source_reads(monkeypatch)
    state = _State()

    with pytest.raises(catalog.CardCatalogError) as exc:
        asyncio.run(
            change_cards_propose.propose_in_slot(
                state,
                SLOT,
                SK,
                kind=KIND,
                params={"source": _sources(tmp_path)["github"]},
                reason="a nicer look",
            )
        )

    assert exc.value.code == "theme_install_denied"
    assert "disabled by policy" in exc.value.message
    assert called == []
    assert state._change_card_store.pending(SLOT) == []
    assert [d["outcome"] for d in decisions] == ["denied"]


def test_a_governance_error_fails_closed(tmp_path, monkeypatch, decisions):
    """An admission that cannot be evaluated refuses the card; it never previews."""
    _install(_SILENT)
    called = _no_source_reads(monkeypatch)

    def _boom(*_a: Any, **_k: Any):
        raise RuntimeError("governance backend down")

    monkeypatch.setattr(gov_mod, "governance_permits", _boom)
    with pytest.raises(catalog.CardCatalogError) as exc:
        _build(_sources(tmp_path)["local"])

    assert exc.value.code == "theme_install_denied"
    assert exc.value.message == "theme installation blocked (governance unavailable)"
    assert called == []
    assert [(d["outcome"], d["reason"]) for d in decisions] == [
        ("denied", "governance unavailable (fail-closed)")
    ]


def test_an_evaluation_error_inside_governance_denies_too(tmp_path, monkeypatch, decisions):
    """``fail_closed=True`` reaches the card: a degraded evaluation is a deny."""
    _install(_SILENT)
    called = _no_source_reads(monkeypatch)
    monkeypatch.setattr(
        gov_mod,
        "resolve_active_scope",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    with pytest.raises(catalog.CardCatalogError) as exc:
        _build(_sources(tmp_path)["zip"])

    assert exc.value.code == "theme_install_denied"
    assert exc.value.message.startswith("theme installation disabled by policy (")
    assert called == []
    assert [d["outcome"] for d in decisions][-1] == "denied"


@pytest.mark.parametrize("policy", [None, _SILENT], ids=["ungoverned", "policy_silent"])
@pytest.mark.parametrize("stype", ["local", "zip"])
def test_a_permitting_policy_previews_as_before(policy, stype, tmp_path, decisions, themes_root):
    _install(policy)

    preview, before, context = _build(_sources(tmp_path)[stype], _State())

    assert before == {}
    assert context["name"] == "Governed Pack"
    assert context["slug"] == "lcars"
    assert context["level"] == 0
    assert context["replaces"] is False
    assert context["selected_theme"] == "custom-matrix"
    assert len(context["digest"]) == 64  # flake-ok: a sha256 hex length, not a tree count
    assert preview
    # The preview installed nothing, and the admission is in the audit trail.
    assert list(themes_root.iterdir()) == []
    assert [(d["scope"], d["outcome"]) for d in decisions] == [
        ("capabilities.theme_install", "allowed")
    ]


def test_the_gate_runs_before_the_preview_on_a_permit(tmp_path, monkeypatch, themes_root):
    """Order, pinned on the allow path: admission first, then the source read."""
    _install(None)
    order: list[str] = []
    real_admission = theme_handlers._theme_install_admission
    real_preview = theme_handlers.preview_theme_install

    def _admission():
        order.append("admission")
        return real_admission()

    def _preview(source: Any):
        order.append("preview")
        return real_preview(source)

    monkeypatch.setattr(theme_handlers, "_theme_install_admission", _admission)
    monkeypatch.setattr(theme_handlers, "preview_theme_install", _preview)

    _build(_sources(tmp_path)["local"])

    assert order == ["admission", "preview"]
