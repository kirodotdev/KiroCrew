"""Launch discovery reads the parent's account, never its destination state."""

from unittest.mock import AsyncMock, Mock

import pytest

from kiro_crew import workload_identity
from kiro_crew.memory_cloud_sync import cloud, instance
from kiro_crew.memory_cloud_sync import launch_sources as live

SOURCE = "a" * 32
OTHER = "b" * 32
BINDING = "c" * 64
pytestmark = pytest.mark.asyncio


@pytest.fixture
def account(monkeypatch):
    monkeypatch.setattr(live.service, "_shared_crew", lambda: False)
    monkeypatch.setattr(workload_identity, "active", lambda: False)
    monkeypatch.setattr(live, "_controls", lambda audit: "")
    remote = AsyncMock()
    remote.catalog.return_value = {OTHER: ("/private", 1), SOURCE: ("Parent", 2)}
    remote.registered_owner.return_value = BINDING
    monkeypatch.setattr(live, "_pinned_login", AsyncMock(return_value=("generation", remote)))
    monkeypatch.setattr(live, "_as_owner", Mock())
    monkeypatch.setattr(
        instance,
        "recorded",
        lambda *args: pytest.fail("read parent registration"),
    )
    return remote


async def test_selection_rechecks_catalog_before_resolving_portable_binding(account):
    assert await live.launch_sources() == (
        [
            {"id": SOURCE, "name": "Parent", "synced_at": 2},
            {"id": OTHER, "name": "", "synced_at": 1},
        ],
        "",
    )
    account.registered_owner.assert_not_awaited()
    assert await live.launch_source_owner(SOURCE) == BINDING
    account.registered_owner.assert_awaited_once_with(SOURCE)
    account.catalog.return_value = {}
    with pytest.raises(live.LoadRefused, match="invalid_instance"):
        await live.launch_source_owner(SOURCE)
    assert account.registered_owner.await_count == 1


async def test_malformed_id_refused_before_signin(account):
    with pytest.raises(live.LoadRefused, match="invalid_instance"):
        await live.launch_source_owner("../source")
    live._pinned_login.assert_not_awaited()


@pytest.mark.parametrize(
    "reason", [live.SHARED_CREW, live.NOT_SIGNED_IN, live.SYNC_OFF, live.SYNC_FORBIDDEN]
)
async def test_parent_controls_refuse_both_paths_before_login(monkeypatch, account, reason):
    if reason == live.SHARED_CREW:
        monkeypatch.setattr(live.service, "_shared_crew", lambda: True)
    elif reason == live.NOT_SIGNED_IN:
        monkeypatch.setattr(workload_identity, "active", lambda: True)
    else:
        monkeypatch.setattr(live, "_controls", lambda audit: reason)
    assert await live.launch_sources() == ([], reason)
    with pytest.raises(live.LoadRefused, match=reason):
        await live.launch_source_owner(SOURCE)
    live._pinned_login.assert_not_awaited()


async def test_changed_signin_returns_neither_catalog_nor_pin(account):
    def changed(action, expected):
        assert expected == "generation"
        raise live.LoadRefused(live.SIGN_IN_CHANGED)

    live._as_owner.side_effect = changed
    assert await live.launch_sources() == ([], live.SIGN_IN_CHANGED)
    with pytest.raises(live.LoadRefused, match="sign_in_changed"):
        await live.launch_source_owner(SOURCE)


async def test_registration_lookup_must_succeed(account):
    account.registered_owner.side_effect = cloud.CloudError(
        "GetMemory", cloud.KIND_ACCOUNT_UNVERIFIED
    )
    with pytest.raises(cloud.CloudError) as error:
        await live.launch_source_owner(SOURCE)
    assert error.value.kind == cloud.KIND_ACCOUNT_UNVERIFIED
