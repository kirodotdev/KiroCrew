"""Runtime fabric: a folder that was just checked is not resolved again, and every refusal stands.

With the switch on the crew log root, a unit's folder, a ledger folder and a worker's two
record paths are answered without resolving the data home again. These tests put every
kind of thing at every one of those names, after a first answer was given and kept, and
hold the answer beside the one main gives for the same disk.
"""

from __future__ import annotations

import itertools
import os
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import requires_symlinks
from kiro_crew import crew_log as lg
from kiro_crew import resolved_pass_fabric
from kiro_crew import session_ledger as sl
from kiro_crew import work_ledger as wl
from kiro_crew.config import paths
from kiro_crew.config.paths import data_home
from kiro_crew.crew_log import CrewLog, projection, store_paths
from kiro_crew.crew_log.errors import CODE_BAD_ROOT, CODE_INVALID_ID, CrewLogError
from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV
from kiro_crew.resolved_pass import resolved_pass
from kiro_crew.session_ledger_layout import resolved_within_once

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

posix_only = pytest.mark.skipif(
    os.name == "nt", reason="Windows keeps no answer across passes: a junction is not in st_mode"
)

UNIT = "acp-held"
SLOT = "chat-held"
WORKER = "dashboard_chat-held-worker"

Ask = Callable[[], Path]
CHECKS: dict[str, Ask] = {
    "unit": lambda: lg.crew_log_dir(lg.KIND_SESSION, UNIT),
    "ledger": lambda: sl.ledger_dir(SLOT),
    "control": lambda: sl.control_dir(SLOT),
    "binding": lambda: wl.binding_path(WORKER),
    "undelivered": lambda: wl.undelivered_path(WORKER),
}
each_check = pytest.mark.parametrize("ask", CHECKS.values(), ids=CHECKS)


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch) -> Path:
    """A data home spelled without links, holding one of everything a check asks about."""
    made = tmp_path.resolve() / "home"
    monkeypatch.setenv("KIROCREW_HOME", str(made))
    _fill(made)
    return made


def _fill(made: Path) -> None:
    CrewLog.create(lg.KIND_SESSION, UNIT, owner="owner", agent="kirocrew", slot=SLOT)
    for folder in (sl.ledger_dir(SLOT), sl.control_dir(SLOT), wl.undelivered_dir()):
        folder.mkdir(parents=True, exist_ok=True)
    wl.bindings_dir().mkdir(parents=True, exist_ok=True)
    for record in (wl.binding_path(WORKER), wl.undelivered_path(WORKER)):
        record.write_text("{}", encoding="utf-8")
    assert data_home() == made


@pytest.fixture
def through_a_link(home, tmp_path, monkeypatch) -> Path:
    """The same data home as the default one of a user whose home folder is a link."""
    linked = tmp_path.resolve() / "linked"
    linked.symlink_to(home.parent, target_is_directory=True)
    monkeypatch.delenv("KIROCREW_HOME")
    monkeypatch.setattr(paths, "_resolved_home", linked / home.name)
    assert data_home() == linked / home.name
    return linked / home.name


@pytest.fixture
def resolves(monkeypatch) -> list[Path]:
    """Every path resolved from here on."""
    asked: list[Path] = []
    real = Path.resolve

    def counted(self, *args, **kwargs):
        asked.append(self)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", counted)
    return asked


@pytest.fixture
def as_windows(monkeypatch) -> None:
    """The fabric's checks as they run on Windows, whose ``lstat`` shows a junction as a folder."""
    windows = SimpleNamespace(name="nt", lstat=os.lstat, path=os.path)
    monkeypatch.setattr(resolved_pass_fabric, "os", windows)


# -- what is not asked again ----------------------------------------------------------


@posix_only
@each_check
def test_a_settled_folder_is_not_resolved_again(ask, resolves):
    first = ask()
    resolves.clear()
    assert ask() == first
    assert resolves == []


@pytest.fixture
def folds_forgotten() -> Iterator[None]:
    yield
    projection.forget_session_folds()
    projection.forget_slot_folds()


@posix_only
@pytest.mark.usefixtures("folds_forgotten")
@pytest.mark.parametrize("grown", [False, True], ids=["nothing-new", "a-new-entry"])
def test_a_warm_fold_resolves_no_folder(grown, resolves):
    """Main resolves the data home once for each of the two."""
    handle = CrewLog.open(lg.KIND_SESSION, UNIT)

    def resolved_by(fold: Callable[[], object]) -> list[Path]:
        if grown:
            handle.append("turn/started", {"turn": 1, "actor": "user", "depth": 0}, src="gateway")
        resolves.clear()
        fold()
        return resolves.copy()

    for fold in (
        lambda: projection.fold_session_warm(UNIT),
        lambda: projection.fold_slot_warm("ledger", (UNIT,), slot=SLOT),
    ):
        fold()
        fold()
        assert resolved_by(fold) == []


