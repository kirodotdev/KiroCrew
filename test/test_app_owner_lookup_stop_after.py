"""A session start's owner walk ends at the last entry it sent servers under.

``runtime_session_load._wait_managed_mcp`` asks which installed app declares the
agent only to wait for that app's own servers among those it sent
(``mcp_start_wait.own_app_servers``: names that start with ``<app>:``). The
lookup walks the apps folder in name order and the first app that declares the
agent answers. These pin that ending the walk at the last entry named before a
separator in a sent server name (``owning_app_for_agent(stop_after=...)``)
changes nothing the start waits for: the walk is a prefix of the whole walk, with
the same reads in the same order, and an owner after its end has no sent server.
The expected owners come from the fixture's own table; the prefix test compares
with the lookup's own whole walk, and the scripted-reads test with a reference
walk written here.
"""

from __future__ import annotations

import itertools
import json
from pathlib import Path

import pytest

from kiro_crew.acp import mcp_start_wait
from kiro_crew.apps import manager as manager_mod
from kiro_crew.apps import manager_lookup
from kiro_crew.apps.manager import InstalledApp, _write_installed
from kiro_crew.edition_locks import runtime_fabric_on

#: app -> (agents its manifest declares, enabled). ``alpha`` and ``beta`` declare
#: the same agent, so the first in name order owns it; ``dormant`` is disabled and
#: still owns ``scout`` ahead of ``gamma``.
APPS: dict[str, tuple[tuple[str, ...], bool]] = {
    "alpha": (("worker",), True),
    "beta": (("worker", "helper"), True),
    "dormant": (("scout",), False),
    "gamma": (("scout", "lone"), True),
    "plain": ((), True),
}
#: An app whose record does not parse: every walk skips it.
BROKEN = "broken"
#: A gateway working path beside the apps: every walk skips it.
SIDECAR = ".gamma-update-inflight"
#: Entries that are not readable apps but end a walk as an app would: a link to a
#: folder outside the data home (a plain folder where links cannot be made), and
#: a plain file.
LINKED = "linked"
STRAY = "stray"
#: Every name the start may have sent servers under: the apps, the skipped
#: entries, and a name no entry has.
SENDABLE = (*APPS, BROKEN, LINKED, STRAY, SIDECAR, "not-installed")
AGENTS = ("worker", "helper", "scout", "lone", "beta--helper", "ghost", "no-app-declares-this")
#: The walk's order: every entry but the sidecar, by name.
ORDER = sorted([*APPS, BROKEN, LINKED, STRAY])


def _write_app(name: str, agents: tuple[str, ...], *, enabled: bool) -> None:
    root = manager_mod.app_dir(name)
    (root / "agents").mkdir(parents=True)
    files = []
    for agent in agents:
        rel = f"agents/{agent}.json"
        (root / rel).write_text(json.dumps({"name": agent}), encoding="utf-8")
        files.append(rel)
    manifest: dict = {"name": name, "version": "1.0.0", "displayName": name.title()}
    if files:
        manifest["agents"] = files
    (root / manager_mod.APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    _write_installed(name, InstalledApp(name=name, version="1.0.0", enabled=enabled))


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A data home with :data:`APPS`, a broken app, a link, a file and a sidecar."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    if runtime_fabric_on():
        from kiro_crew.apps import declared_agents_fabric

        # The fabric's memo keeps an app whose files are older than this window, so a test
        # that starts late would find no read to count. No file here is ever that old.
        monkeypatch.setattr(declared_agents_fabric, "_RACY_WINDOW_NS", 1 << 62)
    for name, (agents, enabled) in APPS.items():
        _write_app(name, agents, enabled=enabled)
    _write_app(BROKEN, ("scout",), enabled=True)
    (manager_mod.app_dir(BROKEN) / manager_mod.INSTALLED_META_FILENAME).write_text(
        "{not json", encoding="utf-8"
    )
    folder = manager_mod.app_dir("gamma").parent
    # A retired tree of gamma that declares ``ghost``: no walk may read it.
    sidecar = folder / SIDECAR
    sidecar.mkdir()
    for item in manager_mod.app_dir("gamma").iterdir():
        if item.is_file():
            (sidecar / item.name).write_bytes(item.read_bytes())
    (sidecar / "agents").mkdir()
    (sidecar / "agents" / "ghost.json").write_text(json.dumps({"name": "ghost"}), "utf-8")
    manifest = json.loads((sidecar / manager_mod.APP_MANIFEST_FILENAME).read_text("utf-8"))
    manifest["agents"] = ["agents/ghost.json"]
    (sidecar / manager_mod.APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), "utf-8")
    outside = tmp_path / "outside-app"
    outside.mkdir()
    (outside / manager_mod.INSTALLED_META_FILENAME).write_text("[]", encoding="utf-8")
    try:
        (folder / LINKED).symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        (folder / LINKED).mkdir()
        (folder / LINKED / manager_mod.INSTALLED_META_FILENAME).write_text("[]", "utf-8")
    (folder / STRAY).write_text("not an app", encoding="utf-8")
    return tmp_path


