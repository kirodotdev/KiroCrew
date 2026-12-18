"""Window listing and targeting: ``computer_list_windows`` and ``window_id``, through
the dispatcher.

``apps_macos.list_apps`` collapses an app to its frontmost titled window, so a small
helper window with a generic title (a 66x20 window titled "Window") can win the
collapse and hide the app's other windows from the model. This tool lists them.

The cases pinned below:

* an auxiliary window in front of the main one: both are listed, front to back;
* the target policy refuses a denied app before listing, and hides a denied window;
* the reply goes through the observation ceiling and the redaction pass;
* every listing ends with a static note that windows can be left out, each field is
  redacted before it is clipped, and a driver failure is an error, not an empty
  listing;
* the class table carries ``mutate`` for the tool, and a call with no read-only ACP
  kind is not auto-approved, which the ACP kind decides whatever the class;
* naming a window's id reads that window, and actions that name it stay bound to it;
* the selected window closes, or its id is recycled by another process: refused;
* ``window_id`` is bounded by the 32-bit maximum, inclusive.

Zero native calls: every case runs on the shipped fake backend. Each platform's own
enumeration is pinned in that platform's test file.
"""

from __future__ import annotations

import dataclasses
from dataclasses import replace
from pathlib import Path

import pytest
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _dispatch, _enable

from kiro_crew import mcp_computer
from kiro_crew.computer_use import (
    backend,
    gate,
)
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import (
    linux_driver,
    macos_driver,
    render,
    tools,
    windows_driver,
)
from kiro_crew.computer_use.backend import ComputerUseBackend
from kiro_crew.computer_use.driver_runtime.backend import CuaBackend
from kiro_crew.computer_use.types import (
    ALL_TOOLS,
    DRIVER_AUTO,
    DRIVER_CHOICES,
    DRIVER_UPSTREAM,
    ERROR_PREFIX,
    MUTATING_TOOLS,
    PLATFORM_LINUX,
    PLATFORM_MACOS,
    PLATFORM_WINDOWS,
    READ_ONLY_TOOLS,
    SNAPSHOT_TTL_SECS,
    TOOL_CLICK,
    TOOL_GET_STATE,
    TOOL_LIST_APPS,
    TOOL_LIST_WINDOWS,
    UNLISTED_WINDOWS_NOTE,
    AppRef,
    DriverResult,
    PolicyConfig,
    WindowRef,
)
from kiro_crew.hooks import TOOL_ALLOW, TOOL_AUTO_APPROVE, HookManager, _cu_read_only_auto_approve
from kiro_crew.platform.governance_parts.tool_calls import (
    CU_CLASS_MUTATE,
    CU_CLASS_OBSERVE,
    computer_use_action_classes,
)
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.fake_computer_use import (
    FAKE_FILES_APP,
    FakeComputerUseBackend,
    FakeNode,
)
from kiro_crew.testing.synthetic_credentials import SAMPLE_AWS_SECRET, github_classic

# A tiny helper window listed BEFORE the real document window.
_HELPER_ID = 9101
_MAIN_ID = FAKE_FILES_APP.window_id


def _press_tree(title: str) -> FakeNode:
    """A one-button window whose title says which window a walk reached."""
    return FakeNode(
        role="AXWindow",
        title=title,
        frame=(0.0, 0.0, 900.0, 600.0),
        children=(FakeNode(role="AXButton", title=f"{title} button", actions=("AXPress",)),),
    )


def _stage_two_windows(fake: FakeComputerUseBackend) -> AppRef:
    """Put a helper window IN FRONT of Fake Files' main window; return the helper."""
    helper = replace(FAKE_FILES_APP, window_id=_HELPER_ID, window_title="Window")
    # The helper is the app's DEFAULT window (the one ``resolve_app`` returns), so the
    # document window is reachable only through the listing.
    fake.apps = (helper,) + tuple(a for a in fake.apps if a.key != FAKE_FILES_APP.key)
    fake.extra_windows = {FAKE_FILES_APP.key: (FAKE_FILES_APP,)}
    fake.window_trees = {
        helper.window_key: _press_tree("Helper"),
        FAKE_FILES_APP.window_key: _press_tree("Main document"),
    }
    return helper


