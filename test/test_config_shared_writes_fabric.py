"""Nobody changes the configuration every caller shares, and who has to takes a copy.

With the runtime fabric on ``KiroCrewConfig.load()`` answers one object
(``test_config_shared_load_fabric.py``). Here every part of it refuses a write by product
code, a write in a gateway is logged and never raises, ``load_memo.own_copy`` gives an
ordinary private object, and everything that only reads cannot tell the shared object
from one of its own. ``_load`` loads as the product does: what a test loads is its own.
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import json
import pickle
import random
import types
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

import conftest_resets_shared_config
import pytest

from kiro_crew.agent_sdk import backends
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config import (
    live,
    live_last_good,
    load_memo,
    loader,
    loader_pipeline,
    paths,
    resolution,
    shared_config_fabric,
)
from kiro_crew.config.loader import AgentConfig, KiroCrewConfig, _invalidate_config_cache
from kiro_crew.testing.wait import default_timeout

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

#: The module name the pretended product code of this suite runs under.
_PRODUCT = "kiro_crew.pretended_module"

#: Fills every kind of value a configuration holds: named records, lists, tables in
#: tables, the one set, and keys core does not know, at the top and inside a section.
_RICH: dict[str, Any] = {
    "default_agent": "default",
    "agents": {
        "default": {
            "kiro_agent": "kirocrew",
            "workspace": "default",
            "memory_store": "default",
            "starters": ["hello"],
            "later_agent_key": {"a": [1, {"b": 2}]},
        },
        "helper": {"kiro_agent": "kirocrew", "workspace": "side", "memory_store": "default"},
    },
    "workspaces": {"default": {"dir": "ws"}, "side": {"dir": "side"}},
    "memory_stores": {"default": {"description": "main"}},
    "agent": {
        "model": "auto",
        "role_models": {"cron": "auto"},
        "subagent_cwd_allowed_roots": ["/srv/one", "/srv/two"],
        "later_section_key": {"deep": [{"er": True}]},
    },
    "slack": {
        "trusted_bot_ids": ["B1", "B2"],
        "allowed_enterprise_ids": ["E1"],
        "channels": {"C1": {"activation": "mention"}},
    },
    "hooks": {"before": [{"command": "true"}]},
    "registries": [{"name": "one", "url": "https://registry.invalid/one"}],
    "later_section": {"list": [1, [2, 3]], "table": {"x": {"y": None}}},
    "channel_presets": [{"name": "base"}],
    "timezone": "Europe/Paris",
}
_RICH_LOCAL: dict[str, Any] = {
    "agent": {"later_section_key": {"deep": ["local"]}},
    "later_section": {"list": ["local"]},
    # Core models no such section and yet reads the overlay's, which fills ``_live_extras``.
    "channel_presets": [{"name": "local"}],
}


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    host = tmp_path / "host"
    data = tmp_path / "data"
    host.mkdir()
    data.mkdir()
    monkeypatch.setenv("HOME", str(host))
    monkeypatch.setenv("USERPROFILE", str(host))
    _use_home(monkeypatch, data)
    _write(data / "config.json", _RICH)
    _write(data / "config.local.json", _RICH_LOCAL)
    yield data
    _invalidate_config_cache()
    load_memo.forget()


def _use_home(monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(paths, "_resolved_home", None, raising=False)
    _invalidate_config_cache()
    load_memo.forget()


def _write(target: Path, document: Any) -> None:
    staged = target.with_name(f"{target.name}.staged")
    staged.write_text(json.dumps(document), encoding="utf-8")
    replace_with_retry(staged, target)


def _load() -> KiroCrewConfig:
    """``KiroCrewConfig.load()`` with the product's own code asking."""
    return loader_pipeline.load_config_with_content_stamp()[0]


def _shared() -> KiroCrewConfig:
    """The object every later load answers."""
    for _ in range(3):
        _load()
    shared = _load()
    assert _load() is shared
    return shared


def _built() -> KiroCrewConfig:
    """What a build gives now: main's own load steps, run to the end with nothing shared."""
    config, _ticket, digest = KiroCrewConfig._load_resolved()
    vars(config).pop(shared_config_fabric._SETTLED, None)
    config._content_digest = digest
    return config


