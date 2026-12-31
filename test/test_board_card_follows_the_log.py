"""The dashboard board card follows the work log between publishes, as the drawer does.

The board's numbers come from the ``work`` fold, but the card store's stamp is the panel's
``published_at``, which a work entry does not move. Refusing every drawer-read card at an
equal stamp froze the card at the counts of the last publish. These tests drive the two real
calls the publish and read routes make, over a real crew log and card store, counting items.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from crew_log_drain import assert_drained
from crew_log_emit_helpers import _isolated_home  # noqa: F401 -- fixture by name

from kiro_crew import agent_panel
from kiro_crew import crew_log as lg
from kiro_crew.crew_log import CrewLog
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.dashboard import card_lifecycle
from kiro_crew.dashboard.handlers import agent_panel as panel_routes
from kiro_crew.pipeline_board_contract import BOARD_TEMPLATE_ID
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

SLOT = "member-pipeline-conductor"
UNIT = "acp-pipeline-conductor"
CREW = "KiroCrew Pipeline Conductor"  # brand-ok: slugified into a template id, not prose
SLUG = "kirocrew-pipeline-conductor"


@pytest.fixture
def store() -> tuple[Any, Any]:
    """The real card store over a running member DM slot, with the model path off."""
    slot = SimpleNamespace(
        key=SLOT,
        _dashboard_card_identity="owner-conductor",
        memory_mode="persistent",
        messages=[],
    )
    state = SimpleNamespace(
        _slots={slot.key: slot},
        conversation_log=None,
        sessions=object(),
        _background_tasks=set(),
        broadcast_ws_owners=lambda *args: None,
        _dynamic_cards=None,
    )
    lifecycle = card_lifecycle.CardLifecycle(state, enabled=False)
    state._dynamic_cards = lifecycle
    return lifecycle, state


def _work(*, action: str, **fields: Any) -> None:
    payload: dict[str, Any] = {"slot": SLOT, "actor": "conductor", "by": SLOT, "action": action}
    payload.update(fields)
    assert crew_log_emit.on_work_recorded(UNIT, payload, timeout=FALLBACK_TIMEOUT_SECS) is True
    assert_drained()


def _create(n: int) -> None:
    item_id = f"it_{n:08x}"
    _work(
        action="create",
        item_id=item_id,
        title=f"item {n}",
        acceptance={"kind": "human_approval"},
        round=3,
    )
    _work(action="bind", item_id=item_id, worker_session_key=f"chat-99-w{n}")


def _drawer_record() -> dict[str, Any]:
    """The record the drawer read builds: the real selection and the real board step."""
    record = panel_routes._panel_record(SLOT, SLUG, agent_panel.crew_key(CREW))
    assert record is not None and isinstance(record.get("card"), dict)
    return record


def _card_total(lifecycle: Any) -> str:
    return lifecycle.derived[SLOT]["card"]["data"]["progress_legend"]


def test_a_drawer_read_after_new_work_refreshes_the_board_card(store: Any) -> None:
    lifecycle, state = store
    owner = agent_panel.crew_key(CREW)
    CrewLog.create(lg.KIND_SESSION, UNIT, owner="owner", agent=CREW, slot=SLOT)
    _work(action="goal", goal="ship the board", round=3)
    _create(0)
    _create(1)

    # The publish route: write the panel, rebuild the card, store it as the writer.
    agent_panel.publish(SLUG, template=BOARD_TEMPLATE_ID, data={"lede": "round 3"}, crew=CREW)
    published = _drawer_record()
    panel_routes._publish_derived_card(state, SLOT, published, owner, authoritative=True)
    at_publish = _card_total(lifecycle)
    assert "2" in at_publish, at_publish

    # The conductor dispatches two more items and does not republish its judgment.
    _create(2)
    _create(3)

    # The drawer read: the same record, the board derived from the log as it is now.
    read = _drawer_record()
    assert read["board"]["progress"]["total"] == 4, "the drawer shows the log's four items"
    # The fold mark orders the card store only: the drawer response never carries it.
    assert "board_fold" in read and "board_fold" not in panel_routes._panel_meta(read)
    panel_routes._publish_derived_card(state, SLOT, read, owner)

    after_read = _card_total(lifecycle)
    assert after_read != at_publish and "4" in after_read, (
        f"the drawer read derived {read['board']['progress']['total']} items, but the "
        f"dashboard card still reads {after_read!r}, as it did at publish ({at_publish!r})"
    )


def test_a_delayed_read_of_an_older_log_does_not_replace_a_newer_card(store: Any) -> None:
    """Control: the ordering the tie-break exists for still holds for the log's own order."""
    lifecycle, state = store
    owner = agent_panel.crew_key(CREW)
    CrewLog.create(lg.KIND_SESSION, UNIT, owner="owner", agent=CREW, slot=SLOT)
    _work(action="goal", goal="ship the board", round=3)
    _create(0)
    agent_panel.publish(SLUG, template=BOARD_TEMPLATE_ID, data={"lede": "round 3"}, crew=CREW)
    early = _drawer_record()  # a read that snapshotted one item
    panel_routes._publish_derived_card(state, SLOT, early, owner, authoritative=True)
    _create(1)
    _create(2)
    late = _drawer_record()
    panel_routes._publish_derived_card(state, SLOT, late, owner)
    newest = _card_total(lifecycle)
    # The delayed arrival of the earlier snapshot must not put one item back.
    panel_routes._publish_derived_card(state, SLOT, early, owner)
    assert _card_total(lifecycle) == newest