# ── dispatcher ──


def test_list_windows_shows_every_window_with_its_id(keystone: Path, fake_backend):
    _enable(keystone)
    _stage_two_windows(fake_backend)
    out = _dispatch(TOOL_LIST_WINDOWS, app=FAKE_FILES_APP.name)
    assert not out.startswith(ERROR_PREFIX), out
    assert f"window_id {_HELPER_ID}" in out
    assert f"window_id {_MAIN_ID}" in out
    # The helper is listed first: the order the driver reports, front to back here.
    assert out.index(f"window_id {_HELPER_ID}") < out.index(f"window_id {_MAIN_ID}")


def test_list_windows_of_a_denied_app_is_refused(keystone: Path, fake_backend):
    """The target policy runs on the resolved app before its windows are listed."""
    _enable(keystone, extra_denied_apps=[FAKE_FILES_APP.bundle_id])
    _stage_two_windows(fake_backend)
    out = _dispatch(TOOL_LIST_WINDOWS, app=FAKE_FILES_APP.name)
    assert out.startswith(ERROR_PREFIX)
    assert not any(name == "list_windows" for name, _ in fake_backend.calls)


def test_list_windows_hides_a_window_whose_title_the_operator_denies(keystone: Path, fake_backend):
    """``extra_denied_apps`` matches window titles, so a sibling whose title it denies
    stays out of the listing exactly as ``computer_list_apps`` keeps it out, even
    though the resolved (default) window passes the policy."""
    _enable(keystone, extra_denied_apps=[FAKE_FILES_APP.window_title])
    _stage_two_windows(fake_backend)
    out = _dispatch(TOOL_LIST_WINDOWS, app=FAKE_FILES_APP.name)
    assert not out.startswith(ERROR_PREFIX), out
    assert f"window_id {_HELPER_ID}" in out
    assert f"window_id {_MAIN_ID}" not in out
    assert FAKE_FILES_APP.window_title not in out


def test_list_windows_judges_each_window_by_its_own_identity(keystone: Path, fake_backend):
    """A window whose own app name the operator blocks stays out even when it shares the
    resolved window's pid, and a window of another allowed name is still listed."""
    _enable(keystone, extra_denied_apps=["blocked.app"])
    mk = lambda wid, name, title: replace(  # noqa: E731
        FAKE_FILES_APP, window_id=wid, name=name, bundle_id=f"{name}.app", window_title=title
    )
    fake_backend.extra_windows = {
        FAKE_FILES_APP.key: (mk(9104, "blocked", "Inbox"), mk(9105, "other", "Docs"))
    }
    out = _dispatch(TOOL_LIST_WINDOWS, app=FAKE_FILES_APP.name)
    assert not out.startswith(ERROR_PREFIX), out
    assert "window_id 9105" in out
    assert "window_id 9104" not in out and "Inbox" not in out


def test_list_windows_hides_a_kiro_crew_window_of_the_app(keystone: Path, fake_backend):
    """The built-in floor applies per window too: a sibling showing Kiro Crew's own
    dashboard is left out of the listing with no operator pattern configured."""
    _enable(keystone)
    _stage_two_windows(fake_backend)
    own = replace(FAKE_FILES_APP, window_id=9102, window_title="Kiro Crew dashboard")
    fake_backend.extra_windows = {FAKE_FILES_APP.key: (FAKE_FILES_APP, own)}
    out = _dispatch(TOOL_LIST_WINDOWS, app=FAKE_FILES_APP.name)
    assert not out.startswith(ERROR_PREFIX), out
    assert f"window_id {_MAIN_ID}" in out
    assert "window_id 9102" not in out
    assert "Kiro Crew" not in out


