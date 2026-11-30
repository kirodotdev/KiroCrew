"""``extra_hidden_dirs`` on the backend SDK's sandboxed spawns (seam level 18).

What is pinned: the keyword only adds hidden paths (no option that lifts, windows or
unseals a mask is offered next to it), each entry is made absolute once at the SDK
entry and handed to the chokepoint as that one spelling, an entry overlapping one of
the data home's read-only leaves (the governance ceilings among them) is refused, a
spawn that would not carry the paths is refused, and every refusal happens before
anything is prepared, on all four spawn names.

``hide_data_home_secrets`` (seam level 21) feeds the same mask from the gateway's own
read+write floor (``security.sensitive_home_dirs()``) at the default and the live data
home, less every read-only leaf, so the ceilings stay readable and the secrets hidden.
"""

from __future__ import annotations

import asyncio
import inspect
import os
from pathlib import Path

import pytest

from kiro_crew import sandbox
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps.backend_sdk import spawn as sdk_spawn
from kiro_crew.config.loader import config_dir
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_SPAWN_NAMES = ("sandboxed_argv", "sandboxed_argv_async", "run_sandboxed", "run_sandboxed_async")


class _Prepare:
    """A stand-in chokepoint: records each call and returns a plan with no cleanup."""

    def __init__(self) -> None:
        self.calls: list[tuple[tuple, dict]] = []

    def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return (["wrapped", *args[0]], {"PATH": "/usr/bin"}, None)


class _PrepareAsync(_Prepare):
    async def __call__(self, *args, **kwargs):  # type: ignore[override]
        return super().__call__(*args, **kwargs)


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=FALLBACK_TIMEOUT_SECS))


@pytest.fixture
def chokepoint(monkeypatch):
    """Both chokepoints recorded, the mask reported as applied, no child run."""
    prepare, prepare_async = _Prepare(), _PrepareAsync()
    asked: list[str] = []

    def applies(mode):
        asked.append(mode)
        return True

    monkeypatch.setattr("kiro_crew.sandbox.sandboxed_spawn_argv", prepare)
    monkeypatch.setattr("kiro_crew.sandbox.sandboxed_spawn_argv_async", prepare_async)
    monkeypatch.setattr("kiro_crew.sandbox.credential_mask_applies", applies)
    monkeypatch.setattr("kiro_crew.sandbox.run_limited", lambda argv, **kw: ("ran", argv, kw))
    return prepare, prepare_async, asked


def test_the_keyword_is_a_level_eighteen_keyword_on_all_four_names() -> None:
    assert sdk._KEYWORD_LEVELS["extra_hidden_dirs"] == 18 <= sdk.SDK_LEVEL
    assert "extra_hidden_dirs" not in sdk.__all__
    for name in _SPAWN_NAMES:
        parameters = inspect.signature(getattr(sdk, name)).parameters
        assert parameters["extra_hidden_dirs"].default == (), name
        assert parameters["extra_hidden_dirs"].kind is inspect.Parameter.KEYWORD_ONLY, name


@pytest.mark.parametrize(
    "knob", ["extra_visible_dirs", "extra_private_dirs", "extra_writable_dirs", "is_kiro_cli"]
)
def test_no_name_offers_an_option_that_lifts_or_opens_a_mask(knob) -> None:
    for name in _SPAWN_NAMES:
        assert knob not in inspect.signature(getattr(sdk, name)).parameters, name


def test_a_relative_entry_is_made_absolute_once_and_forwarded(chokepoint, tmp_path) -> None:
    prepare, _, asked = chokepoint
    private = tmp_path / "private"
    sdk.sandboxed_argv(
        ["tex", "doc.tex"],
        mode="strict",
        extra_hidden_dirs=["kc-hidden-probe", private, str(private / ".." / "private")],
    )
    ((args, kwargs),) = prepare.calls
    assert args == (["tex", "doc.tex"], "strict")
    assert kwargs["extra_hidden_dirs"] == (
        os.path.join(os.getcwd(), "kc-hidden-probe"),
        str(private),
    )
    assert asked == ["strict"]


