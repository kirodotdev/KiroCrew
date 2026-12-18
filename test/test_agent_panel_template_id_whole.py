"""A panel template id is judged whole: a trailing newline is not part of one.

``TEMPLATE_ID_RE`` ends in ``$``, which also matches just before a final newline,
so every check of it uses ``fullmatch``.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew import agent_panel

CREW = "fleet-crew"
NEWLINE = chr(10)


def test_a_template_id_with_a_trailing_newline_is_a_bad_id_not_an_unknown_one() -> None:
    assert agent_panel.resolve_template("default")
    with pytest.raises(agent_panel.PanelError) as caught:
        agent_panel.resolve_template("default" + NEWLINE)
    assert caught.value.code == "bad_template_id"


def test_a_publish_naming_a_template_id_with_a_trailing_newline_is_refused() -> None:
    with pytest.raises(agent_panel.PanelError) as caught:
        agent_panel.publish(CREW, template="default" + NEWLINE, data={"cycle": 1}, crew=CREW)
    assert caught.value.code == "bad_template_id"
    assert agent_panel.read(CREW) is None


def test_a_stored_panel_whose_template_id_ends_in_a_newline_reads_as_none() -> None:
    agent_panel.publish(CREW, template="default", data={"cycle": 1}, crew=CREW)
    assert agent_panel.read(CREW) is not None
    path = agent_panel.panel_path(CREW)
    record = json.loads(path.read_text(encoding="utf-8"))
    record["template"] = "default" + NEWLINE
    path.write_text(json.dumps(record), encoding="utf-8")
    assert agent_panel.read(CREW) is None