def test_list_windows_of_an_app_showing_kiro_crew_is_refused(keystone: Path, fake_backend):
    """When the resolved window is Kiro Crew's own, the target policy refuses before
    any window of that process is listed."""
    _enable(keystone)
    own = replace(FAKE_FILES_APP, window_title="Kiro Crew")
    fake_backend.apps = (own,) + tuple(a for a in fake_backend.apps if a.key != own.key)
    out = _dispatch(TOOL_LIST_WINDOWS, app=FAKE_FILES_APP.name)
    assert out.startswith(ERROR_PREFIX)
    assert not any(name == "list_windows" for name, _ in fake_backend.calls)


def test_list_windows_of_an_unknown_app_is_refused(keystone: Path, fake_backend):
    _enable(keystone)
    out = _dispatch(TOOL_LIST_WINDOWS, app="No Such App")
    assert out.startswith(ERROR_PREFIX)
    assert not any(name == "list_windows" for name, _ in fake_backend.calls)


def test_list_windows_requires_an_app(keystone: Path, fake_backend):
    _enable(keystone)
    assert _dispatch(TOOL_LIST_WINDOWS).startswith(ERROR_PREFIX)


def test_an_app_with_no_listed_window_renders_an_empty_listing():
    """The renderer's answer for an app with no window left: a header, no window line,
    and the note that windows can be left out, so it does not read as an app whose
    windows all closed."""
    out = render.render_windows(FAKE_FILES_APP, ())
    assert out.startswith("0 on-screen window(s)")
    assert "window_id" not in out
    assert out.endswith("\n" + UNLISTED_WINDOWS_NOTE)


@pytest.mark.parametrize("deny_sibling", [False, True], ids=["none-left-out", "one-left-out"])
def test_every_window_listing_ends_with_the_unlisted_note(
    keystone: Path, fake_backend, deny_sibling: bool
):
    """The listing leaves out each window the target policy refuses, so it ends with a
    note saying so. The note is the same whether or not a window was left out: it
    names no hidden window and counts none."""
    denied = [FAKE_FILES_APP.window_title] if deny_sibling else []
    _enable(keystone, extra_denied_apps=denied)
    _stage_two_windows(fake_backend)
    out = _dispatch(TOOL_LIST_WINDOWS, app=FAKE_FILES_APP.name)
    assert not out.startswith(ERROR_PREFIX), out
    assert (f"window_id {_MAIN_ID}" in out) is not deny_sibling
    assert out.endswith("\n" + UNLISTED_WINDOWS_NOTE)
    assert out.count(UNLISTED_WINDOWS_NOTE) == 1
    assert not any(ch.isdigit() for ch in UNLISTED_WINDOWS_NOTE)


def test_a_driver_failure_while_listing_is_an_error_not_an_empty_listing(
    keystone: Path, fake_backend, monkeypatch: pytest.MonkeyPatch
):
    """A driver that fails to enumerate the windows gives an ``Error:`` reply. Read as
    an empty result instead, the failure would say the app has no window, which the
    model cannot tell from the truth."""
    _enable(keystone)
    resolve = fake_backend.resolve_app

    def resolve_then_fail(query: str) -> DriverResult:
        result = resolve(query)
        fake_backend.force_error = "the window server refused"
        return result

    monkeypatch.setattr(fake_backend, "resolve_app", resolve_then_fail)
    out = _dispatch(TOOL_LIST_WINDOWS, app=FAKE_FILES_APP.name)
    assert out.startswith(ERROR_PREFIX), out
    assert "the window server refused" in out
    assert "on-screen window(s)" not in out
    assert any(name == "list_windows" for name, _ in fake_backend.calls)