def _as_code_of(module: str, act: Callable[..., Any], *args: Any) -> Any:
    """Call *act* as if its text stood in *module*."""
    scope = {**act.__globals__, "__name__": module}
    held = types.FunctionType(act.__code__, scope, act.__name__, act.__defaults__, act.__closure__)
    return held(*args)


def _as_product(act: Callable[..., Any], *args: Any) -> Any:
    return _as_code_of(_PRODUCT, act, *args)


def _refused(act: Callable[..., Any], *args: Any) -> None:
    """*act* raises as product code, and the guard was told about that one place."""
    with pytest.raises(shared_config_fabric.SharedConfigWrite, match=_PRODUCT):
        _as_product(act, *args)
    assert len(shared_config_fabric._refused) == 1
    shared_config_fabric._refused.clear()


def _parts(value: Any, path: str = "config") -> Iterator[tuple[str, Any]]:
    """Every object under *value* that something could change, and where it sits."""
    if value is None or isinstance(value, (str, bytes, int, float, frozenset)):
        return
    if isinstance(value, tuple):
        members = [(f"{path}[{at}]", member) for at, member in enumerate(value)]
    elif isinstance(value, list):
        yield path, value
        members = [(f"{path}[{at}]", member) for at, member in enumerate(value)]
    elif isinstance(value, dict):
        yield path, value
        members = [(f"{path}[{key!r}]", member) for key, member in value.items()]
    elif isinstance(value, set):
        yield path, value
        members = []
    else:
        assert dataclasses.is_dataclass(value), f"{path} is a {type(value)}: guard it or name it"
        yield path, value
        members = [(f"{path}.{name}", member) for name, member in vars(value).items()]
    for where, member in members:
        yield from _parts(member, where)


def _whole(value: Any) -> Any:
    """All *value* holds as ordinary data, what sits beside a section's fields included."""
    if isinstance(value, dict):
        return {key: _whole(member) for key, member in value.items()}
    if isinstance(value, (list, tuple)):
        return [_whole(member) for member in value]
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    if dataclasses.is_dataclass(value):
        return (value.__class__, {name: _whole(member) for name, member in vars(value).items()})
    return value


# ── Every part refuses a write by product code ──


def test_no_part_of_the_object_can_be_changed(home):
    shared = _shared()
    before = copy.deepcopy(_whole(shared))
    kinds: dict[type, int] = {}
    for path, part in _parts(shared):
        assert isinstance(part, shared_config_fabric._Shared), path
        kind = next((k for k in (dict, list, set) if isinstance(part, k)), object)
        kinds[kind] = kinds.get(kind, 0) + 1
        if kind is object:
            names = {field.name for field in dataclasses.fields(part)}
            for name in sorted(names - shared_config_fabric._LOADER_RECORDS):
                _refused(lambda p=part, n=name: setattr(p, n, None))
                _refused(lambda p=part, n=name: delattr(p, n))
            _refused(lambda p=part: setattr(p, "something_new", 1))
    assert _whole(shared) == before
    # The document fills each kind, the sections are far more than a handful, and one
    # field is a tuple that holds tables.
    assert kinds[dict] > 20 and kinds[list] > 20 and kinds[set] == 1 and kinds[object] > 60
    assert isinstance(shared._live_extras, tuple)


def _writers_of(kind: type) -> set[str]:
    """The methods of a built-in container its unchangeable twin has not."""
    if kind is list:
        return set(dir(list)) - set(dir(tuple)) - {"copy", "__reversed__"}
    if kind is set:
        return set(dir(set)) - set(dir(frozenset))
    return (set(dir(dict)) - set(dir(types.MappingProxyType)) - {"fromkeys"}) | {"__ior__"}


@pytest.mark.parametrize("kind", [dict, list, set])
def test_every_method_that_changes_a_container_is_refused(home, kind):
    """Derived from the interpreter, so a method a new Python adds is asked about here."""
    config = _shared()
    part = {
        dict: config.agents,
        list: config.agent.subagent_cwd_allowed_roots,
        set: config.slack.trusted_bot_ids,
    }[kind]
    assert isinstance(part, kind) and part
    before = kind(part)
    writers = _writers_of(kind)
    assert len(writers) > 7
    for name in sorted(writers):
        _refused(lambda n=name: getattr(part, n)())
    assert part == before


