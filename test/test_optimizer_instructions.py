"""The user's own Optimize prompt instructions (``agent.optimizer_instructions``).

The optimizer's system prompt is a fixed framing followed by rewrite instructions.
The setting replaces the instructions only; ``""`` keeps the built-in ones, and
``GET /api/optimizer/instructions`` gives Settings both parts to show.
"""

from __future__ import annotations

import hashlib
import json
import logging

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew.config import sections_agent_fields
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.sections_agent_fields import (
    OPTIMIZER_INSTRUCTIONS_MAX_CHARS,
    coerce_optimizer_instructions,
)
from kiro_crew.dashboard.handlers.optimizer import handle_optimizer_instructions
from kiro_crew.dashboard.handlers.optimizer_prompt import (
    OPTIMIZER_DEFAULT_INSTRUCTIONS,
    OPTIMIZER_FRAMING,
    optimizer_system_prompt,
)

PATH = "/api/optimizer/instructions"
NON_OWNER = {"X-Test-User": "someone-else"}
CUSTOM = "Rewrite the draft as one short paragraph."

#: SHA-256 of the system prompt the optimizer sent before its instructions became a
#: setting. An install that never sets them must keep sending exactly that prompt, so a
#: change to the built-in text updates this digest on purpose, never by accident.
_BUILT_IN_PROMPT_SHA256 = "9f6b88f1f305b26527e113a27df384a21c720740a8307572cfb70aad9e2fdb9e"


class TestOptimizerSystemPrompt:
    def test_no_instructions_send_the_built_in_prompt_unchanged(self) -> None:
        prompt = optimizer_system_prompt("")
        assert hashlib.sha256(prompt.encode("utf-8")).hexdigest() == _BUILT_IN_PROMPT_SHA256

    def test_instructions_replace_the_built_in_ones_and_keep_the_framing(self) -> None:
        assert optimizer_system_prompt(CUSTOM) == OPTIMIZER_FRAMING + CUSTOM

    def test_the_built_in_instructions_fit_under_the_cap(self) -> None:
        assert len(OPTIMIZER_DEFAULT_INSTRUCTIONS) <= OPTIMIZER_INSTRUCTIONS_MAX_CHARS


class TestCoerceOptimizerInstructions:
    def test_text_at_the_cap_is_kept_as_written(self) -> None:
        text = "x" * OPTIMIZER_INSTRUCTIONS_MAX_CHARS
        assert coerce_optimizer_instructions(text) == text

    def test_text_over_the_cap_reads_as_the_built_in_instructions_and_says_so(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING, logger=sections_agent_fields.logger.name):
            assert coerce_optimizer_instructions("x" * (OPTIMIZER_INSTRUCTIONS_MAX_CHARS + 1)) == ""
        assert "agent.optimizer_instructions" in caplog.text

    def test_surrounding_whitespace_is_trimmed_as_the_editor_saves(self) -> None:
        assert coerce_optimizer_instructions(f"\n  {CUSTOM} \n") == CUSTOM

    @pytest.mark.parametrize("raw", [None, 12, ["rules"], "", " \n\t"])
    def test_a_value_with_no_text_reads_as_the_built_in_instructions(self, raw: object) -> None:
        assert coerce_optimizer_instructions(raw) == ""

    def test_a_config_file_round_trips(self, tmp_path, monkeypatch) -> None:
        cfg_file = tmp_path / "config.json"
        cfg_file.write_text(
            json.dumps({"agent": {"optimizer_instructions": CUSTOM}}), encoding="utf-8"
        )
        monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: cfg_file)
        cfg = KiroCrewConfig.load()
        assert cfg.agent.optimizer_instructions == CUSTOM


async def _get(headers: dict[str, str] | None = None) -> tuple[int, dict]:
    app = web.Application()
    app.router.add_get(PATH, handle_optimizer_instructions)
    as_owner(app)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        resp = await client.get(PATH, headers=headers or {})
        return resp.status, await resp.json()
    finally:
        await client.close()


class TestInstructionsRoute:
    @pytest.mark.asyncio
    async def test_the_owner_gets_both_parts_and_the_cap(self) -> None:
        status, body = await _get()
        assert status == 200
        assert body == {
            "framing": OPTIMIZER_FRAMING,
            "default_instructions": OPTIMIZER_DEFAULT_INSTRUCTIONS,
            "max_chars": OPTIMIZER_INSTRUCTIONS_MAX_CHARS,
        }

    @pytest.mark.asyncio
    async def test_anyone_else_is_refused(self) -> None:
        status, body = await _get(NON_OWNER)
        assert status == 403
        assert body["code"] == "owner_only"
