"""Owner actions: the grant store across processes, a detach's facts, a long step, a cutover path.

What is pinned: a grant spent in one store and revoked in another (an uninstall in its own
process) never comes back; a pod started since a detach was asked changes no fact the owner
was shown; a card step whose route still runs in this gateway is not settled as
interrupted, and its late answer completes the card; a cutover path that is not valid
UTF-8 is refused ``invalid_path`` before anything opens it.
"""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest
from change_cards_helpers import (  # noqa: F401 - the shared fixture, bound by name
    SLOT,
    Clock,
    _card_headers,
    _propose,
    _propose_setting,
    _run,
    world,
)

from kiro_crew.dashboard import change_cards as cards
from kiro_crew.dashboard.change_cards import CardStore
from kiro_crew.gateway_cutover import target
from kiro_crew.owner_actions import grants, request_kinds
from kiro_crew.owner_actions.cards import _same

APP = "fleet-app"
KEY = b"k" * 32


# ── the grant store: one change at a time across processes ──


def test_a_spend_and_an_uninstall_revoke_in_two_stores_never_bring_a_grant_back(tmp_path):
    path = tmp_path / grants.STORE_NAME
    spender = grants.GrantStore(path, key_source=lambda: KEY)
    made = spender.add(APP, "host.detach", {"destination": "*.lab"}, 30, 5)
    uninstall = grants.GrantStore(path, key_source=lambda: KEY)
    real_save = spender._save
    revoked = threading.Event()
    revokers: list[threading.Thread] = []

    def save_after_the_other_change(listed):
        # The other process's revoke starts after this spend read the list. Without the
        # change lock it reads and saves first, and this save would put the grant back.
        revoker = threading.Thread(
            target=lambda: (uninstall.revoke_app(APP), revoked.set()), name="revoker"
        )
        revokers.append(revoker)
        revoker.start()
        revoked.wait(timeout=1.0)  # flake-ok: the fixed code must keep it blocked here
        real_save(listed)

    spender._save = save_after_the_other_change  # type: ignore[method-assign]
    assert spender.use(made["id"]) is True
    (revoker,) = revokers
    revoker.join(timeout=30)
    assert not revoker.is_alive(), "the revoke never finished"
    assert revoked.is_set()
    assert grants.GrantStore(path, key_source=lambda: KEY).live() == []


# ── host.detach: what the owner is shown ──


@pytest.mark.asyncio
async def test_a_pod_started_since_the_ask_changes_no_detach_fact(monkeypatch) -> None:
    job = SimpleNamespace(id="abc123def456", label="box", profile="u@box.lab", app_pods=["a"])

    async def own_job(_state, _job_id, _app):
        return job

    monkeypatch.setattr(request_kinds, "_own_job", own_job)
    monkeypatch.setattr("kiro_crew.cloud.attach_engine.is_attached", lambda _job: True)
    spec = request_kinds.REQUEST_KINDS["host.detach"]
    args = spec.clean({"job_id": job.id})
    asked = await spec.resolve(None, dict(args), APP)
    job.app_pods = ["a", "b"]
    pressed = await spec.resolve(None, dict(args), APP)
    # The press re-reads the facts and refuses facts_changed when they differ.
    assert _same(pressed, asked)
    assert "stop its pods there" in spec.line(asked, "Fleet")


# ── a card step that runs longer than the stale window ──


def test_a_step_still_running_here_is_not_interrupted_and_its_answer_completes_it(
    world, tmp_path  # noqa: F811
):
    clock = Clock()
    store = CardStore(tmp_path / "c.json", clock=clock)

    async def a_slow_route(_request):
        # The route is still working past the stale window; a refresh reads the card.
        clock.now += cards.INFLIGHT_STALE_SECONDS + 1
        store.sweep()

    world.after_write = a_slow_route

    async def go(c):
        card = await _propose_setting(c)
        body = card["plan"]["apply"][0]["body"]
        r = await c.patch("/api/config/kirocrew", json=body, headers=_card_headers(card))
        return r.status, store.get(card["id"])

    status, rec = _run(world, store, go)
    assert status == 200
    assert rec["status"] == "applied", rec.get("error")


def test_a_step_no_route_holds_still_goes_to_review():
    clock = Clock()
    store = CardStore(None, clock=clock)
    rec = _propose(store)
    store.begin_step(rec, revision=rec["revision"], op="apply", index="0")
    with store.running_here(rec):
        clock.now += cards.INFLIGHT_STALE_SECONDS + 1
        store.sweep()
        assert rec["status"] == "applying" and store.holds_open_card(SLOT)
    store.sweep()
    assert rec["status"] == "partial" and rec["error"]["code"] == cards.CODE_INTERRUPTED


# ── gateway.cutover: a path that is not UTF-8 ──


@pytest.mark.parametrize("raw", ["/srv/wt-\ud800", "/srv/wt-\udcff"])
@pytest.mark.asyncio
async def test_a_cutover_path_that_is_not_utf8_is_refused_before_any_open(raw, monkeypatch) -> None:
    def no_open(_path):
        raise AssertionError("the path was opened")

    monkeypatch.setattr(target.platform_compat, "pin_directory", no_open)
    found, code, error = await target.verify_cutover_target(raw)
    assert (found, code) == (None, "invalid_path") and "UTF-8" in error
    assert await target.repository_of(raw) == ""
