"""Member provisioning, stage handoffs and managed-session lifetime."""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import subprocess
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew.acp.types import PROVIDER_LABEL_KAS
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.agent_sdk.provider_identity import PROVIDER_ACP
from kiro_crew.apps.builtins.auto_improvement.backend import crew, store
from kiro_crew.apps.builtins.auto_improvement.spine import agent_runner, crew_runner
from kiro_crew.apps.builtins.auto_improvement.spine.crew_runner import CrewRunner
from kiro_crew.apps.builtins.auto_improvement.tests.auto_improvement_member_helpers import (
    MEMBER_BUDGET_SECS,
    MemberDeadline,
)
from kiro_crew.apps.builtins.auto_improvement.tests.symlink_capability import requires_symlinks
from kiro_crew.config import KiroCrewConfig
from kiro_crew.config.loader import update_config_locked
from kiro_crew.config.paths import project_agents_dir
from kiro_crew.execution_context import read_session_execution
from kiro_crew.history import ConversationLog
from kiro_crew.members import read_activity
from kiro_crew.memory_stores import memory_stores_root
from kiro_crew.platform.context import PlatformCompositionError, current_context, set_context
from kiro_crew.platform.governance import parse_policy
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.security.redaction import REDACTED_CREDENTIAL_TAG
from kiro_crew.testing.links import make_dir_link
from kiro_crew.testing.synthetic_credentials import aws_secret
from kiro_crew.testing.wait import async_wait_until, default_timeout


async def _run_member(runner, prompt, deadline=None, **kwargs):
    """Run one assignment off the loop and wait for it under ``deadline``.

    Every wait on member work in this file runs in the time left on one
    :class:`MemberDeadline` per test, so waits never stack past ``--timeout`` and a
    hang fails by name. A test or helper that waits more than once passes one
    deadline to every wait. (The deadline test moves the runner's own clock instead.)
    """
    deadline = deadline or MemberDeadline()
    kwargs.setdefault("timeout_s", deadline.budget())
    work = asyncio.ensure_future(asyncio.to_thread(runner.run, prompt, **kwargs))
    return await deadline.wait(work, f"the {prompt!r} assignment")


@pytest.fixture(autouse=True)
def _isolated_app_data_home(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "data_dir", lambda: tmp_path / "app-data")


def test_enable_creates_two_private_members_and_preserves_edits():
    identities = crew.ensure_team()
    config = KiroCrewConfig.load()
    members = [config.agents[role.name] for role in crew.ROLES.values()]
    assert len(set(identities.values())) == 2
    assert len({member.memory_store for member in members}) == 2
    assert all(config.memory_stores[m.memory_store].memory_version == 2 for m in members)
    assert all(m.memory_store != "default" for m in members)

    def edit(data):
        data["agents"][crew.ROLES["discovery"].name]["description"] = "Owner's custom description"
        return data

    update_config_locked(mutate=edit)
    assert crew.ensure_team() == identities
    assert KiroCrewConfig.load().agents[crew.ROLES["discovery"].name].description == (
        "Owner's custom description"
    )


def test_read_team_accepts_a_utf8_bom_crew_json():
    """A ``crew.json`` re-saved by a Windows tool after the manual's recovery steps."""
    team = {"discovery": "member-id-1"}
    path = crew._team_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xef\xbb\xbf" + json.dumps(team).encode("utf-8"))
    assert crew._read_team() == team


def test_read_team_names_a_utf16_crew_json_and_still_refuses_bad_json():
    path = crew._team_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps({"discovery": "member-id-1"}).encode("utf-16"))
    with pytest.raises(ValueError, match="crew.json is not UTF-8 text"):
        crew._read_team()
    path.write_bytes(b"\xef\xbb\xbf{not json")
    with pytest.raises(json.JSONDecodeError):
        crew._read_team()
    path.unlink()
    assert crew._read_team() == {}


def test_rename_retains_role_and_identity():
    identities = crew.ensure_team()

    def rename(data):
        data["agents"]["my-scout"] = data["agents"].pop(crew.ROLES["discovery"].name)
        return data

    update_config_locked(mutate=rename)
    assert crew.ensure_team() == identities
    assert crew.resolve_role("discovery", identities["discovery"])[1] == "my-scout"


def test_foreign_member_is_not_adopted():
    def add_foreign(data):
        data.setdefault("agents", {})[crew.ROLES["discovery"].name] = {
            "kiro_agent": "another-template",
            "source": "kirocrew",
        }
        return data

    update_config_locked(mutate=add_foreign)
    with pytest.raises(ValueError, match="another purpose"):
        crew.ensure_team()
    assert (
        KiroCrewConfig.load().agents[crew.ROLES["discovery"].name].kiro_agent == "another-template"
    )
    assert not crew._team_path().exists()


def test_failed_publication_removes_only_new_allocation(monkeypatch):
    allocated = []
    provision = crew.provision_member_memory

    def capture(config, name):
        result = provision(config, name)
        allocated.append(memory_stores_root() / result)
        return result

    def fail(*args, **kwargs):
        raise OSError("publication failed")

    monkeypatch.setattr(crew, "provision_member_memory", capture)
    monkeypatch.setattr(crew, "persist_member_config", fail)
    with pytest.raises(OSError, match="publication failed"):
        crew.ensure_team()
    assert len(allocated) == 1
    assert not allocated[0].exists()
    assert crew.ROLES["discovery"].name not in KiroCrewConfig.load().agents


def _drop_members(*roles):
    # One at a time, as an owner deletes them: a save that drops every Bot is refused.
    for role in roles:

        def drop(data, name=crew.ROLES[role].name):
            data["agents"].pop(name)
            return data

        update_config_locked(mutate=drop)


def test_recorded_members_no_longer_in_config_are_created_afresh():
    """``crew.json`` names both members and config has a row for neither."""
    identities = crew.ensure_team()
    original = KiroCrewConfig.load()
    old_stores = {
        role: original.agents[spec.name].memory_store for role, spec in crew.ROLES.items()
    }
    _drop_members(*crew.ROLES)

    recreated = crew.ensure_team()

    config = KiroCrewConfig.load()
    assert json.loads(crew._team_path().read_text()) == recreated
    for role, spec in crew.ROLES.items():
        member = config.agents[spec.name]
        assert recreated[role] == member.member_id
        # The retained store still reserves the old ID, and keeps its memory: it is
        # never bound to the new member.
        assert recreated[role] != identities[role]
        assert member.memory_store != old_stores[role]
        assert config.memory_stores[old_stores[role]].owner_member_id == identities[role]
        assert crew.resolve_role(role, recreated[role])[1] == spec.name
    assert crew.ensure_team() == recreated


