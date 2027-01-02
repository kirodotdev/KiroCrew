"""One sandboxed spawn reads the apps' declarations once, and plans exactly as before.

A namespace or ``sandbox-exec`` spawn asks for the declared credential masks and read-only
directories from several pre-spawn passes and from the plan. ``wrap_argv`` opens
:func:`kiro_crew.apps.credential_masks.read_once_per_spawn` around the spawn, so every
ask after the first gets the same reading and the next spawn reads the host again. A
reading that a failed read was part of is not kept, so the next ask reads again.
The ancestor-guard walk climbs from each path only until it meets an entry it listed,
and the walks to the seals of one plan build read each entry their paths share once.
"""

from __future__ import annotations

import errno
import json
import os
import sys
import threading
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import sandbox, sandbox_plan, sandbox_workspace
from kiro_crew.apps import builtin_adoption_pins, credential_masks

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="Windows has no namespace or Seatbelt launcher"
)


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    home = (tmp_path / "home").resolve()
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    monkeypatch.setattr(credential_masks, "config_dir", lambda: home)
    credential_masks.clear_cache()
    sandbox.reset_backend()
    _install(home, "alpha", {"credentialMasks": ["token.json", "keys/"]})
    _install(home, "beta", {"agentReadOnlyDirs": ["notes"]})
    (home / "apps" / "alpha" / "data" / "keys").mkdir()
    (home / "apps" / "beta" / "data" / "notes").mkdir()
    yield home
    sandbox.reset_backend()
    credential_masks.clear_cache()


def _install(home: Path, name: str, declarations: dict[str, list[str]]) -> None:
    app = home / "apps" / name
    (app / "data").mkdir(parents=True, exist_ok=True)
    manifest = {"name": name, "version": "1.0.0", **declarations}
    (app / "app.json").write_text(json.dumps(manifest), encoding="utf-8")


def _count_listings(monkeypatch) -> dict[str, int]:
    """Count this thread's listings of the installed apps, by declaration kind.

    Only this thread's: the agent tool gate lists the same apps on a shared pool thread
    (``tool_gate_declarations``), which an earlier test on the worker may leave running.
    """
    counts: dict[str, int] = {}
    listing = credential_masks._installed_manifests
    test_thread = threading.get_ident()

    def counted(kind=credential_masks.CREDENTIAL_MASKS, **kwargs):
        if threading.get_ident() == test_thread:
            counts[kind.key] = counts.get(kind.key, 0) + 1
        return listing(kind, **kwargs)

    monkeypatch.setattr(credential_masks, "_installed_manifests", counted)
    return counts


def _launcher_text(argv: list[str]) -> str:
    script = sandbox._launcher_script_of(argv)
    assert script is not None
    try:
        return Path(script).read_text(encoding="utf-8")
    finally:
        os.unlink(script)


def test_one_namespace_spawn_lists_each_declaration_once(home, monkeypatch):
    monkeypatch.delenv("KIROCREW_SANDBOX_ACTIVE", raising=False)
    monkeypatch.setattr(sandbox, "detect_backend", lambda *_args, **_kwargs: "namespace")
    counts = _count_listings(monkeypatch)

    argv, script = sandbox.wrap_argv(["/bin/true"], mode="standard")

    assert script is not None and script in argv
    os.unlink(script)
    assert counts == {"credentialMasks": 1, "agentReadOnlyDirs": 1}


def _seatbelt_spawn_counts(monkeypatch, **kwargs) -> dict[str, int]:
    counts = _count_listings(monkeypatch)
    argv, profile = sandbox.wrap_argv(["/bin/true"], mode="standard", **kwargs)
    try:
        assert profile is not None and profile in argv
        assert "sandbox-exec" in [os.path.basename(arg) for arg in argv]
    finally:
        if profile is not None:
            os.unlink(profile)
    return counts


@pytest.mark.parametrize("with_windows", [False, True])
def test_one_sandbox_exec_spawn_lists_each_declaration_once(
    home, tmp_path, monkeypatch, with_windows
):
    monkeypatch.delenv("KIROCREW_SANDBOX_ACTIVE", raising=False)
    detected: list[str] = []
    monkeypatch.setattr(
        sandbox,
        "detect_backend",
        lambda *_args, **_kwargs: detected.append("sandbox-exec") or "sandbox-exec",
    )
    kwargs: dict[str, tuple[str, ...]] = {}
    if with_windows:
        hidden = tmp_path / "hidden"
        hidden.mkdir()
        kwargs = {"extra_hidden_dirs": (str(hidden),)}

    counts = _seatbelt_spawn_counts(monkeypatch, **kwargs)

    assert counts == {"credentialMasks": 1, "agentReadOnlyDirs": 1}
    assert detected


