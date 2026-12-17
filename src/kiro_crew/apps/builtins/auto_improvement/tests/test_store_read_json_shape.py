import pytest

from kiro_crew.apps.builtins.auto_improvement.backend import deps, store


@pytest.mark.parametrize("body", ["[1, 2]", '"text"', "5", "true"])
def test_non_object_config_reads_as_the_default(tmp_path, monkeypatch, body):
    cfg = tmp_path / "config.json"
    cfg.write_text(body, encoding="utf-8")
    monkeypatch.setattr(store, "config_path", lambda: cfg)
    monkeypatch.setattr(deps, "config_path", lambda: cfg)
    assert store.read_json(cfg, {}) == {}
    assert deps._configured_provider() == ""
    assert deps._configured_host() == ""


def test_read_json_without_a_dict_default_is_unchanged(tmp_path):
    p = tmp_path / "x.json"
    p.write_text("[1]", encoding="utf-8")
    assert store.read_json(p) == [1]