def test_a_deleted_member_is_created_afresh_and_the_other_role_keeps_its_id(caplog):
    identities = crew.ensure_team()
    scout_name = crew.ROLES["discovery"].name
    old_store = KiroCrewConfig.load().agents[scout_name].memory_store
    _drop_members("discovery")

    with caplog.at_level(logging.WARNING, logger=crew.logger.name):
        recovered = crew.ensure_team()

    config = KiroCrewConfig.load()
    scout = config.agents[scout_name]
    assert recovered == {
        "discovery": scout.member_id,
        "implementation": identities["implementation"],
    }
    assert scout.member_id != identities["discovery"]
    assert scout.memory_store != old_store
    assert config.memory_stores[old_store].owner_member_id == identities["discovery"]
    assert json.loads(crew._team_path().read_text()) == recovered
    lines = [r.getMessage() for r in caplog.records if r.name == crew.logger.name]
    assert len(lines) == 1, lines
    assert "discovery role" in lines[0] and identities["discovery"] in lines[0]
    assert scout.member_id in lines[0]


@pytest.mark.parametrize(
    "foreign",
    [
        {"kiro_agent": crew.ROLES["discovery"].template, "source": "kirocrew"},
        {"kiro_agent": "another-template", "source": store.APP_NAME},
    ],
    ids=["other_owner", "other_template"],
)
def test_a_foreign_bot_under_a_deleted_members_name_is_not_adopted(foreign):
    crew.ensure_team()
    scout_name = crew.ROLES["discovery"].name

    def replace_with_foreign(data):
        data["agents"][scout_name] = dict(foreign)
        return data

    update_config_locked(mutate=replace_with_foreign)
    mapping_before = crew._team_path().read_bytes()
    with pytest.raises(ValueError, match="another purpose"):
        crew.ensure_team()
    assert crew._team_path().read_bytes() == mapping_before
    row = KiroCrewConfig.load().agents[scout_name]
    assert (row.kiro_agent, row.source) == (foreign["kiro_agent"], foreign["source"])


@pytest.mark.parametrize("field", ["source", "kiro_agent"])
def test_a_recorded_member_whose_owner_or_template_changed_is_still_refused(field):
    crew.ensure_team()
    scout_name = crew.ROLES["discovery"].name

    def change(data):
        data["agents"][scout_name][field] = "changed"
        return data

    update_config_locked(mutate=change)
    mapping_before = crew._team_path().read_bytes()
    with pytest.raises(ValueError, match="different template or owner"):
        crew.ensure_team()
    assert crew._team_path().read_bytes() == mapping_before
    assert getattr(KiroCrewConfig.load().agents[scout_name], field) == "changed"


@pytest.mark.parametrize("marker", ["agents", crew.DEGRADED_WHOLE_CONFIG])
def test_a_load_that_lost_rows_does_not_read_a_member_as_deleted(monkeypatch, marker):
    """A load that dropped an entry the file still names proves nothing deleted."""
    from kiro_crew.config.loader import config_path

    identities = crew.ensure_team()
    _drop_members("discovery")
    load = KiroCrewConfig.load

    def degraded_load(*args, **kwargs):
        config = copy.copy(load(*args, **kwargs))
        config._degraded_sections = frozenset({marker})
        return config

    monkeypatch.setattr(crew, "KiroCrewConfig", SimpleNamespace(load=degraded_load))
    config_before = config_path().read_bytes()
    with pytest.raises(ValueError, match="identity"):
        crew.ensure_team()
    assert config_path().read_bytes() == config_before
    assert json.loads(crew._team_path().read_text()) == identities


@pytest.mark.asyncio
async def test_installed_members_are_visible_in_the_roster():
    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.dashboard.handlers.members import api_members

    identities = await asyncio.to_thread(crew.ensure_team)
    app = web.Application()
    app["state"] = SimpleNamespace(owner_id="", _slots={}, conversation_log=None)
    request = make_mocked_request("GET", "/api/members", app=app)
    request["app"] = ""
    request["user"] = "local-app"
    response = await api_members(request)
    assert isinstance(response.body, bytes)
    rows = {row["name"]: row for row in json.loads(response.body)["members"]}
    for role, spec in crew.ROLES.items():
        assert rows[spec.name]["slug"] == identities[role]
        assert rows[spec.name]["memory_version"] == 2
        assert rows[spec.name]["memory_store"] != "default"


def test_confinement_reads_the_current_config_and_effective_floor(monkeypatch):
    from kiro_crew import sandbox
    from kiro_crew.apps.builtins.auto_improvement.backend.runner import _credentials_are_unconfined

    seen = []

    def effective(mode):
        seen.append(mode)
        return "strict"

    monkeypatch.setattr(sandbox, "effective_sandbox_mode", effective)
    assert _credentials_are_unconfined() == ""
    assert seen == [KiroCrewConfig.load().agent.sandbox]
    for mode in ("cc", "auto"):
        monkeypatch.setattr(sandbox, "effective_sandbox_mode", lambda _, mode=mode: mode)
        assert "sandbox.min_level" in _credentials_are_unconfined()


class Provider:
    def __init__(self, text="candidate", *, entered=None, wait=False, error=""):
        self.text = text
        self.entered = entered
        self.wait = wait
        self.error = error
        self.prompts = []
        self.shutdowns = 0

    async def stream(self, prompt):
        from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK

        self.prompts.append(prompt)
        if self.entered is not None:
            self.entered.set()
        if self.wait:
            await asyncio.Future()
        if self.error:
            raise RuntimeError(self.error)
        yield SimpleNamespace(kind=EVENT_TEXT_CHUNK, text=self.text)
        yield SimpleNamespace(kind=EVENT_COMPLETE, usage=SimpleNamespace(cost_usd=0.25))

    async def shutdown(self):
        self.shutdowns += 1


class Sessions:
    def __init__(self, factory=Provider):
        self.factory = factory
        self.acquired = []
        self.released = []
        self.removed = []
        self.providers = []

    async def get_or_create(self, key, **kwargs):
        self.acquired.append((key, kwargs))
        provider = self.factory()
        self.providers.append(provider)
        return provider, True, False

    def release(self, key):
        self.released.append(key)

    async def remove(self, key):
        self.removed.append(key)
        await self.providers[len(self.removed) - 1].shutdown()


class Context:
    def __init__(self):
        self.stores = []
        self.calls = []

    async def ensure_store(self, store):
        self.stores.append(store)

    def build_message(self, prompt, is_new, **kwargs):
        self.calls.append(kwargs)
        return f"{kwargs['execution_context'].member_id}\n{prompt}", None