def test_list_windows_of_an_app_whose_windows_closed_after_resolving_shows_none(
    keystone: Path, fake_backend, monkeypatch: pytest.MonkeyPatch
):
    """Every window of the app closes between resolving it and listing its windows:
    the reply is an empty listing, not a refusal and not a stale window."""
    _enable(keystone)
    resolve = fake_backend.resolve_app

    def resolve_then_close(query: str) -> DriverResult:
        result = resolve(query)
        fake_backend.apps = tuple(a for a in fake_backend.apps if a.key != FAKE_FILES_APP.key)
        return result

    monkeypatch.setattr(fake_backend, "resolve_app", resolve_then_close)
    out = _dispatch(TOOL_LIST_WINDOWS, app=FAKE_FILES_APP.name)
    assert not out.startswith(ERROR_PREFIX), out
    assert out.startswith("0 on-screen window(s)"), out
    assert "window_id" not in out
    assert any(name == "list_windows" for name, _ in fake_backend.calls)


def test_a_listing_the_driver_could_not_read_in_full_says_so(
    keystone: Path, fake_backend, monkeypatch: pytest.MonkeyPatch
):
    """The driver's note that some windows went unread reaches the reply, after the
    listing, so a short listing never reads as every window the app has."""
    _enable(keystone)
    note = "Some windows may be missing: 1 app(s) could not be read in full."
    listed = fake_backend.list_windows

    def cut(app: AppRef) -> DriverResult:
        return replace(listed(app), text=note)

    monkeypatch.setattr(fake_backend, "list_windows", cut)
    out = _dispatch(TOOL_LIST_WINDOWS, app=FAKE_FILES_APP.name)
    assert not out.startswith(ERROR_PREFIX), out
    assert f"window_id {_MAIN_ID}" in out
    assert out.endswith(note), out
    assert out.index(UNLISTED_WINDOWS_NOTE) < out.index(note)


def test_a_credential_in_a_window_title_is_redacted_in_the_listing(keystone: Path, fake_backend):
    """Window titles are user content; the listing ends with the redaction pass."""
    _enable(keystone)
    token = github_classic(seed=71)
    leaky = replace(FAKE_FILES_APP, window_id=9103, window_title=f"deploy {token} notes")
    fake_backend.extra_windows = {FAKE_FILES_APP.key: (leaky,)}
    out = _dispatch(TOOL_LIST_WINDOWS, app=FAKE_FILES_APP.name)
    assert not out.startswith(ERROR_PREFIX), out
    assert "window_id 9103" in out
    assert token not in out


#: Each clipped listing field, rendered with *text* in it.
_CLIPPED_FIELDS = {
    "window-title": lambda text: render.render_windows(
        FAKE_FILES_APP, (WindowRef(window_id=5, title=text),)
    ),
    "window-listing-label": lambda text: render.render_windows(
        replace(FAKE_FILES_APP, bundle_id=text), ()
    ),
}


@pytest.mark.parametrize("field", sorted(_CLIPPED_FIELDS))
def test_a_credential_the_field_clip_would_cut_is_still_redacted(field: str):
    """Each listing field is redacted before it is clipped to 200 characters. A token
    starting at character 187 is cut by the clip; clipped first, the token's first 14
    characters would survive, too short for the credential pattern to match, and the
    pass over the whole listing would let them through."""
    token = github_classic(seed=72)
    out = _CLIPPED_FIELDS[field]("x" * 185 + " " + token)
    assert "x" * 185 in out, out
    assert token[:4] not in out, out


def test_list_windows_goes_through_the_observation_ceiling(
    keystone: Path, fake_backend, monkeypatch: pytest.MonkeyPatch
):
    """The listing is shaped by ``gate.apply_observation_ceiling`` like the app list,
    so a ceiling that narrows window titles or drops a window narrows this reply."""
    _enable(keystone)
    _stage_two_windows(fake_backend)
    note = "Window titles are withheld here."

    def ceiling(payload, **_scope):
        windows = payload.get(tools._PAYLOAD_WINDOWS)
        if windows is None:
            return dict(payload)
        kept = tuple({**w, gate.APP_WINDOW_TITLE_KEY: ""} for w in windows[:1])
        return {tools._PAYLOAD_WINDOWS: kept, gate.PAYLOAD_NOTES: (note,)}

    monkeypatch.setattr(gate, "apply_observation_ceiling", ceiling)
    out = _dispatch(TOOL_LIST_WINDOWS, app=FAKE_FILES_APP.name)
    assert not out.startswith(ERROR_PREFIX), out
    assert f"window_id {_HELPER_ID} (untitled)" in out
    assert f"window_id {_MAIN_ID}" not in out
    assert FAKE_FILES_APP.window_title not in out
    assert out.endswith(note)


