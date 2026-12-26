"""``node_vm_child.require_node``: a machine without Node skips by name, CI does not."""

from __future__ import annotations

from pathlib import Path

import pytest
from node_vm_child import require_node


@pytest.fixture
def no_node(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))


def test_a_machine_without_node_skips_by_name(no_node, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CI", raising=False)
    with pytest.raises(pytest.skip.Exception, match="node is not on PATH"):
        require_node()


def test_ci_without_node_fails(no_node, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI", "true")
    with pytest.raises(pytest.fail.Exception, match="node is not on PATH"):
        require_node()


def test_node_on_path_is_returned(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("node_vm_child.shutil.which", {"node": "/opt/node/bin/node"}.get)
    assert require_node() == "/opt/node/bin/node"
