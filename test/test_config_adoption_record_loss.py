"""A stale whole-document save must not forget adopted apps, or their trust with them."""

from __future__ import annotations

import json

import pytest

from kiro_crew.config.loader import (
    ConfigWriteRefused,
    KiroCrewConfig,
    config_path,
    update_config_locked,
    write_config_atomically,
)

_REPO = "https://github.com/example/x"
_MARKER = {
    "state": "adopted",
    "commit": "a" * 40,
    "repository": _REPO,
    "addedName": True,
    "setRepository": True,
    "removedLocal": False,
}
_GRANTED = {
    "apps_trusted": ["x"],
    "apps_trusted_repositories": {"x": _REPO},
    "apps_builtin_adoption": {"x": _MARKER},
}


def _agent() -> dict:
    return json.loads(config_path().read_text(encoding="utf-8"))["agent"]


def test_a_copy_loaded_before_adoption_cannot_wipe_it() -> None:
    write_config_atomically(config_path(), {"agent": {}})
    stale = KiroCrewConfig.load()
    write_config_atomically(config_path(), {"agent": _GRANTED})

    with pytest.raises(ConfigWriteRefused, match=r"record of 1 app\(s\)"):
        stale.save()

    assert _agent() == _GRANTED


def test_revoke_keeps_the_record_and_owner_writes_may_drop_it() -> None:
    write_config_atomically(config_path(), {"agent": _GRANTED})

    update_config_locked(
        config_path(), mutate=lambda doc: doc["agent"].update(apps_trusted=[]) or doc
    )
    assert _agent()["apps_trusted"] == []

    write_config_atomically(config_path(), {"agent": {}}, allow_bot_loss=True)
    assert _agent() == {}