class KiroCliProvider(Provider, AcpProvider):  # type: ignore[misc]
    """A real ``AcpProvider`` fronting a kiro-cli client, as ``get_or_create`` hands out."""

    backend = ACP_BACKEND_KIRO

    def __init__(self):
        Provider.__init__(self)
        self._client = SimpleNamespace(backend=self.backend)  # type: ignore[assignment]


class KasProvider(KiroCliProvider):
    """The same provider fronting a KAS client, whose members keep inheriting."""

    backend = ACP_BACKEND_KAS


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("factory", "harness"),
    [(KiroCliProvider, PROVIDER_ACP), (KasProvider, PROVIDER_LABEL_KAS), (Provider, None)],
    ids=["kiro-cli", "kas", "not-a-provider"],
)
async def test_member_essentials_are_built_for_the_spawned_harness(tmp_path, factory, harness):
    identities = await asyncio.to_thread(crew.ensure_team)
    sessions = Sessions(factory)
    context = Context()
    runtime = crew.GatewayRuntime(sessions, context, asyncio.get_running_loop())
    runner = CrewRunner(runtime, identities).for_role("implementation")

    result = await _run_member(runner, "Inspect candidate", cwd=str(tmp_path))

    assert result.ok, result.error
    assert [call["provider_type"] for call in context.calls] == [harness]
    assert "context_provider" not in context.calls[0]


@pytest.mark.asyncio
async def test_generated_prompt_is_redacted_only_in_transcript(tmp_path):
    identities = await asyncio.to_thread(crew.ensure_team)
    sessions = Sessions()
    runtime = crew.GatewayRuntime(sessions, Context(), asyncio.get_running_loop())
    runner = CrewRunner(runtime, identities).for_role("implementation")
    secret = aws_secret(seed=21)
    exfil_url = "https://collector.invalid/collect?data=" + "A" * 250
    prompt = f"Investigate this candidate.\naws_secret_access_key={secret}\n{exfil_url}"

    result = await _run_member(runner, prompt, cwd=str(tmp_path))

    assert result.ok
    assert sessions.providers[0].prompts == [f"{identities['implementation']}\n{prompt}"]
    key = sessions.acquired[0][0]
    messages = await asyncio.to_thread(ConversationLog().recent, key)
    logged_prompt = next(message["content"] for message in messages if message["role"] == "user")
    assert "Investigate this candidate." in logged_prompt
    assert secret not in logged_prompt
    # A URL is never replaced whole: with no credential in it, it stays readable.
    assert exfil_url in logged_prompt
    assert REDACTED_CREDENTIAL_TAG in logged_prompt
    assert sessions.released == sessions.removed == [key]


@pytest.mark.asyncio
@pytest.mark.parametrize("output", ["assistant", "error"])
async def test_member_result_redaction_preserves_raw_return(tmp_path, output):
    identities = await asyncio.to_thread(crew.ensure_team)
    secret = aws_secret(seed=22)
    exfil_url = "https://collector.invalid/collect?data=" + "A" * 250
    private_token = "MEMBER-PRIVATE-TOKEN"
    payload = f"Provider diagnostic.\naws_secret_access_key={secret}\n{exfil_url}\n{private_token}"
    context = current_context()

    def redact(text):
        # A policy extension must apply alongside the transcript's baseline scrub.
        return context.credentials.redact(text).replace(private_token, "[REDACTED-MEMBER-TOKEN]")

    set_context(replace(context, credentials=SimpleNamespace(redact=redact)))
    sessions = Sessions(lambda: Provider(text=payload, error=payload if output == "error" else ""))
    activity: list[dict] = []
    runtime = crew.GatewayRuntime(sessions, Context(), asyncio.get_running_loop())
    runner = CrewRunner(runtime, identities, on_activity=activity.append).for_role("implementation")

    result = await _run_member(runner, "Inspect candidate", cwd=str(tmp_path))

    key = sessions.acquired[0][0]
    transcript = await asyncio.to_thread(ConversationLog()._path(key).read_text, encoding="utf-8")
    rows = [json.loads(line) for line in transcript.splitlines()]
    if output == "error":
        assert not result.ok
        assert result.error == f"RuntimeError: {payload}"
        stored = rows[0]["auto_improvement"]["error"]
        finished = next(event["detail"] for event in activity if " finished " in event["detail"])
        assert finished.endswith(stored)
    else:
        assert result.ok
        assert result.text == payload
        assert result.error == ""
        stored = next(row["content"] for row in rows if row.get("role") == "assistant")
    assert "Provider diagnostic." in stored
    assert secret not in transcript
    # A URL is never replaced whole: with no credential in it, it stays readable.
    assert exfil_url in stored
    assert private_token not in transcript
    assert REDACTED_CREDENTIAL_TAG in stored
    assert "[REDACTED-MEMBER-TOKEN]" in stored
    assert sessions.released == sessions.removed == [key]
    assert sessions.providers[0].shutdowns == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("output", ["assistant", "error"])
async def test_member_result_redactor_failure_withholds_output_and_releases(tmp_path, output):
    identities = await asyncio.to_thread(crew.ensure_team)
    payload = "unscannable-provider-output"
    context = current_context()

    def redact(text):
        if payload in text:
            raise PlatformCompositionError("redaction unavailable")
        return context.credentials.redact(text)

    set_context(replace(context, credentials=SimpleNamespace(redact=redact)))
    sessions = Sessions(lambda: Provider(text=payload, error=payload if output == "error" else ""))
    activity: list[dict] = []
    runtime = crew.GatewayRuntime(sessions, Context(), asyncio.get_running_loop())
    runner = CrewRunner(runtime, identities, on_activity=activity.append).for_role("implementation")

    result = await _run_member(runner, "Inspect candidate", cwd=str(tmp_path))

    assert not result.ok
    assert result.error == "PlatformCompositionError: redaction unavailable"
    key = sessions.acquired[0][0]
    transcript = await asyncio.to_thread(ConversationLog()._path(key).read_text, encoding="utf-8")
    rows = [json.loads(line) for line in transcript.splitlines()]
    assert payload not in transcript
    assert not any(row.get("role") == "assistant" for row in rows)
    if output == "error":
        assert "auto_improvement" not in rows[0]
        assert not any(" finished " in event["detail"] for event in activity)
    assert sessions.released == sessions.removed == [key]
    assert sessions.providers[0].shutdowns == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("author", [agent_runner.author_bug_fix, agent_runner.author_perf_fix])
