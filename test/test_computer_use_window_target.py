"""Window listing: ``computer_list_windows``, through the dispatcher.

``apps_macos.list_apps`` collapses an app to its frontmost titled window, so a small
helper window with a generic title (a 66x20 window titled "Window") can win the
collapse and hide the app's other windows from the model. This tool lists them.

The cases pinned below:

* an auxiliary window in front of the main one: both are listed, front to back;
* the target policy refuses a denied app before listing, and hides a denied window,
  judged by the window's own identity where the driver reads one;
* the reply goes through the observation ceiling and the redaction pass;
* every listing ends with a static note that windows can be left out, each field is
  redacted before it is clipped, and a driver failure is an error, not an empty
  listing;
* the class table gives the tool ``mutate``, its default, so the read-only auto-approve
  helper does not pass it. A call with no read-only ACP kind reaches the prompt;
* a driver that does not list windows refuses through the base class, and the tool
  is offered only where the driver lists windows.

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
from kiro_crew.computer_use.render import UNLISTED_WINDOWS_NOTE
from kiro_crew.computer_use.types import (
    ALL_TOOLS,
    ERROR_PREFIX,
    MUTATING_TOOLS,
    OBS_WINDOW_TITLES,
    PLATFORM_LINUX,
    PLATFORM_MACOS,
    PLATFORM_WINDOWS,
    READ_ONLY_TOOLS,
    TOOL_LIST_WINDOWS,
    AppRef,
    DriverResult,
    WindowRef,
)
from kiro_crew.hooks import TOOL_ALLOW, TOOL_AUTO_APPROVE, HookManager, _cu_read_only_auto_approve
from kiro_crew.platform.governance_parts.tool_calls import (
    CU_CLASS_MUTATE,
    CU_CLASS_OBSERVE,
    CU_MCP_SERVER,
    computer_use_action_classes,
)
from kiro_crew.testing.fake_computer_use import FAKE_FILES_APP, FakeComputerUseBackend
from kiro_crew.testing.synthetic_credentials import B64, github_classic, synth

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
    though the resolved (default) window passes the policy. No listed window carries
    an identity of its own, so each is judged by the app's identity and its own title:
    the allowed one is listed beside the left-out one."""
    _enable(keystone, extra_denied_apps=[FAKE_FILES_APP.window_title])
    _stage_two_windows(fake_backend)
    out = _dispatch(TOOL_LIST_WINDOWS, app=FAKE_FILES_APP.name)
    assert not out.startswith(ERROR_PREFIX), out
    assert f"window_id {_HELPER_ID}" in out
    assert f"window_id {_MAIN_ID}" not in out
    assert FAKE_FILES_APP.window_title not in out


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


def test_list_windows_declares_the_window_titles_channel_to_the_gate(
    keystone: Path, fake_backend, monkeypatch: pytest.MonkeyPatch
):
    """Window titles are the user data the listing discloses, so the dispatcher names
    that channel to ``gate.require_computer_use``, as it does for the app list."""
    _enable(keystone)
    seen: list[dict] = []
    real = gate.require_computer_use

    def recording(action: str, **kwargs):
        seen.append({"action": action, **kwargs})
        return real(action, **kwargs)

    monkeypatch.setattr(gate, "require_computer_use", recording)
    out = _dispatch(TOOL_LIST_WINDOWS, app=FAKE_FILES_APP.name)
    assert not out.startswith(ERROR_PREFIX), out
    assert [call["observations"] for call in seen if call["action"] == TOOL_LIST_WINDOWS] == [
        (OBS_WINDOW_TITLES,)
    ]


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
    """The class table gives the listing ``mutate``, its default for a tool with no row,
    not ``observe``, and the tool-set partition puts it in ``MUTATING_TOOLS`` with the
    input tools."""
    assert computer_use_action_classes(TOOL_LIST_WINDOWS) == (CU_CLASS_MUTATE,)
    assert CU_CLASS_OBSERVE not in computer_use_action_classes(TOOL_LIST_WINDOWS)
    assert TOOL_LIST_WINDOWS in MUTATING_TOOLS
    assert TOOL_LIST_WINDOWS not in READ_ONLY_TOOLS