def test_an_object_nobody_keeps_refuses_writes_too(home):
    """The first load after a change is not the kept object; code may not count on that."""
    _write(home / "config.json", {**_RICH, "timezone": "Asia/Tokyo"})
    first = _load()
    _refused(lambda: setattr(first.agent, "model", "other"))
    assert first is not _load()


def test_no_load_answers_an_object_before_its_guard_is_on(home, monkeypatch):
    """Guarding puts new lists and tables in. Who met the object earlier holds the plain
    ones, and a write into those is reported to nobody."""
    guard = shared_config_fabric._read_only
    guarded: list[bool] = []

    def guarding(value: Any) -> Any:
        kept = shared_config_fabric._kept
        guarded.append(kept is None or isinstance(kept.config, shared_config_fabric._Shared))
        return guard(value)

    monkeypatch.setattr(shared_config_fabric, "_read_only", guarding)
    _shared()
    assert guarded and all(guarded)


def test_a_write_through_the_standard_library_names_its_caller(home):
    shared = _shared()
    roots = shared.agent.subagent_cwd_allowed_roots
    _refused(lambda: random.Random(1).shuffle(roots))
    assert roots == ["/srv/one", "/srv/two"]


def test_a_refusal_the_caller_swallows_still_fails_its_test(home, monkeypatch):
    guard = conftest_resets_shared_config._shared_config_is_read_only(monkeypatch)
    next(guard)
    shared = _shared()

    def swallowing() -> None:
        try:
            shared.timezone = "Asia/Tokyo"
        except Exception:  # noqa: BLE001 - what a tolerant caller does
            pass

    _as_product(swallowing)
    assert shared.timezone == "Europe/Paris"
    with pytest.raises(AssertionError, match=_PRODUCT):
        next(guard)
    assert shared_config_fabric._kept is None  # nor does the next test meet this one's object


# ── A gateway, and a test's own arrangement ──


def test_in_a_gateway_a_write_goes_through_and_is_logged_once(home, monkeypatch, caplog):
    monkeypatch.delenv("KIROCREW_STRICT_SHARED_CONFIG")
    shared = _shared()

    def write(value: str) -> None:
        shared.workspaces["a-private-name"] = value

    for value in ("hidden-1", "hidden-2"):
        _as_product(write, value)

    assert shared.workspaces["a-private-name"] == "hidden-2"
    told = [r for r in caplog.records if r.module == "shared_config_fabric"]
    assert [record.levelname for record in told] == ["ERROR"]
    line = told[0].getMessage()
    assert f"{_PRODUCT}:{write.__code__.co_firstlineno + 1}" in line
    assert "hidden" not in line and "a-private-name" not in line
    fresh = _load()
    assert fresh is not shared and "a-private-name" not in fresh.workspaces


class Holders:
    """The two places beside ``load()`` that give out the object again: a memo of the whole
    configuration, as the context builder keeps one, and the live watcher's snapshot."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, shared: KiroCrewConfig) -> None:
        self.watch = live.ConfigWatch()
        monkeypatch.setattr(live, "_WATCH", self.watch)
        self.watch.prime(shared, self.watch._current_fingerprint())
        self.woken: list[None] = []
        monkeypatch.setattr(self.watch, "notify_written", lambda: self.woken.append(None))
        assert self.memo() is shared and live.snapshot() is shared

    @staticmethod
    def memo() -> KiroCrewConfig:
        return load_memo.memoized("holders", KiroCrewConfig.load, lambda config: config)

    def tick(self) -> KiroCrewConfig:
        """The watcher's next look at the files, none of which has changed."""
        asyncio.run(self.watch._cycle())
        snapshot = live.snapshot()
        assert snapshot is not None
        return snapshot


def test_in_a_gateway_a_written_object_is_given_to_nobody_again(home, monkeypatch):
    """One forgotten copy changes a setting for everyone; it may not stay until a restart."""
    monkeypatch.delenv(shared_config_fabric.STRICT_ENV)
    saved = copy.deepcopy(_whole(_shared()))

    def write(config: KiroCrewConfig) -> None:
        config.agent.model = "stray"
        config.hooks["stray"] = []

    for _ in range(2):  # the log names a place once; what its writes cause is the same each time
        shared = _shared()
        holders = Holders(monkeypatch, shared)
        _as_product(write, shared)
        assert _whole(_load()) == saved
        assert _whole(holders.memo()) == saved
        assert _whole(holders.tick()) == saved
        # Not woken: code that writes at every call costs the watcher one reload per poll.
        assert holders.woken == []