def test_no_entry_leaves_the_chokepoint_call_unchanged(chokepoint) -> None:
    prepare, _, asked = chokepoint
    sdk.sandboxed_argv(["ls"], extra_hidden_dirs=[])
    assert prepare.calls == [((["ls"], "standard"), {"env": None, "strip_python_env": False})]
    assert asked == []


def test_a_data_home_secret_beside_the_ceilings_may_be_hidden(chokepoint) -> None:
    prepare, _, _ = chokepoint
    secret = config_dir() / "sel_hmac.key"
    sdk.run_sandboxed(["tex"], mode="strict", extra_hidden_dirs=[secret])
    ((_args, kwargs),) = prepare.calls
    assert kwargs["extra_hidden_dirs"] == (str(secret),)


@pytest.mark.parametrize(
    "entry",
    [
        "a single path, not a list",
        b"bytes",
        Path("one-path"),
    ],
)
def test_one_path_instead_of_a_list_is_refused_before_preparing(chokepoint, entry) -> None:
    prepare, _, _ = chokepoint
    with pytest.raises(TypeError):
        sdk.sandboxed_argv(["ls"], extra_hidden_dirs=entry)
    assert prepare.calls == []


@pytest.mark.parametrize(
    ("entry", "error"),
    [
        (7, TypeError),
        (None, TypeError),
        (b"/x", TypeError),
        ("", ValueError),
        ("a\x00b", ValueError),
    ],
)
def test_a_malformed_entry_is_refused_before_preparing(chokepoint, entry, error) -> None:
    prepare, prepare_async, asked = chokepoint
    with pytest.raises(error):
        sdk.sandboxed_argv(["ls"], extra_hidden_dirs=[entry])
    with pytest.raises(error):
        sdk.run_sandboxed(["ls"], extra_hidden_dirs=[entry])
    with pytest.raises(error):
        _run(sdk.sandboxed_argv_async(["ls"], extra_hidden_dirs=[entry]))
    with pytest.raises(error):
        _run(sdk.run_sandboxed_async(["ls"], extra_hidden_dirs=[entry]))
    assert prepare.calls == [] and prepare_async.calls == [] and asked == []


def _ceiling_entry(spelling: str) -> Path:
    """*spelling* under the live data home; ``~`` names the home-relative ceiling."""
    if spelling == "~":
        return Path.home() / ".kiro" / "crew" / "security_policy.json"
    return config_dir() / spelling


@pytest.mark.parametrize(
    "spelling",
    [
        "security_policy.json",
        "admission_policy.json",
        "computer_use.json",
        "profiles",
        "profiles/default.json",
        ".",
        "..",
        "~",
    ],
)
def test_an_entry_overlapping_a_read_only_leaf_is_refused_on_every_name(
    chokepoint, spelling
) -> None:
    prepare, prepare_async, asked = chokepoint
    entry = _ceiling_entry(spelling)
    with pytest.raises(ValueError, match="overlaps"):
        sdk.sandboxed_argv(["ls"], extra_hidden_dirs=[entry])
    with pytest.raises(ValueError, match="overlaps"):
        sdk.run_sandboxed(["ls"], extra_hidden_dirs=[entry])
    with pytest.raises(ValueError, match="overlaps"):
        _run(sdk.sandboxed_argv_async(["ls"], extra_hidden_dirs=[entry]))
    with pytest.raises(ValueError, match="overlaps"):
        _run(sdk.run_sandboxed_async(["ls"], extra_hidden_dirs=[entry]))
    assert prepare.calls == [] and prepare_async.calls == [] and asked == []


def test_the_ceilings_checked_are_the_sandbox_read_only_leaves_under_the_live_home() -> None:
    targets = {os.path.realpath(t) for t in sdk_spawn._ceiling_targets()}
    for leaf in ("security_policy.json", "admission_policy.json", "profiles", "computer_use.json"):
        assert leaf in sandbox._CREW_READONLY_LEAVES, leaf
        assert os.path.realpath(config_dir() / leaf) in targets, leaf