def test_the_next_seatbelt_spawn_lists_the_declarations_again(home, monkeypatch):
    monkeypatch.delenv("KIROCREW_SANDBOX_ACTIVE", raising=False)
    monkeypatch.setattr(sandbox, "detect_backend", lambda *_args, **_kwargs: "sandbox-exec")
    counts = _count_listings(monkeypatch)

    for spawns in (1, 2):
        argv, profile = sandbox.wrap_argv(["/bin/true"], mode="standard")
        try:
            assert profile is not None and profile in argv
            assert "sandbox-exec" in [os.path.basename(arg) for arg in argv]
        finally:
            if profile is not None:
                os.unlink(profile)
        assert counts == {"credentialMasks": spawns, "agentReadOnlyDirs": spawns}


@pytest.mark.parametrize("fallback", ["crew hides", "delegation refused"])
def test_one_seatbelt_fallback_from_kiro_delegation_lists_each_declaration_once(
    home, tmp_path, monkeypatch, fallback
):
    monkeypatch.delenv("KIROCREW_SANDBOX_ACTIVE", raising=False)
    _profile_text(sandbox.sandbox_exec_argv(["/bin/true"], "standard"))
    delegations: list[list[str]] = []

    def refuse_delegation(argv, *_args, **_kwargs):
        delegations.append(argv)
        return None

    def no_backend_detection(*_args, **_kwargs):
        raise AssertionError("the fallback returned before backend detection")

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sandbox, "kiro_internal_sandbox_enabled", lambda: True)
    monkeypatch.setattr(sandbox, "_delegate_to_kiro_internal_sandbox", refuse_delegation)
    monkeypatch.setattr(sandbox, "detect_backend", no_backend_detection)
    kwargs: dict[str, object] = {"is_kiro_cli": True}
    if fallback == "crew hides":
        hidden = tmp_path / "hidden"
        hidden.mkdir()
        kwargs["extra_hidden_dirs"] = (str(hidden),)

    counts = _seatbelt_spawn_counts(monkeypatch, **kwargs)

    assert counts == {"credentialMasks": 1, "agentReadOnlyDirs": 1}
    assert len(delegations) == (0 if fallback == "crew hides" else 1)


def test_the_next_spawn_reads_the_manifests_again(home, monkeypatch):
    with credential_masks.read_once_per_spawn():
        first = credential_masks.declared_crew_leaves()
    _install(home, "alpha", {"credentialMasks": ["other.json"]})
    with credential_masks.read_once_per_spawn():
        second = credential_masks.declared_crew_leaves()

    assert "apps/alpha/data/token.json" in first
    assert "apps/alpha/data/other.json" in second
    assert "apps/alpha/data/token.json" not in second


def test_a_recorded_install_retires_the_reading_inside_a_spawn(home, monkeypatch):
    with credential_masks.read_once_per_spawn():
        assert "apps/alpha/data/token.json" in credential_masks.declared_crew_leaves()
        _install(home, "alpha", {"credentialMasks": ["other.json"]})
        unchanged = credential_masks.declared_crew_leaves()
        credential_masks.remember_declaration("alpha")
        recorded = credential_masks.declared_crew_leaves()

    assert "apps/alpha/data/token.json" in unchanged
    assert "apps/alpha/data/other.json" in recorded
    assert "apps/alpha/data/token.json" not in recorded


def test_a_reading_does_not_outlive_its_scope(home, monkeypatch):
    counts = _count_listings(monkeypatch)
    with credential_masks.read_once_per_spawn():
        credential_masks.declared_masks()
        with credential_masks.read_once_per_spawn():
            credential_masks.declared_masks()
    credential_masks.declared_masks()
    credential_masks.declared_masks()

    assert counts == {"credentialMasks": 3}


def _flaky(
    real: Callable[..., object], target: Path | None = None
) -> tuple[Callable[..., object], list[object]]:
    """*real*, except that this thread's first call on *target* raises ``EMFILE``.

    Returns the wrapper and the list of this thread's calls on *target* (every call when
    *target* is ``None``), so a test sees whether the read was tried again. Other
    threads' calls, and calls on other paths, go through untouched.
    """
    test_thread = threading.get_ident()
    calls: list[object] = []

    def flaky(*args, **kwargs):
        first = args[0] if args else None
        if threading.get_ident() == test_thread and (
            target is None
            or (isinstance(first, (str, os.PathLike)) and os.fspath(first) == str(target))
        ):
            calls.append(first)
            if len(calls) == 1:
                raise OSError(errno.EMFILE, os.strerror(errno.EMFILE))
        return real(*args, **kwargs)

    return flaky, calls


