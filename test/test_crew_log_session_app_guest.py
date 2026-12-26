"""A session's crew log takes an app guest's own entries, and its readers know them.

The chat-slot crew-log seam (App Kit seam level 30) appends an app's own entry into the
session log of a chat slot the app owns. The format half of that is pinned here: a
session's log accepts ``app:<name>/<action>`` signed ``app:<name>`` and nothing else
from that guest, and the session readers' vocabulary (``KNOWN_TYPES``) holds every
well-formed guest type, so a fold passes such an entry by instead of skipping it. A
skip would be a seq gap, which the ``class`` fold reads as damage and
``recorded_class`` refuses on, so a session an app wrote into would read as
unclassifiable to every cross-session reader.
"""

from __future__ import annotations

import pytest

from kiro_crew import crew_log as lg
from kiro_crew.crew_log import CrewLog, CrewLogError
from kiro_crew.crew_log import projection as crew_log
from kiro_crew.crew_log import read as crew_log_read
from kiro_crew.crew_log.entry_types import RETIRED_SESSION_ENTRY_TYPES, SESSION_ENTRY_TYPES
from kiro_crew.crew_log.schema import (
    GuestAwareTypes,
    app_guest_type_and_src,
    check_ownership,
    is_guest_type,
)

SESSION = "s-guest"
APP = "probe-app"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    """Every test writes into its own data home and leaves no class bundle behind."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    crew_log_read.reset_class_bundles()
    yield
    crew_log_read.reset_class_bundles()


def _session() -> CrewLog:
    return CrewLog.create(lg.KIND_SESSION, SESSION, owner="raymond", agent="kirocrew")


def _opened_with_class(handle: CrewLog) -> None:
    handle.append(
        "session/opened",
        {
            "agent": "kirocrew",
            "slot": "dashboard:1",
            "model": "opus",
            "cwd": "/w",
            "owner": "raymond",
            "resumed": False,
            "class": {"memory": "persistent", "app": APP},
        },
        src="gateway",
    )


def _code(excinfo) -> str:
    return excinfo.value.code


def test_a_session_log_takes_an_app_guests_own_namespace():
    handle = _session()
    try:
        entry = handle.append(f"app:{APP}/recorded", {"n": 1}, src=f"app:{APP}", ignorable=True)
    finally:
        handle.release_ownership()
    assert (entry.type, entry.src, entry.ignorable) == (f"app:{APP}/recorded", f"app:{APP}", True)


@pytest.mark.parametrize(
    "entry_type",
    ["turn/started", "radar/recorded", "app:other-app/recorded", f"app:{APP}-tools/recorded"],
)
def test_an_app_guest_writes_nothing_else_into_a_session_log(entry_type):
    """Not a turn's type, not a core ledger's, and not another app's namespace, an app
    whose name extends this one's included."""
    with pytest.raises(CrewLogError) as exc:
        check_ownership(lg.KIND_SESSION, entry_type, f"app:{APP}")
    assert _code(exc) == lg.CODE_NAMESPACE_VIOLATION


def test_a_crew_guest_is_still_refused_by_a_session_log():
    with pytest.raises(CrewLogError) as exc:
        check_ownership(lg.KIND_SESSION, "crew/report", "crew:qa")
    assert _code(exc) == lg.CODE_BAD_SRC


def test_a_type_and_its_signature_come_from_one_app_name():
    assert app_guest_type_and_src(APP, "recorded") == (f"app:{APP}/recorded", f"app:{APP}")
    for bad in ("", "a/b", "line\n", "two words"):
        with pytest.raises(CrewLogError) as exc:
            app_guest_type_and_src(APP, bad)
        assert _code(exc) == lg.CODE_BAD_TYPE
    with pytest.raises(CrewLogError) as exc:
        app_guest_type_and_src("bad/name", "recorded")
    assert _code(exc) == lg.CODE_BAD_SRC


@pytest.mark.parametrize(
    ("entry_type", "guest"),
    [
        (f"app:{APP}/recorded", True),
        ("app:x/y", True),
        ("app:/y", False),
        ("app:x/y/z", False),
        ("app:x\n/y", False),
        ("app:x/y\n", False),
        ("apps:x/y", False),
        ("turn/started", False),
        ("", False),
        (None, False),
    ],
)
def test_a_guest_type_is_recognized_only_when_well_formed(entry_type, guest):
    assert is_guest_type(entry_type) is guest
    assert (entry_type in GuestAwareTypes(())) is guest


def test_the_session_vocabulary_knows_every_guest_type_and_lists_only_declared_ones():
    # The object itself, since a set rebuilt from it holds the declared types alone.
    assert isinstance(crew_log.KNOWN_TYPES, GuestAwareTypes)
    for name in ("status", "class"):
        assert crew_log._FOLDS[name].affects is crew_log.KNOWN_TYPES, name
    assert f"app:{APP}/recorded" in crew_log.KNOWN_TYPES
    assert "turn/started" in crew_log.KNOWN_TYPES
    assert "turn/noted" not in crew_log.KNOWN_TYPES
    assert set(crew_log.KNOWN_TYPES) == set(SESSION_ENTRY_TYPES) | RETIRED_SESSION_ENTRY_TYPES
    assert crew_log.KNOWN_TYPES == frozenset(SESSION_ENTRY_TYPES) | RETIRED_SESSION_ENTRY_TYPES


def test_a_folding_read_yields_an_app_entry_instead_of_skipping_it():
    handle = _session()
    try:
        _opened_with_class(handle)
        handle.append(f"app:{APP}/recorded", {"n": 1}, src=f"app:{APP}", ignorable=True)
        types = [entry.type for entry in handle.iter_from(1, known=crew_log.KNOWN_TYPES)]
    finally:
        handle.release_ownership()
    assert types == ["session/opened", f"app:{APP}/recorded"]


def test_an_app_entry_leaves_the_session_class_readable():
    """MUTATION-SENSITIVE: a skipped guest entry would be a hole in the class history.

    The class reader refuses a log whose fold has a seq gap or stopped short of the
    tail, so an app's entry in the middle of the log, and one at its end, must both be
    folded through for the session's class to stay readable.
    """
    handle = _session()
    try:
        _opened_with_class(handle)
        handle.append(f"app:{APP}/recorded", {"n": 1}, src=f"app:{APP}", ignorable=True)
        handle.append("session/class", {"memory": "persistent", "app": APP}, src="gateway")
        handle.append(f"app:{APP}/recorded", {"n": 2}, src=f"app:{APP}", ignorable=True)
    finally:
        handle.release_ownership()
    recorded = crew_log_read.recorded_class(SESSION)
    assert recorded is not None, "an app's entry made the session's class unreadable"
    assert (recorded["app"], recorded["damaged"], recorded["complete"]) == (APP, False, True)


def test_the_status_fold_counts_an_app_entry_as_one_of_the_sessions():
    handle = _session()
    try:
        _opened_with_class(handle)
        handle.append(f"app:{APP}/recorded", {"n": 1}, src=f"app:{APP}", ignorable=True)
    finally:
        handle.release_ownership()
    value = crew_log.fold_session(SESSION, names=("status",)).projection("status").value
    assert value["entries"] == 2