def test_what_a_test_arranged_stays_for_who_holds_it(home, monkeypatch):
    """A test sets a scene in the snapshot by writing into it, as with the fabric off."""
    shared = _shared()
    holders = Holders(monkeypatch, shared)
    shared.timezone = "Asia/Tokyo"
    assert holders.memo() is shared and holders.tick() is shared


def test_in_a_gateway_an_object_nobody_shares_is_its_callers_own(home, monkeypatch, caplog):
    """The load that read a changed file, and every load of a file that is missing."""
    monkeypatch.delenv("KIROCREW_STRICT_SHARED_CONFIG")
    for document in ({**_RICH, "timezone": "Asia/Tokyo"}, None):
        if document is None:
            (home / "config.json").unlink()
        else:
            _write(home / "config.json", document)
        own = _load()
        assert not any(isinstance(part, shared_config_fabric._Shared) for _, part in _parts(own))
        assert load_memo.own_copy(own) is own
        _as_product(lambda config=own: config.workspaces.clear())
        assert _load().workspaces
    assert not [r for r in caplog.records if r.module == "shared_config_fabric"]


@pytest.mark.parametrize("module", [__name__, "kiro_crew.testing.pretended"])
def test_what_a_tests_own_code_loads_is_its_own(home, module):
    """A test sets its scene by changing what it loaded, or hands it to product code that
    writes into what it is given. Nobody else meets that object, as with the fabric off."""
    shared = _shared()
    own = _as_code_of(module, lambda: KiroCrewConfig.load())
    assert own is not shared and _whole(own) == _whole(shared)
    assert not any(isinstance(part, shared_config_fabric._Shared) for _, part in _parts(own))
    assert load_memo.own_copy(own) is own
    _as_product(lambda: own.agents.clear())
    assert _load() is shared and shared.agents


def test_a_load_on_another_thread_counts_as_the_products(home):
    """Who asked for it is not on the stack there: ``asyncio.to_thread(KiroCrewConfig.load)``."""
    shared = _shared()
    with ThreadPoolExecutor(1) as pool:
        assert pool.submit(KiroCrewConfig.load).result(default_timeout()) is shared


def test_a_test_may_arrange_what_the_product_loaded_and_the_next_load_is_fresh(home):
    shared = _shared()
    shared.timezone = "Asia/Tokyo"
    shared.agent.subagent_cwd_allowed_roots.append("/srv/three")
    del shared.agents["helper"]
    assert shared.timezone == "Asia/Tokyo"
    assert shared.agent.subagent_cwd_allowed_roots[-1] == "/srv/three"
    assert "helper" not in shared.agents
    fresh = _load()
    assert _whole(fresh) == _whole(_built())


# ── A copy of one's own ──


def test_a_private_copy_holds_the_same_and_can_be_changed(home):
    shared = _shared()
    before = copy.deepcopy(_whole(shared))
    mine = load_memo.own_copy(shared)

    assert mine is not shared and type(mine) is KiroCrewConfig
    assert _whole(mine) == before
    ordinary = {id(part) for _, part in _parts(mine)}
    assert not ordinary & {id(part) for _, part in _parts(shared)}
    assert not any(isinstance(part, shared_config_fabric._Shared) for _, part in _parts(mine))

    def change() -> None:
        mine.timezone = "Asia/Tokyo"
        mine.agents["new"] = mine.agents.pop("helper")
        mine.agents["default"].starters.append("bye")
        mine.slack.trusted_bot_ids.add("B3")

    _as_product(change)
    assert _whole(shared) == before
    assert _load() is shared


def test_an_object_nobody_shares_comes_back_itself(home):
    for own in (KiroCrewConfig(), types.SimpleNamespace(agent=AgentConfig()), object(), None):
        assert load_memo.own_copy(own) is own