def _fail_once(monkeypatch, failing: str, home: Path) -> list[object]:
    """Make this thread's first *failing* read raise, and return that read's calls."""
    alpha = home / "apps" / "alpha" / "app.json"
    if failing == "manifest read":
        flaky, calls = _flaky(credential_masks._read_json, alpha)
        monkeypatch.setattr(credential_masks, "_read_json", flaky)
    elif failing == "frozen built-ins":
        flaky, calls = _flaky(builtin_adoption_pins.load_adoption_pins)
        monkeypatch.setattr(builtin_adoption_pins, "load_adoption_pins", flaky)
    else:
        name, target = {
            "manifest stat": ("stat", alpha),
            "installed apps listing": ("scandir", home / "apps"),
            "built-in apps listing": ("scandir", credential_masks._builtins_root()),
        }[failing]
        flaky, calls = _flaky(getattr(os, name), target)
        # The module's own ``os`` binding, so no other module's call reaches the fault.
        monkeypatch.setattr(credential_masks, "os", SimpleNamespace(**{**vars(os), name: flaky}))
    return calls


@pytest.mark.parametrize(
    ("failing", "loses_alpha"),
    [
        ("manifest read", True),
        ("manifest stat", True),
        ("installed apps listing", True),
        ("built-in apps listing", False),
        ("frozen built-ins", False),
    ],
)
def test_a_read_that_fails_inside_a_spawn_is_read_again(home, monkeypatch, failing, loses_alpha):
    calls = _fail_once(monkeypatch, failing, home)

    with credential_masks.read_once_per_spawn():
        failed = credential_masks.declared_masks()
        read_again = credential_masks.declared_masks()
        tries_after_reading_again = len(calls)
        kept = credential_masks.declared_masks()
        tries_after_keeping = len(calls)
    outside = credential_masks.declared_masks()

    # The failed listing was not kept, so the next ask read again; that one was kept.
    assert tries_after_reading_again == tries_after_keeping == 2
    assert ("alpha" in failed) is not loses_alpha
    assert read_again == kept == outside
    assert kept["alpha"] == ("token.json", "keys/")


def test_a_data_home_that_does_not_resolve_answers_inside_a_spawn_as_outside(home, monkeypatch):
    def unresolvable():
        raise OSError(errno.EACCES, os.strerror(errno.EACCES))

    monkeypatch.setattr(credential_masks, "config_dir", unresolvable)
    outside = credential_masks.declared_masks()
    with credential_masks.read_once_per_spawn():
        inside = credential_masks.declared_masks()

    assert inside == outside


def test_a_manifest_that_does_not_parse_is_read_once_like_any_other(home, monkeypatch):
    (home / "apps" / "beta" / "app.json").write_text("{not json", encoding="utf-8")
    outside = credential_masks.declared_masks()
    counts = _count_listings(monkeypatch)

    with credential_masks.read_once_per_spawn():
        first = credential_masks.declared_masks()
        second = credential_masks.declared_masks()

    assert counts == {"credentialMasks": 1}
    assert first == second == outside


@pytest.mark.parametrize(
    ("level", "with_windows"),
    [("standard", False), ("strict", False), ("cc", False), ("standard", True)],
)
def test_one_reading_per_spawn_plans_the_same_launcher(home, tmp_path, level, with_windows):
    kwargs: dict[str, tuple[str, ...]] = {}
    if with_windows:
        hidden = tmp_path / "hidden"
        hidden.mkdir()
        kwargs = {
            "extra_hidden_dirs": (str(hidden),),
            "extra_visible_dirs": (str(home / "apps" / "beta" / "data" / "notes"),),
        }
    # The first spawn creates the mask targets; the compared ones find them in place.
    _launcher_text(sandbox.namespace_argv(["/bin/true"], level, **kwargs))

    unscoped = _launcher_text(sandbox.namespace_argv(["/bin/true"], level, **kwargs))
    with credential_masks.read_once_per_spawn():
        scoped = _launcher_text(sandbox.namespace_argv(["/bin/true"], level, **kwargs))

    assert "apps/alpha/data/token.json" in scoped
    assert scoped == unscoped


