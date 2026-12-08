"""A conversation whose record already carries a name spends no naming turn.

After a gateway restart the in-process claim tracker is empty, so the first
exchange on every conversation takes the claim again. The pin read that
``maybe_auto_title`` is handed already shows the record's title, and the write
guard refuses any record that has one, so a background model turn started there
is billed and then thrown away. This counts those turns.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from kiro_crew.history import ConversationLog
from kiro_crew.messaging import auto_title

pytestmark = pytest.mark.usefixtures("ample_host_free_memory")


class _Provider:
    """The shared background session: counts every prompt it is sent."""

    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def stream(self, message, timeout=120.0):
        self.prompts.append(message)
        yield SimpleNamespace(kind=EVENT_TEXT_CHUNK, text="Deploy the gateway", request_id=None)
        yield SimpleNamespace(kind=EVENT_COMPLETE, text="", request_id=None)

    async def reject_tool(self, request_id):  # pragma: no cover - no tool asked
        pass


class _Sessions:
    def __init__(self, provider: _Provider) -> None:
        self._provider = provider

    async def get_or_create(self, key, agent=None, channel_id=None, start_priority=None):
        return self._provider, True, False

    def release(self, key):
        pass

    async def recycle_background(self):
        pass


@pytest.fixture(autouse=True)
def _isolate_claims():
    auto_title.reset()
    yield
    auto_title.reset()


async def _first_exchange_after_restart(sessions, log, key) -> str:
    """What Telegram's turn engine does once the turn's transcript row is written."""
    pin = await auto_title.pin_record(log, key)
    assert auto_title.try_claim(key) is True  # the restart: the tracker is empty
    return await auto_title.maybe_auto_title(
        sessions,
        log,
        key,
        "how do I roll back?",
        "Run the rollback job.",
        pin=pin,
        source="telegram",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("conversations", [1, 10, 50])
async def test_named_conversations_spend_no_naming_turn_after_restart(tmp_path, conversations):
    log = ConversationLog(base_dir=tmp_path / "sessions")
    keys = [f"telegram:kirocrew:direct:{n}" for n in range(conversations)]
    for n, key in enumerate(keys):
        log.append(key, "user", "hello", mid=f"u{n}")
        log.set_title(key, f"Named before the restart {n}")

    auto_title.reset()  # gateway restart: the in-memory claims are gone
    provider = _Provider()
    sessions = _Sessions(provider)
    applied = [await _first_exchange_after_restart(sessions, log, key) for key in keys]

    # Every name survives (this already holds on the pin) ...
    assert applied == [""] * conversations
    for n, key in enumerate(keys):
        assert log.get_metadata(key)["title"] == f"Named before the restart {n}"
        # ... and the claim is kept, so the next exchange does not try again.
        assert auto_title.is_titled(key)
    # ... and no background model turn was spent to learn what the pin already said.
    assert len(provider.prompts) == 0


@pytest.mark.asyncio
async def test_a_named_record_deleted_after_the_pin_releases_the_claim(tmp_path):
    """The skip settles the claim as the write guard's refusal does: a key that no
    longer names the pinned record must not keep a claim that would silence naming
    for whatever conversation takes that key next."""
    log = ConversationLog(base_dir=tmp_path / "sessions")
    key = "telegram:kirocrew:direct:8"
    log.append(key, "user", "hello", mid="u8")
    log.set_title(key, "Named before the restart")
    pin = await auto_title.pin_record(log, key)
    assert auto_title.try_claim(key) is True
    log.delete_session(key)  # deleted between the pin and the scheduled task
    provider = _Provider()

    applied = await auto_title.maybe_auto_title(
        _Sessions(provider), log, key, "u", "a", pin=pin, source="telegram"
    )

    assert applied == ""
    assert len(provider.prompts) == 0
    assert not auto_title.is_titled(key)


@pytest.mark.asyncio
async def test_an_untitled_record_is_still_named(tmp_path):
    """The other side: no title on the record means one naming turn, applied."""
    log = ConversationLog(base_dir=tmp_path / "sessions")
    key = "telegram:kirocrew:direct:7"
    log.append(key, "user", "hello", mid="u7")
    provider = _Provider()
    assert (
        await _first_exchange_after_restart(_Sessions(provider), log, key) == "Deploy the gateway"
    )
    assert len(provider.prompts) == 1
    assert log.get_metadata(key)["title"] == "Deploy the gateway"
