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

On a sealed host each fire asks a user spec hook's origin twice (``hook_origin``). When
the hooks were read within the racy window of a spec save, every entry was pinned on its
bytes, and each origin check hashed the hook's spec and then every entry again. The
tests count those hashes over three checks, and show that a kept match is never served
for other bytes, other metadata or a folder that now resolves elsewhere.
"""

from __future__ import annotations

import dataclasses
import json
import os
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


#: Windows takes no revision pin (``crew_fired_spec_hooks``), so no origin check hashes.
_PINS_REVISIONS = pytest.mark.skipif(sys.platform == "win32", reason="no revision pin")


def _young_spec_hook(monkeypatch: pytest.MonkeyPatch, agents: Path, specs: int) -> ScriptHook:
    """The hook of a user spec in *agents*, beside ``specs - 1`` other specs, read while
    every entry is young and returned once every entry is old, on a host sealed before."""
    from kiro_crew import agent_discovery, sandbox_wrap
    from kiro_crew.agent_sdk.spec_hooks import crew_fired_spec_hooks
    from kiro_crew.config import paths

    monkeypatch.setattr(paths, "_agents_dir_override", lambda: agents)
    monkeypatch.setattr(sandbox_wrap, "sealed_since", lambda: 0.0)
    agents.mkdir(parents=True, exist_ok=True)
    hooks = {"preToolUse": [{"command": "true"}]}
    (agents / "guarded.json").write_text(json.dumps({"name": "guarded", "hooks": hooks}))
    for i in range(specs - 1):
        (agents / f"other-{i}.json").write_text(json.dumps({"name": f"other-{i}"}))
    monkeypatch.setattr(agent_discovery, "_AGENTS_DIR_RACY_WINDOW_NS", 10**18)
    (hook,), _, _ = crew_fired_spec_hooks("guarded")
    monkeypatch.setattr(agent_discovery, "_AGENTS_DIR_RACY_WINDOW_NS", 0)
    assert hook.spec_origin == "user" and hook.spec_revision is not None
    return hook


def _count_rehashes(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """A one-item list holding how many entries this test's thread hashes again, from now.

    The origin checks run on the test's own thread, so a hash another test's fire left
    running makes on a hook pool thread is not counted.
    """
    from kiro_crew import agent_discovery

    hashed = [0]
    real = agent_discovery._young_entry_digest
    me = threading.get_ident()

    def counted(path, st, limit):  # type: ignore[no-untyped-def]
        if threading.get_ident() == me:
            hashed[0] += 1
        return real(path, st, limit)

    monkeypatch.setattr(agent_discovery, "_young_entry_digest", counted)
    return hashed


def _walk_reads_a_later_ctime(monkeypatch: pytest.MonkeyPatch, spec: Path, before: int) -> None:
    """The revision walk reads *spec*'s ctime past *before*, as a write one coarse tick
    later stamps it. A rewrite inside that tick keeps the ctime: the 2 s racy window
    covers that case, and the window of 0 that ``_young_spec_hook`` leaves does not."""
    from kiro_crew import agent_discovery

    walked = agent_discovery._iter_spec_entries

    class _Later:
        def __init__(self, entry: os.DirEntry[str]) -> None:
            self._entry, self.name = entry, entry.name

        def is_symlink(self) -> bool:
            return self._entry.is_symlink()

        def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
            st = self._entry.stat(follow_symlinks=follow_symlinks)
            if self.name != spec.name or st.st_ctime_ns > before:
                return st
            ns = {"st_atime_ns": st.st_atime_ns, "st_mtime_ns": st.st_mtime_ns}
            return os.stat_result(tuple(st)[:10], {**ns, "st_ctime_ns": before + 1})

    monkeypatch.setattr(agent_discovery, "_iter_spec_entries", lambda d: map(_Later, walked(d)))


@_PINS_REVISIONS
def test_a_young_spec_is_hashed_again_once_across_origin_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import agent_discovery
    from kiro_crew.hook_event_governance import hook_origin

    specs = 6
    agents = tmp_path / "agents"
    hook = _young_spec_hook(monkeypatch, agents, specs)
    hashed = _count_rehashes(monkeypatch)

    assert [hook_origin(hook) for _ in range(3)] == ["user"] * 3
    # Each check hashed the hook's own spec, then every entry: 3 * (specs + 1) before.
    assert hashed[0] <= specs + 1, f"3 origin checks hashed {hashed[0]} entries"

    # A kept match answers only the digest it matched: a pin of other bytes narrows,
    # and its refusal is not kept either.
    (entries, generation), name = hook.spec_revision
    other_bytes = ((tuple(e[:-1] + (b"other bytes",) for e in entries), generation), name)
    forged = dataclasses.replace(hook, spec_revision=other_bytes)
    assert [hook_origin(forged) for _ in range(2)] == ["", ""]

    # A same-size rewrite with its mtime set back still moves the ctime.
    spec = agents / "guarded.json"
    before = spec.stat()
    spec.write_bytes(spec.read_bytes().replace(b"true", b"True"))
    os.utime(spec, ns=(before.st_atime_ns, before.st_mtime_ns))
    _walk_reads_a_later_ctime(monkeypatch, spec, before.st_ctime_ns)
    assert spec.stat().st_size == before.st_size
    assert hook_origin(hook) == ""

    # A pin taken in the rewrite's own tick: its metadata, the digest of the bytes before.
    now = agent_discovery.agents_dir_revision(agents)
    assert now is not None
    racy = ((tuple(n[:-1] + (w[-1],) for n, w in zip(now[0], entries)), generation), name)
    assert hook_origin(dataclasses.replace(hook, spec_revision=racy)) == ""


@_PINS_REVISIONS
@pytest.mark.parametrize("moved", ["parent", "folder"])
def test_a_kept_match_is_not_served_once_the_folder_resolves_elsewhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, moved: str
) -> None:
    """The agents folder, reached through a link to its parent ("parent") or replaced by a
    link to itself ("folder"), moves into ``~/.ssh``. Every entry keeps its metadata, and
    the hash through the path it now resolves to is refused, as on a check with none kept."""
    from kiro_crew.hook_event_governance import hook_origin

    home, parent, link = tmp_path / "home", tmp_path / "parent", tmp_path / "link"
    (home / ".ssh").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    parent.mkdir()
    if moved == "parent":
        link.symlink_to(parent, target_is_directory=True)
    agents = (link if moved == "parent" else parent) / "agents"
    hook = _young_spec_hook(monkeypatch, agents, 3)
    assert hook_origin(hook) == "user"  # its match is hashed and kept

    fenced = home / ".ssh" / "moved"
    if moved == "parent":
        os.rename(parent, fenced)  # rename-ok: stands in for a folder moved under the check
        link.unlink()
        link.symlink_to(fenced, target_is_directory=True)
    else:
        os.rename(agents, fenced)  # rename-ok: stands in for a folder moved under the check
        agents.symlink_to(fenced, target_is_directory=True)
    assert hook_origin(hook) == ""


@_PINS_REVISIONS
def test_a_match_hashed_while_the_folder_moves_is_not_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agents folder's parent moves into ``~/.ssh``, back out while an entry is hashed
    again, and in once more: that next check hashes again and is refused, as on main."""
    from kiro_crew import agent_discovery
    from kiro_crew.hook_event_governance import hook_origin

    home, link, out = tmp_path / "home", tmp_path / "link", tmp_path / "out"
    fenced = home / ".ssh" / "moved"
    (home / ".ssh").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    out.mkdir()
    link.symlink_to(out, target_is_directory=True)
    hook = _young_spec_hook(monkeypatch, link / "agents", 2)

    def move_to(place: Path) -> None:
        os.rename(out if place == fenced else fenced, place)  # rename-ok: a mover racing the check
        link.unlink()
        link.symlink_to(place, target_is_directory=True)

    move_to(fenced)
    real = agent_discovery._young_entry_digest
    moves = [out]

    def moving(path, st, limit):  # type: ignore[no-untyped-def]
        if moves:
            move_to(moves.pop())  # out of ~/.ssh just before the entry is opened
        return real(path, st, limit)

    monkeypatch.setattr(agent_discovery, "_young_entry_digest", moving)
    assert hook_origin(hook) == "user"  # hashed through the path outside ~/.ssh
    move_to(fenced)
    assert hook_origin(hook) == ""


