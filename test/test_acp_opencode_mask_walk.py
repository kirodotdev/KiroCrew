"""OpenCode's version and read-back checks pass when the mask's labelling outlasts them.

Behind the Windows harness mask a child starts only after the mask's launcher has
labelled every hidden path, which takes longer than either limit on a large data
home. Each check's own limit counts from the child's start.
"""

from __future__ import annotations

import json

import mask_launcher_stand_in
import pytest

from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.harness import opencode as opencode_mod
from kiro_crew.acp.harness import process_adapter_for
from kiro_crew.acp_backends import ACP_BACKEND_OPENCODE

_CHILD_LIMIT_S = 2.0
_LABELLING_S = 4.0


@pytest.fixture
def masked_argv(monkeypatch, tmp_path):
    return mask_launcher_stand_in.install_double(monkeypatch, tmp_path)[0]


def _client(tmp_path) -> AcpClient:
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_OPENCODE)
    client._process_adapter = process_adapter_for(ACP_BACKEND_OPENCODE)
    return client


def test_the_version_check_passes_when_labelling_outlasts_its_limit(
    monkeypatch, tmp_path, masked_argv
) -> None:
    monkeypatch.setattr(
        opencode_mod, "_OPENCODE_VERSION_TIMEOUT_S", _CHILD_LIMIT_S
    )  # flake-ok: the limit under test, shorter than the stand-in's labelling
    argv = masked_argv("version", output="1.19.6", labelling=_LABELLING_S)
    assert opencode_mod._opencode_reported_major(_client(tmp_path), argv) == 1


def test_the_read_back_passes_when_labelling_outlasts_its_limit(
    monkeypatch, tmp_path, masked_argv
) -> None:
    monkeypatch.setattr(
        opencode_mod, "_OPENCODE_READBACK_TIMEOUT_S", _CHILD_LIMIT_S
    )  # flake-ok: the limit under test, shorter than the stand-in's labelling
    argv = masked_argv("readback", output=json.dumps({"permission": "ask"}), labelling=_LABELLING_S)
    assert opencode_mod._verify_opencode_routing(
        _client(tmp_path), ACP_BACKEND_OPENCODE, argv, "{}"
    ) == ("", "")
