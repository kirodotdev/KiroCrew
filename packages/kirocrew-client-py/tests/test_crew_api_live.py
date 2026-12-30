"""Runs against a real gateway. Set CREW_BASE_URL and CREW_OWNER_TOKEN (never printed).

Without them every test here is skipped. Point them at a throwaway gateway with
its own data home, bound to 127.0.0.1; the conversation test creates and deletes
one conversation there.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from kirocrew_client import Crew, CrewApiError, CrewResponseError, api, models

BASE_URL = os.environ.get("CREW_BASE_URL")
TOKEN = os.environ.get("CREW_OWNER_TOKEN")
pytestmark = pytest.mark.skipif(not (BASE_URL and TOKEN), reason="set CREW_BASE_URL and CREW_OWNER_TOKEN")

# Read-only operations that need no id: safe to send to any gateway.
SURVEY = [
    "list_models",
    "get_info",
    "get_capabilities",
    "get_grant",
    "list_conversations",
    "list_approvals",
    "list_events",
    "list_owner_grants",
    "list_owner_grant_requests",
    "list_owner_approvals",
    "list_owner_questions",
    "list_owner_bots",
    "list_bots",
    "list_chats",
    "list_artifacts",
]


def test_a_conversation_is_created_read_listed_and_deleted() -> None:
    with Crew(BASE_URL or "", token=TOKEN) as crew:
        made = api.create_conversation(crew, {"metadata": {"by": "kirocrew-client"}})
        assert api.get_conversation(crew, made.id).id == made.id
        assert any(c.id == made.id for c in api.list_conversations(crew).data)
        assert api.delete_conversation(crew, made.id).deleted is True
    print("conversation: created, read, listed, deleted")


def test_the_async_client_reads_the_same_models() -> None:
    import asyncio

    from kirocrew_client import AsyncCrew, aio

    async def run() -> list[str]:
        async with AsyncCrew(BASE_URL or "", token=TOKEN) as crew:
            return [model.id for model in (await aio.list_models(crew)).data]

    with Crew(BASE_URL or "", token=TOKEN) as crew:
        assert asyncio.run(run()) == [model.id for model in api.list_models(crew).data]
    print("async list_models: same as sync")


def test_get_v1_models_with_a_bearer_credential() -> None:
    with Crew(BASE_URL or "", token=TOKEN) as crew:
        listed = api.list_models(crew)
    assert isinstance(listed, models.ModelList)
    assert all(isinstance(model.id, str) and model.id for model in listed.data)
    print(f"models: {len(listed.data)}")


def test_get_v1_models_without_a_credential_is_the_typed_401() -> None:
    with Crew(BASE_URL or "") as crew, pytest.raises(CrewApiError) as caught:
        api.list_models(crew)
    assert caught.value.status == 401
    assert isinstance(caught.value.body, models.Error)
    assert caught.value.code


def test_the_stock_openai_client_lists_models_with_only_the_address_and_key_changed() -> None:
    openai = pytest.importorskip("openai")
    with Crew(BASE_URL or "", token=TOKEN) as crew:
        ours = [model.id for model in api.list_models(crew).data]
        theirs = [model.id for model in openai.OpenAI(**crew.openai_options()).models.list().data]
    assert theirs == ours


def test_survey_which_read_only_operations_this_build_serves() -> None:
    """Not a pass/fail contract test: it records what each call met, for the report."""
    met: dict[str, str] = {}
    with Crew(BASE_URL or "", token=TOKEN) as crew:
        for op_id in SURVEY:
            try:
                getattr(api, op_id)(crew)
                met[op_id] = "ok: answered and matched the spec"
            except CrewApiError as exc:
                met[op_id] = f"refused: {exc.status} {exc.code or ''}".strip()
            except CrewResponseError as exc:
                met[op_id] = f"answered {exc.response.status_code}, body off the spec"
    out = os.environ.get("CREW_SDK_SURVEY_OUT")
    if out:
        Path(out).write_text(json.dumps(met, indent=2) + "\n", encoding="utf-8")
    for op_id, what in met.items():
        print(f"{op_id}: {what}")
    assert met["list_models"].startswith("ok")
