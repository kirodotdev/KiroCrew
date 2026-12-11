"""A benchmark run id and an eval set id are judged whole.

``_RUN_ID`` and ``_EVALSET_ID`` end in ``$``, which also matches just before a
final newline, so every check of one uses ``fullmatch``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from kiro_crew.eval.bench import own_memory, provider_run

NEWLINE = chr(10)


def _record() -> dict:
    options = provider_run.RunOptions.from_request(
        {"suite": "tiny", "providers": ["builtin"], "k": [1, 5], "limit_instances": None}
    )
    run = provider_run.BenchRun(id=provider_run.new_run_id(), options=options, caller="owner")
    return run.to_record()


def test_a_stored_run_whose_id_ends_in_a_newline_reads_as_no_run() -> None:
    record = _record()
    assert provider_run.BenchRun.from_record(record) is not None
    record["id"] += NEWLINE
    assert provider_run.BenchRun.from_record(record) is None


def test_an_eval_set_id_with_a_trailing_newline_builds_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    built: list[Path] = []

    async def fake_build_in(root, *_args):
        built.append(root)

    monkeypatch.setattr(own_memory, "evalsets_dir", lambda: tmp_path)
    monkeypatch.setattr(own_memory, "_build_in", fake_build_in)
    options = own_memory.EvalSetOptions(stores=["default"])
    with pytest.raises(ValueError, match="bad eval set id"):
        asyncio.run(
            own_memory.build(
                "e_0123456789ab" + NEWLINE, options, resolve_path=lambda _p: None, dry_run=True
            )
        )
    assert built == []
    asyncio.run(
        own_memory.build("e_0123456789ab", options, resolve_path=lambda _p: None, dry_run=True)
    )
    assert built == [tmp_path / "e_0123456789ab"]
