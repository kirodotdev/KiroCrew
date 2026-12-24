"""The refusal of ``kirocrew kas remove`` for an engine version chats still run.

Pins acp-client.md: with the runtime fabric on it counts the sessions that share a running
engine of the version; with it off it keeps main's words.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew.acp import kas_bundle, kas_engine_in_use_fabric


@pytest.mark.parametrize("on", [True, False])
def test_rf_row_63_a_version_in_use_says_who_uses_it(monkeypatch, tmp_path, on) -> None:
    if on:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    else:
        monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    home = tmp_path / "1.2.3"
    home.mkdir(parents=True)
    monkeypatch.setattr(
        kas_bundle, "_move_aside", lambda _home: (_ for _ in ()).throw(OSError(13, "in use"))
    )
    monkeypatch.setattr(kas_engine_in_use_fabric, "sessions_on", lambda _home: 7)
    with pytest.raises(kas_bundle.KasBundleError) as refused:
        kas_bundle.remove_version("1.2.3", root=tmp_path)
    if on:
        assert "7 open chat(s) or background session(s) share a running engine" in str(
            refused.value
        )
        assert "stop that session" not in str(refused.value)
    else:
        assert str(refused.value).endswith(
            "if a KAS session is running it, stop that session and retry"
        )


def test_rf_row_63_the_count_is_the_tenants_of_engines_under_that_folder(
    monkeypatch, tmp_path
) -> None:
    home = tmp_path / "engines" / "kas" / "1.2.3"
    home.mkdir(parents=True)
    images = {11: home / "node" / "node.exe", 12: tmp_path / "elsewhere" / "node.exe"}
    module = kas_engine_in_use_fabric
    monkeypatch.setattr(module, "tracked_session_roots", lambda: dict.fromkeys((11, 12, 13)))
    monkeypatch.setattr(module.platform_compat, "get_process_start_id", lambda pid: f"s{pid}")
    monkeypatch.setattr(
        module.platform_compat,
        "windows_process_image_path",
        lambda pid, _start: str(images[pid]) if pid in images else None,
    )
    monkeypatch.setattr(
        module, "read_session_pid_mapping", lambda _pid: SimpleNamespace(tenant_count=6)
    )
    assert module.sessions_on(home) == 6
    monkeypatch.setattr(
        module, "read_session_pid_mapping", lambda _pid: SimpleNamespace(tenant_count=0)
    )
    assert module.sessions_on(home) == 0, "an engine with no session yet has no count to name"
    monkeypatch.setattr(module, "tracked_session_roots", lambda: None)
    assert module.sessions_on(home) == 0, "an unreadable record counts nothing"
    monkeypatch.setattr(module, "sessions_on", lambda _home: 0)
    # Nothing known to run it: the folder may be held by something else, or be read-only.
    assert module.in_use_hint(home).startswith("if chats share a running engine")