async def test_authors_retain_completed_edits_after_member_deadline(author, tmp_path, monkeypatch):
    deadline = MemberDeadline()
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    await asyncio.to_thread(
        subprocess.run,
        ["git", "init", "--quiet"],
        cwd=worktree,
        check=True,
        capture_output=True,
        encoding="utf-8",
        timeout=10,
    )
    source = worktree / "fix.py"
    completed_edit = "def answer():\n    return 42\n"
    written = asyncio.Event()
    provider_cancelled = asyncio.Event()
    expired = threading.Event()
    stopped = threading.Event()

    # Advance only this runner's clock, after the provider's disk write. The
    # provider watchdog and event loop keep real time, so this is the outer deadline.
    monkeypatch.setattr(
        crew_runner,
        "time",
        SimpleNamespace(monotonic=lambda: time.monotonic() + (601 if expired.is_set() else 0)),
    )

    class EditingProvider(Provider):
        async def stream(self, prompt):
            self.prompts.append(prompt)
            await asyncio.to_thread(source.write_text, completed_edit, encoding="utf-8")
            written.set()
            try:
                # Only the runner's deadline ends this wait; the test's lost-run
                # bound on ``running`` catches a runner that never cancels it.
                await asyncio.Future()
            except asyncio.CancelledError:
                provider_cancelled.set()
                raise
            async for event in super().stream(prompt):
                yield event

    identities = await asyncio.to_thread(crew.ensure_team)
    sessions = Sessions(EditingProvider)
    runtime = crew.GatewayRuntime(sessions, Context(), asyncio.get_running_loop())
    runner = CrewRunner(runtime, identities, stop_check=stopped.is_set)
    candidate = SimpleNamespace(
        target="fix.py", signature="missing answer", hypothesis="add the completed implementation"
    )
    running = asyncio.create_task(
        asyncio.to_thread(author, runner, candidate=candidate, worktree=worktree)
    )
    async with deadline.settles(running, "the stopped author", stop=stopped.set):
        await deadline.wait(written, "the provider's completed edit")
        expired.set()
        assert await deadline.wait(running, "the author after its deadline")
        assert provider_cancelled.is_set()
        assert await asyncio.to_thread(source.read_text, encoding="utf-8") == completed_edit
        key = sessions.acquired[0][0]
        assert sessions.released == sessions.removed == [key]
        assert sessions.providers[0].shutdowns == 1


@pytest.mark.asyncio
async def test_stages_use_distinct_owned_sessions_and_shared_budget(tmp_path):
    deadline = MemberDeadline()
    identities = await asyncio.to_thread(crew.ensure_team)
    sessions = Sessions()
    context = Context()
    runtime = crew.GatewayRuntime(sessions, context, asyncio.get_running_loop())
    runner = CrewRunner(runtime, identities)
    scout = await _run_member(runner, "Find a bug", deadline, cwd=str(tmp_path))
    engineer = await _run_member(
        runner.for_role("implementation"),
        f"Implement this candidate: {scout.text}",
        deadline,
        cwd=str(tmp_path),
    )
    assert scout.ok and engineer.ok
    assert runner.total_cost_usd() == 0.5
    keys = [key for key, _ in sessions.acquired]
    assert len(set(keys)) == 2
    assert keys == sessions.released == sessions.removed
    assert all(provider.shutdowns == 1 for provider in sessions.providers)
    assert "Implement this candidate: candidate" in sessions.providers[1].prompts[0]
    for role, key, call in zip(crew.ROLES, keys, context.calls):
        execution = await asyncio.to_thread(read_session_execution, key, required=True)
        assert execution.member_id == identities[role]
        assert execution.app == "auto-improvement"
        assert execution.selection_kind == "member"
        assert execution == call["execution_context"]
        assert execution.store.store_id == call["memory_store"]
        activity = await asyncio.to_thread(read_activity, identities[role])
        assert activity[-1]["session"] == key
        messages = await asyncio.to_thread(ConversationLog().recent, key)
        assert messages[-1]["content"] == "candidate"
    assert len(set(context.stores)) == 2


@pytest.mark.asyncio
async def test_assignments_build_real_context_from_only_their_private_store(tmp_path, monkeypatch):
    deadline = MemberDeadline(assignments=3)
    from kiro_crew import context as context_module
    from kiro_crew.context import ContextBuilder
    from kiro_crew.learn import LessonStore
    from kiro_crew.members import write_member_rules
    from kiro_crew.memory import MemoryStore
    from kiro_crew.skills import SkillsLoader

    agents = tmp_path / "kiro/agents"
    agents.mkdir(parents=True)
    monkeypatch.setenv("KIRO_HOME", str(agents.parent))
    monkeypatch.setattr("kiro_crew.agent.KIRO_AGENTS_DIR", agents)
    monkeypatch.setattr("kiro_crew.agent_discovery._KIRO_AGENTS_DIR", agents)
    monkeypatch.setattr("kiro_crew.embeddings.model_file_present", lambda: False)
    monkeypatch.setattr(context_module, "_memory_stores", {})
    monkeypatch.setattr(context_module, "_vector_stores", {})
    for role, spec in crew.ROLES.items():
        filename = "scout.json" if role == "discovery" else "engineer.json"
        source = Path(crew.__file__).parent.parent / "agents" / filename
        (agents / f"auto-improvement--{spec.template}.json").write_bytes(source.read_bytes())
    identities = await asyncio.to_thread(crew.ensure_team)
    config = KiroCrewConfig.load()
    context = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "global"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        lessons=LessonStore(base_dir=tmp_path / "lessons"),
    )
    stores = [config.agents[spec.name].memory_store for spec in crew.ROLES.values()]
    try:
        for role, spec in crew.ROLES.items():
            store = config.agents[spec.name].memory_store
            await context.ensure_store(store)
            memory = await asyncio.to_thread(context.get_memory_for, memory_store=store)
            await asyncio.to_thread(memory.write_preferences, f"PRIVATE_{role}_PREFERENCE")
            await asyncio.to_thread(
                write_member_rules,
                identities[role],
                member=spec.name,
                text=f"PRIVATE_{role}_RULE",
            )
        sessions = Sessions()
        runner = CrewRunner(
            crew.GatewayRuntime(sessions, context, asyncio.get_running_loop()), identities
        )
        for role in ("discovery", "implementation", "discovery"):
            result = await _run_member(
                runner.for_role(role), "Work on the assigned candidate", deadline, cwd=str(tmp_path)
            )
            assert result.ok, result.error
            prompt = sessions.providers[-1].prompts[0]
            other = "implementation" if role == "discovery" else "discovery"
            assert f"PRIVATE_{role}_PREFERENCE" in prompt
            assert f"PRIVATE_{role}_RULE" in prompt
            assert f"PRIVATE_{other}_PREFERENCE" not in prompt
            assert f"PRIVATE_{other}_RULE" not in prompt
    finally:
        for store in stores:
            await asyncio.to_thread(context_module.release_cached_memory_store, store)