def _owner(agent: str) -> str:
    """The whole walk's owner, from the table: the first readable app declaring *agent*."""
    for name in ORDER:
        if name not in APPS:
            continue
        declared = APPS[name][0]
        if agent in declared or agent in {f"{name}--{a}" for a in declared}:
            return name
    return ""


def _narrowed_owner(agent: str, stop_after: frozenset[str]) -> str:
    """The narrowed walk's owner, from the table: the whole walk's, up to the last sent entry."""
    sent = [i for i, name in enumerate(ORDER) if name in stop_after]
    owner = _owner(agent)
    if not sent or not owner or ORDER.index(owner) > sent[-1]:
        return ""
    return owner


def _params(wire: str, sent: tuple[str, ...], where: str) -> dict:
    """A start that sent one server under each name in *sent*, on the session or in the block."""
    servers = [f"{app}:srv" for app in sent]
    block = {"users-own": {}}
    session = [{"name": "kirocrew-core"}]
    if where == "session":
        session += [{"name": name} for name in servers]
    else:
        block.update({name: {} for name in servers})
    return {
        "mcpServers": session,
        "_meta": {"kiro": {"customAgents": [{"id": wire, "mcpServers": block}]}},
    }


def _sent_sets() -> list[tuple[str, ...]]:
    """No name, every single name, every pair, and all of :data:`SENDABLE`.

    The end of a narrowed walk depends only on its last sent entry, so larger sets
    add no case.
    """
    small = itertools.chain.from_iterable(itertools.combinations(SENDABLE, n) for n in (0, 1, 2))
    return [*small, SENDABLE]


def test_the_table_is_what_the_whole_walk_answers(home):
    for agent in AGENTS:
        owner = manager_lookup.owning_app_for_agent(agent)
        assert (owner.app if owner else "") == _owner(agent), agent


@pytest.mark.parametrize("where", ["block", "session"])
@pytest.mark.parametrize("agent", AGENTS)
def test_the_start_waits_for_the_servers_the_whole_walk_would_give(home, agent, where):
    # A KAS alias: the block is keyed by the wire id, the lookup by the agent's own.
    wire = f"{agent}-crewmate"
    for sent in _sent_sets():
        params = _params(wire, sent, where)
        names = mcp_start_wait.sent_server_names(params, wire)
        stop_after = mcp_start_wait.sent_server_prefixes(names)
        assert stop_after == frozenset(sent)
        waited = mcp_start_wait.servers_of(
            names, mcp_start_wait.owning_app_for_start(agent, stop_after)
        )
        assert waited == mcp_start_wait.own_app_servers(params, wire, _owner(agent)), (agent, sent)


@pytest.mark.parametrize("agent", AGENTS)
def test_the_narrowed_walk_answers_the_whole_walks_owner_up_to_the_last_sent_entry(home, agent):
    for sent in _sent_sets():
        stop_after = frozenset(sent)
        owner = manager_lookup.owning_app_for_agent(agent, stop_after=stop_after)
        assert (owner.app if owner else "") == _narrowed_owner(agent, stop_after), (agent, sent)