def _profile_text(wrapped: tuple[list[str], str | None]) -> str:
    _argv, profile = wrapped
    assert profile is not None
    try:
        return Path(profile).read_text(encoding="utf-8")
    finally:
        os.unlink(profile)


@pytest.mark.parametrize(
    ("level", "with_windows"),
    [
        ("standard", False),
        ("strict", False),
        ("cc", False),
        ("standard", True),
        ("strict", True),
        ("cc", True),
    ],
)
def test_one_reading_per_spawn_plans_the_same_seatbelt_profile(home, tmp_path, level, with_windows):
    kwargs: dict[str, tuple[str, ...]] = {}
    if with_windows:
        hidden = tmp_path / "hidden"
        hidden.mkdir()
        kwargs = {
            "extra_hidden_dirs": (str(hidden),),
            "extra_visible_dirs": (str(home / "apps" / "beta" / "data" / "notes"),),
        }
    _profile_text(sandbox.sandbox_exec_argv(["/bin/true"], level, **kwargs))

    unscoped = _profile_text(sandbox.sandbox_exec_argv(["/bin/true"], level, **kwargs))
    with credential_masks.read_once_per_spawn():
        scoped = _profile_text(sandbox.sandbox_exec_argv(["/bin/true"], level, **kwargs))

    assert "apps/alpha/data/token.json" in scoped
    assert scoped == unscoped


def _climb_every_path(paths: tuple[str, ...]) -> list[str]:
    """Every path's own climb to the root, deduplicated afterwards."""
    guards: list[str] = []
    for item in paths:
        current = os.path.normpath(item)
        while os.path.dirname(current) != current:
            guards.append(current)
            current = os.path.dirname(current)
    return list(dict.fromkeys(guards))


@pytest.mark.parametrize(
    "paths",
    [
        ("/a/b/c", "/a/b/c", "/a/x/y", "/a/b", "/a/b/c/d"),
        ("/a/b/c/d", "/a/b", "/a/b/c/d/e", "/z"),
        ("rel/one", "rel/two", "./rel", "", ".", "/", "//srv//data/", "/srv/data/old"),
        (),
    ],
)
def test_the_ancestor_walk_lists_what_climbing_every_path_lists(paths):
    assert sandbox_plan.path_ancestor_guards(paths) == _climb_every_path(paths)


def test_the_ancestor_walk_stops_at_an_entry_it_listed(monkeypatch):
    calls = 0
    dirname = os.path.dirname
    the_walk = sandbox_plan.path_ancestor_guards.__code__

    def counted(path):
        nonlocal calls
        # The stdlib's own dirname: count only the walk's calls, not another thread's.
        if sys._getframe(1).f_code is the_walk:
            calls += 1
        return dirname(path)

    monkeypatch.setattr(sandbox_plan.os.path, "dirname", counted)
    depth_six = "/a/b/c/d/e/f"
    guards = sandbox_plan.path_ancestor_guards((depth_six,) * 50)

    assert guards == ["/a/b/c/d/e/f", "/a/b/c/d/e", "/a/b/c/d", "/a/b/c", "/a/b", "/a"]
    # One climb of six steps and its stop at the root; each repeat stops at once.
    assert calls == 7


def test_one_plan_build_reads_each_entry_its_walks_share_once(home, monkeypatch):
    reads: list[str] = []
    readlink = os.readlink
    the_walk = sandbox_workspace._resolution_entries.__code__
    test_thread = threading.get_ident()

    def counted(path, *args, **kwargs):
        # The stdlib's own readlink: count only this thread's walk, not any other call.
        if threading.get_ident() == test_thread and sys._getframe(1).f_code is the_walk:
            reads.append(os.fspath(path))
        return readlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "readlink", counted)
    sandbox._spawn_plan(sandbox_plan.BACKEND_NAMESPACE, "standard")

    # Every walk starts at the root, so without a shared reading its first names are
    # read again by each walk.
    assert reads
    assert [path for path, count in Counter(reads).items() if count > 1] == []


def test_walks_that_share_their_reads_list_what_each_walk_lists_alone(tmp_path):
    root = tmp_path.resolve()
    (root / "real" / "kiro" / "agents").mkdir(parents=True)
    (root / "links").mkdir()
    (root / "links" / "current").symlink_to(root / "real" / "kiro")
    (root / "xl").symlink_to(root / "links")
    (root / ".kiro").symlink_to("xl/../links/current")
    (root / "loop").symlink_to("/".join(["loop"] * 200))
    paths = [
        str(root / rel)
        for rel in (
            ".kiro/agents",
            ".kiro/agents/spec.json",
            "xl/current/agents",
            "real/kiro/../kiro/agents",
            "links/current",
            "absent/name",
            "absent",
            ".kiro/absent/deeper",
            "loop/agents",
        )
    ]
    links: dict[str, str | bool] = {}

    shared = [sandbox_workspace._resolution_entries(path, links) for path in paths * 2]

    assert shared == [sandbox_workspace._resolution_entries(path) for path in paths * 2]