def test_a_spawn_that_would_not_carry_the_paths_is_refused(monkeypatch, chokepoint) -> None:
    prepare, prepare_async, _ = chokepoint
    monkeypatch.setattr("kiro_crew.sandbox.credential_mask_applies", lambda mode: False)
    hidden = ["kc-hidden-probe"]
    for call in (
        lambda: sdk.sandboxed_argv(["ls"], extra_hidden_dirs=hidden),
        lambda: sdk.run_sandboxed(["ls"], extra_hidden_dirs=hidden),
        lambda: _run(sdk.sandboxed_argv_async(["ls"], extra_hidden_dirs=hidden)),
        lambda: _run(sdk.run_sandboxed_async(["ls"], extra_hidden_dirs=hidden)),
    ):
        with pytest.raises(sdk.SandboxUnavailableError) as raised:
            call()
        assert raised.value.kind == "no_backend"
    assert prepare.calls == [] and prepare_async.calls == []


def test_another_tier_is_refused_before_the_paths_are_checked(chokepoint) -> None:
    prepare, _, asked = chokepoint
    with pytest.raises(ValueError, match="sandbox mode"):
        sdk.sandboxed_argv(["ls"], mode="off", extra_hidden_dirs=["kc-hidden-probe"])
    assert prepare.calls == [] and asked == []


def test_run_sandboxed_forwards_the_paths_and_runs_the_wrapped_argv(chokepoint) -> None:
    prepare, _, _ = chokepoint
    got = sdk.run_sandboxed(
        ["tex"], mode="strict", extra_hidden_dirs=["kc-hidden-probe"], check=True
    )
    assert got == ("ran", ["wrapped", "tex"], {"env": {"PATH": "/usr/bin"}, "check": True})
    ((_args, kwargs),) = prepare.calls
    assert kwargs["extra_hidden_dirs"] == (os.path.join(os.getcwd(), "kc-hidden-probe"),)


def test_the_async_preparation_forwards_the_same_paths(chokepoint) -> None:
    _, prepare_async, asked = chokepoint
    plan = _run(sdk.sandboxed_argv_async(["tex"], mode="strict", extra_hidden_dirs=["kc-a"]))
    assert plan == (["wrapped", "tex"], {"PATH": "/usr/bin"}, None)
    ((args, kwargs),) = prepare_async.calls
    assert args == (["tex"], "strict")
    assert kwargs == {
        "env": None,
        "strip_python_env": False,
        "extra_hidden_dirs": (os.path.join(os.getcwd(), "kc-a"),),
    }
    assert asked == ["strict"]


def test_the_async_run_forwards_the_paths_to_its_preparation(monkeypatch, chokepoint) -> None:
    _, prepare_async, _ = chokepoint

    class _Done:
        returncode = 0
        pid = 0

        async def communicate(self, _input=None):
            return (b"out", b"")

    async def fake_create(*argv, **kwargs):
        return _Done()

    monkeypatch.setattr("kiro_crew.sandbox.create_subprocess_limited", fake_create)
    monkeypatch.setattr(
        "kiro_crew.platform_compat._isolated_group_of_live_child", lambda pid, *, reaped: None
    )
    done = _run(sdk.run_sandboxed_async(["tex"], mode="strict", extra_hidden_dirs=["kc-b"]))
    assert done.stdout == b"out"
    ((_args, kwargs),) = prepare_async.calls
    assert kwargs["extra_hidden_dirs"] == (os.path.join(os.getcwd(), "kc-b"),)


# --------------------------------------------------------------------------- #
# hide_data_home_secrets (seam level 21): the gateway's own secret list, by reference
# --------------------------------------------------------------------------- #

_FAKE_SENSITIVE = (
    ".aws",
    ".kiro/crew/.env",
    ".kiro/crew/sel_hmac.key",
    ".kiro/crew/security_policy.json",
    ".kiro/crew/profiles",
    ".kiro/crew/config-provenance/endorsed/computer_use.json",
    ".kirocrew/.local_secret",
)


def _forwarded(prepare: _Prepare) -> tuple[str, ...]:
    ((_args, kwargs),) = prepare.calls
    return kwargs["extra_hidden_dirs"]