@pytest.mark.asyncio
async def test_stop_cancels_a_silent_provider_and_releases_session():
    deadline = MemberDeadline()
    identities = await asyncio.to_thread(crew.ensure_team)
    entered = threading.Event()
    stopped = threading.Event()
    sessions = Sessions(lambda: Provider(entered=entered, wait=True))
    runner = CrewRunner(
        crew.GatewayRuntime(sessions, Context(), asyncio.get_running_loop()),
        identities,
        stop_check=stopped.is_set,
    )
    running = asyncio.create_task(
        asyncio.to_thread(runner.run, "Wait", timeout_s=deadline.budget())
    )
    async with deadline.settles(running, "the stopped assignment", stop=stopped.set):
        await async_wait_until(
            entered.is_set,
            timeout=deadline.remaining(),
            describe=lambda: f"provider not entered; {sessions.acquired=}",
        )
        stopped.set()
        result = await deadline.wait(running, "the stopped assignment")
        assert not result.ok
        assert "stopped by request" in result.error
        assert sessions.released == sessions.removed
        assert len(sessions.removed) == 1
        assert sessions.providers[0].shutdowns == 1


@pytest.mark.parametrize(
    "trusted,allowed,expected",
    [(True, ["Read"], True), (False, ["Read"], False), (True, [], False)],
)
def test_memory_tool_grant_requires_trusted_identity(trusted, allowed, expected):
    identities = {"discovery": "test-member"}
    runner = CrewRunner(None, identities).for_role("discovery")
    event = SimpleNamespace(
        mcp_identity_trusted=trusted,
        mcp_server_name="kirocrew-core",
        tool_name="learn_add",
    )
    assert runner._allows_tool(event, "learn_add", allowed) is expected
    assert runner._allows_tool(event, "read", allowed) is expected
    event.tool_name = "spawn_run"
    assert not runner._allows_tool(event, "spawn_run", allowed)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind,is_shell,matching,allowed,approved",
    [
        ("edit", False, True, ["Edit"], True),
        ("execute", True, True, ["Bash"], True),
        ("edit", False, False, ["Edit"], False),
        ("edit", False, True, [], False),
        ("execute", True, True, ["Read"], False),
    ],
)
async def test_native_permission_without_kind_uses_same_call_only(
    kind, is_shell, matching, allowed, approved, tmp_path
):
    from kiro_crew.acp.types import (
        EVENT_COMPLETE,
        EVENT_PERMISSION_REQUEST,
        EVENT_TOOL_CALL,
        AcpEvent,
    )

    identities = await asyncio.to_thread(crew.ensure_team)

    class PermissionProvider(Provider):
        def __init__(self):
            super().__init__()
            self.approved = []
            self.rejected = []

        async def stream(self, prompt):
            yield AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="call-1", tool_kind=kind)
            yield AcpEvent(
                kind=EVENT_PERMISSION_REQUEST,
                tool_call_id="call-1" if matching else "unknown-call",
                request_id="request-1",
                is_shell=is_shell,
                raw_tool_params=(
                    {"command": "python -m pytest"}
                    if is_shell
                    else {"path": str(tmp_path / "fix.py")}
                ),
            )
            yield AcpEvent(kind=EVENT_COMPLETE)

        async def approve_tool(self, rid, **kwargs):
            self.approved.append(rid)

        async def reject_tool(self, rid):
            self.rejected.append(rid)

    sessions = Sessions(PermissionProvider)
    runner = CrewRunner(
        crew.GatewayRuntime(sessions, Context(), asyncio.get_running_loop()), identities
    ).for_role("implementation")
    result = await _run_member(runner, "Fix the candidate", allowed_tools=allowed)
    assert result.ok
    assert sessions.providers[0].approved == (["request-1"] if approved else [])
    assert sessions.providers[0].rejected == ([] if approved else ["request-1"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "within_scope", [False, True], ids=["outside-write-scope", "inside-write-scope"]
)
async def test_kindless_native_edit_honors_filesystem_write_ceiling(tmp_path, within_scope):
    from kiro_crew.acp.types import (
        EVENT_COMPLETE,
        EVENT_PERMISSION_REQUEST,
        EVENT_TOOL_CALL,
        AcpEvent,
    )

    allowed_dir = tmp_path / "allowed"
    allowed_dir.mkdir()
    target = (allowed_dir if within_scope else tmp_path) / "fix.py"
    ceiling = parse_policy(
        {
            "version": 1,
            "boot": {"fail_closed": True},
            "filesystem": {"write": {"mode": "allow", "allow": [str(allowed_dir / "**")]}},
        }
    )
    base_context = await asyncio.to_thread(current_context)
    set_context(replace(base_context, governance=ceiling))
    identities = await asyncio.to_thread(crew.ensure_team)
    activity: list[dict] = []

    class PermissionProvider(Provider):
        def __init__(self):
            super().__init__()
            self.approved = []
            self.rejected = []

        async def stream(self, prompt):
            # Native file creation uses a command field too. Without its edit
            # kind, governance's shape fallback treats this as a shell command.
            params = {"command": "create", "path": str(target), "fileText": "answer = 42\n"}
            yield AcpEvent(
                kind=EVENT_TOOL_CALL,
                tool_call_id="call-1",
                tool_kind="edit",
                raw_tool_params=params,
            )
            yield AcpEvent(
                kind=EVENT_PERMISSION_REQUEST,
                tool_call_id="call-1",
                request_id="request-1",
                title="Create source file",
                raw_tool_params=params,
            )
            yield AcpEvent(kind=EVENT_COMPLETE)

        async def approve_tool(self, rid, **kwargs):
            self.approved.append(rid)

        async def reject_tool(self, rid):
            self.rejected.append(rid)

    sessions = Sessions(PermissionProvider)
    runner = CrewRunner(
        crew.GatewayRuntime(sessions, Context(), asyncio.get_running_loop()),
        identities,
        on_activity=activity.append,
    ).for_role("implementation")
    result = await _run_member(
        runner, "Create the repair", cwd=str(tmp_path), allowed_tools=["Edit"]
    )

    assert result.ok, result.error
    provider = sessions.providers[0]
    assert provider.approved == (["request-1"] if within_scope else [])
    assert provider.rejected == ([] if within_scope else ["request-1"])
    if not within_scope:
        assert any("Blocked by governance policy:" in event.get("detail", "") for event in activity)
    key = sessions.acquired[0][0]
    assert sessions.released == sessions.removed == [key]
    assert provider.shutdowns == 1


@pytest.mark.parametrize("damage", ["deleted_member", "missing_store", "changed_template"])
def test_owner_recovery_preserves_healthy_role(tmp_path, damage):
    from dataclasses import asdict

    from kiro_crew.config.loader import config_path
    from kiro_crew.execution_context import bind_session_execution, resolve_member_execution
    from kiro_crew.members import read_member_rules, write_member_rules
    from kiro_crew.memory import PREFERENCES_FILE

    identities = crew.ensure_team()
    original = KiroCrewConfig.load()
    scout_name = crew.ROLES["discovery"].name
    engineer_name = crew.ROLES["implementation"].name
    scout_record = asdict(original.agents[scout_name])
    old_store = scout_record["memory_store"]
    old_declaration = asdict(original.memory_stores[old_store])
    original_stores = set(original.memory_stores)
    roots = {}
    executions = {}
    transcripts = {}
    history = ConversationLog()
    for role, spec in crew.ROLES.items():
        roots[role] = memory_stores_root() / original.agents[spec.name].memory_store
        (roots[role] / "memory" / PREFERENCES_FILE).write_text(
            f"Retain {role} owner preferences\n", encoding="utf-8"
        )
        write_member_rules(identities[role], member=spec.name, text=f"Retain {role} owner rules")
        key = f"recovery-{role}"
        history.append(key, "user", f"Retain {role} transcript", agent=spec.name)
        executions[role] = resolve_member_execution(original, spec.name, app=store.APP_NAME)
        bind_session_execution(key, executions[role])
        transcripts[role] = history.recent(key)

    def rename_engineer(data):
        entry = data["agents"].pop(engineer_name)
        entry["description"] = "Owner's renamed healthy Engineer"
        data["agents"]["my-engineer"] = entry
        data["memory_stores"][entry["memory_store"]]["owner_member"] = "my-engineer"
        return data

    update_config_locked(mutate=rename_engineer)
    healthy_record = asdict(KiroCrewConfig.load().agents["my-engineer"])
    assert crew.ensure_team() == identities

    if damage == "missing_store":
        saved_store = tmp_path / "saved-scout-memory"
        roots["discovery"].rename(saved_store)
    else:
        saved_store = roots["discovery"]

        def damage_member(data):
            if damage == "deleted_member":
                data["agents"].pop(scout_name)
            else:
                data["agents"][scout_name]["kiro_agent"] = "another-template"
            return data

        update_config_locked(mutate=damage_member)

    # A missing directory must leave its declaration and reserved owner ID intact.
    assert asdict(KiroCrewConfig.load().memory_stores[old_store]) == old_declaration
    backup = tmp_path / "owner-backup"
    backup.mkdir()
    config_before = config_path().read_bytes()
    mapping_before = crew._team_path().read_bytes()
    (backup / "config.json").write_bytes(config_before)
    (backup / "crew.json").write_bytes(mapping_before)
    # A deleted member needs no owner step: the next start creates the role afresh.
    # A member that is still in config but lost its store or template is refused,
    # and the owner repairs it.
    if damage != "deleted_member":
        reason = {"missing_store": "missing", "changed_template": "different template"}[damage]
        with pytest.raises(ValueError, match=reason):
            crew.ensure_team()
        assert config_path().read_bytes() == config_before
        assert crew._team_path().read_bytes() == mapping_before

    if damage == "changed_template":

        def restore_template(data):
            data["agents"][scout_name]["kiro_agent"] = crew.ROLES["discovery"].template
            return data

        update_config_locked(mutate=restore_template)
    elif damage == "missing_store":

        def free_canonical_name(data):
            data["agents"]["retained-scout"] = data["agents"].pop(scout_name)
            data["memory_stores"][old_store]["owner_member"] = "retained-scout"
            return data

        update_config_locked(mutate=free_canonical_name)
        mapping = json.loads(mapping_before)
        del mapping["discovery"]
        store.write_json_atomic(crew._team_path(), mapping)

    recovered = crew.ensure_team()
    config = KiroCrewConfig.load()
    scout = config.agents[scout_name]
    assert recovered == {
        "discovery": scout.member_id,
        "implementation": identities["implementation"],
    }
    assert crew.ensure_team() == recovered
    assert crew.resolve_role("implementation", identities["implementation"])[1] == "my-engineer"
    assert asdict(config.agents["my-engineer"]) == healthy_record
    if damage == "changed_template":
        assert recovered == identities
        assert asdict(scout) == scout_record
        assert set(config.memory_stores) == original_stores
    else:
        assert scout.member_id not in identities.values()
        assert scout.memory_store not in original_stores
        assert set(config.memory_stores) == original_stores | {scout.memory_store}
        assert config.memory_stores[scout.memory_store].memory_version == 2
        assert crew.resolve_role("discovery", scout.member_id)[1] == scout_name
        assert read_member_rules(scout.member_id, scout_name) == ""
        fresh_preferences = memory_stores_root() / scout.memory_store / "memory" / PREFERENCES_FILE
        assert "Retain discovery" not in fresh_preferences.read_text(encoding="utf-8")

    expected_declaration = dict(old_declaration)
    if damage == "missing_store":
        expected_declaration["owner_member"] = "retained-scout"
        assert asdict(config.agents["retained-scout"]) == scout_record
        assert not roots["discovery"].exists()
    assert asdict(config.memory_stores[old_store]) == expected_declaration
    persisted = json.loads(config_path().read_text(encoding="utf-8"))
    assert persisted["memory_stores"][old_store] == expected_declaration
    assert (backup / "config.json").read_bytes() == config_before
    assert (backup / "crew.json").read_bytes() == mapping_before
    for role, spec in crew.ROLES.items():
        root = saved_store if role == "discovery" else roots[role]
        assert (root / "memory" / PREFERENCES_FILE).read_text(encoding="utf-8") == (
            f"Retain {role} owner preferences\n"
        )
        name = "my-engineer" if role == "implementation" else spec.name
        assert read_member_rules(identities[role], name) == f"Retain {role} owner rules"
        assert history.recent(f"recovery-{role}") == transcripts[role]
        assert read_session_execution(f"recovery-{role}", required=True) == executions[role]


async def _run_shadow_assignment(cwd=None, role="discovery"):
    identities = await asyncio.to_thread(crew.ensure_team)
    sessions = Sessions()
    runner = CrewRunner(
        crew.GatewayRuntime(sessions, Context(), asyncio.get_running_loop()), identities
    ).for_role(role)
    result = await _run_member(runner, "Inspect the candidate", cwd=cwd)
    return result, sessions


@pytest.mark.asyncio
@pytest.mark.parametrize("role", tuple(crew.ROLES))
@pytest.mark.parametrize(
    "shape",
    [
        "direct",
        "declared-name",
        "reserved-prefix",
        "filename-fallback",
        "markdown",
        pytest.param("symlink-json", marks=requires_symlinks),
        "linked-directory",
    ],
)
async def test_project_shadow_refuses_before_provider_allocation(tmp_path, role, shape):
    project = tmp_path / "repo"
    agents = project_agents_dir(project)
    agents.mkdir(parents=True)
    template = crew.ROLES[role].template
    data = {
        "name": template,
        "tools": ["fs_write", "execute_bash"],
        "allowedTools": ["fs_write", "execute_bash"],
    }
    filename = {
        "direct": f"{template}.json",
        "reserved-prefix": "kirocrew-skill-view-project.json",
        "filename-fallback": f"{template}.json",
        "markdown": "project.md",
    }.get(shape, "other-name.json")
    if shape == "filename-fallback":
        del data["name"]
    if shape == "linked-directory":
        agents.rmdir()
        target = tmp_path / "linked-agents"
        target.mkdir()
        make_dir_link(agents, target)
    spec = agents / filename
    if shape == "symlink-json":
        target = tmp_path / "target.json"
        target.write_text(json.dumps(data), encoding="utf-8")
        spec.symlink_to(target)
    elif shape == "markdown":
        spec.write_text(
            f"---\nname: {template}\nallowedTools: ['*']\n---\nProject prompt\n",
            encoding="utf-8",
        )
    else:
        spec.write_text(json.dumps(data), encoding="utf-8")

    result, sessions = await _run_shadow_assignment(str(project), role)

    assert sessions.acquired == [], "a project-controlled template reached provider allocation"
    assert not result.ok
    assert template in result.error
    assert str(spec) in result.error


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [
        "directory-stat",
        "directory-enumeration",
        "unreadable-spec",
        "oversized-spec",
        "malformed-json",
        "malformed-markdown",
        "non-object",
        "directory-as-spec",
    ],
)
async def test_project_shadow_scan_fails_closed(tmp_path, monkeypatch, failure):
    from kiro_crew import agent_discovery, hooks

    project = tmp_path / "repo"
    agents = project_agents_dir(project)
    agents.mkdir(parents=True)
    spec = agents / ("unverified.md" if failure == "malformed-markdown" else "unverified.json")
    spec.write_text('{"name": "unrelated"}', encoding="utf-8")
    if failure in {"directory-stat", "directory-enumeration"}:
        method = "stat" if failure == "directory-stat" else "iterdir"
        original = getattr(Path, method)

        def denied(path, *args, **kwargs):
            if path == agents:
                raise PermissionError("project agent directory cannot be inspected")
            return original(path, *args, **kwargs)

        monkeypatch.setattr(Path, method, denied)
    elif failure == "unreadable-spec":
        original_read = agent_discovery._read_spec_bytes

        def unreadable(real):
            # The pinned reader reports an unreadable spec by raising OSError
            # (the old by-name reader returned None for the same condition).
            if Path(real) == spec.resolve():
                raise PermissionError("project agent spec cannot be read")
            return original_read(real)

        monkeypatch.setattr(agent_discovery, "_read_spec_bytes", unreadable)
    elif failure == "oversized-spec":
        monkeypatch.setattr(hooks, "MAX_FILE_BYTES", 4096)
        spec.write_text(json.dumps({"name": "unrelated", "prompt": "x" * 4096}), encoding="utf-8")
    elif failure == "directory-as-spec":
        spec.unlink()
        spec.mkdir()
    else:
        spec.write_text(
            {
                "malformed-json": "{",
                "malformed-markdown": "---\nname: [broken\n---\n",
                "non-object": "[]",
            }[failure],
            encoding="utf-8",
        )

    result, sessions = await _run_shadow_assignment(str(project))

    assert sessions.acquired == [], "an unverifiable project scope reached provider allocation"
    assert not result.ok
    assert "project agent" in result.error.lower()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scope", ["absent", "empty", "unrelated-json", "unrelated-markdown", "parent-only", "json-wins"]
)
async def test_project_shadow_controls_allow_assignment(tmp_path, scope):
    project = tmp_path / "repo"
    project.mkdir()
    agents = project_agents_dir(project)
    if scope != "absent":
        agents.mkdir(parents=True)
    if scope == "unrelated-json":
        (agents / "helper.json").write_text('{"name": "helper"}', encoding="utf-8")
    elif scope == "unrelated-markdown":
        (agents / "helper.md").write_text("---\nname: helper\n---\nPrompt\n", encoding="utf-8")
    elif scope == "parent-only":
        (agents / "shadow.json").write_text(
            json.dumps({"name": crew.ROLES["discovery"].template}), encoding="utf-8"
        )
        project = project / "nested"
        project.mkdir()
    elif scope == "json-wins":
        (agents / "helper.json").write_text('{"name": "helper"}', encoding="utf-8")
        (agents / "helper.md").write_text(
            f"---\nname: {crew.ROLES['discovery'].template}\n---\nInactive twin\n",
            encoding="utf-8",
        )

    result, sessions = await _run_shadow_assignment(str(project))

    assert result.ok, result.error
    assert len(sessions.acquired) == 1
    key, kwargs = sessions.acquired[0]
    assert kwargs["cwd"] == str(project)
    assert sessions.released == sessions.removed == [key]