def test_an_earlier_build_over_the_same_log_does_not_replace_a_later_one(store: Any) -> None:
    """Two reads over the same entries: the board built first is the older one.

    Its age line and stale mark were read off the clock earlier, so a delayed arrival of it
    must not replace the card the later build stored.
    """
    lifecycle, state = store
    owner = agent_panel.crew_key(CREW)
    CrewLog.create(lg.KIND_SESSION, UNIT, owner="owner", agent=CREW, slot=SLOT)
    _work(action="goal", goal="ship the board", round=3)
    _create(0)
    agent_panel.publish(SLUG, template=BOARD_TEMPLATE_ID, data={"lede": "round 3"}, crew=CREW)
    panel_routes._publish_derived_card(state, SLOT, _drawer_record(), owner, authoritative=True)
    first = _drawer_record()
    second = _drawer_record()
    panel_routes._publish_derived_card(state, SLOT, second, owner)
    held = lifecycle.derived[SLOT]["board"]
    assert held == panel_routes._board_order(second)

    panel_routes._publish_derived_card(state, SLOT, first, owner)
    assert lifecycle.derived[SLOT]["board"] == held


def test_a_same_second_older_record_still_loses_to_the_writer(store: Any) -> None:
    """Control: a refresher holding ANOTHER record of the same second is still refused."""
    lifecycle, state = store
    owner = agent_panel.crew_key(CREW)
    CrewLog.create(lg.KIND_SESSION, UNIT, owner="owner", agent=CREW, slot=SLOT)
    _work(action="goal", goal="ship the board", round=3)
    _create(0)
    agent_panel.publish(SLUG, template=BOARD_TEMPLATE_ID, data={"lede": "older"}, crew=CREW)
    older = _drawer_record()
    _create(1)
    agent_panel.publish(SLUG, template=BOARD_TEMPLATE_ID, data={"lede": "newer"}, crew=CREW)
    newer = _drawer_record()
    newer["published_at"] = older["published_at"]  # one second-granularity stamp
    panel_routes._publish_derived_card(state, SLOT, newer, owner, authoritative=True)
    _create(2)
    # A delayed read of the older record, over a log that has since grown.
    stale = dict(older)
    stale.update(
        {k: v for k, v in _drawer_record().items() if k in ("board", "card", "board_fold")}
    )
    stale["data"] = older["data"]
    stale["card"] = {**stale["card"], "data": {**stale["card"]["data"], "lede": "older"}}
    # Only the source tells it apart: its fold mark is later and over more entries.
    assert panel_routes._board_order(stale)[1:] > panel_routes._board_order(newer)[1:]
    panel_routes._publish_derived_card(state, SLOT, stale, owner)
    assert lifecycle.derived[SLOT]["card"]["data"]["lede"] == "newer"