def _held(hidden: tuple[str, ...], path: os.PathLike[str] | str) -> bool:
    """Whether an entry of *hidden* is *path* or one of its ancestors, so the child cannot read it."""
    target = os.path.normcase(os.path.abspath(path))
    return any(
        target == os.path.normcase(entry) or target.startswith(os.path.normcase(entry) + os.sep)
        for entry in hidden
    )


def _covers(hidden: tuple[str, ...], path: os.PathLike[str] | str) -> bool:
    """Whether an entry of *hidden* is, holds or sits in *path*."""
    target = os.path.normcase(os.path.abspath(path))
    for entry in hidden:
        mine = os.path.normcase(entry)
        if mine == target or target.startswith(mine + os.sep) or mine.startswith(target + os.sep):
            return True
    return False


def test_hide_data_home_secrets_is_a_level_twenty_one_keyword_on_all_four_names() -> None:
    assert sdk._KEYWORD_LEVELS["hide_data_home_secrets"] == 21 <= sdk.SDK_LEVEL
    assert "hide_data_home_secrets" not in sdk.__all__
    for name in _SPAWN_NAMES:
        parameter = inspect.signature(getattr(sdk, name)).parameters["hide_data_home_secrets"]
        assert parameter.default is False, name
        assert parameter.kind is inspect.Parameter.KEYWORD_ONLY, name


def test_left_off_the_chokepoint_call_is_unchanged(chokepoint) -> None:
    prepare, _, asked = chokepoint
    sdk.sandboxed_argv(["ls"], hide_data_home_secrets=False)
    assert prepare.calls == [((["ls"], "standard"), {"env": None, "strip_python_env": False})]
    assert asked == []


def test_the_list_is_read_from_the_gateway_at_call_time(monkeypatch, chokepoint) -> None:
    prepare, _, asked = chokepoint
    monkeypatch.setattr("kiro_crew.security.sensitive_home_dirs", lambda: _FAKE_SENSITIVE)
    sdk.sandboxed_argv(["tex"], mode="strict", hide_data_home_secrets=True)
    hidden = _forwarded(prepare)
    home, data_home = Path.home(), config_dir()
    for path in (
        home / ".aws",
        home / ".kiro" / "crew" / ".env",
        home / ".kiro" / "crew" / "sel_hmac.key",
        home / ".kirocrew" / ".local_secret",
        # The data-home leaves are hidden at the live data home too.
        data_home / ".env",
        data_home / "sel_hmac.key",
    ):
        assert os.path.abspath(path) in hidden, path
    assert len(hidden) == len(set(hidden))
    assert asked == ["strict"]


def test_the_four_ceilings_are_left_out_at_every_spelling(monkeypatch, chokepoint) -> None:
    prepare, _, _ = chokepoint
    monkeypatch.setattr("kiro_crew.security.sensitive_home_dirs", lambda: _FAKE_SENSITIVE)
    sdk.run_sandboxed(["tex"], mode="strict", hide_data_home_secrets=True)
    hidden = _forwarded(prepare)
    for root in (Path.home() / ".kiro" / "crew", config_dir()):
        for leaf in sdk_spawn.READABLE_CEILING_LEAVES:
            assert not _covers(hidden, root / leaf), root / leaf
        # A read-only leaf that is not one of the four is hidden, whatever the list says.
        assert _held(hidden, root / "config-provenance"), root


def test_the_live_list_hides_the_secrets_and_leaves_every_ceiling_readable(chokepoint) -> None:
    from kiro_crew import security

    prepare, _, _ = chokepoint
    sdk.sandboxed_argv(["tex"], mode="strict", hide_data_home_secrets=True)
    hidden = _forwarded(prepare)
    data_home = config_dir()
    for secret in (".env", "live_target.json", ".local_secret", "sel_hmac.key"):
        assert os.path.abspath(data_home / secret) in hidden, secret
    for leaf in sandbox._CREW_READONLY_LEAVES:
        if leaf in sdk_spawn.READABLE_CEILING_LEAVES:
            assert not _covers(hidden, data_home / leaf), leaf
        else:
            assert _held(hidden, data_home / leaf), leaf
    # Every other entry of the gateway's list is hidden under the home directory.
    for rel in security.sensitive_home_dirs():
        path = os.path.join(str(Path.home()), rel)
        if sdk_spawn._ceiling_overlap(path) is None:
            assert os.path.abspath(path) in hidden, rel