# ── the class table and the gate ──


def test_list_windows_is_not_an_observation():
    """The class table records the listing as ``mutate``, not ``observe``, and the
    tool-set partition puts it with the tools meant to be approved per call. The row
    documents that intent; the gate's decision for this tool rests on the ACP kind
    (see the gate test below)."""
    assert computer_use_action_classes(TOOL_LIST_WINDOWS) == (CU_CLASS_MUTATE,)
    assert CU_CLASS_OBSERVE not in computer_use_action_classes(TOOL_LIST_WINDOWS)
    assert TOOL_LIST_WINDOWS in MUTATING_TOOLS
    assert TOOL_LIST_WINDOWS not in READ_ONLY_TOOLS


@pytest.mark.parametrize(
    ("tool", "auto_approved"),
    [
        (TOOL_LIST_APPS, True),
        (TOOL_GET_STATE, True),
        (TOOL_LIST_WINDOWS, False),
        (TOOL_CLICK, False),
    ],
)
def test_read_only_auto_approve_helper_passes_only_the_observation_tools(
    monkeypatch: pytest.MonkeyPatch, tool: str, auto_approved: bool
):
    """With Computer Use enabled, ``_cu_read_only_auto_approve`` reads the class table:
    it passes the two ``observe`` tools and refuses ``computer_list_windows``, the same
    answer it gives a click. This pins the helper's reading of the table, not a gate
    decision: the gate calls the helper only for kind ``read`` or ``fetch``, which its
    kind allow-list has already auto-approved for every tool."""
    from kiro_crew.computer_use import enable_state

    monkeypatch.setattr(enable_state, "is_enabled", lambda: True)
    assert _cu_read_only_auto_approve(f"mcp__kirocrew-computer__{tool}") is auto_approved


@pytest.mark.parametrize("kind", ["", "other"])
def test_the_gate_prompts_for_list_windows_without_a_read_only_kind(kind: str):
    """At the PreToolUse gate a listing call with no ACP kind, or kind ``other``, is
    not auto-approved: it reaches the approval prompt.

    This does not pin the ``mutate`` row. No ``kirocrew-computer`` call without a
    ``read`` or ``fetch`` kind is auto-approved, ``computer_list_apps`` included, and
    the test passes with the row set to ``observe``."""
    listing = HookManager().on_tool_call(
        f"mcp__kirocrew-computer__{TOOL_LIST_WINDOWS}", tool_kind=kind
    )
    assert listing.action == TOOL_ALLOW
    assert listing.action != TOOL_AUTO_APPROVE


def test_a_window_title_over_the_field_limit_is_clipped_in_the_listing():
    """A title longer than 200 characters is listed clipped, so it is not the full
    title a later ``app`` argument would need."""
    title = "report " + "x" * 250
    out = render.render_windows(FAKE_FILES_APP, (WindowRef(window_id=5, title=title),))
    assert title not in out
    assert 'window_id 5 "report x' in out
    assert "…" in out


@pytest.mark.parametrize("tool", [TOOL_LIST_WINDOWS, TOOL_CLICK])
def test_a_read_kind_auto_approves_a_listing_as_it_does_a_click(tool: str):
    """The ACP kind decides at the gate, not the class: a frame that says kind ``read``
    is auto-approved by the kind allow-list in ``_tier_read_only`` before the class
    table is read, for the listing and for a click alike. kiro-cli stamps no kind on an
    MCP frame, so there every Computer Use call reaches the prompt."""
    decision = HookManager().on_tool_call(f"mcp__kirocrew-computer__{tool}", tool_kind="read")
    assert decision.action == TOOL_AUTO_APPROVE