def test_an_own_object_keeps_its_identity_and_gets_copies_of_its_shared_sections(home):
    """The gateway's own object, on which a live apply put sections of a later load."""
    shared = _shared()
    before = copy.deepcopy(_whole(shared))
    own = _built()
    own.slack, own.slack_channels = shared.slack, shared.slack_channels
    assert load_memo.own_copy(own) is own
    assert not any(isinstance(part, shared_config_fabric._Shared) for _, part in _parts(own))

    def change() -> None:
        own.slack.trusted_bot_ids.add("B3")
        own.slack_channels["C9"] = {"activation": "mention"}

    _as_product(change)
    assert _whole(shared) == before


def test_off_a_private_copy_is_the_loaded_object_itself(home, monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    loaded = _load()
    assert load_memo.own_copy(loaded) is loaded


# ── What only reads cannot tell the difference ──


def test_readers_see_an_ordinary_configuration(home):
    shared, plain = _shared(), _built()
    assert shared == plain and plain == shared
    assert repr(shared.agent) == repr(plain.agent)
    assert isinstance(shared, KiroCrewConfig) and isinstance(shared.agent, AgentConfig)
    assert shared.agent.__class__ is AgentConfig
    assert type(shared.agents["default"]) is type(shared.agents["helper"])
    for merged in (False, True):
        assert json.dumps(shared.to_dict(live=merged)) == json.dumps(plain.to_dict(live=merged))
    assert sorted(shared.agents) == sorted(plain.agents)
    assert shared.hooks | {"more": 1} == plain.hooks | {"more": 1}


#: How code makes a new value from the configuration or from a part of it.
_MAKES: dict[str, Callable[[KiroCrewConfig], Any]] = {
    "asdict": dataclasses.asdict,
    "deepcopy": copy.deepcopy,
    # nosemgrep: python.lang.security.deserialization.pickle.avoid-pickle -- the bytes are this test's own dumps of its own configuration
    "pickle": lambda shared: pickle.loads(pickle.dumps(shared)),
    "replace": lambda shared: dataclasses.replace(shared.agent, model="other"),
    "type of a section": lambda shared: type(shared.agent)(model="other"),
    "list.copy": lambda shared: shared.agent.subagent_cwd_allowed_roots.copy(),
    "slice": lambda shared: shared.agent.subagent_cwd_allowed_roots[:],
    "sum": lambda shared: shared.agent.subagent_cwd_allowed_roots + ["/srv/three"],
    "product": lambda shared: shared.agent.subagent_cwd_allowed_roots * 2,
    "copy.copy of a list": lambda shared: copy.copy(shared.agent.subagent_cwd_allowed_roots),
    "dict.copy": lambda shared: shared.slack_channels.copy(),
    "merge": lambda shared: shared.slack_channels | {},
    "set.copy": lambda shared: shared.slack.trusted_bot_ids.copy(),
    "union": lambda shared: shared.slack.trusted_bot_ids | {"B3"},
    "copy.copy of a set": lambda shared: copy.copy(shared.slack.trusted_bot_ids),
}


@pytest.mark.parametrize("made", sorted(_MAKES))
def test_what_is_made_from_it_is_ordinary_and_writable(home, made):
    value = _MAKES[made](_shared())
    assert not isinstance(value, shared_config_fabric._Shared)
    if made in ("asdict", "deepcopy", "pickle"):
        assert not any(isinstance(part, shared_config_fabric._Shared) for _, part in _parts(value))


def test_a_shallow_copy_is_writable_and_what_it_holds_is_not(home):
    shared = _shared()
    mine = copy.copy(shared)
    assert type(mine) is KiroCrewConfig and mine == shared
    _as_product(lambda: setattr(mine, "timezone", "Asia/Tokyo"))
    assert shared.timezone == "Europe/Paris"
    _refused(lambda: setattr(mine.agent, "model", "other"))


def test_the_watcher_keeps_a_last_good_section_without_touching_either(home):
    """The live watcher answers a section that does not parse from the one before."""
    before = _shared()
    _write(home / "config.json", {**_RICH, "agent": "broken"})
    after = _shared()
    old, new = copy.deepcopy(_whole(before)), copy.deepcopy(_whole(after))
    kept = live_last_good.keep_last_good_sections(before, after)
    assert kept.agent.model == before.agent.model
    assert (_whole(before), _whole(after)) == (old, new)


# ── The same answer as a build, whatever happens in between ──


def _documents() -> list[Any]:
    """Configurations as people have them: set up, old, half broken, from a later build."""
    return [
        _RICH,
        {},
        {"agents": {}, "default_agent": "gone"},
        {"workspaces": {"default": "ws"}, "agents": {"default": {"kiro_agent": "kirocrew"}}},
        {**_RICH, "agent": ["not", "an", "object"], "timezone": 7},
        {**_RICH, "stt": {"provider": "whisper"}, "dashboard": {"port": "high"}},
        {**_RICH, "connections_ui": False, "meta": {"lastTouchedVersion": "0.6.0"}},
        {**_RICH, "skills": {"lazy_load": False}, "meta": {"lastTouchedVersion": "0.5.2"}},
        {**_RICH, "agent": {"acp_backend": "codex", "sandbox_allow_unsandboxed_exec": True}},
        {**_RICH, "slack": {"enabled": True, "shared_access": {"enabled": True}}},
        {**_RICH, "agents": {f"bot{n}": {"kiro_agent": "kirocrew"} for n in range(12)}},
        ["a", "list"],
    ]


def _story(seed: int, answer: Callable[[], KiroCrewConfig], root: Path, patch: Any) -> list[str]:
    """What *answer* gave through a run of random changes of every input, and the files it left.

    The same *seed* makes the same changes and asks the same number of times.
    """
    pick = random.Random(seed)
    homes = [root / "one", root / "two"]
    for home in homes:
        home.mkdir(parents=True)
    patch.setattr(backends, "_selectable", set(backends._selectable))
    harnesses = sorted(backends._selectable)
    resolution.reset_degraded_observations()
    conftest_resets_shared_config.forget_shared_config()
    _use_home(patch, homes[0])

    def base() -> None:
        _write(homes[0] / "config.json", pick.choice(_documents()))

    def overlay() -> None:
        document = pick.choice([_RICH_LOCAL, {}, {"timezone": "UTC"}, ["a", "list"]])
        _write(homes[0] / "config.local.json", document)

    def gone() -> None:
        name = pick.choice(["config.json", "config.local.json"])
        (homes[0] / name).unlink(missing_ok=True)

    def broken() -> None:
        (homes[0] / "config.json").write_text("{", encoding="utf-8")

    def marker() -> None:
        name = loader_pipeline.CONNECTIONS_UI_MIGRATION_MARKER
        (homes[0] / name).unlink(missing_ok=True)

    def policy() -> None:
        backends._selectable.symmetric_difference_update({pick.choice(harnesses)})

    def moved() -> None:
        homes.reverse()
        _use_home(patch, homes[0])

    def nothing() -> None:
        """Only the questions below."""

    changes = [base, base, base, overlay, gone, broken, marker, policy, moved]
    told = []
    for _ in range(40):
        change = pick.choice([*changes, _invalidate_config_cache, *[nothing] * 5])
        change()
        for _ in range(pick.randint(1, 8)):
            config = _whole(answer())
            # When the file was written is the one thing two runs cannot share.
            config[1]["_base_since"] = config[1]["_base_since"] is not None
            left = {f.name: f.read_text("utf-8") for f in sorted(homes[0].glob("config*.json"))}
            told.append(f"{change.__name__}: {config!r} {left!r}".replace(str(root), "ROOT"))
    return told


@pytest.mark.parametrize("seed", range(12))
def test_every_answer_is_the_one_main_gives(home, monkeypatch, tmp_path, seed):
    class Stopped(datetime):
        """A write stamps the time into the file; both runs write at the same one."""

        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return cls(2027, 1, 1, tzinfo=tz)

    monkeypatch.setattr(loader, "datetime", Stopped)
    given: list[KiroCrewConfig] = []

    def load() -> KiroCrewConfig:
        given.append(_load())
        return given[-1]

    told = {}
    for name, answer in {"load": load, "built": _built}.items():
        with monkeypatch.context() as patch:
            told[name] = _story(seed, answer, tmp_path / name, patch)
    for at, (shared, main) in enumerate(zip(told["load"], told["built"], strict=True)):
        assert shared == main, f"answer {at}"
    # The run is about the shared object only if a good part of its answers were one.
    assert len(given) - len({id(config) for config in given}) > 10
