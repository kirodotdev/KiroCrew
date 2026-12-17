"""The main-spec repair re-asks the binary about every spec it rewrote.

``repair_agent_specs`` (the readiness card's repair POST) rebuilds when
``kirocrew.json`` is missing, and ``rebuild_agent_config`` writes
``kirocrew-lite.json`` again in the same pass. A lite-spec rejection the last probe
latched is judged afresh on the rewritten file, not served from the latch.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from kiro_prerequisite_helpers import _agents_dir_never_the_real_home  # noqa: F401
from kiro_prerequisite_helpers import _isolate_agent_specs  # noqa: F401
from kiro_prerequisite_helpers import _make_executable, _no_audit

from kiro_crew.agent_files import AGENT_FILENAME, LITE_AGENT_FILENAME, REQUIRED_KIRO_AGENT_FILES
from kiro_crew.kiro_prerequisite import KiroPrerequisiteService, ProcessResult


def _agents_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from kiro_crew import agent as agent_module

    agents = tmp_path / "agents"
    agents.mkdir(exist_ok=True)
    monkeypatch.setattr(agent_module, "KIRO_AGENTS_DIR", agents)
    return agents


class TestMainSpecRepairReprobesRewrittenSpecs:
    """The main-spec repair re-asks the binary about every spec it rewrote.

    ``rebuild_agent_config`` writes ``kirocrew-lite.json`` again in the same pass
    as ``kirocrew.json``. When the last probe latched the main spec MISSING and
    only the lite spec REJECTED, the rebuild replaces the refused file, so the
    post-repair answer has to come from the binary, not from the old latch.
    """

    @staticmethod
    def _service(
        tmp_path: Path, agents: Path, validated: list[str], *, signed_in: bool = True
    ) -> KiroPrerequisiteService:
        _make_executable(tmp_path / ".local" / "bin" / "kiro-cli")
        token = tmp_path / ".aws" / "sso" / "cache" / "kiro-auth-token-cli.json"
        token.parent.mkdir(parents=True, exist_ok=True)
        token.write_text('{"accessToken":"secret"}', encoding="utf-8")

        async def run(_command: str, args: list[str], **_kwargs: Any) -> ProcessResult:
            if args[:1] == ["whoami"] and not signed_in:
                return ProcessResult(ok=False, returncode=1, output="error: You are not logged in")
            # A signed-in kiro-cli: it refuses a spec whose ``name`` is not a
            # string, and its reason quotes the value it read.
            if args[:2] == ["agent", "validate"]:
                spec = Path(args[-1])
                validated.append(spec.name)
                name = json.loads(spec.read_text(encoding="utf-8")).get("name")
                if not isinstance(name, str):
                    return ProcessResult(
                        ok=False,
                        returncode=1,
                        output=f"Error: Json supplied at {spec} is invalid: got {name!r}",
                    )
            return ProcessResult(ok=True, returncode=0)

        def lister() -> list[tuple[str, Path]]:
            return [(n, agents / n) for n in REQUIRED_KIRO_AGENT_FILES if (agents / n).is_file()]

        return KiroPrerequisiteService(
            platform_name="linux",
            environ={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
            home=tmp_path,
            process_runner=run,
            audit_writer=_no_audit,
            spec_lister=lister,
        )

    @staticmethod
    def _rebuild_writes(
        agents: Path, monkeypatch: pytest.MonkeyPatch, *, lite: str, rebuilds: list[int]
    ) -> None:
        from kiro_crew import agent as agent_module

        def rebuild() -> Path:
            # What rebuild_agent_config does for these two files: both are written.
            rebuilds.append(1)
            (agents / AGENT_FILENAME).write_text('{"name": "kirocrew"}', encoding="utf-8")
            (agents / LITE_AGENT_FILENAME).write_text(lite, encoding="utf-8")
            return agents / AGENT_FILENAME

        monkeypatch.setattr(agent_module, "rebuild_agent_config", rebuild)

    @pytest.mark.asyncio
    async def test_a_rewritten_lite_spec_the_binary_accepts_clears_its_rejection(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        agents = _agents_dir(tmp_path, monkeypatch)
        # The latched state: the main spec is gone (the boot rebuild failed) and
        # the lite spec an older build left is refused by kiro-cli.
        (agents / LITE_AGENT_FILENAME).write_text('{"name": 5}', encoding="utf-8")
        validated: list[str] = []
        service = self._service(tmp_path, agents, validated)
        before = await service.snapshot(force=True)
        assert before["missing_agent_specs"] == [AGENT_FILENAME]
        assert before["rejected_agent_specs"] == [LITE_AGENT_FILENAME]
        rebuilds: list[int] = []
        self._rebuild_writes(
            agents, monkeypatch, lite='{"name": "kirocrew-lite"}', rebuilds=rebuilds
        )
        validated.clear()

        after = await service.repair_agent_specs("owner")

        assert rebuilds == [1]
        assert validated.count(LITE_AGENT_FILENAME) == 1
        assert after["missing_agent_specs"] == []
        assert after["agent_spec_repair_error"] == ""
        assert after["rejected_agent_specs"] == []
        assert after["repair_required"] is False
        assert after["ready"] is True

    @pytest.mark.asyncio
    async def test_a_rewritten_lite_spec_the_binary_still_refuses_names_the_new_reason(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        agents = _agents_dir(tmp_path, monkeypatch)
        (agents / LITE_AGENT_FILENAME).write_text('{"name": 5}', encoding="utf-8")
        validated: list[str] = []
        service = self._service(tmp_path, agents, validated)
        before = await service.snapshot(force=True)
        assert "got 5" in before["agent_spec_rejection_detail"]
        rebuilds: list[int] = []
        self._rebuild_writes(agents, monkeypatch, lite='{"name": 6}', rebuilds=rebuilds)

        after = await service.repair_agent_specs("owner")

        # The re-probe judges the rewritten file: still refused, with its own reason.
        assert after["rejected_agent_specs"] == [LITE_AGENT_FILENAME]
        assert "got 6" in after["agent_spec_rejection_detail"]
        assert after["repair_required"] is True
        assert after["ready"] is False

    @pytest.mark.asyncio
    async def test_a_signed_out_re_probe_judges_the_rewritten_lite_spec(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Signed out, the probe applies KAS's loading check; the repair re-runs it."""
        agents = _agents_dir(tmp_path, monkeypatch)
        (agents / LITE_AGENT_FILENAME).write_text('{"name": 5}', encoding="utf-8")
        validated: list[str] = []
        service = self._service(tmp_path, agents, validated, signed_in=False)
        kas_checked: list[str] = []

        async def kas_loading() -> tuple[list[str], str]:
            kas_checked.append("lite")
            spec = json.loads((agents / LITE_AGENT_FILENAME).read_text(encoding="utf-8"))
            if isinstance(spec.get("name"), str):
                return [], ""
            return [LITE_AGENT_FILENAME], "KAS cannot load kirocrew-lite"

        service._probe_kas_spec_loading = kas_loading  # type: ignore[method-assign]
        before = await service.snapshot(force=True)
        assert before["rejected_agent_specs"] == [LITE_AGENT_FILENAME]
        self._rebuild_writes(agents, monkeypatch, lite='{"name": "kirocrew-lite"}', rebuilds=[])
        kas_checked.clear()

        after = await service.repair_agent_specs("owner")

        assert kas_checked == ["lite"]
        assert after["rejected_agent_specs"] == []
        assert validated == []  # signed out: ``agent validate`` is never asked

    @pytest.mark.asyncio
    async def test_a_stale_rejection_of_a_deleted_main_spec_is_re_probed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        agents = _agents_dir(tmp_path, monkeypatch)
        (agents / AGENT_FILENAME).write_text('{"name": 5}', encoding="utf-8")
        (agents / LITE_AGENT_FILENAME).write_text('{"name": "kirocrew-lite"}', encoding="utf-8")
        validated: list[str] = []
        service = self._service(tmp_path, agents, validated)
        assert (await service.snapshot(force=True))["rejected_agent_specs"] == [AGENT_FILENAME]
        (agents / AGENT_FILENAME).unlink()
        self._rebuild_writes(agents, monkeypatch, lite='{"name": "kirocrew-lite"}', rebuilds=[])
        validated.clear()

        after = await service.repair_agent_specs("owner")

        assert validated.count(AGENT_FILENAME) == 1
        assert after["rejected_agent_specs"] == []
        assert after["ready"] is True

    @pytest.mark.asyncio
    async def test_a_repair_with_nothing_rejected_does_not_re_probe(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        agents = _agents_dir(tmp_path, monkeypatch)
        (agents / LITE_AGENT_FILENAME).write_text('{"name": "kirocrew-lite"}', encoding="utf-8")
        validated: list[str] = []
        service = self._service(tmp_path, agents, validated)
        assert (await service.snapshot(force=True))["rejected_agent_specs"] == []
        self._rebuild_writes(agents, monkeypatch, lite='{"name": "kirocrew-lite"}', rebuilds=[])
        validated.clear()

        after = await service.repair_agent_specs("owner")

        # No latched rejection, so the repair spends no ``agent validate`` spawn.
        assert validated == []
        assert after["ready"] is True