# ── Where the tool is listed ──


def test_tools_list_leaves_out_list_windows_where_the_driver_cannot_list_windows(
    keystone: Path, monkeypatch: pytest.MonkeyPatch
):
    """Every call would cost an approval and then refuse, so the model is not offered
    the tool; the other tools stay listed."""
    _enable(keystone)
    monkeypatch.setattr(mcp_computer, "driver_lists_windows", lambda: False)
    names = [tool["name"] for tool in mcp_computer._list_tools()]
    assert names == [name for name in ALL_TOOLS if name != TOOL_LIST_WINDOWS]
    monkeypatch.setattr(mcp_computer, "driver_lists_windows", lambda: True)
    assert TOOL_LIST_WINDOWS in [tool["name"] for tool in mcp_computer._list_tools()]


def test_driver_lists_windows_reads_this_platform_and_the_driver_choice(
    monkeypatch: pytest.MonkeyPatch,
):
    here = backend.platform_id_for_current_os()
    monkeypatch.setattr(backend, "WINDOW_LISTING_DRIVERS", frozenset({(here, DRIVER_AUTO)}))
    assert backend.driver_lists_windows(DRIVER_AUTO) is True
    assert backend.driver_lists_windows(DRIVER_UPSTREAM) is False
    monkeypatch.setattr(backend, "_driver_choice", lambda: None)
    assert backend.driver_lists_windows() is True, "an unreadable choice reads as auto"


def _built_driver(platform_id: str, choice: str) -> type:
    """The class ``select_default_backend`` builds for *platform_id* and *choice*."""
    if choice == DRIVER_UPSTREAM:
        return backend.UnsupportedBackend if platform_id == PLATFORM_MACOS else CuaBackend
    return {
        PLATFORM_MACOS: macos_driver.MacOSBackend,
        PLATFORM_WINDOWS: windows_driver.WindowsBackend,
        PLATFORM_LINUX: linux_driver.LinuxBackend,
    }[platform_id]


def test_the_window_listing_drivers_are_the_ones_that_override_list_windows():
    """The table the tool list reads names exactly the drivers that list windows, so
    a driver that gains ``list_windows`` is listed and one without it is not."""
    overriding = {
        (platform_id, choice)
        for platform_id in (PLATFORM_MACOS, PLATFORM_WINDOWS, PLATFORM_LINUX)
        for choice in DRIVER_CHOICES
        if (cls := _built_driver(platform_id, choice)) is not backend.UnsupportedBackend
        and cls.list_windows is not ComputerUseBackend.list_windows
    }
    assert backend.WINDOW_LISTING_DRIVERS == overriding


# ── window_id: dispatcher ──


def test_the_multi_window_note_redacts_a_credential_in_the_app_label():
    """The note joins the reply after the tree's redaction pass, so a credential in
    the app's identity must be redacted in the note itself."""
    secret = SAMPLE_AWS_SECRET

    class _TwoWindows:
        def list_windows_noted(self, app):
            return (WindowRef(window_id=1, title="One"), WindowRef(window_id=2, title="Two")), ""

    walked = replace(FAKE_FILES_APP, bundle_id=f"dev.kirocrew aws_secret_access_key={secret}")
    note = tools._multi_window_note(
        _TwoWindows(),  # type: ignore[arg-type]
        walked,
        PolicyConfig(),
        verify_anchor=None,
        session_key="",
        agent="",
        app="",
    )
    assert note, "two windows must produce the note"
    assert secret not in note
    assert f"window_id {walked.window_id}" in note