def _leaves_the_gateway_list_names() -> set[str]:
    """The data-home leaves ``security.sensitive_home_dirs()`` names, relative to the data home."""
    from kiro_crew import security

    prefixes = tuple(f"{p.rstrip('/')}/" for p in security.crew_home_prefixes())
    named: set[str] = set()
    for rel in security.sensitive_home_dirs():
        rel = rel.replace(os.sep, "/")
        named.update(rel[len(p) :].rstrip("/") for p in prefixes if rel.startswith(p))
    return named


@pytest.mark.parametrize("relocated", [False, True], ids=["default-home", "relocated-home"])
def test_every_secret_leaf_stays_hidden_at_both_data_homes(
    monkeypatch, tmp_path, chokepoint, relocated
) -> None:
    # The option leaves out an entry that overlaps a read-only leaf. If an entry ever
    # held one (a parent of ``profiles/``, say), every secret beneath it would be left
    # out with it. So whatever the list holds, each secret leaf must still be hidden,
    # at the default data home and at the live one.
    if relocated:
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "relocated-crew"))
    prepare, _, _ = chokepoint
    sdk.sandboxed_argv(["tex"], mode="strict", hide_data_home_secrets=True)
    hidden = _forwarded(prepare)
    roots = (Path.home() / ".kiro" / "crew", config_dir())
    if relocated:
        assert roots[0] != roots[1]
    named = _leaves_the_gateway_list_names()

    def is_named(leaf: str) -> bool:
        return any(leaf == n or leaf.startswith(n + "/") for n in named)

    secrets = {".env", "live_target.json", ".local_secret", "sel_hmac.key"}
    hidden_leaves = {leaf for leaf in sandbox._CREW_HIDDEN_LEAVES if is_named(leaf)}
    visible_secrets = {leaf for leaf in sandbox._CREW_SANDBOX_VISIBLE_LEAVES if is_named(leaf)}
    for root in roots:
        for leaf in sorted(secrets | hidden_leaves | visible_secrets):
            assert _held(hidden, root / leaf), root / leaf
        # The per-bridge tokens are a secret even though the sandbox seals them read-only.
        assert _held(hidden, root / "crew-oauth-bridge"), root
        # Exactly the four ceilings stay readable: every other read-only leaf is hidden.
        readable = {
            leaf for leaf in sandbox._CREW_READONLY_LEAVES if not _held(hidden, root / leaf)
        }
        assert readable == set(sdk_spawn.READABLE_CEILING_LEAVES), (root, readable)
        for leaf in sdk_spawn.READABLE_CEILING_LEAVES:
            assert not _covers(hidden, root / leaf), root / leaf
    # A hidden leaf the gateway's list does not name is masked by the tier in every
    # mode; the only one is the sealed scratch root, the agent's own write area.
    tier_only = {leaf for leaf in sandbox._CREW_HIDDEN_LEAVES if not is_named(leaf)}
    assert tier_only <= set(sandbox._CREW_SEALED_MASK_LEAVES), tier_only


def test_the_readable_ceilings_are_read_only_leaves_of_the_sandbox() -> None:
    # Each stays readable because the sandbox seals it read-only in every mode.
    assert set(sdk_spawn.READABLE_CEILING_LEAVES) <= set(sandbox._CREW_READONLY_LEAVES)