@posix_only
def test_a_worker_whose_home_has_no_undelivered_folder_costs_no_resolve(resolves):
    shutil.rmtree(wl.undelivered_dir())
    first = wl.undelivered_path(WORKER)
    assert first.parent == wl.undelivered_dir()
    resolves.clear()
    assert wl.undelivered_path(WORKER) == first
    assert wl.undelivered_path("dashboard_chat-other").parent == wl.undelivered_dir()
    assert resolves == []


@posix_only
def test_the_crew_log_root_is_asked_about_once_per_pass(monkeypatch):
    asked: list[Path] = []
    real = resolved_pass_fabric.is_real_root
    monkeypatch.setattr(
        resolved_pass_fabric, "is_real_root", lambda root: asked.append(root) or real(root)
    )
    for passes in (1, 2):
        with resolved_pass():
            lg.crew_log_dir(lg.KIND_SESSION, UNIT)
            lg.crew_log_dir(lg.KIND_SESSION, "acp-another")
        assert len(asked) == passes


@requires_symlinks
@posix_only
@each_check
def test_a_home_reached_through_a_link_is_resolved_once_per_pass(ask, through_a_link, resolves):
    with resolved_pass():
        first = ask()
        assert resolves
        resolves.clear()
        again = ask()
        held = resolves.copy()
    assert again == first
    # The worker's two record paths are asked outside any pass, so nothing holds them.
    if first.is_relative_to((through_a_link / "work-ledger").resolve()):
        assert held
    else:
        assert held == []
    resolves.clear()
    ask()
    assert resolves, "the next pass checks the folder again"


# -- what is refused, and when -------------------------------------------------------


@requires_symlinks
@pytest.mark.parametrize("moved", ["crew-log", "crew-log/sessions"])
def test_a_crew_log_root_moved_away_and_linked_back_is_refused_at_once(moved, home, tmp_path):
    lg.crew_log_dir(lg.KIND_SESSION, UNIT)
    (home / moved).rename(tmp_path / "away")
    (home / moved).symlink_to(tmp_path / "away", target_is_directory=True)
    for _ in range(2):
        with pytest.raises(CrewLogError) as refused:
            lg.crew_log_dir(lg.KIND_SESSION, UNIT)
        assert refused.value.code == CODE_BAD_ROOT


@pytest.mark.usefixtures("as_windows")
def test_windows_takes_the_full_check_of_the_crew_log_root(resolves):
    root = store_paths._checked_crew_log_root(lg.KIND_SESSION)
    assert root in resolves


@requires_symlinks
def test_a_unit_folder_swapped_for_a_link_is_refused_at_once(tmp_path):
    folder = lg.crew_log_dir(lg.KIND_SESSION, UNIT)
    folder.rename(tmp_path / "away")
    folder.symlink_to(tmp_path / "away", target_is_directory=True)
    with pytest.raises(CrewLogError) as refused:
        lg.crew_log_dir(lg.KIND_SESSION, UNIT)
    assert refused.value.code == CODE_INVALID_ID


@requires_symlinks
@pytest.mark.parametrize("ask", [CHECKS["ledger"], CHECKS["control"]], ids=["ledger", "control"])
def test_a_ledger_folder_swapped_for_a_link_is_refused_at_once(ask, tmp_path):
    folder = ask()
    folder.rename(tmp_path / "away")
    folder.symlink_to(tmp_path / "away", target_is_directory=True)
    with pytest.raises(ValueError, match="Path traversal blocked"):
        ask()


@pytest.mark.parametrize("name", ["..", "../beside", "a/../../beside", "absolute"])
def test_a_name_that_leads_out_of_its_folder_is_refused_each_time(name, home):
    base = home / "ledger"
    name = str(home / "beside") if name == "absolute" else name
    assert resolved_within_once(base, name) is None
    with resolved_pass():
        for _ in range(2):
            assert resolved_within_once(base, name) is None


@requires_symlinks
def test_a_folder_made_during_a_pass_is_checked_when_it_is_first_seen(tmp_path):
    with resolved_pass():
        planted = lg.crew_log_dir(lg.KIND_SESSION, "acp-later")
        assert not planted.exists()
        assert lg.crew_log_dir(lg.KIND_SESSION, "acp-later") == planted
        (tmp_path / "away").mkdir()
        planted.symlink_to(tmp_path / "away", target_is_directory=True)
        with pytest.raises(CrewLogError) as refused:
            lg.crew_log_dir(lg.KIND_SESSION, "acp-later")
        assert refused.value.code == CODE_INVALID_ID
        planted.unlink()
        planted.mkdir()
        assert lg.crew_log_dir(lg.KIND_SESSION, "acp-later") == planted