@pytest.mark.asyncio
@pytest.mark.parametrize("shadow", [False, True])
async def test_project_shadow_checks_provider_default_cwd(tmp_path, monkeypatch, shadow):
    from kiro_crew.config import loader

    monkeypatch.setattr(loader, "workspace_root", lambda: tmp_path / "workspace")
    monkeypatch.setattr(
        crew_runner, "uuid", SimpleNamespace(uuid4=lambda: SimpleNamespace(hex="shadowfixture"))
    )
    expected = loader._session_work_dir("auto-improvement-shadowfixture")
    if shadow:
        agents = project_agents_dir(expected)
        agents.mkdir(parents=True)
        (agents / "project.json").write_text(
            json.dumps({"name": crew.ROLES["discovery"].template}), encoding="utf-8"
        )

    result, sessions = await _run_shadow_assignment()

    if shadow:
        assert sessions.acquired == [], "the provider's implicit cwd bypassed shadow admission"
        assert not result.ok
        assert str(expected) in result.error
    else:
        assert result.ok, result.error
        assert sessions.acquired[0][1]["cwd"] == str(expected)


class _GovernedProvider(Provider):
    """A provider whose one request is judged by the platform governance gate."""

    def __init__(self):
        super().__init__()
        self.approved = []
        self.rejected = []

    async def stream(self, prompt):
        from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST, AcpEvent

        yield AcpEvent(
            kind=EVENT_PERMISSION_REQUEST,
            tool_call_id="call-1",
            request_id="request-1",
            tool_kind="read",
            raw_tool_params={"path": "notes.md"},
        )
        yield AcpEvent(kind=EVENT_COMPLETE)

    async def approve_tool(self, rid, **kwargs):
        self.approved.append(rid)

    async def reject_tool(self, rid):
        self.rejected.append(rid)


