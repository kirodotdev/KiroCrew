"""``ctx.sealed_record`` and ``backend_sdk.read_sealed_record``: one sealed record per app.

What is pinned: the seam is published at level 54 on every context; a record is named
only by a real app name and holds only a JSON object under the size cap; a write is
atomic, refuses a link at the folder, and leaves exactly one Security Event Log row,
the ``allowed`` one written fail-closed before the record is published; the read fails
closed on every state it cannot read as a record; a spawned backend reads only its own
app's record and is offered no writer; and the two start-time steps an app's
registered-checkout trust takes (an empty baseline at a start with the app off, a
one-time adoption on an upgrade) answer through the seam exactly as they answered
through a direct file under the same folder, which is how the Dev Fleet app's pod trust
keeps its behavior when it moves onto the seam.
"""

from __future__ import annotations

import json
import math
import os
import shutil
from pathlib import Path
from typing import Any, Callable

import pytest

from kiro_crew import platform_compat
from kiro_crew import sel as sel_mod
from kiro_crew.apps import audit_sdk
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps import host_exec_grants
from kiro_crew.apps.app_sdk_level import APP_SDK_LEVEL
from kiro_crew.apps.context import AppContext, build_app_context
from kiro_crew.apps.sealed_record_sdk import (
    MAX_RECORD_BYTES,
    SealedRecordSDK,
    SealedRecordUnreadable,
    read_record,
    record_name,
    write_record,
)
from kiro_crew.config.paths import config_dir

APP = "record-probe"
OTHER = "record-other"


def _leaf() -> Path:
    return config_dir() / host_exec_grants.GRANTS_LEAF


def _record_path(app: str = APP) -> Path:
    return _leaf() / f"{app}.record.json"


