"""``relayed_by_pane`` reads the relay marker and fails toward "not relayed"."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER, relayed_by_pane


class _RaisingHeaders:
    def get(self, _name: str) -> str:
        raise RuntimeError("unreadable")


def test_a_marked_request_is_relayed() -> None:
    assert relayed_by_pane(SimpleNamespace(headers={PANE_RELAY_MARKER: "1"})) is True


def test_an_unmarked_or_empty_marker_is_not_relayed() -> None:
    assert relayed_by_pane(SimpleNamespace(headers={})) is False
    assert relayed_by_pane(SimpleNamespace(headers={PANE_RELAY_MARKER: ""})) is False


def test_a_request_without_readable_headers_is_not_relayed() -> None:
    assert relayed_by_pane(object()) is False
    assert relayed_by_pane(SimpleNamespace(headers=_RaisingHeaders())) is False


def test_a_relayed_pane_may_only_answer_one_call() -> None:
    from kiro_crew.dashboard.instance_pane_marker import refuses_standing_approval

    relayed = SimpleNamespace(headers={PANE_RELAY_MARKER: "1"})
    direct = SimpleNamespace(headers={})
    for one_call in ("approved", "rejected", "rejected_once", "approve", "reject", "reject_once"):
        assert refuses_standing_approval(relayed, one_call) is False, one_call
    for standing in (
        "trust",
        "trust_reads",
        "trust_command",
        "trust_base",
        "always_allow_tool",
        "yolo",
    ):
        assert refuses_standing_approval(relayed, standing) is True, standing
        assert refuses_standing_approval(direct, standing) is False, standing


def test_every_approval_route_a_pane_reaches_refuses_a_standing_grant() -> None:
    """The three approval routes the relay allows each ask the marker before they
    act on the answer."""
    from pathlib import Path

    src = Path(__file__).resolve().parent.parent / "src" / "kiro_crew" / "dashboard"
    for rel in (
        "chat_api/slot_approval.py",
        "handlers/crew_workers.py",
        "handlers_channel.py",
    ):
        assert "refuses_standing_approval(request" in (src / rel).read_text(encoding="utf-8"), rel


def test_a_relayed_pane_cannot_set_a_folder_field_that_decides_what_runs() -> None:
    from kiro_crew.dashboard.instance_pane_marker import refused_folder_fields

    relayed = SimpleNamespace(headers={PANE_RELAY_MARKER: "1"})
    body = {"name": "x", "project_dir": "/srv/project", "steering_dirs": [], "default_prompt": ""}
    # A create's empty value leaves the default, so only a given value is refused.
    assert refused_folder_fields(relayed, body, update=False) == ["project_dir"]
    assert refused_folder_fields(relayed, {"name": "x", "color": "blue"}, update=False) == []
    assert refused_folder_fields(SimpleNamespace(headers={}), body, update=False) == []


def test_a_relayed_pane_cannot_clear_a_folder_field_with_an_empty_value() -> None:
    from kiro_crew.dashboard.instance_pane_marker import refused_folder_fields

    relayed = SimpleNamespace(headers={PANE_RELAY_MARKER: "1"})
    # An update's null, "" or [] clears the stored setting, so presence is refused.
    assert refused_folder_fields(relayed, {"chat_expiry_hours": None}, update=True) == [
        "chat_expiry_hours"
    ]
    cleared = {"project_dir": "", "steering_dirs": [], "default_prompt": "", "name": "x"}
    assert refused_folder_fields(relayed, cleared, update=True) == [
        "default_prompt",
        "project_dir",
        "steering_dirs",
    ]
    assert refused_folder_fields(relayed, {"name": "x", "color": "blue"}, update=True) == []
    assert refused_folder_fields(SimpleNamespace(headers={}), cleared, update=True) == []


def test_a_relayed_pane_cannot_pin_a_folder_to_a_crew() -> None:
    from kiro_crew.dashboard.instance_pane_marker import refused_folder_fields

    relayed = SimpleNamespace(headers={PANE_RELAY_MARKER: "1"})
    # The relay forwards the owner's session, so the owner-only default_crew gate
    # alone would accept it: the relay refusal is what keeps a pane holder from
    # sending the owner's next folder chat to another machine.
    pinned = {"name": "x", "default_crew": "peer-1"}
    assert refused_folder_fields(relayed, pinned, update=False) == ["default_crew"]
    assert refused_folder_fields(relayed, pinned, update=True) == ["default_crew"]
    assert refused_folder_fields(relayed, {"default_crew": ""}, update=True) == ["default_crew"]
    assert refused_folder_fields(relayed, {"default_crew": ""}, update=False) == []
    assert refused_folder_fields(SimpleNamespace(headers={}), pinned, update=True) == []


@pytest.mark.asyncio
async def test_a_relayed_update_cannot_clear_a_folder_expiry(tmp_path, monkeypatch) -> None:
    from aiohttp.test_utils import TestClient, TestServer
    from chat_test_helpers import _make_folder_app, _make_state

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    relayed = {PANE_RELAY_MARKER: "1"}
    async with TestClient(TestServer(_make_folder_app(state))) as client:
        resp = await client.post("/api/chat/folders", json={"name": "w", "chat_expiry_hours": 24})
        assert resp.status == 201, await resp.text()
        fid = (await resp.json())["id"]
        resp = await client.patch(
            f"/api/chat/folders/{fid}", json={"chat_expiry_hours": None}, headers=relayed
        )
        assert resp.status == 403
        assert (await resp.json())["code"] == "relayed_pane_folder_field"
        stored = next(f for f in state._folders if f["id"] == fid)
        assert stored["chat_expiry_hours"] == 24
        resp = await client.patch(f"/api/chat/folders/{fid}", json={"name": "v"}, headers=relayed)
        assert resp.status == 200, await resp.text()


def test_both_folder_writers_ask_the_marker() -> None:
    from pathlib import Path

    src = Path(__file__).resolve().parent.parent / "src" / "kiro_crew" / "dashboard"
    text = (src / "chat_folders_routes.py").read_text(encoding="utf-8")
    assert text.count("refused_folder_fields(request, body, update=False)") == 1
    assert text.count("refused_folder_fields(request, body, update=True)") == 1
