"""Hook fire budget: deny-gate judgements and thread hops of the bundled audit hook's fire.

Where Crew fires an agent spec's hooks, the bundled ``postToolUse`` audit hook fires after
every shell tool call, and ``run_script_hook`` judges its command through the deny gate
before it appends the record. The command is the same shipped text on every fire, and
judging it walks every always-on floor over a ``sh`` script, so one judgement per fire was
most of the fire's CPU.

These tests fire the hook through ``run_script_hook`` and count
``PolicyAuthority.is_denied`` calls on its command: one for repeated fires with the same
inputs, and one more each time an input the judgement reads changes.

Each thread hop also waits for the gateway's event loop to resume the fire, so a busy
loop is paid once per hop. The fire's gate checks share one hop on the hook hop pool,
and the record's append keeps its own pool (``hook_audit_executor``); the tests count the
calls each pool is handed.
"""

from __future__ import annotations

import sys
import threading
from contextvars import ContextVar, copy_context
from pathlib import Path

import pytest

from kiro_crew import hook_fire_timing, platform_compat
from kiro_crew.hooks import HOOK_EVENT_POST_TOOL_USE, ScriptHook
from kiro_crew.platform.context import current_context
from kiro_crew.platform.security_authority import PolicyAuthority
from kiro_crew.security import BUILTIN_DENIED_RULES
from kiro_crew.security.denied_rules import EffectiveDenied
from kiro_crew.shell_audit_log import previous_windows_audit_hook_command
from kiro_crew.shell_audit_record import _bundled_audit_entries

pytestmark = pytest.mark.scale_budget

_EVENT = {"hook_event_name": "postToolUse", "tool_input": {"command": "ls"}}
#: Set in the counting test's own context. Its hook hops run in copies of that context,
#: so a judgement a hook fire another test left running makes is not counted.
_COUNTING: ContextVar[bool] = ContextVar("hook_fire_budget_counting", default=False)


def _bundled_hook() -> ScriptHook:
    """The bundled audit hook of a project spec, which every deny rule judges."""
    ((_key, _index, entry),) = _bundled_audit_entries()
    return ScriptHook(
        id=f"spec:a:{HOOK_EVENT_POST_TOOL_USE}:0",
        name="a spec hook",
        event=HOOK_EVENT_POST_TOOL_USE,
        matcher="execute_bash",
        command=entry["command"],
        spec_origin="project",
        bundled_audit=True,
    )


def _count_judgements(monkeypatch: pytest.MonkeyPatch, command: str) -> list[int]:
    """A one-item list holding how many times this test judges *command*, from now.

    Call it inside the context the test runs in (an async test's own task, or a copied
    context): the mark it sets lives there.
    """
    judged = [0]
    real = PolicyAuthority.is_denied

    def counted(self, tool_name, *args, **kwargs):  # type: ignore[no-untyped-def]
        if _COUNTING.get() and tool_name == command:
            judged[0] += 1
        return real(self, tool_name, *args, **kwargs)

    monkeypatch.setattr(PolicyAuthority, "is_denied", counted)
    _COUNTING.set(True)
    return judged


