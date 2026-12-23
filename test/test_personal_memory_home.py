"""Personal cloud operations need positive evidence, not just inactive preview routes."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew.memory_cloud_sync import cloud, launch_sources, restore, service
from kiro_crew.shared_crew import preview


@pytest.fixture
def switch(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.delenv(preview.PREVIEW_ENV, raising=False)
    preview.reset_for_tests()
    yield tmp_path / "shared_crew_preview.json"
    preview.reset_for_tests()


@pytest.mark.parametrize("body", [None, b"{}\n", b'{"enabled" : false}'])
def test_known_personal_defaults(switch, body):
    (switch.parent / ".vault").mkdir(exist_ok=True)
    if body is not None:
        switch.write_bytes(body)
    assert not preview.preview_enabled()
    assert not service._shared_crew()


def test_sandbox_precreator_publishes_a_recognized_default(switch):
    from kiro_crew.sandbox_precreate import _CREW_PRECREATE_READONLY_FILE_LEAVES
    from kiro_crew.sandbox_seals import _publish_empty_ceiling

    assert switch.name in _CREW_PRECREATE_READONLY_FILE_LEAVES
    assert _publish_empty_ceiling(str(switch), str(switch.parent))
    assert not service._shared_crew()


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b" ",
        b"{",
        b'{"enabled":fals',
        b"\xff",
        b"null",
        b"false",
        b"[]",
        b'{"unexpected":false}',
        b'{"enabled":false,"extra":1}',
        b'{"enabled":0}',
        b'{"enabled":"false"}',
        b'{"enabled":true,"enabled":false}',
    ],
)
def test_damaged_or_ambiguous_is_neither_shared_preview_nor_personal(switch, body):
    switch.write_bytes(body)
    assert not preview.preview_enabled()
    assert service._shared_crew()
    preview.write_stored(False)
    assert service._shared_crew(), "repair does not change an ambiguous boot snapshot"
    preview.reset_for_tests()
    assert not service._shared_crew()


@pytest.mark.parametrize("new", [b"{", b'{"enabled":true}'])
def test_personal_operation_rechecks_even_after_a_personal_boot(switch, new):
    assert not service._shared_crew()
    switch.write_bytes(new)
    assert not preview.preview_enabled(), "existing route gate keeps the boot answer"
    assert service._shared_crew()


def test_active_preview_blocks_after_pending_off(switch):
    preview.write_stored(True)
    assert preview.preview_enabled()
    preview.write_stored(False)
    assert service._shared_crew()


@pytest.mark.parametrize("transport", ["shared-crew-ssm", "shared-crew-tailscale"])
def test_retained_access_state_is_not_personal_after_switch_off(switch, transport):
    preview.write_stored(False)
    store = switch.parent / ".vault" / transport
    store.mkdir(parents=True)
    (store / "invites.json").write_bytes(b"{")
    assert not preview.preview_enabled()
    assert service._shared_crew()


@pytest.mark.skipif(os.name != "posix", reason="POSIX aliases and FIFOs")
@pytest.mark.parametrize("kind", ["dangling", "link", "hardlink", "directory", "fifo"])
def test_noncanonical_switch_is_not_personal(switch, kind):
    other = switch.with_name("other")
    if kind in {"link", "hardlink"}:
        other.write_bytes(b'{"enabled":false}')
    if kind in {"link", "dangling"}:
        switch.symlink_to(other)
    elif kind == "hardlink":
        os.link(other, switch)
    elif kind == "fifo":
        os.mkfifo(switch)
    else:
        switch.mkdir()
    assert service._shared_crew()


@pytest.mark.parametrize("mode", ["explicit", "env", "unreadable", "torn"])
def test_no_credentials_or_transfer_at_personal_entry_points(switch, monkeypatch, mode):
    # With a retry status on disk the gateway still checks sharing before it reads
    # the sign-in. Fail at the credential boundary, not at a fake transport.
    service._write_status({"stopped": cloud.KIND_SIGN_IN, "next_round_at": 1e20})
    preview.write_stored(mode == "explicit")
    if mode == "env":
        monkeypatch.setenv(preview.PREVIEW_ENV, "1")
    elif mode == "unreadable":
        original = os.open

        def refuse_record(name, *args, **kwargs):
            if Path(name) == switch:
                raise PermissionError("test read denied")
            return original(name, *args, **kwargs)

        monkeypatch.setattr(os, "open", refuse_record)
    elif mode == "torn":
        switch.write_bytes(b"")

    def unexpected(*args, **kwargs):
        pytest.fail("shared/unknown home consulted credentials or entered a transfer")

    monkeypatch.setattr(service, "_sign_in", unexpected)
    monkeypatch.setattr(service, "_sync", unexpected)
    monkeypatch.setattr(restore.RestoreRemote, "from_login", unexpected)
    monkeypatch.setattr(launch_sources, "_pinned_login", unexpected)
    assert not asyncio.run(service.gateway_visit(SimpleNamespace()))
    assert asyncio.run(service.run_round()) == {"stopped": "shared_crew"}
    assert service.read_status()["stopped"] == cloud.KIND_SIGN_IN
    with pytest.raises(cloud.CloudError, match="forbidden"):
        restore.list_instances()
    if os.name == "posix":
        assert asyncio.run(launch_sources.launch_sources()) == ([], launch_sources.SHARED_CREW)
        with pytest.raises(launch_sources.LoadRefused) as refused:
            asyncio.run(launch_sources.launch_source_owner("a" * 32))
        assert refused.value.code == launch_sources.SHARED_CREW
