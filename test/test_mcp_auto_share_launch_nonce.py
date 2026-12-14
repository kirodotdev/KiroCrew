"""A per-launch env nonce re-stamped into an agent spec is not a changed MCP launch.

A launcher writes a fresh ``AIM_CREDS_AGENT_INJECTION`` value into every agent
spec it manages on each launch. The launch digest the MCP declaration watch
keeps per declared stdio server (``folder_use._launch_digest``) leaves that
value out (``agent_spec_format.volatile_env_keys``), so the watch reads no
changed launch and restarts no broker for it. The key itself and every other
env value still count. These tests sit beside ``test_mcp_auto_share.py`` rather
than in it because adding them there would take that file past its 1,600-line
working target (code-style.md, Splitting a file); the helpers and the autouse
fixture come from there.
"""

from __future__ import annotations

import json

import pytest
from mcp_launch_approval_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APPROVED_CMD,
    toggle_home_fixture,
)
from test_mcp_auto_share import (  # noqa: F401 -- the autouse fixture applies per module
    _agents,
    _fixed_mcp_sources,
    _run_watch,
    _StopWatch,
    _watch_orch,
)

#: Opts this module out of the conftest fixtures that approve every launch and
#: turn this pass off, as ``test_mcp_auto_share.py`` does.
ENFORCE_LAUNCH_APPROVAL = True
AUTO_SHARE = True

_NONCE_ENV = {"PROBE_URL": "${PROBE_URL}", "AIM_CREDS_AGENT_INJECTION": "fake-nonce-1"}


@pytest.mark.parametrize(
    ("after", "named"),
    [
        ({**_NONCE_ENV, "AIM_CREDS_AGENT_INJECTION": "fake-nonce-22"}, False),
        ({**_NONCE_ENV, "PROBE_URL": "${PROBE_URL_ELSEWHERE}"}, True),
        ({"PROBE_URL": "${PROBE_URL}"}, True),
        ({**_NONCE_ENV, "PROBE_MODE": "x"}, True),
    ],
    ids=[
        "the-launch-nonce-alone",
        "another-env-value-too",
        "the-nonce-key-removed",
        "another-env-key-added",
    ],
)
def test_a_new_launch_nonce_alone_is_not_a_changed_launch(toggle_home, after, named):
    """A launcher re-stamps one env value into the agent specs on every launch.

    The launch digests the watch compares read equal across that re-stamp, so no
    server is named as changed or edited. Every other env edit still names it.
    """
    from kiro_crew.mcp_gateway.auto_share import (
        changed_launch_names,
        declared_launches,
        edited_launch_names,
    )

    def _write(env: dict) -> None:
        _agents(toggle_home, a={"creds-agent": {"command": _APPROVED_CMD, "args": [], "env": env}})

    _write(_NONCE_ENV)
    before = declared_launches()
    _write(after)
    current = declared_launches()

    assert before is not None and current is not None
    expected = frozenset({"creds-agent"}) if named else frozenset()
    assert (current == before) is (not named)
    assert changed_launch_names(before, current) == expected
    assert edited_launch_names(before, current) == expected


@pytest.mark.parametrize(
    ("after", "restarts"),
    [
        ({**_NONCE_ENV, "AIM_CREDS_AGENT_INJECTION": "fake-nonce-22"}, 0),
        ({**_NONCE_ENV, "PROBE_URL": "${PROBE_URL_ELSEWHERE}"}, 1),
        ({"PROBE_URL": "${PROBE_URL}"}, 1),
    ],
    ids=["the-launch-nonce-alone", "another-env-value-too", "the-nonce-key-removed"],
)
def test_a_re_stamped_launch_nonce_in_a_spec_restarts_no_broker(
    tmp_path, toggle_home, after, restarts
):
    """The real watch over a routed server whose spec a launcher re-stamps.

    The spec's stat moves, so the watch re-reads the launches; a nonce alone
    reads as the same launch and the poll ends there, with no share pass and no
    apply. Another env edit of that server still restarts the broker. Every
    rewrite changes the file's size, so the stat gate opens whatever the clock's
    granularity.
    """
    (tmp_path / "config.json").write_text(
        json.dumps({"mcp_gateway": {"stub_overrides": {"srv": True}}})
    )

    def _write(env: dict) -> None:
        _agents(toggle_home, a={"srv": {"command": _APPROVED_CMD, "args": [], "env": env}})

    _write(_NONCE_ENV)
    applied: list[bool] = []
    orch = _watch_orch(applied)
    polls = {"n": 0}

    async def _wait(_secs):
        polls["n"] += 1
        if polls["n"] == 1:
            _write(after)
        elif polls["n"] == 3:
            raise _StopWatch

    _run_watch(orch, _wait)

    assert applied == [True] * restarts
    assert orch.refreshed == 0