@each_check
def test_another_data_home_is_seen_at_once(ask, home, tmp_path, monkeypatch):
    for _ in range(2):
        assert ask().is_relative_to(home)
    other = tmp_path.resolve() / "other"
    monkeypatch.setenv("KIROCREW_HOME", str(other))
    assert ask().is_relative_to(other)
    with resolved_pass():
        monkeypatch.setenv("KIROCREW_HOME", str(home))
        assert ask().is_relative_to(home)
        monkeypatch.setenv("KIROCREW_HOME", str(other))
        assert ask().is_relative_to(other)


@each_check
def test_a_data_home_made_again_at_the_same_place_gives_the_same_answer(ask, home):
    first = ask()
    shutil.rmtree(home)
    assert ask() == first
    _fill(home)
    assert ask() == first


# -- the same answer as main's, for every disk ----------------------------------------


def _absent(at: Path, _away: Path) -> None:
    pass


def _folder(at: Path, _away: Path) -> None:
    at.mkdir()


def _file(at: Path, _away: Path) -> None:
    at.write_text("not a folder", encoding="utf-8")


def _link_outside(at: Path, away: Path) -> None:
    (away / "outside").mkdir()
    at.symlink_to(away / "outside", target_is_directory=True)


def _link_back(at: Path, away: Path) -> None:
    """What stood here, moved away and reached through a link: the same folder by its id."""
    at.symlink_to(away / "moved", target_is_directory=True)


def _link_beside(at: Path, _away: Path) -> None:
    beside = at.with_name("beside-" + at.name)
    beside.mkdir()
    at.symlink_to(beside, target_is_directory=True)


def _link_to_nothing(at: Path, away: Path) -> None:
    at.symlink_to(away / "nothing")


def _link_to_itself(at: Path, _away: Path) -> None:
    at.symlink_to(at)


STATES = [
    _absent,
    _folder,
    _file,
    _link_outside,
    _link_back,
    _link_beside,
    _link_to_nothing,
    _link_to_itself,
]
#: Each check with the names on its way, from the data home down to what it answers.
LEVELS = {
    "unit": ["crew-log", "crew-log/sessions", None],
    "ledger": ["ledger", None],
    "control": ["ledger", "ledger/{control}", None],
    "binding": ["work-ledger", "work-ledger/bindings", None],
    "undelivered": ["work-ledger", "work-ledger/undelivered", None],
}


def _verdict(ask: Ask, spelled: Callable[[Path], str] = str) -> object:
    """The path *ask* gave, as it spelled it, or how it refused."""
    try:
        return spelled(ask())
    except (CrewLogError, wl.WorkLedgerError) as exc:
        return type(exc), exc.code, str(exc)
    except (ValueError, OSError, RuntimeError) as exc:
        return type(exc), str(exc)


def _clear(at: Path) -> None:
    if at.is_symlink() or at.is_file():
        at.unlink()
    elif at.exists():
        shutil.rmtree(at)


@requires_symlinks
@posix_only
@pytest.mark.parametrize("shape", ["plain", "linked"])
@pytest.mark.parametrize(
    ("check", "level"), [(name, n) for name, way in LEVELS.items() for n in range(len(way))]
)
def test_every_disk_gives_the_answer_main_gives(
    check, level, shape, request, home, tmp_path, monkeypatch
):
    ask = CHECKS[check]
    at = LEVELS[check][level]
    named = ask() if at is None else home / at.format(control=sl.control_dir(SLOT).parent.name)
    if shape == "linked":
        request.getfixturevalue("through_a_link")
    warm = _verdict(ask)  # kept, as the earlier operation of a running gateway leaves it

    for state in STATES:
        away = tmp_path.resolve() / f"away{state.__name__}"
        away.mkdir()
        named.rename(away / "moved")
        state(named, away)
        # A folder moved away and linked back is still the folder that was proved, by its
        # id: the memo then gives the path it gave before, not the one through the link.
        spelled = os.path.realpath if state is _link_back else str
        answers = []
        for on, in_a_pass in itertools.product((True, False), (False, True)):
            monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1" if on else "0")
            if in_a_pass:
                with resolved_pass():
                    answers.append(_verdict(ask, spelled))
            else:
                answers += [_verdict(ask, spelled), _verdict(ask, spelled)]
        assert answers == [answers[-1]] * len(answers), state.__name__

        # And back: the answer that was kept is given again.
        monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
        _clear(named)
        (away / "moved").rename(named)
        assert _verdict(ask) == warm, state.__name__
