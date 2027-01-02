"""``dashboard.crewmate_threads`` went from off to on; a stored false is only reported."""

from __future__ import annotations

import json

from kiro_crew.config import superseded_defaults as SD
from kiro_crew.config.loader import KiroCrewConfig


def test_stored_reply_threads_false_is_reported_but_never_flipped(tmp_path, monkeypatch, capsys):
    """Older saves wrote the false unasked, and it is also the switch's off: only name it."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"dashboard": {"crewmate_threads": False}}), encoding="utf-8")

    drift = SD.superseded_default_drift(json.loads(path.read_text(encoding="utf-8")))
    assert [(row.dotted_key, row.auto_adopt) for row in drift] == [
        ("dashboard.crewmate_threads", False)
    ]
    assert KiroCrewConfig.load().dashboard.crewmate_threads is False

    issues: list[str] = []
    SD.render_doctor_section(issues)
    out = " ".join(capsys.readouterr().out.split())
    assert "dashboard.crewmate_threads" in out and "#64103" in out
    assert "Settings > Chat > Transcript" in out
    assert issues == []
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["dashboard"]["crewmate_threads"] is False