@pytest.fixture
def rows(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Every Security Event Log row the seam writes, the ``critical`` flag included."""
    written: list[dict[str, Any]] = []

    class _Sel:
        def log_api_access(self, **row: Any) -> None:
            written.append(dict(row))

    monkeypatch.setattr(sel_mod, "sel", lambda: _Sel())
    monkeypatch.setattr(audit_sdk, "sel", lambda: _Sel())
    return written


@pytest.fixture
def no_leaf() -> Path:
    """The data home with no ``host-exec-grants`` folder at all."""
    shutil.rmtree(_leaf(), ignore_errors=True)
    return _leaf()


# ── the seam and its level ──────────────────────────────────────────────────


def test_the_seam_is_published_at_level_fifty_four() -> None:
    for name in ("read_sealed_record", "SealedRecordUnreadable"):
        assert sdk._LAZY_EXPORTS[name] == "sealed_record", name
        assert sdk._EXPORT_LEVELS[name] == 54, name
        assert name in sdk.__all__, name
    assert sdk.SealedRecordUnreadable is SealedRecordUnreadable
    assert issubclass(SealedRecordUnreadable, OSError)
    assert APP_SDK_LEVEL >= 54


def test_every_context_holds_its_own_record(rows, tmp_path) -> None:
    for ctx in (AppContext(name=APP, data_dir=tmp_path), build_app_context(APP, tmp_path)):
        assert isinstance(ctx.sealed_record, SealedRecordSDK)
        ctx.sealed_record.write({"n": 1})
        assert ctx.sealed_record.read() == {"n": 1}
    assert AppContext(name=OTHER, data_dir=tmp_path).sealed_record.read() is None


def test_the_backend_sdk_offers_no_writer() -> None:
    from kiro_crew.apps.backend_sdk import sealed_record

    assert sealed_record.__all__ == ["SealedRecordUnreadable", "read_sealed_record"]
    published = {name for name in sdk.__all__ if "sealed" in name.lower()}
    assert published == {"SealedRecordUnreadable", "read_sealed_record"}


# ── names ───────────────────────────────────────────────────────────────────


def test_a_record_is_named_after_its_app() -> None:
    assert record_name(APP) == f"{APP}.record.json"


_NOT_APP_NAMES = ("", "..", "../record-probe", "a/b", "a\\b", "a.b", "Record", "probe\n", "system")


@pytest.mark.parametrize("name", _NOT_APP_NAMES)
def test_a_name_that_is_not_an_apps_is_refused_everywhere(name, rows, no_leaf) -> None:
    with pytest.raises(ValueError):
        record_name(name)
    with pytest.raises(ValueError):
        read_record(name)
    with pytest.raises(ValueError):
        write_record(name, {"n": 1})

    assert not no_leaf.exists(), "a refused name must create nothing"
    assert [(r["operation"], r["outcome"], r["caller"]) for r in rows] == [
        ("sealed_record.write", "denied", "app_sdk")
    ]


def test_a_record_never_reads_as_the_apps_enable_marker(rows) -> None:
    write_record(APP, {"n": 1})

    assert _record_path().is_file()
    assert host_exec_grants.host_exec_granted(APP) is False


# ── a write and a read ──────────────────────────────────────────────────────


def test_a_write_reads_back_and_leaves_one_allowed_row(rows, no_leaf) -> None:
    write_record(APP, {"checkout": "/srv/checkout", "n": 2})

    assert read_record(APP) == {"checkout": "/srv/checkout", "n": 2}
    text = json.dumps({"checkout": "/srv/checkout", "n": 2}, sort_keys=True, indent=1)
    assert _record_path().read_bytes() == text.encode("utf-8")
    assert rows == [
        {
            "caller": f"app:{APP}",
            "operation": f"{APP}.sealed_record.write",
            "outcome": "allowed",
            "source": "app",
            "resources": f"{APP}.record.json bytes={len(text)}",
            "error": "",
            "critical": True,
        }
    ]


def test_a_second_write_replaces_the_record(rows) -> None:
    write_record(APP, {"n": 1})
    write_record(APP, {})

    assert read_record(APP) == {}
    assert [r["outcome"] for r in rows] == ["allowed", "allowed"]


def test_no_record_and_no_folder_both_read_as_none(no_leaf) -> None:
    assert read_record(APP) is None
    no_leaf.mkdir()
    assert read_record(APP) is None


def test_an_app_reads_only_its_own_record(rows) -> None:
    write_record(OTHER, {"n": 1})

    assert read_record(APP) is None
    assert read_record(OTHER) == {"n": 1}


# ── refused records ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "record, error",
    [
        (["not", "an", "object"], TypeError),
        ("text", TypeError),
        ({"n": object()}, TypeError),
        ({"n": math.nan}, ValueError),
        ({"n": "a" * MAX_RECORD_BYTES}, ValueError),
    ],
)
def test_a_refused_record_writes_nothing_and_one_denial(record, error, rows) -> None:
    write_record(APP, {"kept": True})
    rows.clear()

    with pytest.raises(error):
        write_record(APP, record)

    assert read_record(APP) == {"kept": True}
    assert [(r["operation"], r["outcome"]) for r in rows] == [
        (f"{APP}.sealed_record.write", "denied")
    ]


def test_a_record_at_the_cap_is_written(rows) -> None:
    padding = MAX_RECORD_BYTES - len(json.dumps({"n": ""}, sort_keys=True, indent=1))
    write_record(APP, {"n": "a" * padding})

    assert len(_record_path().read_bytes()) == MAX_RECORD_BYTES
    assert read_record(APP) == {"n": "a" * padding}


def test_a_write_the_log_cannot_record_is_not_published(monkeypatch, no_leaf) -> None:
    written: list[dict[str, Any]] = []

    class _FullSel:
        def log_api_access(self, **row: Any) -> None:
            written.append(dict(row))
            if row.get("critical"):
                raise OSError("the security event log is full")

    monkeypatch.setattr(sel_mod, "sel", lambda: _FullSel())
    monkeypatch.setattr(audit_sdk, "sel", lambda: _FullSel())

    with pytest.raises(OSError):
        write_record(APP, {"n": 1})

    assert read_record(APP) is None
    assert [r["outcome"] for r in written] == ["allowed", "failed"]
    # Neither the record nor its staged temp file is left in the folder.
    assert sorted(p.name for p in no_leaf.iterdir()) == []


def test_a_linked_folder_is_refused_for_the_write_and_the_read(rows, no_leaf, tmp_path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / f"{APP}.record.json").write_text('{"planted": true}', encoding="utf-8")
    platform_compat.symlink_or_junction(str(outside), str(no_leaf))

    with pytest.raises(OSError):
        write_record(APP, {"n": 1})
    with pytest.raises(SealedRecordUnreadable):
        read_record(APP)

    assert json.loads((outside / f"{APP}.record.json").read_text(encoding="utf-8")) == {
        "planted": True
    }
    assert [r["outcome"] for r in rows] == ["failed"]


# ── the read fails closed ───────────────────────────────────────────────────


def _plant_bytes(data: bytes) -> None:
    _leaf().mkdir(exist_ok=True)
    _record_path().write_bytes(data)


@pytest.mark.parametrize(
    "data",
    [
        b"{not json",
        b"[1, 2]",
        b'"text"',
        b'{"n": NaN}',
        b"\xff\xfe{}",
        b"{" + b" " * MAX_RECORD_BYTES + b"}",
    ],
    ids=["corrupt", "array", "string", "nan", "not-utf8", "over-the-cap"],
)
def test_a_record_that_is_not_a_record_is_unreadable_never_none(data) -> None:
    _plant_bytes(data)

    with pytest.raises(SealedRecordUnreadable):
        read_record(APP)


def test_a_folder_at_the_record_name_is_unreadable() -> None:
    _record_path().mkdir(parents=True)

    with pytest.raises(SealedRecordUnreadable):
        read_record(APP)


def test_a_hardlinked_record_is_unreadable(tmp_path) -> None:
    other = tmp_path / "elsewhere.json"
    other.write_text('{"n": 1}', encoding="utf-8")
    _leaf().mkdir(exist_ok=True)
    try:
        os.link(other, _record_path())
    except OSError as exc:  # pragma: no cover - a filesystem without hard links
        pytest.skip(f"no hard links here: {exc}")

    with pytest.raises(SealedRecordUnreadable):
        read_record(APP)


def test_a_linked_record_is_unreadable(tmp_path) -> None:
    # A file link needs a real symlink: listed in test/requires-real-symlinks.txt.
    planted = tmp_path / "planted.json"
    planted.write_text('{"n": 1}', encoding="utf-8")
    _leaf().mkdir(exist_ok=True)
    os.symlink(planted, _record_path())

    with pytest.raises(SealedRecordUnreadable):
        read_record(APP)


def test_a_file_at_the_folder_name_is_unreadable(no_leaf) -> None:
    no_leaf.write_text("", encoding="utf-8")

    with pytest.raises(SealedRecordUnreadable):
        read_record(APP)


# ── a spawned backend reads its own record ──────────────────────────────────


def test_a_spawned_backend_reads_its_own_record(monkeypatch, rows) -> None:
    write_record(APP, {"n": 1})
    monkeypatch.setenv("KIROCREW_APP_NAME", APP)

    assert sdk.read_sealed_record() == {"n": 1}
    assert sdk.read_sealed_record(APP) == {"n": 1}
    with pytest.raises(LookupError):
        sdk.read_sealed_record(OTHER)


def test_a_process_the_gateway_did_not_name_reads_nothing(monkeypatch, rows) -> None:
    write_record(APP, {"n": 1})
    monkeypatch.delenv("KIROCREW_APP_NAME", raising=False)

    with pytest.raises(LookupError):
        sdk.read_sealed_record()
    with pytest.raises(LookupError):
        sdk.read_sealed_record(APP)


def test_a_spawned_backend_sees_an_unreadable_record_as_unreadable(monkeypatch) -> None:
    _plant_bytes(b"{not json")
    monkeypatch.setenv("KIROCREW_APP_NAME", APP)

    with pytest.raises(sdk.SealedRecordUnreadable):
        sdk.read_sealed_record()


# ── the upgrade path: a registered-checkout trust through the seam ──────────


class _DirectStore:
    """The record as an app wrote it before the seam: a file of its own in the folder."""

    def __init__(self, app: str) -> None:
        self.path = _leaf() / f"{app}.pod-trust.json"

    def read(self) -> dict[str, Any] | None:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError:
            return {}
        try:
            data = json.loads(raw)
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    def exists(self) -> bool:
        return self.path.exists()

    def write(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, sort_keys=True, indent=1), encoding="utf-8")

    def corrupt(self) -> None:
        self.write({})
        self.path.write_text("{not json", encoding="utf-8")


class _SeamStore:
    """The same three answers through ``ctx.sealed_record``."""

    def __init__(self, app: str) -> None:
        self.record = SealedRecordSDK(app)
        self.app = app

    def read(self) -> dict[str, Any] | None:
        try:
            return self.record.read()
        except SealedRecordUnreadable:
            return {}

    def exists(self) -> bool:
        try:
            return self.record.read() is not None
        except SealedRecordUnreadable:
            return True

    def write(self, data: dict[str, Any]) -> None:
        self.record.write(data)

    def corrupt(self) -> None:
        self.write({})
        _record_path(self.app).write_text("{not json", encoding="utf-8")


class _Trust:
    """The baseline and adoption steps of an app's registered-checkout trust.

    The logic of ``mark_fresh_baseline``, ``adopt_existing`` and the registered-checkout
    check in the Dev Fleet app's ``backend/pod_trust.py``, over a store, so the same
    steps run against the direct file and against the seam.
    """

    def __init__(self, app: str, store: Any) -> None:
        self.app = app
        self.store = store
        self.baseline_pending = False

    def mark_fresh_baseline(self) -> None:
        try:
            if self.store.exists() or host_exec_grants.host_exec_granted(self.app):
                return
            if self.store.read() is None:
                self.store.write({})
        except OSError:
            self.baseline_pending = True

    def adopt_existing(self, checkout: str) -> None:
        if self.store.exists() or not host_exec_grants.host_exec_granted(self.app):
            return
        if self.store.read() is not None:
            return
        try:
            self.store.write(
                {} if self.baseline_pending else {"checkout": os.path.realpath(checkout)}
            )
        except OSError:
            pass

    def registered(self, checkout: str) -> bool:
        recorded = (self.store.read() or {}).get("checkout")
        return isinstance(recorded, str) and os.path.realpath(recorded) == os.path.realpath(
            checkout
        )


def _first_enable_after_a_start(trust: _Trust, checkout: str) -> bool:
    trust.mark_fresh_baseline()  # the gateway starts with the app off
    host_exec_grants.grant_host_exec(trust.app)  # the owner enables it
    trust.mark_fresh_baseline()
    trust.adopt_existing(checkout)
    return trust.registered(checkout)


def _upgrade_with_the_app_on(trust: _Trust, checkout: str) -> bool:
    host_exec_grants.grant_host_exec(trust.app)  # on before the upgrade, no record yet
    trust.mark_fresh_baseline()
    trust.adopt_existing(checkout)
    return trust.registered(checkout)


def _upgrade_then_a_moved_checkout(trust: _Trust, checkout: str) -> bool:
    _upgrade_with_the_app_on(trust, checkout)
    moved = os.path.join(os.path.dirname(checkout), "moved")
    os.makedirs(moved, exist_ok=True)
    trust.adopt_existing(moved)  # adoption runs once: a later checkout is not recorded
    return trust.registered(checkout) and not trust.registered(moved)


def _baseline_that_could_not_be_written(trust: _Trust, checkout: str) -> bool:
    trust.baseline_pending = True  # the start's empty record did not land
    host_exec_grants.grant_host_exec(trust.app)
    trust.adopt_existing(checkout)
    return trust.registered(checkout)


def _unreadable_record(trust: _Trust, checkout: str) -> bool:
    trust.store.corrupt()
    host_exec_grants.grant_host_exec(trust.app)
    trust.mark_fresh_baseline()
    trust.adopt_existing(checkout)
    return trust.registered(checkout)


_SCENARIOS: dict[str, tuple[Callable[[_Trust, str], bool], bool]] = {
    "first enable after a start trusts no discovered checkout": (
        _first_enable_after_a_start,
        False,
    ),
    "an upgrade with the app on keeps its checkout": (_upgrade_with_the_app_on, True),
    "adoption records the checkout once": (_upgrade_then_a_moved_checkout, True),
    "a baseline that did not land adopts nothing": (_baseline_that_could_not_be_written, False),
    "an unreadable record trusts nothing and is left alone": (_unreadable_record, False),
}


@pytest.mark.parametrize("scenario", sorted(_SCENARIOS))
def test_the_trust_steps_answer_through_the_seam_as_through_the_direct_file(
    scenario, rows, tmp_path
) -> None:
    run, expected = _SCENARIOS[scenario]
    checkout = tmp_path / "checkout"
    checkout.mkdir()

    direct_app, seam_app = f"{APP}-direct", f"{APP}-seam"
    direct = _Trust(direct_app, _DirectStore(direct_app))
    seam = _Trust(seam_app, _SeamStore(seam_app))

    assert run(direct, str(checkout)) is expected
    assert run(seam, str(checkout)) is expected
    assert direct.store.read() == seam.store.read()
