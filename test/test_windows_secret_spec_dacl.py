"""On Windows, the files that carry projected MCP secrets get an owner-only DACL.

An agent spec and the global ``mcp.json`` hold the vault's secrets
(``mcpServers.*.env``, remote ``headers``, ``oauth.clientSecret``). On POSIX
both writers leave them ``0o600``; on Windows ``fchmod_safe`` does nothing, so
without an explicit lockdown each file takes its folder's inherited ACL, which
under a relocated ``KIRO_HOME`` can grant ``Authenticated Users`` read (#52288).

The DACL call is recorded rather than run, so this holds on every host; the
POSIX tests pin that the mode handling there is unchanged.
"""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import pytest

from kiro_crew import mcp_cleanup, platform_compat


@pytest.fixture
def windows_lockdown(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Report the platform as Windows and record each owner-only lockdown."""
    calls: list[str] = []

    def _record(path: object) -> None:
        calls.append(str(path))

    monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    monkeypatch.setattr(platform_compat, "restrict_to_owner", _record)
    return calls


def test_a_new_spec_is_locked_owner_only_before_it_is_published(
    tmp_path: Path, windows_lockdown: list[str]
) -> None:
    from kiro_crew.agent_parts.spec_files import _atomic_json_write_unguarded

    target = tmp_path / "kirocrew.json"
    _atomic_json_write_unguarded(target, {"mcpServers": {"s": {"env": {"TOKEN": "x"}}}})

    assert len(windows_lockdown) == 1
    # The lockdown lands on the temp file, so the published name never exists
    # under the folder's DACL.
    assert Path(windows_lockdown[0]).parent == tmp_path
    assert windows_lockdown[0].endswith(".tmp")
    assert json.loads(target.read_text(encoding="utf-8"))["mcpServers"]["s"]["env"] == {
        "TOKEN": "x"
    }


def test_a_changed_spec_rewrite_is_locked_again(
    tmp_path: Path, windows_lockdown: list[str]
) -> None:
    from kiro_crew.agent_parts.spec_files import _atomic_json_write_unguarded

    target = tmp_path / "kirocrew.json"
    _atomic_json_write_unguarded(target, {"v": 1})
    _atomic_json_write_unguarded(target, {"v": 2})

    assert len(windows_lockdown) == 2
    assert json.loads(target.read_text(encoding="utf-8")) == {"v": 2}


def test_a_failed_lockdown_refuses_the_spec_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.agent_parts.spec_files import _atomic_json_write_unguarded

    def _fail(path: object) -> None:
        raise OSError("SetNamedSecurityInfoW failed")

    monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    monkeypatch.setattr(platform_compat, "restrict_to_owner", _fail)
    target = tmp_path / "kirocrew.json"

    with pytest.raises(OSError, match="SetNamedSecurityInfoW"):
        _atomic_json_write_unguarded(target, {"secret": "x"})
    assert not target.exists()
    assert list(tmp_path.iterdir()) == []


def test_global_mcp_json_replace_is_locked_owner_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows_lockdown: list[str]
) -> None:
    target = tmp_path / "mcp.json"
    target.write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr(mcp_cleanup, "_kiro_mcp_json", lambda: target)

    mcp_cleanup._replace_mcp_json('{"mcpServers": {}}\n')

    assert len(windows_lockdown) == 1
    assert Path(windows_lockdown[0]).parent == tmp_path.resolve()
    assert target.read_text(encoding="utf-8") == '{"mcpServers": {}}\n'


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits")
def test_posix_spec_write_applies_no_dacl_and_keeps_its_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.agent_parts.spec_files import _atomic_json_write_unguarded

    calls: list[object] = []
    monkeypatch.setattr(platform_compat, "restrict_to_owner", calls.append)
    target = tmp_path / "kirocrew.json"
    target.write_text("{}")
    target.chmod(0o700)

    _atomic_json_write_unguarded(target, {"v": 1})

    assert calls == []
    assert stat.S_IMODE(target.stat().st_mode) == 0o700


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits")
def test_posix_mcp_json_replace_keeps_its_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[object] = []
    monkeypatch.setattr(platform_compat, "restrict_to_owner", calls.append)
    target = tmp_path / "mcp.json"
    target.write_text("{}\n", encoding="utf-8")
    target.chmod(0o644)
    monkeypatch.setattr(mcp_cleanup, "_kiro_mcp_json", lambda: target)

    mcp_cleanup._replace_mcp_json('{"mcpServers": {}}\n')

    assert calls == []
    assert stat.S_IMODE(target.stat().st_mode) == 0o644