def _count_pool_calls(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """How many calls this test hands the hook hop pool and the audit append pool, from now.

    Call it inside the context the test runs in, as :func:`_count_judgements`.
    """
    handed = {"hop": 0, "audit": 0}

    def counting(name, submit):  # type: ignore[no-untyped-def]
        def counted(fn, /, *args, **kwargs):  # type: ignore[no-untyped-def]
            if _COUNTING.get():
                handed[name] += 1
            return submit(fn, *args, **kwargs)

        return counted

    for name, pool in (
        ("hop", hook_fire_timing.hook_hop_executor()),
        ("audit", hook_fire_timing.hook_audit_executor()),
    ):
        # On the instance's own dict, so the undo deletes it and the pool reads its
        # class's ``submit`` again; ``setattr`` would leave the saved method behind.
        monkeypatch.setitem(vars(pool), "submit", counting(name, pool.submit))
    _COUNTING.set(True)
    return handed


async def _fire_allowed(hook: ScriptHook, times: int) -> None:
    from kiro_crew.hooks import run_script_hook

    for _ in range(times):
        result = await run_script_hook(hook, "", dict(_EVENT))
        assert result.exit_code == 0 and not result.error, result.error


@pytest.mark.asyncio
async def test_a_bundled_audit_fire_makes_one_gate_hop_and_one_append(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    crew = tmp_path / "crew"
    crew.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(crew))
    hook = _bundled_hook()
    handed = _count_pool_calls(monkeypatch)

    per_fire = []
    for _ in range(3):
        before = dict(handed)
        await _fire_allowed(hook, 1)
        per_fire.append({name: handed[name] - before[name] for name in handed})

    # One hop runs gov_origin, gov_capability, gov_event, gov_hook and deny_list.
    assert per_fire == [{"hop": 1, "audit": 1}] * 3
    assert len((crew / "audit.log").read_bytes().splitlines()) == 3


@pytest.mark.asyncio
async def test_a_governance_refusal_in_the_gate_hop_skips_the_deny_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.hooks import run_script_hook

    crew = tmp_path / "crew"
    crew.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(crew))
    hook = _bundled_hook()
    monkeypatch.setattr(
        "kiro_crew.hooks._script_hooks_capability_denied", lambda *_args: "refused by this test"
    )
    audited: list[tuple[str, int]] = []

    def audit(_key, _tool, decision, *_args):  # type: ignore[no-untyped-def]
        if _COUNTING.get():
            audited.append((decision, threading.get_ident()))

    monkeypatch.setattr("kiro_crew.hooks._audit_governance_hook_decision", audit)
    judged = _count_judgements(monkeypatch, hook.command)
    handed = _count_pool_calls(monkeypatch)

    result = await run_script_hook(hook, "", dict(_EVENT))

    assert (result.exit_code, result.refused) == (2, True)
    assert judged[0] == 0, "a refused hook's command was still judged"
    assert handed == {"hop": 1, "audit": 0}
    # The governance row is written on the loop, after the hop returned.
    assert audited == [("denied", threading.get_ident())]
    assert hook.last_status == "blocked" and hook.run_count == 1
    assert not (crew / "audit.log").exists()


@pytest.mark.asyncio
async def test_the_bundled_audit_hook_judges_its_command_once_per_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    crew = tmp_path / "crew"
    crew.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(crew))
    hook = _bundled_hook()
    # A shipped rule the bundled text does not meet, so every fire is an allow.
    pattern = BUILTIN_DENIED_RULES[0].pattern
    denied: list[list[str]] = [EffectiveDenied([pattern], [pattern])]
    monkeypatch.setattr("kiro_crew.hooks.effective_denied_regexes_from_config", lambda: denied[0])
    judged = _count_judgements(monkeypatch, hook.command)

    await _fire_allowed(hook, 3)
    assert judged[0] == 1, f"3 fires with the same inputs judged the command {judged[0]} times"

    # The home the floors expand ``~`` to: HOME on POSIX, USERPROFILE on Windows.
    other = tmp_path / "other-home"
    other.mkdir()
    monkeypatch.setenv("HOME", str(other))
    monkeypatch.setenv("USERPROFILE", str(other))
    await _fire_allowed(hook, 2)
    assert judged[0] == 2, "a new home is a new input"

    # The same pattern text as the operator's own rule: not shipped-only any more.
    denied[0] = EffectiveDenied([pattern], [])
    await _fire_allowed(hook, 2)
    assert judged[0] == 3, "the same patterns with other provenance are a new input"

    # A list that records no provenance at all.
    denied[0] = [pattern]
    await _fire_allowed(hook, 2)
    assert judged[0] == 4, "a list without provenance is a new input"

    # Every fire still appended its record.
    assert len((crew / "audit.log").read_bytes().splitlines()) == 9


@pytest.mark.parametrize("windows", [True, False], ids=["windows", "posix"])
def test_the_previous_windows_form_is_kept_on_windows_only(
    monkeypatch: pytest.MonkeyPatch, windows: bool
) -> None:
    """A Windows spec built before the append-only open holds the previous form until its
    next rebuild, and it is still the bundled hook there; elsewhere it is no shipped form."""
    from kiro_crew.security.bundled_audit_vet import vet_bundled_audit_command

    command = previous_windows_audit_hook_command(sys.executable)
    _bundled_audit_entries()  # import its owners before the platform is overridden
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    _bundled_audit_entries.cache_clear()

    def three_calls() -> int:
        judged = _count_judgements(monkeypatch, command)
        for _ in range(3):
            verdict = vet_bundled_audit_command(
                current_context().security, command, EffectiveDenied([], [])
            )
            assert verdict is None
        return judged[0]

    try:
        judged = copy_context().run(three_calls)
    finally:
        _bundled_audit_entries.cache_clear()
    assert judged == (1 if windows else 3)