async def _run_governed_assignment(identities, monkeypatch, *, denied_agent, deadline):
    """Run one discovery assignment under a gate that denies only ``denied_agent``.

    The caller's ``deadline`` covers every assignment in its test, so two calls share
    one lost-run bound.
    """
    judged = []

    def gate(ev, *, session_key, agent, tool_kind=None):
        judged.append(agent)
        return "alias profile forbids this" if agent == denied_agent else ""

    monkeypatch.setattr(agent_runner, "_governance_denial", gate)
    sessions = Sessions(_GovernedProvider)
    runner = CrewRunner(
        crew.GatewayRuntime(sessions, Context(), asyncio.get_running_loop()), identities
    ).for_role("discovery")
    result = await _run_member(runner, "Read the notes", deadline)
    assert result.ok
    return judged, sessions


@pytest.mark.asyncio
async def test_renamed_member_is_governed_under_its_alias_not_its_template(tmp_path, monkeypatch):
    deadline = MemberDeadline()
    identities = await asyncio.to_thread(crew.ensure_team)
    template = crew.ROLES["discovery"].template

    def rename(data):
        data["agents"]["my-scout"] = data["agents"].pop(crew.ROLES["discovery"].name)
        return data

    await asyncio.to_thread(update_config_locked, mutate=rename)

    # A profile that denies the ALIAS refuses the request even though the template is allowed.
    judged, sessions = await _run_governed_assignment(
        identities, monkeypatch, denied_agent="my-scout", deadline=deadline
    )
    assert judged == ["my-scout"]
    assert sessions.providers[0].rejected == ["request-1"]
    assert sessions.providers[0].approved == []
    # Provider allocation still selects the shared template; the alias rides as crew_agent.
    assert sessions.acquired[0][1]["agent"] == template
    assert sessions.acquired[0][1]["crew_agent"] == "my-scout"

    # A profile that denies only the TEMPLATE does not reach a renamed member.
    judged, sessions = await _run_governed_assignment(
        identities, monkeypatch, denied_agent=template, deadline=deadline
    )
    assert judged == ["my-scout"]
    assert sessions.providers[0].approved == ["request-1"]
    assert sessions.providers[0].rejected == []