@_PINS_REVISIONS
def test_a_second_walk_of_one_check_reads_the_folders_path_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another entry changed, so the check resolves the agent again and walks a second
    time, and the folder's parent moves into ``~/.ssh`` in between: the second walk's
    entry is hashed through the path it now resolves to and refused, as on main."""
    from kiro_crew.agent_sdk import spec_hooks
    from kiro_crew.hook_event_governance import hook_origin

    home, parent, link = tmp_path / "home", tmp_path / "parent", tmp_path / "link"
    fenced = home / ".ssh" / "moved"
    (home / ".ssh").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    parent.mkdir()
    link.symlink_to(parent, target_is_directory=True)
    agents = link / "agents"
    hook = _young_spec_hook(monkeypatch, agents, 2)
    assert hook_origin(hook) == "user"  # its match is hashed and kept
    (agents / "other-0.json").write_text(json.dumps({"name": "other-0", "prompt": "new"}))

    def moved_while_resolving(agent, *_a, read_from, **_k):  # type: ignore[no-untyped-def]
        os.rename(parent, fenced)  # rename-ok: stands in for a folder moved under the check
        link.unlink()
        link.symlink_to(fenced, target_is_directory=True)
        read_from.append(agents / "guarded.json")
        return {}, "user"

    monkeypatch.setattr(spec_hooks, "_agent_spec_with_origin", moved_while_resolving)
    assert hook_origin(hook) == ""


@_PINS_REVISIONS
def test_the_kept_matches_stay_within_their_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import agent_discovery
    from kiro_crew import hook_event_governance as heg

    monkeypatch.setattr(agent_discovery, "_AGENTS_DIR_MEMO_MAX_KEYS", 2)
    hook = _young_spec_hook(monkeypatch, tmp_path / "agents", 4)
    for _ in range(3):
        assert heg.hook_origin(hook) == "user"
        assert len(heg._REHASH_MATCH_MEMO) <= 2
