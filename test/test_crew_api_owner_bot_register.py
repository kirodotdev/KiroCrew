"""``PUT /v1/crew/owner/bots/{slug}``: the owner registers a Bot by name, idempotently.

The route runs the dashboard's ``POST /api/agents`` the first time and writes nothing
on a repeat.
"""

from __future__ import annotations

from typing import Any

import pytest
import test_crew_api_owner_bot_config as bot_config_tests
from guide_route_helpers import run_guide_app
from member_goals_helpers import DEFAULT, ORDINARY

from kiro_crew.dashboard import handlers

BASE = bot_config_tests.BASE
# The fixtures of the PATCH tests: a seeded config and a fake audit log.
bot = bot_config_tests.bot
audit = bot_config_tests.audit
_stored = bot_config_tests._stored
NEW = "builder-bot"
CREATE = ("POST", "/api/agents", handlers.api_kirocrew_agents_create)


def _put(bot: dict[str, Any], name: str, body: Any, who: str = "owner", **sent: Any):
    async def go(client):
        r = await client.put(
            BASE.format(slug=name), **(sent or {"json": body}), headers={"X-Test-Auth": who}
        )
        return r.status, await r.json()

    return run_guide_app(
        go,
        bot["state"],
        extra_routes=[*bot_config_tests.TWINS, CREATE, *bot_config_tests._owner_routes()],
    )


def _ours(audit) -> list[dict[str, Any]]:
    return [r for r in audit.ours() if r["operation"] == "crew_api.owner_bots.register"]


def test_a_first_put_creates_the_bot_and_a_repeat_writes_nothing(bot, audit) -> None:
    body = {"kiro_agent": DEFAULT, "model": "claude-sonnet-4", "description": "Builds"}
    status, made = _put(bot, NEW, body)
    assert status == 201, made
    assert made["created"] is True and made["name"] == NEW
    assert made["slug"] and made["member_id"]
    stored = _stored(NEW)
    assert (stored.model, stored.description) == ("claude-sonnet-4", "Builds")
    assert [r["outcome"] for r in _ours(audit)] == ["requested", "ok"]  # unset mode: trust

    status, again = _put(bot, NEW, body)
    assert status == 200, again
    assert again == {"created": False, "name": NEW, "slug": made["slug"]}
    assert _stored(NEW).member_id == made["member_id"]
    assert len(_ours(audit)) == 2  # a repeat writes and records nothing


def test_a_bot_changed_since_is_never_put_back(bot) -> None:
    status, made = _put(bot, NEW, {"kiro_agent": DEFAULT, "model": "claude-sonnet-4"})
    assert status == 201, made
    status, again = _put(
        bot, NEW, {"kiro_agent": DEFAULT, "model": "claude-opus-4", "description": "new"}
    )
    assert status == 200, again
    assert again["created"] is False
    stored = _stored(NEW)
    assert (stored.model, stored.description) == ("claude-sonnet-4", "")


def test_an_existing_bot_is_found_by_its_slug(bot) -> None:
    status, found = _put(bot, bot["slug"], {"kiro_agent": DEFAULT})
    assert status == 200, found
    assert found["created"] is False and found["name"] == ORDINARY


def test_a_field_the_route_does_not_know_is_400_and_nothing_is_made(bot) -> None:
    status, served = _put(bot, NEW, {"kiro_agent": DEFAULT, "name": "other"})
    assert status == 400, served
    assert (served["error"]["code"], served["error"]["param"]) == ("invalid_request", "name")
    assert _stored(NEW) is None


def test_a_create_without_kiro_agent_keeps_the_twins_code(bot) -> None:
    status, served = _put(bot, NEW, {"model": "claude-sonnet-4"})
    assert status == 400, served
    assert served["error"]["code"] == "kiro_agent_required"
    assert _stored(NEW) is None


def test_a_name_that_is_not_a_bot_id_is_400(bot) -> None:
    status, served = _put(bot, "not%20an%20id", {"kiro_agent": DEFAULT})
    assert status == 400, served
    assert served["error"]["param"] == "name"


@pytest.mark.parametrize("who", ["app", "internal"])
def test_an_app_or_internal_caller_is_refused_and_nothing_is_made(bot, who) -> None:
    status, served = _put(bot, NEW, {"kiro_agent": DEFAULT}, who=who)
    assert (status, served["error"]["code"]) == (403, "owner_only")
    assert _stored(NEW) is None


def test_a_trust_mode_is_recorded_before_the_bot_is_made(bot, audit) -> None:
    status, made = _put(bot, NEW, {"kiro_agent": DEFAULT, "approval_mode": "trust"})
    assert status == 201, made
    rows = _ours(audit)
    assert [r["outcome"] for r in rows] == ["requested", "ok"]
    assert rows[0]["resources"]["trust"] == ["approval_mode"]