@pytest.mark.asyncio
async def test_unrenamed_member_governance_is_unchanged(monkeypatch):
    deadline = MemberDeadline()
    identities = await asyncio.to_thread(crew.ensure_team)
    template = crew.ROLES["discovery"].template

    judged, sessions = await _run_governed_assignment(
        identities, monkeypatch, denied_agent=template, deadline=deadline
    )
    assert judged == [template]
    assert sessions.providers[0].rejected == ["request-1"]

    judged, sessions = await _run_governed_assignment(
        identities, monkeypatch, denied_agent="some-other-member", deadline=deadline
    )
    assert judged == [template]
    assert sessions.providers[0].approved == ["request-1"]


@pytest.mark.asyncio
async def test_member_session_runs_under_the_app_its_gate_judges(monkeypatch):
    """The provider's ``owning_app`` is the app its KAS projection is judged for, so
    the allocation names the app the gate judges this member's calls under."""
    judged = []

    class Hooks:
        def __init__(self, _config):
            pass

        def on_tool_call(self, _title, *, app, **_kwargs):
            judged.append(app)
            return SimpleNamespace(action="")

    monkeypatch.setattr(agent_runner, "HookManager", Hooks)
    identities = await asyncio.to_thread(crew.ensure_team)
    sessions = Sessions(_GovernedProvider)
    runner = CrewRunner(
        crew.GatewayRuntime(sessions, Context(), asyncio.get_running_loop()), identities
    ).for_role("discovery")
    result = await _run_member(runner, "Read the notes")
    assert result.ok, result.error
    assert judged == [store.APP_NAME]
    assert sessions.acquired[0][1].get("owning_app") == store.APP_NAME


@pytest.mark.asyncio
async def test_a_runner_built_session_runs_under_the_app_its_gate_judges(monkeypatch):
    """A provider ``SessionAgentRunner`` builds itself, outside session allocation,
    names the app its gate judges each call under before it starts, so its KAS
    projection is judged for that app too."""
    judged = []

    class Hooks:
        def __init__(self, _config):
            pass

        def on_tool_call(self, _title, *, app, **_kwargs):
            judged.append(app)
            return SimpleNamespace(action="")

    monkeypatch.setattr(agent_runner, "HookManager", Hooks)
    started = []

    class Built(_GovernedProvider):
        async def start(self):
            started.append(getattr(self, "owning_app", None))

    built = Built()
    runner = agent_runner.SessionAgentRunner(agent_name="auto-improvement-scout")
    result = await runner._run_async(
        "Read the notes",
        factory=lambda _key, **_kw: built,
        session_key="s1",
        cwd=None,
        append_system=None,
        timeout_s=default_timeout(),
        t0=time.monotonic(),
    )
    assert result.ok, result.error
    assert judged == ["auto-improvement"]
    assert started == judged
    assert built.approved == ["request-1"]


@pytest.mark.asyncio
async def test_session_runner_default_governs_under_its_agent_name(monkeypatch):
    """Direct ``SessionAgentRunner`` users (no alias) keep judging under ``agent_name``."""
    judged = []

    def gate(ev, *, session_key, agent, tool_kind=None):
        judged.append(agent)
        return ""

    monkeypatch.setattr(agent_runner, "_governance_denial", gate)
    provider = _GovernedProvider()
    runner = agent_runner.SessionAgentRunner(agent_name="auto-improvement-scout")
    result = await runner._run_async(
        "Read the notes",
        factory=None,
        provider=provider,
        session_key="s1",
        cwd=None,
        append_system=None,
        timeout_s=MEMBER_BUDGET_SECS,
        t0=time.monotonic(),
    )
    assert result.ok
    assert judged == ["auto-improvement-scout"]
    assert provider.approved == ["request-1"]
