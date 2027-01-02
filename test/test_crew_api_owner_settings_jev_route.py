from __future__ import annotations

import json

from test_crew_api_owner_settings_change import (  # noqa: F401
    _change,
    _on_disk,
    _refused,
    _serve,
    audit,
    config,
)

from kiro_crew.config.loader import _invalidate_config_cache, config_path
from kiro_crew.config.loader_locations import config_local_path


def _routed_default_saved() -> None:
    doc = json.loads(config_path().read_text(encoding="utf-8"))
    doc["agent"].update({"model": "auto", "model_jev_route": True})
    config_path().write_text(json.dumps(doc), encoding="utf-8")
    _invalidate_config_cache()


def test_the_routed_entry_is_refused_and_nothing_is_written() -> None:
    answer = _serve(lambda client: _change(client, {"agent.model": "auto:jev"}))
    _refused(answer, 400, "invalid_request", "agent.model")
    assert "model_jev_route" not in _on_disk()["agent"]


def test_a_model_saved_here_drops_the_routed_default() -> None:
    _routed_default_saved()
    status, body = _serve(lambda client: _change(client, {"agent.model": "another-model"}))
    assert status == 200, body
    assert _on_disk()["agent"]["model"] == "another-model"
    assert "model_jev_route" not in _on_disk()["agent"]


def test_the_saved_model_sent_again_keeps_the_routed_default() -> None:
    _routed_default_saved()
    settings = {"agent.model": "auto", "timezone": "UTC"}
    status, body = _serve(lambda client: _change(client, settings))
    assert status == 200, body
    assert _on_disk()["agent"]["model_jev_route"] is True
    assert _on_disk()["timezone"] == "UTC"


def _local_file_sets_the_routed_default() -> None:
    config_local_path().write_text(
        json.dumps({"agent": {"model_jev_route": True}}), encoding="utf-8"
    )
    _invalidate_config_cache()


def test_a_model_change_is_refused_while_the_local_file_sets_the_routed_default() -> None:
    _routed_default_saved()
    _local_file_sets_the_routed_default()
    before = _on_disk()
    answer = _serve(lambda client: _change(client, {"agent.model": "another-model"}))
    assert answer[0] == 409, answer
    assert (answer[1]["error"]["code"], answer[1]["error"]["param"]) == (
        "config_overlay_owned",
        "agent.model_jev_route",
    )
    assert _on_disk() == before


def test_the_saved_model_sent_again_is_saved_while_the_local_file_sets_the_flag() -> None:
    _routed_default_saved()
    _local_file_sets_the_routed_default()
    settings = {"agent.model": "auto", "timezone": "UTC"}
    status, body = _serve(lambda client: _change(client, settings))
    assert status == 200, body
    assert _on_disk()["timezone"] == "UTC"
    assert _on_disk()["agent"]["model"] == "auto"
    assert _on_disk()["agent"]["model_jev_route"] is True
