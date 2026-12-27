"""What an app's launch is admitted on: its own install's hosts, a readable profile registry.

A later install under an app's name does not get the hosts an earlier one launched.

A launch record names the install that launched it (``LaunchJob.app_install``), so a new
install under the same name can neither see, count, remove nor run pods on that host. The
host still goes at its lifetime.
"""

from __future__ import annotations

import time

import pytest
from test_app_hosts_sdk import (  # noqa: F401 - fixtures
    _home,
    _launch,
    _refused,
    _run,
    _sdk,
    deletes,
    engine,
    granted,
    limits,
    rows,
    state,
)

from kiro_crew.apps import hosts_attach
from kiro_crew.apps import hosts_sdk as hosts


@pytest.mark.parametrize("now", ["install-b", ""])
def test_a_later_install_under_the_name_does_not_get_a_launched_host(
    granted, rows, limits, state, deletes, monkeypatch, now: str  # noqa: F811
) -> None:
    installed = {"id": "install-a"}
    monkeypatch.setattr(hosts_attach, "current_install", lambda _app: installed["id"])
    host = _run(_launch(state))
    assert state.cloud_launch_store.get(host["job_id"]).app_install == "install-a"
    assert [h["job_id"] for h in _run(_sdk(state).list())] == [host["job_id"]]

    installed["id"] = now  # uninstalled and installed anew, or the install cannot be read
    assert _run(_sdk(state).list()) == []
    assert _refused(_sdk(state).status(host["job_id"])) == hosts.UNKNOWN_HOST
    assert _refused(_sdk(state).remove(host["job_id"])) == hosts.UNKNOWN_HOST
    assert _run(_sdk(state).limits())["live"] == 0
    assert deletes == []


def test_a_launch_is_refused_while_the_install_identity_cannot_be_read(
    granted, rows, limits, state, monkeypatch  # noqa: F811
) -> None:
    """Counted by no identity, the app's hosts would not count against its limit, and the
    new one would belong to any later install under the name."""
    installed = {"id": "install-a"}
    monkeypatch.setattr(hosts_attach, "current_install", lambda _app: installed["id"])
    _run(_launch(state))
    before = len(state.cloud_launch_store.list())

    installed["id"] = ""
    assert _refused(_launch(state)) == hosts_attach.INSTALL_UNREADABLE
    assert len(state.cloud_launch_store.list()) == before


def test_the_earlier_installs_host_still_goes_at_its_lifetime(
    granted, rows, limits, state, deletes, monkeypatch  # noqa: F811
) -> None:
    installed = {"id": "install-a"}
    monkeypatch.setattr(hosts_attach, "current_install", lambda _app: installed["id"])
    host = _run(_launch(state))
    installed["id"] = "install-b"
    job = state.cloud_launch_store.get(host["job_id"])
    job.expires_at = time.time() - 1
    state.cloud_launch_store.save(job)
    _run(hosts.expire_hosts(state))
    assert [d[0] for d in deletes] == [job.tag]


def test_a_launch_is_refused_while_the_profile_registry_cannot_be_read(
    granted, rows, limits, state, monkeypatch, tmp_path  # noqa: F811
) -> None:
    from kiro_crew.deploy import profiles

    primary = tmp_path / "profiles.json"
    primary.write_text("{not json", encoding="utf-8")
    legacy = tmp_path / "legacy.json"
    legacy.write_text(
        '{"version": 2, "default": "dev", "profiles": [{"name": "dev", "region": "us-west-2"}]}',
        encoding="utf-8",
    )
    monkeypatch.setattr(profiles, "_registry_path", lambda: primary)
    monkeypatch.setattr(profiles, "_legacy_registry_path", lambda: legacy)
    assert _refused(_launch(state)) == hosts.UNKNOWN_PROFILE
    assert state.cloud_launch_store.list() == []
