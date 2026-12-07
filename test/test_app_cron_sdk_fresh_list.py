"""``ctx.cron``'s fresh list of an app's own jobs and the unreadable-store probe (seam level 27).

A former built-in that arms its jobs from a shift schedule read the cron service by
private name: the locked fresh read (``list_jobs_async``), then the unreadable-store
latch (``raise_if_store_unreadable``), because an unreadable ``crons.json`` loads as an
empty list and would read as "nothing to change". What is pinned: the fresh read is
the service's own, passes ``include_disabled`` through with the service's default, and
is held to the app's own jobs; a non-bool is refused before the service is touched;
the probe is the service's own latch and raises its own class; and the backend SDK
names that same class for an app's ``except``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps.cron_sdk import CronSDK
from kiro_crew.cron import CronService
from kiro_crew.cron import CronStoreUnreadable as FacadeCronStoreUnreadable
from kiro_crew.cron_service.store import _CRONS_FILE, CronStoreUnreadable
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

APP = "rotation-probe"

#: Valid-looking JSON that is not valid UTF-8: the load fails and the latch is set,
#: while a real record stays on disk.
_UNREADABLE = b'{"version": 2, "jobs": [{"id": "j-keep", "name": "keep"}], "n": "\xff\xfe"}'


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, timeout=FALLBACK_TIMEOUT_SECS))


class _Service:
    """Records each fresh read; answers jobs of this app, another app and a person."""

    def __init__(self) -> None:
        self.reads: list[tuple[Any, ...]] = []
        self.probes = 0
        self.jobs = [
            SimpleNamespace(id="a1", created_by=f"app:{APP}", enabled=True),
            SimpleNamespace(id="a2", created_by=f"app:{APP}", enabled=False),
            SimpleNamespace(id="o1", created_by="app:other-app", enabled=True),
            SimpleNamespace(id="p1", created_by="", enabled=True),
            SimpleNamespace(id="x1", created_by=f"app:{APP}-tools", enabled=True),
        ]

    async def list_jobs_async(self, *args: Any, **kwargs: Any) -> list[Any]:
        self.reads.append((args, kwargs))
        include_disabled = args[0] if args else kwargs.get("include_disabled", False)
        return [j for j in self.jobs if include_disabled or j.enabled]

    def raise_if_store_unreadable(self) -> None:
        self.probes += 1


def test_the_fresh_read_is_the_services_held_to_the_apps_own_jobs() -> None:
    service = _Service()
    sdk_ = CronSDK(APP, service)

    assert [j.id for j in _run(sdk_.list_jobs_async(True))] == ["a1", "a2"]
    assert [j.id for j in _run(sdk_.list_jobs_async())] == ["a1"]
    # The flag reaches the service as given, with the service's own default.
    assert service.reads == [((True,), {}), ((False,), {})]


@pytest.mark.parametrize("flag", [1, 0, "yes", None])
def test_a_non_bool_flag_is_refused_before_the_service_is_read(flag: Any) -> None:
    service = _Service()
    with pytest.raises(ValueError):
        _run(CronSDK(APP, service).list_jobs_async(flag))
    assert service.reads == []


def test_the_probe_is_the_services_own_latch() -> None:
    service = _Service()
    assert CronSDK(APP, service).raise_if_store_unreadable() is None
    assert service.probes == 1


def test_the_backend_sdk_names_the_services_own_class() -> None:
    assert FacadeCronStoreUnreadable is CronStoreUnreadable
    assert sdk.CronStoreUnreadable is CronStoreUnreadable
    assert issubclass(CronStoreUnreadable, ValueError)
    assert sdk._LAZY_EXPORTS["CronStoreUnreadable"] == "errors"
    assert sdk._EXPORT_LEVELS["CronStoreUnreadable"] == 27 <= sdk.SDK_LEVEL


def test_control_a_readable_store_lists_and_probes_clean(tmp_path: Path) -> None:
    sdk_ = CronSDK(APP, CronService(base_dir=tmp_path))
    assert _run(sdk_.list_jobs_async(True)) == []
    assert sdk_.raise_if_store_unreadable() is None


def test_an_unreadable_store_lists_empty_and_the_probe_refuses(tmp_path: Path) -> None:
    (tmp_path / _CRONS_FILE).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / _CRONS_FILE).write_bytes(_UNREADABLE)
    sdk_ = CronSDK(APP, CronService(base_dir=tmp_path))

    # The empty list alone cannot tell a corrupt store from an empty one...
    assert _run(sdk_.list_jobs_async(True)) == []
    # ...so the probe after it says which, with the service's own wording.
    with pytest.raises(sdk.CronStoreUnreadable, match="Move the unreadable file aside"):
        sdk_.raise_if_store_unreadable()
    # Nothing was written over the record still on disk.
    assert (tmp_path / _CRONS_FILE).read_bytes() == _UNREADABLE