def test_the_multi_window_note_counts_what_the_observation_ceiling_shows(
    keystone: Path, fake_backend, monkeypatch: pytest.MonkeyPatch
):
    """The note counts the windows ``computer_list_windows`` would show, so a ceiling
    that drops a window from the listing drops it from the count too."""
    _enable(keystone)
    _stage_two_windows(fake_backend)

    def ceiling(payload, **_scope):
        windows = payload.get(tools._PAYLOAD_WINDOWS)
        if windows is None:
            return dict(payload)
        return {tools._PAYLOAD_WINDOWS: tuple(windows[:1]), gate.PAYLOAD_NOTES: ()}

    monkeypatch.setattr(gate, "apply_observation_ceiling", ceiling)
    out = _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name)
    assert not out.startswith(ERROR_PREFIX), out
    assert "has 2 windows" not in out


def test_naming_the_main_window_reads_the_main_window(keystone: Path, fake_backend):
    _enable(keystone)
    _stage_two_windows(fake_backend)
    default = _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name)
    assert "Helper button" in default
    chosen = _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, window_id=_MAIN_ID)
    assert "Main document button" in chosen
    assert "Helper button" not in chosen
    assert f"Window id: {_MAIN_ID}." in chosen


def test_a_multi_window_snapshot_says_so(keystone: Path, fake_backend):
    """Without the note a model has no reason to look for the second window."""
    _enable(keystone)
    _stage_two_windows(fake_backend)
    out = _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name)
    assert "has 2 windows" in out
    assert TOOL_LIST_WINDOWS in out


def test_a_single_window_snapshot_carries_no_multi_window_note(keystone: Path, fake_backend):
    _enable(keystone)
    out = _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name)
    assert "windows; this is window_id" not in out
    assert f"Window id: {_MAIN_ID}." in out


def test_an_unknown_window_id_is_refused_before_any_walk(keystone: Path, fake_backend):
    _enable(keystone)
    _stage_two_windows(fake_backend)
    out = _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, window_id=4242)
    assert out.startswith(ERROR_PREFIX)
    assert "window_id 4242" in out and TOOL_LIST_WINDOWS in out
    assert not any(name == "snapshot" for name, _ in fake_backend.calls)


def test_an_action_naming_the_window_acts_on_that_window(keystone: Path, fake_backend):
    _enable(keystone)
    _stage_two_windows(fake_backend)
    _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, window_id=_MAIN_ID)
    out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, window_id=_MAIN_ID, element_index=1)
    assert not out.startswith(ERROR_PREFIX), out
    # The refreshed tree is the main window's, not the helper's.
    assert "Main document button" in out and "Helper button" not in out


def test_a_focus_change_does_not_move_a_bound_action(keystone: Path, fake_backend):
    """The user brings the main window forward between the snapshot and the click:
    the app's default window changes, the action that names the helper stays put."""
    _enable(keystone)
    helper = _stage_two_windows(fake_backend)
    _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, window_id=_HELPER_ID)
    # Refocus: the main window becomes the app's default window, the helper an extra.
    fake_backend.apps = (FAKE_FILES_APP,) + tuple(
        a for a in fake_backend.apps if a.key != FAKE_FILES_APP.key
    )
    fake_backend.extra_windows = {FAKE_FILES_APP.key: (helper,)}
    out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, window_id=_HELPER_ID, element_index=1)
    assert not out.startswith(ERROR_PREFIX), out
    assert "Helper button" in out and "Main document button" not in out


def test_an_action_without_window_id_names_the_window_its_indices_belong_to(
    keystone: Path, fake_backend
):
    """Indices from the main window must not be applied to the default (helper)
    window. The refusal says which window_id to pass instead of the bare
    "call computer_get_state first", which would lead to a snapshot of the helper."""
    _enable(keystone)
    _stage_two_windows(fake_backend)
    _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, window_id=_MAIN_ID)
    calls_before = len(fake_backend.calls)
    out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=1)
    assert out.startswith(ERROR_PREFIX)
    assert f"window_id={_MAIN_ID}" in out
    assert not any(name == "click" for name, _ in fake_backend.calls[calls_before:])


def test_a_closed_window_refuses_the_action(keystone: Path, fake_backend):
    _enable(keystone)
    _stage_two_windows(fake_backend)
    _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, window_id=_MAIN_ID)
    fake_backend.extra_windows = {}  # the main window closed
    out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, window_id=_MAIN_ID, element_index=1)
    assert out.startswith(ERROR_PREFIX)
    assert f"window_id {_MAIN_ID}" in out
    assert not any(name == "click" for name, _ in fake_backend.calls)