@pytest.mark.parametrize("agent", AGENTS)
def test_the_narrowed_walk_reads_a_prefix_of_the_whole_walk(home, agent, monkeypatch):
    """Same order, same reads, then it stops; no file past its end is opened."""
    read: list[str] = []
    opened: list[str] = []
    folder = manager_mod.app_dir("alpha").parent
    real_declared = manager_lookup._declared_agents
    real_owner_json = manager_lookup._owner_json

    def declared(entry):
        read.append(entry.name)
        return real_declared(entry)

    def owner_json(path, *args, **kwargs):
        if folder in Path(path).parents:
            opened.append(Path(path).relative_to(folder).parts[0])
        return real_owner_json(path, *args, **kwargs)

    monkeypatch.setattr(manager_lookup, "_declared_agents", declared)
    monkeypatch.setattr(manager_lookup, "_owner_json", owner_json)
    manager_lookup.owning_app_for_agent(agent)
    whole, whole_opened = list(read), list(opened)
    assert opened, "the spy on the screened reader sees no read"
    for sent in _sent_sets():
        read.clear()
        opened.clear()
        manager_lookup.owning_app_for_agent(agent, stop_after=frozenset(sent))
        assert read == whole[: len(read)], (agent, sent)
        assert opened == whole_opened[: len(opened)], (agent, sent)
        last = max((ORDER.index(name) for name in sent if name in ORDER), default=-1)
        assert len(read) <= last + 1, (agent, sent)
        assert set(opened) <= set(ORDER[: last + 1]), (agent, sent, opened)


#: Per-read answers by the read's position in the walk, as when apps change while it
#: runs: "none" is an entry mid-update (no record yet), "declares" declares the agent,
#: "not" does not. Positions past a script's end read "not".
SCRIPTS = {
    "first-unreadable": ("none", "declares"),
    "owner-in-the-middle": ("not", "none", "not", "declares"),
    "owner-last": ("not",) * (len(ORDER) - 1) + ("declares",),
    "no-owner": ("none", "not") * len(ORDER),
    "two-declare": ("not", "declares", "none", "declares"),
}


@pytest.mark.parametrize("script", SCRIPTS)
def test_scripted_reads_give_the_wait_of_a_reference_walk(home, monkeypatch, script):
    """The narrowed walk, given the same answer at each position, waits for what a
    reference whole walk written here waits for."""
    agent = "scout"
    answers = SCRIPTS[script]

    def answer(position: int) -> str:
        return answers[position - 1] if position <= len(answers) else "not"

    def scripted(entry):
        scripted.position += 1
        kind = answer(scripted.position)
        if kind == "none":
            return None
        return (entry.name, True, frozenset({agent}) if kind == "declares" else frozenset())

    for sent in _sent_sets():
        scripted.position = 0
        monkeypatch.setattr(manager_lookup, "_declared_agents", scripted)
        owner = manager_lookup.owning_app_for_agent(agent, stop_after=frozenset(sent))
        reference = next((name for i, name in enumerate(ORDER, 1) if answer(i) == "declares"), "")
        params = _params(agent, sent, "block")
        got = mcp_start_wait.own_app_servers(params, agent, owner.app if owner else "")
        assert got == mcp_start_wait.own_app_servers(params, agent, reference), (
            script,
            sent,
            owner,
            reference,
        )


def test_the_listing_is_sorted_before_its_end_is_cut(home, monkeypatch):
    """An unsorted listing: the walk ends at the last named entry in name order."""
    folder = manager_mod.app_dir("alpha").parent
    read: list[str] = []
    real = manager_lookup._declared_agents

    class Listing:
        def iterdir(self):
            return iter([folder / "gamma", folder / "alpha", folder / "plain"])

    monkeypatch.setattr(manager_mod, "apps_dir", lambda: Listing())
    monkeypatch.setattr(
        manager_lookup, "_declared_agents", lambda entry: read.append(entry.name) or real(entry)
    )

    # gamma owns scout, but sorts after alpha, the only named entry.
    assert manager_lookup.owning_app_for_agent("scout", stop_after=frozenset({"alpha"})) is None
    assert read == ["alpha"]


def test_two_apps_declaring_one_agent_keep_the_first_owner(home):
    """Only ``beta``'s servers were sent, but ``alpha`` comes first and owns ``worker``."""
    owner = manager_lookup.owning_app_for_agent("worker", stop_after=frozenset({"beta"}))

    assert owner is not None and owner.app == "alpha"
    assert (
        mcp_start_wait.own_app_servers(_params("worker", ("beta",), "block"), "worker", owner.app)
        == ()
    )


