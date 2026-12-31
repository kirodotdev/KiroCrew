"""A codex-acp outside the range Crew tested it on gets one warning row; it still runs.

The tested range is 2.6.0 to 2.x: the Real Adapter Contract lane pins codex-acp 2.15.0
in ``test/real_adapters/package.json``, and every live codex capture reports it. 2.6.0
is the first release whose ``stripShellPrefix`` spells an approval's command as 2.15.0
does; 2.0.0 to 2.5.0 drop the first and last apostrophe of the whole wrapped line.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew.acp.client_turn_control import (
    CODEX_ACP_TESTED_RANGE,
    CODEX_ACP_TESTED_VERSION,
    untested_version_issue,
)
from kiro_crew.agent_sdk import backends as sdk_backends
from kiro_crew.dashboard import chat_runner
from kiro_crew.providers.acp import AcpProvider

CODEX = sdk_backends.ACP_BACKEND_CODEX
PACKAGE = sdk_backends.ACP_BACKEND_NODE_ADAPTER_PACKAGES[CODEX]
REPO = Path(__file__).resolve().parent
LANE_PACKAGE_JSON = REPO / "real_adapters" / "package.json"
LIVE_CAPTURE = REPO / "fixtures" / "acp_frames" / "codex" / "session-live.jsonl"


@pytest.mark.parametrize(
    "version", ["1.11.0", "1.99.9", "2.0.0", "2.5.0", "2.5.9", "3.0.0", "3.1.2", "0.0.0"]
)
def test_outside_the_tested_range_warns_with_version_range_and_fix(version):
    issue = untested_version_issue(CODEX, version)
    assert f"codex {version} is outside the tested range 2.6.0 to 2.x" in issue
    assert f"npm i -g {PACKAGE}@2" in issue
    assert "start a new chat" in issue


def test_the_notice_names_the_copy_to_update_when_the_global_one_does_not_run():
    """The resolver can pick CODEX_ACP_BIN or a project's own install over the global
    copy the command updates, so the notice names that copy too."""
    issue = untested_version_issue(CODEX, "2.5.0")
    assert issue.endswith(
        "If CODEX_ACP_BIN or a project's own install supplies the adapter, update that copy."
    )
    assert "CODEX_ACP_BIN" not in untested_version_issue(sdk_backends.ACP_BACKEND_GOOSE, "1.0.0")


@pytest.mark.parametrize(
    "version",
    [
        *(
            pytest.param(v, id=f"the_tested_major_is_silent-{v}")
            for v in ["2.6.0", "2.15.0", "2.99.0", "2.6.0+build.1"]
        ),
        *(
            pytest.param(v, id=f"an_unreadable_version_is_silent_and_does_not_raise-{v}")
            for v in ["", "unknown", "2.3", "v2.3.0", None]
        ),
    ],
)
def test_a_tested_or_unreadable_version_is_silent_and_does_not_raise(version):
    assert untested_version_issue(CODEX, version) == ""


def test_the_tested_release_is_the_lane_pin_and_the_live_capture():
    pins = json.loads(LANE_PACKAGE_JSON.read_text(encoding="utf-8"))["dependencies"]
    assert pins[PACKAGE] == CODEX_ACP_TESTED_VERSION
    versions = {
        info["version"]
        for line in LIVE_CAPTURE.read_text(encoding="utf-8").splitlines()
        if line.strip()
        for info in [(json.loads(line).get("result") or {}).get("agentInfo")]
        if isinstance(info, dict) and info.get("version")
    }
    assert versions == {CODEX_ACP_TESTED_VERSION}
    low, high = CODEX_ACP_TESTED_RANGE
    tested = tuple(int(part) for part in CODEX_ACP_TESTED_VERSION.split("."))
    assert low <= tested < high
    assert low == (tested[0], 6, 0)
    assert high == (tested[0] + 1, 0, 0)


def test_the_provider_reads_the_session_handshake():
    inner = SimpleNamespace(backend=CODEX, agent_version="3.0.0")
    notice = AcpProvider.tested_version_notice.fget(
        SimpleNamespace(_client=inner, agent_version="3.0.0")
    )
    assert "3.0.0" in notice and "2.6.0 to 2.x" in notice


def test_a_new_session_outside_the_range_gets_one_notice_row(monkeypatch):
    rows = []
    monkeypatch.setattr(chat_runner, "append_and_surface", lambda *args, **kw: rows.append(args))
    notice = untested_version_issue(CODEX, "1.11.0")
    chat_runner._notice_steer_upgrade(
        object(), object(), SimpleNamespace(tested_version_notice=notice)
    )
    assert len(rows) == 1
    assert rows[0][2] == "notice"
    assert "1.11.0" in rows[0][3] and "2.6.0 to 2.x" in rows[0][3]
