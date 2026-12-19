"""Window listing: ``computer_list_windows``, through the dispatcher.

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
* a driver that does not list windows refuses through the base class.

Zero native calls: every case runs on the shipped fake backend. Each platform's own
enumeration is pinned in that platform's test file.
"""

from __future__ import annotations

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
    TOOL_CLICK,
    TOOL_GET_STATE,
    TOOL_LIST_APPS,
    TOOL_LIST_WINDOWS,
    UNLISTED_WINDOWS_NOTE,
    AppRef,
    DriverResult,
    WindowRef,
)
from kiro_crew.hooks import TOOL_ALLOW, TOOL_AUTO_APPROVE, HookManager, _cu_read_only_auto_approve
from kiro_crew.platform.governance_parts.tool_calls import (
    CU_CLASS_MUTATE,
    CU_CLASS_OBSERVE,
    computer_use_action_classes,
)
from kiro_crew.testing.fake_computer_use import FAKE_FILES_APP, FakeComputerUseBackend
from kiro_crew.testing.synthetic_credentials import github_classic

# A tiny helper window listed BEFORE the real document window.
_HELPER_ID = 9101
_MAIN_ID = FAKE_FILES_APP.window_id


def _stage_two_windows(fake: FakeComputerUseBackend) -> AppRef:
    """Put a helper window IN FRONT of Fake Files' main window; return the helper."""
    helper = replace(FAKE_FILES_APP, window_id=_HELPER_ID, window_title="Window")
    # The helper is the app's DEFAULT window (the one ``resolve_app`` returns), so the
    # document window is reachable only through the listing.
    fake.apps = (helper,) + tuple(a for a in fake.apps if a.key != FAKE_FILES_APP.key)
    fake.extra_windows = {FAKE_FILES_APP.key: (FAKE_FILES_APP,)}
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


def test_a_driver_that_does_not_list_windows_refuses_through_the_base_class():
    """``ComputerUseBackend.list_windows`` is not abstract: a driver that has no
    enumeration yet inherits a refusal that names the tool and the platform, and the
    dispatcher returns it as an error rather than an empty listing."""
    result = ComputerUseBackend.list_windows(FakeComputerUseBackend(), FAKE_FILES_APP)
    assert result.ok is False
    assert result.text == backend.LIST_WINDOWS_UNSUPPORTED.format(platform="fake")
    assert "computer_list_windows" in result.text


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