def test_a_name_the_listing_gives_twice_is_walked_to_its_last_occurrence(home, monkeypatch):
    """A listing may name one entry twice (an entry deleted and made again while it is read)."""
    gamma = manager_mod.app_dir("gamma")
    calls: list[str] = []
    real = manager_lookup._declared_agents

    def first_unreadable(entry):
        calls.append(entry.name)
        return None if len(calls) == 1 else real(entry)

    class Listing:
        def iterdir(self):
            return iter([gamma, gamma])

    monkeypatch.setattr(manager_mod, "apps_dir", lambda: Listing())
    monkeypatch.setattr(manager_lookup, "_declared_agents", first_unreadable)

    owner = manager_lookup.owning_app_for_agent("scout", stop_after=frozenset({"gamma"}))

    assert owner is not None and owner.app == "gamma"
    assert calls == ["gamma", "gamma"]


def test_a_start_that_sent_no_app_server_lists_no_app(home, monkeypatch):
    listed: list[object] = []
    real = manager_lookup.apps_dir
    monkeypatch.setattr(manager_mod, "apps_dir", lambda: listed.append(1) or real())

    assert mcp_start_wait.owning_app_for_start("worker", frozenset()) == ""
    assert listed == []
    assert mcp_start_wait.owning_app_for_start("worker") == "alpha"
    assert listed == [1]


def test_an_apps_servers_are_all_returned_in_their_sent_order():
    params = {
        "mcpServers": [{"name": "shop:one"}, {"name": "other:x"}],
        "_meta": {"kiro": {"customAgents": [{"id": "me", "mcpServers": {"shop:two": {}}}]}},
    }
    sent = mcp_start_wait.sent_server_names(params, "me")

    assert mcp_start_wait.own_app_servers(params, "me", "shop") == ("shop:one", "shop:two")
    assert mcp_start_wait.servers_of(sent, "shop") == ("shop:one", "shop:two")
    # The separator is part of the match: ``shopping`` is not ``shop``.
    assert mcp_start_wait.servers_of(("shopping:x", "shop:y"), "shop") == ("shop:y",)
    # An owner's name ends at any separator of a server name, not only the first.
    assert mcp_start_wait.servers_of(("a:b:c", "a:x"), "a:b") == ("a:b:c",)
    assert mcp_start_wait.servers_of(("a:b:c",), "a") == ("a:b:c",)
    # No owner, no servers, even for a name that starts with a separator.
    assert mcp_start_wait.servers_of((":x", "a:y"), "") == ()


def test_the_sent_prefixes_are_every_part_before_a_separator():
    params = {
        "mcpServers": [
            {"name": "a:b:c"},
            {"name": ":lead:x"},
            {"name": ":solo"},
            {"name": "x"},
            {"name": "d::e"},
        ],
        "_meta": {"kiro": {"customAgents": [{"id": "me", "mcpServers": {"shop:cat": {}}}]}},
    }

    assert mcp_start_wait.sent_server_prefixes(
        mcp_start_wait.sent_server_names(params, "me")
    ) == frozenset({"a", "a:b", ":lead", "d", "d:", "shop"})
    # Another agent's block is not this start's.
    assert mcp_start_wait.sent_server_prefixes(
        mcp_start_wait.sent_server_names(params, "other")
    ) == frozenset({"a", "a:b", ":lead", "d", "d:"})


def test_the_sent_names_are_read_after_cleaning_and_the_cap(monkeypatch):
    """Cleaned: stripped, a control character dropped, a repeat kept once, each name cut at
    the name cap. Capped: at most ``STATUS_CAP`` names."""
    from kiro_crew.acp.mcp_session_report import _NAME_CAP

    monkeypatch.setattr(mcp_start_wait, "STATUS_CAP", 4)
    fits = "f" * (_NAME_CAP - 2) + ":x"  # its separator is inside the name cap
    cut = "c" * _NAME_CAP + ":x"  # its separator is past the name cap
    block = {"ctl\x07app:srv": {}, "tail:y": {}}
    params = {
        "mcpServers": [{"name": n} for n in ("  shop:srv  ", fits, cut, "shop:srv")],
        "_meta": {"kiro": {"customAgents": [{"id": "me", "mcpServers": block}]}},
    }
    sent = mcp_start_wait.sent_server_names(params, "me")

    assert mcp_start_wait.sent_server_prefixes(sent) == frozenset(
        {"shop", "f" * (_NAME_CAP - 2), "ctlapp"}
    )
    assert mcp_start_wait.own_app_servers(params, "me", "ctlapp") == ("ctlapp:srv",)
    assert mcp_start_wait.own_app_servers(params, "me", "c" * _NAME_CAP) == ()
    # The fifth distinct name is past the cap.
    assert mcp_start_wait.own_app_servers(params, "me", "tail") == ()