def test_a_window_id_in_a_denied_app_gets_the_policy_refusal_whether_or_not_it_exists(
    keystone: Path, fake_backend
):
    """The target policy answers before the window id is checked. A "no window N"
    refusal from a denied app would tell the caller which ids exist in it."""
    _enable(keystone, extra_denied_apps=[FAKE_FILES_APP.bundle_id])
    _stage_two_windows(fake_backend)
    live = _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, window_id=_MAIN_ID)
    missing = _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, window_id=4242)
    assert live.startswith(ERROR_PREFIX) and missing.startswith(ERROR_PREFIX)
    assert "window_id 4242" not in missing
    assert live == missing
    assert not any(name == "snapshot" for name, _ in fake_backend.calls)


def test_the_multi_window_note_does_not_count_a_window_the_operator_denies(
    keystone: Path, fake_backend
):
    """The note counts the same windows ``computer_list_windows`` shows. Counting a
    denied sibling would disclose that it exists and point the model at a listing
    that does not show it."""
    _enable(keystone, extra_denied_apps=[FAKE_FILES_APP.window_title])
    _stage_two_windows(fake_backend)
    out = _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name)
    assert not out.startswith(ERROR_PREFIX), out
    assert "Helper button" in out
    assert "has 2 windows" not in out


def test_an_expired_snapshot_is_reported_as_old_not_redirected_to_a_sibling(
    keystone: Path, fake_backend, monkeypatch: pytest.MonkeyPatch
):
    """The default window's snapshot expires while a sibling's is still fresh. An
    action on the default window must get the "state is Ns old" refusal; pointing it
    at the sibling would apply the default window's indices to another window."""
    _enable(keystone)
    _stage_two_windows(fake_backend)
    clock = ManualClock(monotonic_start=1000.0)
    clock.install(monkeypatch, cu_index)
    real_snapshot = fake_backend.snapshot

    def snapshot_on_the_test_clock(app, req):
        result = real_snapshot(app, req)
        snap = dataclasses.replace(result.snapshot, captured_at=clock.monotonic())
        return dataclasses.replace(result, snapshot=snap)

    monkeypatch.setattr(fake_backend, "snapshot", snapshot_on_the_test_clock)
    _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name)
    clock.advance(60)
    _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, window_id=_MAIN_ID)
    clock.advance(SNAPSHOT_TTL_SECS - 55)
    out = _dispatch(TOOL_CLICK, app=FAKE_FILES_APP.name, element_index=1)
    assert out.startswith(ERROR_PREFIX)
    assert "old" in out
    assert "window_id=" not in out
    assert not any(name == "click" for name, _ in fake_backend.calls)


# A CoreGraphics window number is a 32-bit unsigned integer. Written as a literal so
# a widened bound in the code cannot widen the test with it.
_LARGEST_WINDOW_ID = 0xFFFFFFFF


@pytest.mark.parametrize("bad", [-1, _LARGEST_WINDOW_ID + 1, True, "12"])
def test_an_out_of_range_window_id_is_refused_by_the_schema(keystone: Path, fake_backend, bad):
    _enable(keystone)
    out = _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, window_id=bad)
    assert out.startswith(ERROR_PREFIX)
    assert fake_backend.calls == []


def test_the_largest_window_id_passes_the_schema(keystone: Path, fake_backend):
    """The bound is inclusive: the largest id reaches the window lookup, which
    refuses it as a window the app does not have."""
    _enable(keystone)
    out = _dispatch(TOOL_GET_STATE, app=FAKE_FILES_APP.name, window_id=_LARGEST_WINDOW_ID)
    assert out.startswith(ERROR_PREFIX)
    assert f"window_id {_LARGEST_WINDOW_ID} is not an on-screen window" in out, out
