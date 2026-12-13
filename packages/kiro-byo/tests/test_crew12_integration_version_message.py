"""Keep compatibility rejection messages in sync with the shipped product."""
import pytest

from kiro_byo.host import integration_manager


def test_older_crew_rejection_does_not_mention_retired_byo_version(monkeypatch, tmp_path):
    monkeypatch.setattr(integration_manager, "running_crew",
                        lambda: ("0.11.2", tmp_path, tmp_path))
    with pytest.raises(integration_manager.IntegrationError) as err:
        integration_manager.resolve_target(tmp_path)
    message = str(err.value)
    assert "0.11.2" in message
    assert "BYO integration" in message
    assert "0.3.2" not in message