@pytest.mark.parametrize("trusted", [True, False], ids=["host-trusted", "untrusted"])
def test_the_read_only_auto_approve_helper_does_not_pass_the_listing(
    monkeypatch: pytest.MonkeyPatch, trusted: bool
):
    """With Computer Use enabled, ``_cu_read_only_auto_approve`` passes a
    ``kirocrew-computer`` identity only when it is host-trusted and names a tool the
    class table calls ``observe``. The listing's class is ``mutate``, the table's
    default, so it is not passed under either identity."""
    from kiro_crew.computer_use import enable_state

    monkeypatch.setattr(enable_state, "is_enabled", lambda: True)
    passed = _cu_read_only_auto_approve(
        TOOL_LIST_WINDOWS, CU_MCP_SERVER, mcp_identity_trusted=trusted
    )
    assert passed is False


@pytest.mark.parametrize("trusted", [True, False], ids=["host-trusted", "untrusted"])
@pytest.mark.parametrize("kind", ["", "other"])
def test_the_gate_prompts_for_list_windows_without_a_read_only_kind(
    monkeypatch: pytest.MonkeyPatch, kind: str, trusted: bool
):
    """At the PreToolUse gate a listing call with no ACP kind, or kind ``other``, is
    not auto-approved: it reaches the approval prompt. That holds with Computer Use
    enabled, under the host-trusted ``kirocrew-computer`` identity and under an
    untrusted one."""
    from kiro_crew.computer_use import enable_state

    monkeypatch.setattr(enable_state, "is_enabled", lambda: True)
    listing = HookManager().on_tool_call(
        f"mcp__kirocrew-computer__{TOOL_LIST_WINDOWS}",
        tool_kind=kind,
        mcp_server_name=CU_MCP_SERVER,
        mcp_tool_name=TOOL_LIST_WINDOWS,
        mcp_identity_trusted=trusted,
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


def test_an_app_label_over_the_field_limit_is_clipped_in_the_listing():
    """The app label in the listing's header is clipped to 200 characters, as a title is."""
    name = "Reports " + "y" * 250
    out = render.render_windows(replace(FAKE_FILES_APP, name=name, bundle_id=""), ())
    assert name not in out
    assert name[:200] + "…" in out


def _long_listing(count: int = 200) -> "tuple[WindowRef, ...]":
    """*count* windows whose listing is far over one reply: long titles, every seventh
    untitled, every third with no rect."""
    return tuple(
        WindowRef(
            window_id=5000 + i,
            title="" if i % 7 == 3 else f"Report {i} " + "word " * 38,
            bounds=None if i % 3 == 1 else (10.0 + i, 20.0, 640.0, 480.0),
        )
        for i in range(count)
    )


def _listed_ids(out: str) -> list[int]:
    return [int(line.split()[2]) for line in out.splitlines() if line.startswith("- window_id ")]


def test_a_long_window_listing_fits_the_reply_and_counts_the_rest():
    """A listing over ``render.TREE_RESPONSE_BUDGET`` keeps the leading windows that fit
    and says how many are not listed, as a long app list does. The header still counts
    every window, and the closing note still ends the listing."""
    windows = _long_listing()
    out = render.render_windows(FAKE_FILES_APP, windows)
    assert render.reply_length(out) <= render.TREE_RESPONSE_BUDGET
    assert render.reply_length(out) > render.TREE_RESPONSE_BUDGET - 1_000
    listed = _listed_ids(out)
    assert 0 < len(listed) < len(windows)
    assert render.WINDOWS_CUT_NOTE.format(count=len(windows) - len(listed)) in out
    assert out.startswith(f"{len(windows)} on-screen window(s)")
    assert out.endswith("\n" + UNLISTED_WINDOWS_NOTE)
    # An untitled window and one with no rect are among those kept.
    lines = out.splitlines()
    assert "- window_id 5003 (untitled) @ x=13,y=20 640x480" in lines
    assert next(line for line in lines if line.startswith("- window_id 5001 ")).endswith('"')


def test_a_long_window_listing_keeps_the_first_windows_in_the_drivers_order():
    """The windows kept are the leading ones, front to back as the driver gave them:
    none is skipped and none is reordered."""
    windows = _long_listing()
    listed = _listed_ids(render.render_windows(FAKE_FILES_APP, windows))
    assert listed == [win.window_id for win in windows][: len(listed)]


def test_a_long_window_listing_reaches_the_model_whole(keystone: Path, fake_backend):
    """Through the dispatcher the reply is under ``render.REPLY_LIMIT``, the size past
    which the engine shows the model only the two ends of a reply."""
    _enable(keystone)
    fake_backend.extra_windows = {
        FAKE_FILES_APP.key: tuple(
            replace(FAKE_FILES_APP, window_id=win.window_id, window_title=win.title or "Untitled")
            for win in _long_listing()
        )
    }
    out = _dispatch(TOOL_LIST_WINDOWS, app=FAKE_FILES_APP.name)
    assert not out.startswith(ERROR_PREFIX), out
    assert render.reply_length(out) <= render.REPLY_LIMIT
    assert "not listed for length" in out


def test_a_long_listing_of_wide_titles_fits_by_the_length_the_engine_counts():
    """A character outside the BMP is two UTF-16 units, and the engine counts units: a
    listing of such titles fits by ``render.reply_length``, not by its count of
    characters, and the note counts the rest."""
    windows = tuple(WindowRef(window_id=6000 + i, title="\U0001f600" * 200) for i in range(150))
    out = render.render_windows(FAKE_FILES_APP, windows)
    assert render.reply_length(out) <= render.TREE_RESPONSE_BUDGET
    listed = _listed_ids(out)
    assert 0 < len(listed) < len(windows)
    assert render.WINDOWS_CUT_NOTE.format(count=len(windows) - len(listed)) in out


def test_a_value_after_a_line_separator_in_a_title_is_withheld():
    """A title holds ``Authorization: Bearer``, a line separator and a value. Flattened
    to one line the value stands beside the header's name, and the pass over the whole
    listing withholds it."""
    value = synth(40, B64, 91)
    title = "Authorization: Bearer" + "\u2028" + value
    out = render.render_windows(FAKE_FILES_APP, (WindowRef(window_id=5, title=title),))
    assert _listed_ids(out) == [5]
    assert value not in out


def test_the_listing_note_says_a_window_off_the_screen_is_not_listed():
    """The closing note names a window that is not on the user's screen now, in the
    words the app list marks such an app with, so an empty listing of an app that list
    shows does not read as an app with no window."""
    assert render.OTHER_SPACE_MARK.strip(" ()") in UNLISTED_WINDOWS_NOTE
    assert render.render_windows(FAKE_FILES_APP, ()).endswith("\n" + UNLISTED_WINDOWS_NOTE)


def test_a_short_window_listing_is_not_cut():
    """A listing inside the budget lists every window and carries no count of a rest."""
    windows = _long_listing(count=40)
    out = render.render_windows(FAKE_FILES_APP, windows)
    assert _listed_ids(out) == [win.window_id for win in windows]
    assert "not listed for length" not in out


def test_a_budget_no_window_line_fits_leaves_the_header_the_count_and_the_note(
    monkeypatch: pytest.MonkeyPatch,
):
    """With no room for a single window line the listing is its header, the count of
    all its windows and the closing note. A real line is far under the budget (a label
    and a title of 200 characters each at most), so the budget is lowered here."""
    monkeypatch.setattr(render, "TREE_RESPONSE_BUDGET", 150)
    windows = (WindowRef(window_id=5, title="Quarterly report " * 9),)
    out = render.render_windows(FAKE_FILES_APP, windows)
    assert _listed_ids(out) == []
    assert out.splitlines() == [
        out.splitlines()[0],
        render.WINDOWS_CUT_NOTE.format(count=1),
        UNLISTED_WINDOWS_NOTE,
    ]
    assert out.startswith("1 on-screen window(s)")


_DASHES, _KIND = "-" * 5, "RSA PRIVATE" + " KEY"
_KEY_BEGIN, _KEY_END = f"{_DASHES}BEGIN {_KIND}{_DASHES}", f"{_DASHES}END {_KIND}{_DASHES}"
_KEY_BODY = [synth(64, B64, seed) for seed in range(6)]
_PROSE = "The river path is open again. "


def _key_parts() -> set[str]:
    return {line[i : i + 10] for line in _KEY_BODY for i in range(0, len(line) - 9, 5)}


@pytest.mark.parametrize("opens_in", ["a-title", "the-app-label"])
def test_a_key_over_the_texts_of_a_window_listing_is_taken_out(opens_in: str):
    """A private key whose lines are spread over the listing's texts, one line a text,
    shows none of its body: the label and the titles are read together, as the texts of
    an app list are, and no body line alone looks like a credential. Every window is
    still listed, an untitled one among them."""
    opening = _PROSE * 9 + _KEY_BEGIN
    titles = [*_KEY_BODY[:3], "", *_KEY_BODY[3:], _KEY_END, "After"]
    app = FAKE_FILES_APP
    if opens_in == "the-app-label":
        app = replace(FAKE_FILES_APP, bundle_id=opening)
    else:
        titles = [opening, *titles]
    windows = tuple(WindowRef(window_id=70 + i, title=title) for i, title in enumerate(titles))
    out = render.render_windows(app, windows)
    assert sorted(part for part in _key_parts() if part in out) == []
    assert _listed_ids(out) == [win.window_id for win in windows]
    assert f"- window_id {70 + titles.index('')} (untitled)" in out
    assert '"After"' in out


def test_each_listing_line_carries_the_window_rect():
    """The rect tells a 66x20 helper from the document window, so each line shows it."""
    win = WindowRef(window_id=5, title="Doc", bounds=(152.0, 73.0, 656.0, 422.0))
    out = render.render_windows(FAKE_FILES_APP, (win,))
    assert '- window_id 5 "Doc" @ x=152,y=73 656x422' in out


def test_list_windows_judges_each_window_by_its_own_identity(
    keystone: Path, fake_backend, monkeypatch: pytest.MonkeyPatch
):
    """Where the driver reads an identity per window, as the Linux driver does, a window
    whose own app name the operator blocks stays out even when it shares the resolved
    window's pid, and a window of another allowed name is still listed."""
    _enable(keystone, extra_denied_apps=["blocked.app"])
    mk = lambda wid, name, title: replace(  # noqa: E731
        FAKE_FILES_APP, window_id=wid, name=name, bundle_id=f"{name}.app", window_title=title
    )
    own = {9104: mk(9104, "blocked", "Inbox"), 9105: mk(9105, "other", "Docs")}
    fake_backend.extra_windows = {FAKE_FILES_APP.key: tuple(own.values())}
    listed = fake_backend.list_windows

    def with_identity(app: AppRef) -> DriverResult:
        result = listed(app)
        windows = tuple(replace(w, app=own.get(w.window_id)) for w in result.windows)
        return replace(result, windows=windows)

    monkeypatch.setattr(fake_backend, "list_windows", with_identity)
    out = _dispatch(TOOL_LIST_WINDOWS, app=FAKE_FILES_APP.name)
    assert not out.startswith(ERROR_PREFIX), out
    assert "window_id 9105" in out
    assert "window_id 9104" not in out and "Inbox" not in out


def test_a_driver_that_does_not_list_windows_refuses_through_the_base_class():
    """``ComputerUseBackend.list_windows`` is not abstract: a driver that has no
    enumeration yet inherits a refusal that names the tool and the platform, and the
    dispatcher returns it as an error rather than an empty listing."""
    result = ComputerUseBackend.list_windows(FakeComputerUseBackend(), FAKE_FILES_APP)
    assert result.ok is False
    assert result.text == backend.LIST_WINDOWS_UNSUPPORTED.format(platform="fake")
    assert "computer_list_windows" in result.text


# ── Where the tool is listed ──


def test_tools_list_leaves_out_list_windows_where_the_driver_cannot_list_windows(
    keystone: Path, monkeypatch: pytest.MonkeyPatch
):
    """Every call would refuse, after an approval where the gate asks for one, so the
    model is not offered the tool; the other tools stay listed."""
    _enable(keystone)
    monkeypatch.setattr(mcp_computer, "driver_lists_windows", lambda: False)
    names = [tool["name"] for tool in mcp_computer._list_tools()]
    assert names == [name for name in ALL_TOOLS if name != TOOL_LIST_WINDOWS]
    monkeypatch.setattr(mcp_computer, "driver_lists_windows", lambda: True)
    assert TOOL_LIST_WINDOWS in [tool["name"] for tool in mcp_computer._list_tools()]


def test_driver_lists_windows_reads_this_platform(monkeypatch: pytest.MonkeyPatch):
    here = backend.platform_id_for_current_os()
    monkeypatch.setattr(backend, "WINDOW_LISTING_PLATFORMS", frozenset({here}))
    assert backend.driver_lists_windows() is True
    monkeypatch.setattr(backend, "WINDOW_LISTING_PLATFORMS", frozenset())
    assert backend.driver_lists_windows() is False


#: The class ``select_default_backend`` builds on each platform.
_BUILT_DRIVER = {
    PLATFORM_MACOS: macos_driver.MacOSBackend,
    PLATFORM_WINDOWS: windows_driver.WindowsBackend,
    PLATFORM_LINUX: linux_driver.LinuxBackend,
}


def test_the_window_listing_platforms_are_the_ones_whose_driver_overrides_list_windows():
    """The table the tool list reads names exactly the platforms whose driver lists
    windows, so a driver that gains ``list_windows`` is listed and one without it is not."""
    overriding = {
        platform_id
        for platform_id, cls in _BUILT_DRIVER.items()
        if cls.list_windows is not ComputerUseBackend.list_windows
    }
    assert backend.WINDOW_LISTING_PLATFORMS == overriding