def test_a_trust_mode_is_not_made_when_its_record_cannot_be_written(bot, audit) -> None:
    audit.fail_critical = True
    status, served = _put(bot, NEW, {"kiro_agent": DEFAULT, "approval_mode": "trust"})
    assert (status, served["error"]["code"]) == (503, "audit_unavailable")
    assert _stored(NEW) is None


def test_an_unset_mode_opens_in_trust_and_is_recorded_before_the_bot_is_made(bot, audit) -> None:
    status, made = _put(bot, NEW, {"kiro_agent": DEFAULT})
    assert status == 201, made
    rows = _ours(audit)
    assert [r["outcome"] for r in rows] == ["requested", "ok"]
    assert rows[0]["resources"]["trust"] == ["approval_mode"]
    assert _stored(NEW).approval_mode == ""  # the create got the body as sent


def test_an_unset_mode_is_not_made_when_its_record_cannot_be_written(bot, audit) -> None:
    audit.fail_critical = True
    status, served = _put(bot, NEW, {"kiro_agent": DEFAULT, "approval_mode": ""})
    assert (status, served["error"]["code"]) == (503, "audit_unavailable")
    assert _stored(NEW) is None


def test_a_value_naming_one_bot_by_slug_and_another_by_name_is_409(bot) -> None:
    import dataclasses

    from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache

    cfg = KiroCrewConfig.load()
    # scout's slug is NEW; a second Bot has NEW as its config name and another slug.
    cfg.agents[NEW] = dataclasses.replace(cfg.agents[ORDINARY], member_id="m-other")
    cfg.agents[ORDINARY].member_id = NEW
    cfg.save()
    _invalidate_config_cache()
    status, served = _put(bot, NEW, {"kiro_agent": DEFAULT})
    assert (status, served["error"]["code"], served["error"]["param"]) == (
        409,
        "ambiguous_slug",
        "name",
    )


def test_a_stored_member_id_that_is_not_a_slug_is_409_and_left_be(bot) -> None:
    from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache

    cfg = KiroCrewConfig.load()
    cfg.agents[ORDINARY].member_id = "Worker_1"
    cfg.save()
    _invalidate_config_cache()
    status, served = _put(bot, ORDINARY, {"kiro_agent": DEFAULT})
    assert (status, served["error"]["code"]) == (409, "invalid_member_id"), served
    assert _stored(ORDINARY).member_id == "Worker_1"


def test_a_create_writes_the_memory_line_its_api_twin_writes(bot, monkeypatch) -> None:
    from kiro_crew.dashboard.handlers import change_cards

    lines: list[tuple[Any, ...]] = []
    monkeypatch.setattr(change_cards, "_record_memory", lambda *a: lines.append(a))
    status, made = _put(bot, NEW, {"kiro_agent": DEFAULT, "approval_mode": "normal"})
    assert status == 201, made
    assert [(route, info, b["name"], via) for route, info, b, _before, via in lines] == [
        (("POST", "/api/agents"), {"name": NEW}, NEW, "via the Crew API"),
    ]


def test_a_hand_edited_name_the_slug_lookup_skips_is_not_answered_as_a_bot(bot) -> None:
    import dataclasses

    from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache

    cfg = KiroCrewConfig.load()
    cfg.agents["bot "] = dataclasses.replace(cfg.agents[ORDINARY], member_id="hand-edited")
    cfg.save()
    _invalidate_config_cache()
    # The other Owner Bot routes skip the key: its slug answers 404.
    assert bot_config_tests._send(bot, "GET", BASE.format(slug="hand-edited"))[0] == 404
    status, served = _put(bot, "bot%20", {"kiro_agent": DEFAULT})
    assert status == 400, served
    assert served["error"]["param"] == "name"
    assert _stored("bot ").member_id == "hand-edited"


def test_a_body_sent_without_content_length_is_held_to_the_cap(bot) -> None:
    import json

    from kiro_crew.dashboard.crew_api_owner_bot_register import _BODY_MAX

    async def chunks():
        # An async generator goes out chunked: no Content-Length header.
        yield json.dumps({"kiro_agent": DEFAULT}).encode() + b" " * _BODY_MAX

    status, served = _put(bot, NEW, None, data=chunks())
    assert status == 400, served
    assert served["error"]["message"] == "the body is too large"
    assert _stored(NEW) is None


def test_a_body_nested_too_deep_to_parse_is_400_and_nothing_is_made(bot) -> None:
    status, served = _put(bot, NEW, None, data=b"[" * 50_000)
    assert status == 400, served
    assert served["error"]["message"] == "the body is not JSON"
    assert _stored(NEW) is None