def test_a_read_that_fails_other_than_not_there_is_read_again(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    (root / "real").mkdir()
    (root / "link").symlink_to(root / "real")
    flaky, calls = _flaky(os.readlink, root / "link")
    monkeypatch.setattr(os, "readlink", flaky)
    links: dict[str, str | bool] = {}

    failed = sandbox_workspace._resolution_entries(str(root / "link" / "x"), links)
    read_again = sandbox_workspace._resolution_entries(str(root / "link" / "x"), links)

    # The failed read stopped its own walk only; the next walk read the link afresh.
    assert len(calls) == 2
    assert str(root / "real") not in failed
    assert read_again == sandbox_workspace._resolution_entries(str(root / "link" / "x"))
    assert str(root / "real") in read_again


def test_a_walk_that_reaches_its_object_reports_what_realpath_answers(tmp_path):
    root = tmp_path.resolve()
    (root / "real" / "kiro" / "agents").mkdir(parents=True)
    (root / "real" / "kiro" / "agents" / "spec.json").write_text("{}", encoding="utf-8")
    (root / "links").mkdir()
    (root / "links" / "current").symlink_to(root / "real" / "kiro")
    (root / "xl").symlink_to(root / "links")
    (root / ".kiro").symlink_to("xl/../links/current")
    (root / "rel").symlink_to("real/kiro/agents/spec.json")
    (root / "loop").symlink_to("/".join(["loop"] * 200))
    (root / "dangling").symlink_to(root / "nowhere")
    reached_paths = [
        ".kiro/agents",
        ".kiro/agents/spec.json",
        "xl/current/agents",
        "real/kiro/../kiro/agents",
        "links/current",
        "rel",
        "",
    ]
    links: dict[str, str | bool] = {}

    for rel in reached_paths * 2:
        path = str(root / rel) if rel else str(root)
        reached: list[str] = []
        sandbox_workspace._resolution_entries(path, links, reached)
        assert reached == [os.path.realpath(path)], path
    # A walk that does not reach an object leaves *reached* alone: the caller asks
    # ``realpath`` itself.
    for rel in ("absent/name", "absent", ".kiro/absent/deeper", "loop/agents", "dangling"):
        reached = []
        sandbox_workspace._resolution_entries(str(root / rel), links, reached)
        assert reached == [], rel


def test_the_plan_resolves_its_masks_and_app_pins_as_realpath_under_a_linked_home(
    tmp_path, monkeypatch
):
    from kiro_crew import sandbox_argv

    real_home = tmp_path.resolve() / "real-home"
    real_home.mkdir()
    linked_home = tmp_path.resolve() / "home"
    linked_home.symlink_to(real_home)
    crew = linked_home / ".kiro" / "crew"
    crew.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(linked_home))
    monkeypatch.setenv("KIROCREW_HOME", str(crew))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    monkeypatch.setattr(credential_masks, "config_dir", lambda: crew)
    credential_masks.clear_cache()
    sandbox.reset_backend()
    _install(crew, "alpha", {"credentialMasks": ["token.json", "keys/"]})
    (crew / "apps" / "alpha" / "data" / "keys").mkdir()
    try:
        request = sandbox_plan.SandboxRequest(tier="standard")
        host = sandbox_argv._live_plan_host(request)
        caps = sandbox_plan.CAPABILITIES[request.backend]
        sources = sandbox_plan._mask_sources(sandbox_plan._tier_dirs(request, host, caps), host)
    finally:
        sandbox.reset_backend()
        credential_masks.clear_cache()

    expected = tuple(
        dict.fromkeys(
            resolved
            for source in sources
            if os.path.exists(source) and (resolved := os.path.realpath(source)) != source
        )
    )
    assert host.mask_target_spellings == expected
    assert any(spelling.startswith(str(real_home)) for spelling in expected)
    # The app's folder is pinned after the masks once, under whichever spelling reached it.
    alpha = os.path.realpath(crew / "apps" / "alpha")
    assert [os.path.realpath(pin) for pin in host.mask_parent_pins].count(alpha) == 1