def test_no_entry_of_the_gateway_list_holds_a_readable_ceiling() -> None:
    # The option leaves out an entry that overlaps one of the four ceilings. An entry
    # that HELD one would be left out whole, with the secrets beside it, so none may.
    from kiro_crew import security

    prefixes = tuple(f"{p.rstrip('/')}/" for p in security.crew_home_prefixes())
    for rel in security.sensitive_home_dirs():
        rel = rel.replace(os.sep, "/")
        leaf = next((rel[len(p) :] for p in prefixes if rel.startswith(p)), None)
        if leaf is None:
            continue
        held = [
            ro for ro in sdk_spawn.READABLE_CEILING_LEAVES if ro.startswith(leaf.rstrip("/") + "/")
        ]
        assert held == [], (rel, held)


def test_the_option_adds_to_the_callers_own_paths(monkeypatch, chokepoint) -> None:
    prepare, _, _ = chokepoint
    monkeypatch.setattr("kiro_crew.security.sensitive_home_dirs", lambda: (".aws",))
    sdk.sandboxed_argv(
        ["tex"], mode="strict", extra_hidden_dirs=["kc-hidden-probe"], hide_data_home_secrets=True
    )
    # The caller's own paths first, then the gateway's list, then its read-only leaves.
    assert _forwarded(prepare)[:2] == (
        os.path.join(os.getcwd(), "kc-hidden-probe"),
        os.path.abspath(Path.home() / ".aws"),
    )


def test_a_callers_ceiling_entry_is_still_refused_beside_the_option(chokepoint) -> None:
    prepare, _, _ = chokepoint
    with pytest.raises(ValueError, match="overlaps"):
        sdk.sandboxed_argv(
            ["ls"],
            extra_hidden_dirs=[config_dir() / "security_policy.json"],
            hide_data_home_secrets=True,
        )
    assert prepare.calls == []


@pytest.mark.parametrize("value", [1, "yes", None, 0.0])
def test_a_flag_that_is_not_a_bool_is_refused_before_preparing(chokepoint, value) -> None:
    prepare, prepare_async, asked = chokepoint
    with pytest.raises(TypeError, match="bool"):
        sdk.sandboxed_argv(["ls"], hide_data_home_secrets=value)
    with pytest.raises(TypeError, match="bool"):
        sdk.run_sandboxed(["ls"], hide_data_home_secrets=value)
    with pytest.raises(TypeError, match="bool"):
        _run(sdk.sandboxed_argv_async(["ls"], hide_data_home_secrets=value))
    with pytest.raises(TypeError, match="bool"):
        _run(sdk.run_sandboxed_async(["ls"], hide_data_home_secrets=value))
    assert prepare.calls == [] and prepare_async.calls == [] and asked == []


def test_a_spawn_that_would_not_carry_the_secrets_is_refused(monkeypatch, chokepoint) -> None:
    prepare, prepare_async, _ = chokepoint
    monkeypatch.setattr("kiro_crew.sandbox.credential_mask_applies", lambda mode: False)
    for call in (
        lambda: sdk.sandboxed_argv(["tex"], hide_data_home_secrets=True),
        lambda: sdk.run_sandboxed(["tex"], hide_data_home_secrets=True),
        lambda: _run(sdk.sandboxed_argv_async(["tex"], hide_data_home_secrets=True)),
        lambda: _run(sdk.run_sandboxed_async(["tex"], hide_data_home_secrets=True)),
    ):
        with pytest.raises(sdk.SandboxUnavailableError) as raised:
            call()
        assert raised.value.kind == "no_backend"
    assert prepare.calls == [] and prepare_async.calls == []


def test_the_async_names_resolve_the_secrets_off_the_loop(monkeypatch, chokepoint) -> None:
    import threading

    _, prepare_async, _ = chokepoint
    threads: list[int] = []
    resolve = sdk_spawn._data_home_secret_dirs

    def recorded():
        threads.append(threading.get_ident())
        return resolve()

    monkeypatch.setattr(sdk_spawn, "_data_home_secret_dirs", recorded)
    _run(sdk.sandboxed_argv_async(["tex"], mode="strict", hide_data_home_secrets=True))
    assert len(threads) == 1 and threads[0] != threading.get_ident()
    ((_args, kwargs),) = prepare_async.calls
    assert os.path.abspath(config_dir() / ".env") in kwargs["extra_hidden_dirs"]
