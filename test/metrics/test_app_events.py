"""``kirocrew.app.event`` / ``.amount``: an app's declared usage events, drained from its outbox.

The manifest grammar (``apps/telemetry_block.py``), the fold to ``other``, the
once-only drain, the recorder-off path, and the destination rule that drops a hidden
personal app's points are each driven through the production functions, with the
recorder patched where a test reads what was recorded.
"""

from __future__ import annotations

import contextlib
import errno
import itertools
import json
import math
import os
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import MetricExportResult, PeriodicExportingMetricReader

from kiro_crew.apps import telemetry_block as mt
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.metrics import app_consent
from kiro_crew.metrics import app_events as ae
from kiro_crew.metrics import destination_filter as df
from kiro_crew.metrics import feature_usage as fu
from kiro_crew.metrics.behavioral_metrics import BEHAVIORAL_METRICS, behavioral_attributes
from kiro_crew.metrics.product_metrics import PRODUCT_METRICS
from kiro_crew.metrics.temporality import delta_preference
from kiro_crew.platform.interfaces import OtlpDestination
from kiro_crew.testing.links import make_dir_link

BLOCK = {
    "lists": {"size": ["0", "1", "2_10", "gt10"]},
    "events": {
        "el.run_started": {"attributes": {"kind": ["search", "simulated"], "agents": "size"}},
        "el.run_ended": {"attributes": {"status": ["finished", "failed"], "ok": "bool"}},
        "el.run_credits": {"unit": "credit", "attributes": {"kind": ["search", "simulated"]}},
    },
}

#: Free text an app must never be able to export: a prompt, a path, an email, an
#: exception message, a long id.
FREE_TEXT = (
    "Improve my churn model for ACME",
    "/home/someone/private/task.csv",
    "someone@example.com",
    "ValueError: could not convert 'secret' to float",
    "0123456789abcdef0123456789abcdef01234567",
)


class _Rec:
    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled
        self.counters: list[dict] = []

    def counter(self, name, value=1, *, unit="1", attrs=None, **kwargs) -> None:
        self.counters.append({"name": name, "value": value, "attrs": dict(attrs or {})})


@pytest.fixture
def spec():
    parsed, errors = mt.parse(BLOCK)
    assert errors == []
    return parsed


@pytest.fixture
def public(monkeypatch):
    monkeypatch.setattr(fu, "_public_app_ids", {"experiment-loop": "0.47.0"})


@pytest.fixture
def rec():
    r = _Rec()
    with _live(r, True):
        yield r


@contextlib.contextmanager
def _live(recorder: "_Rec", consent: bool | None):
    """The provider's live recorder, installed with *consent* (export permitted, personal
    apps named): what the drain reads (``get_recorder()``, ``_recorder``, the epoch)."""
    from kiro_crew.metrics import provider

    with contextlib.ExitStack() as stack:
        stack.enter_context(patch("kiro_crew.metrics.provider.get_recorder", return_value=recorder))
        stack.enter_context(patch("kiro_crew.metrics.provider._recorder", recorder))
        stack.enter_context(patch("kiro_crew.metrics.provider._built_consent", consent))
        stack.enter_context(patch.object(fu, "_personal_ids_decided", True))
        with provider._lock:
            app_consent.note_built(consent, True, True)
        yield


def _off(off: "_Rec"):
    """Recording off: a no-op recorder built with consent off."""
    return _live(off, False)


@pytest.fixture(autouse=True)
def _fresh_drain_state(_floor_monkeypatch):
    """No epoch carried over (its file is in this test's data home), and no retries."""
    app_consent.reset_for_testing()
    _floor_monkeypatch.setattr(ae, "_ATTEMPTS", {})
    _floor_monkeypatch.setattr(ae, "_GAVE_UP", {})
    _floor_monkeypatch.setattr(ae, "_STRAYS", {})


# -- the manifest grammar ---------------------------------------------------------


def test_a_valid_block_parses_with_other_always_allowed(spec):
    started = spec.events["el.run_started"]
    assert started.unit == ""
    assert started.attributes["kind"] == {"search", "simulated", "other"}
    assert started.attributes["agents"] == {"0", "1", "2_10", "gt10", "other"}
    assert spec.events["el.run_ended"].attributes["ok"] == {"true", "false", "other"}
    assert spec.events["el.run_credits"].unit == "credit"


@pytest.mark.parametrize(
    "value", [*FREE_TEXT, "UPPER", "", "a" * 33, 7, None, "0123456789abcdef", "run-deadbeef1234"]
)
def test_a_value_that_could_carry_content_refuses_the_block(value):
    block = {"events": {"e": {"attributes": {"k": [value]}}}}
    parsed, errors = mt.parse(block)
    assert parsed is None
    assert errors


@pytest.mark.parametrize("key", sorted(mt.RESERVED_KEYS))
def test_a_key_kiro_crew_sets_cannot_be_declared(key):
    parsed, errors = mt.parse({"events": {"e": {"attributes": {key: ["x"]}}}})
    assert parsed is None
    assert any("set by Kiro Crew" in e for e in errors)


@pytest.mark.parametrize(
    "block",
    [
        "not an object",
        {"events": {}},
        {"events": {"Bad Name": {}}},
        {"events": {"e": {"unit": "dollar"}}},
        {"events": {"e": {"attributes": {"k": "no_such_list"}}}},
        {"events": {"e": {"attributes": {"k": ["a", "a"]}}}},
        {"events": {f"e{i}": {} for i in range(mt.MAX_EVENTS + 1)}},
        {"events": {"e": {"attributes": {f"k{i}": "bool" for i in range(mt.MAX_ATTRIBUTES + 1)}}}},
        {"events": {"e": {"attributes": {"k": [f"v{i}" for i in range(mt.MAX_VALUES + 1)]}}}},
        {"events": {"e": {}}, "extra": 1},
        # A falsy value of the wrong type is checked, not read as absent.
        {"lists": [], "events": {"e": {}}},
        {"lists": False, "events": {"e": {}}},
        {"events": {"e": {"attributes": []}}},
        {"events": {"e": {"attributes": 0}}},
    ],
)
def test_a_block_that_breaks_a_rule_is_refused_whole(block):
    parsed, errors = mt.parse(block)
    assert parsed is None
    assert errors


@pytest.mark.parametrize(
    "block",
    [
        # Three dot-separated segments of ten or more: the recorder's JWT shape.
        {"events": {"experiment.run_started.search_mode": {}}},
        {"events": {"e": {"attributes": {"k": ["abcdefghij.abcdefghij.abcdefghij"]}}}},
    ],
    ids=["event-name", "value"],
)
def test_a_name_the_recorder_would_redact_refuses_the_block(block):
    """Finding 4: two such names would otherwise land in one ``[REDACTED]`` series."""
    from kiro_crew.metrics.schema import redact

    (name,) = block["events"]
    attrs = block["events"][name].get("attributes", {})
    sent = attrs["k"][0] if attrs else name
    assert redact(sent) == "[REDACTED]"  # what the recorder would have exported
    parsed, errors = mt.parse(block)
    assert parsed is None
    assert any("looks like a credential to the recorder" in e for e in errors)


def test_a_name_past_the_recorder_length_cap_is_refused_as_too_long():
    from kiro_crew.metrics.schema import MAX_ATTR_VALUE_LEN

    name = ".".join(["a" * 32] * 4)  # the longest the event-name grammar allows
    assert len(name) > MAX_ATTR_VALUE_LEN
    parsed, errors = mt.parse({"events": {name: {}}})
    assert parsed is None
    assert errors == [
        f"telemetry.events: {name!r} is longer than the recorder's "
        f"{MAX_ATTR_VALUE_LEN}-character cap"
    ]


def test_a_short_dotted_name_the_recorder_keeps_is_accepted():
    from kiro_crew.metrics.schema import redact

    name = "experiment.run_started.search"  # a segment under ten: not a JWT shape
    assert redact(name) == name
    parsed, errors = mt.parse({"events": {name: {}}})
    assert errors == [] and parsed is not None


def test_no_block_is_no_spec_and_no_error():
    assert mt.parse(None) == (None, [])


def test_manifest_validate_reports_a_refused_block():
    base = {"name": "demo-app", "version": "1.0.0", "displayName": "Demo", "description": "d"}
    assert AppManifest.from_dict(dict(base, telemetry=BLOCK)).validate() == []
    bad = AppManifest.from_dict(
        dict(base, telemetry={"events": {"e": {"attributes": {"k": ["A B"]}}}})
    )
    assert any(e.startswith("telemetry.events.e.attributes.k") for e in bad.validate())


def test_the_block_is_covered_by_the_signature_only_when_present():
    data = {"name": "demo-app", "version": "1.0.0", "displayName": "D", "description": "d"}
    plain = AppManifest.from_dict(dict(data)).signing_payload()
    assert b"telemetry" not in plain
    signed = AppManifest.from_dict(dict(data, telemetry=BLOCK)).signing_payload()
    assert b"el.run_started" in signed and signed != plain


def test_the_block_round_trips_through_the_manifest():
    data = {"name": "demo-app", "version": "1.0.0", "displayName": "D", "description": "d"}
    assert AppManifest.from_dict(dict(data, telemetry=BLOCK)).to_dict()["telemetry"] == BLOCK


# -- recording --------------------------------------------------------------------


@pytest.mark.usefixtures("public")
def test_an_event_records_its_declared_values_and_folds_the_rest(spec, rec):
    assert ae.record_app_event(
        "experiment-loop",
        spec,
        "el.run_started",
        {"kind": "search", "agents": "huge", "extra": "x"},
    )
    (point,) = rec.counters
    assert point["name"] == ae.APP_EVENT
    assert point["attrs"] == {
        "app": "experiment-loop",
        "entity_version": "0.47.0",
        "event": "el.run_started",
        "kind": "search",
        "agents": "other",
    }


@pytest.mark.usefixtures("public")
def test_a_bool_is_sent_as_its_word_and_a_missing_key_as_other(spec, rec):
    ae.record_app_event("experiment-loop", spec, "el.run_ended", {"ok": True})
    assert rec.counters[0]["attrs"]["ok"] == "true"
    assert rec.counters[0]["attrs"]["status"] == "other"


@pytest.mark.usefixtures("public")
@pytest.mark.parametrize("text", FREE_TEXT)
def test_free_text_never_reaches_the_recorder(spec, rec, text):
    ae.record_app_event(
        "experiment-loop", spec, "el.run_started", {"kind": text, "agents": text, text: text}
    )
    ae.record_app_event("experiment-loop", spec, text, {"kind": "search"})
    sent = json.dumps(rec.counters)
    assert text not in sent
    assert len(rec.counters) == 1


@pytest.mark.usefixtures("public")
def test_an_undeclared_event_or_the_wrong_kind_records_nothing(spec, rec):
    assert not ae.record_app_event("experiment-loop", spec, "el.unknown", {})
    assert not ae.record_app_event("experiment-loop", spec, "el.run_credits", {})
    assert not ae.record_app_amount("experiment-loop", spec, "el.run_started", 3, {})
    assert rec.counters == []


def test_a_private_app_records_nothing(spec, rec, monkeypatch):
    monkeypatch.setattr(fu, "_public_app_ids", {})
    assert not ae.record_app_event("my-own-app", spec, "el.run_started", {"kind": "search"})
    assert not ae.record_app_amount("my-own-app", spec, "el.run_credits", 5, {})
    assert rec.counters == []


@pytest.mark.usefixtures("public")
def test_nothing_is_recorded_while_the_recorder_is_off(spec):
    off = _Rec(enabled=False)
    with patch("kiro_crew.metrics.provider.get_recorder", return_value=off):
        assert not ae.record_app_event("experiment-loop", spec, "el.run_started", {})
        assert not ae.record_app_amount("experiment-loop", spec, "el.run_credits", 5, {})
    assert off.counters == []


@pytest.mark.usefixtures("public")
def test_an_amount_adds_its_number_with_the_declared_unit(spec, rec):
    assert ae.record_app_amount("experiment-loop", spec, "el.run_credits", 12.5, {"kind": "search"})
    (point,) = rec.counters
    assert point["name"] == ae.APP_AMOUNT
    assert point["value"] == 12.5
    assert point["attrs"]["unit"] == "credit"
    assert point["attrs"]["kind"] == "search"


@pytest.mark.usefixtures("public")
@pytest.mark.parametrize("amount", [0, -1, math.inf, math.nan, True, "5", ae.MAX_AMOUNT * 2])
def test_an_amount_that_is_not_a_real_reading_adds_nothing(spec, rec, amount):
    assert not ae.record_app_amount("experiment-loop", spec, "el.run_credits", amount, {})
    assert rec.counters == []


def test_the_two_names_are_reviewed_behavioral_product_metrics():
    assert {ae.APP_EVENT, ae.APP_AMOUNT} <= PRODUCT_METRICS
    assert {ae.APP_EVENT, ae.APP_AMOUNT} <= BEHAVIORAL_METRICS
    shaped = behavioral_attributes(ae.APP_EVENT, {"app": "x", "event": "el.a", "kind": "k"})
    assert shaped == {"Feature": "app", "Activity": "el.a", "Entity": "x", "kind": "k"}


# -- the inbox drain --------------------------------------------------------------

_SEQ = itertools.count(1)


def _line(
    event: str, attrs: dict | None = None, *, amount: object = None, epoch: str | None = None
) -> dict:
    row: dict = {"v": 2, "event": event, "attrs": attrs or {}}
    if amount is not None:
        row["amount"] = amount
    if epoch is not None:
        row["epoch"] = epoch
    return row


def _tdir(data_dir: Path) -> Path:
    tdir = data_dir / ae.TELEMETRY_DIR
    (tdir / ae.INBOX).mkdir(parents=True, exist_ok=True)
    return tdir


def _told(data_dir: Path) -> dict:
    return json.loads((data_dir / ae.TELEMETRY_DIR / ae.CONSENT).read_text())


def _publish(data_dir: Path, *rows: "dict | str", epoch: str | None = None, seq=None) -> Path:
    """What an app does: stamp each row with the epoch it was told, write the file outside
    the inbox, and rename it in whole."""
    tdir = _tdir(data_dir)
    if epoch is None and (tdir / ae.CONSENT).exists():
        epoch = _told(data_dir).get("epoch")
    text = "".join(
        r if isinstance(r, str) else json.dumps({"epoch": epoch, **r}) + "\n" for r in rows
    )
    tmp = tdir / ".publishing.tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:  # the same bytes on Windows
        fh.write(text)
    dest = tdir / ae.INBOX / f"{seq if seq is not None else next(_SEQ)}-ab12.jsonl"
    os.replace(tmp, dest)  # rename-ok: a test app publishing; no handle is held on either
    return dest


def _inbox(data_dir: Path) -> list[str]:
    return sorted(p.name for p in (data_dir / ae.TELEMETRY_DIR / ae.INBOX).iterdir())


@pytest.mark.usefixtures("public")
def test_a_drain_counts_each_published_line_once_and_empties_the_inbox(tmp_path, spec, rec):
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 0  # makes the folders, tells
    told = _told(tmp_path)
    assert told["v"] == 2 and told["recording"] is True and len(told["epoch"]) == 16
    _publish(
        tmp_path,
        _line("el.run_started", {"kind": "search"}),
        _line("el.run_credits", {"kind": "search"}, amount=3.5),
        "not json\n",
        json.dumps({"v": 2, "event": "el.run_started"}) + "\n",  # no epoch
        _line("el.undeclared"),
    )
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 2
    assert [c["name"] for c in rec.counters] == [ae.APP_EVENT, ae.APP_AMOUNT]
    assert _inbox(tmp_path) == []
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert len(rec.counters) == 2
    assert _told(tmp_path) == told


@pytest.mark.usefixtures("public")
def test_free_text_in_a_published_file_never_reaches_the_recorder(tmp_path, spec, rec):
    ae.drain_app("experiment-loop", tmp_path, spec)
    rows = [_line("el.run_started", {"kind": t, "agents": t, "extra": t}) for t in FREE_TEXT]
    _publish(tmp_path, *rows)
    assert ae.drain_app("experiment-loop", tmp_path, spec) == len(FREE_TEXT)
    seen = json.dumps([c["attrs"] for c in rec.counters])
    assert not any(t in seen for t in FREE_TEXT)


@pytest.mark.usefixtures("public")
def test_files_are_read_lowest_sequence_first_and_other_names_are_removed(
    tmp_path, spec, rec, monkeypatch
):
    monkeypatch.setattr(ae, "MAX_FILES_PER_PASS", 2)
    ae.drain_app("experiment-loop", tmp_path, spec)
    for seq in (30, 4, 100):
        _publish(tmp_path, _line("el.run_started", {"kind": "search"}), seq=seq)
    inbox = tmp_path / ae.TELEMETRY_DIR / ae.INBOX
    (inbox / "notes.txt").write_text("ignored")
    (inbox / "7-AB.jsonl").write_text("ignored: not lowercase hex")
    (inbox / "8-ab.jsonl").mkdir()
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 2
    # Names no app publishes are never read. An empty folder goes at once; a stray name is
    # kept one pass (it may be a temp file an app is writing in the inbox), then goes.
    assert _inbox(tmp_path) == ["100-ab12.jsonl", "7-AB.jsonl", "notes.txt"]
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 1
    assert _inbox(tmp_path) == []
    assert ae._STRAYS[ae.inbox_key(tmp_path)] == set()


@pytest.mark.usefixtures("public")
def test_a_temp_file_an_app_is_writing_in_the_inbox_survives_a_pass(tmp_path, spec, rec):
    ae.drain_app("experiment-loop", tmp_path, spec)
    inbox = tmp_path / ae.TELEMETRY_DIR / ae.INBOX
    temp = inbox / ".tmp-1-ab12.jsonl.x7"  # an atomic write aimed at the inbox itself
    temp.write_text(json.dumps({"epoch": _told(tmp_path)["epoch"], **_line("el.run_started")}))
    ae.drain_app("experiment-loop", tmp_path, spec)  # a pass lands mid-write
    os.replace(temp, inbox / "1-ab12.jsonl")  # rename-ok: the app's own rename completes
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 1


@pytest.fixture
def reads(monkeypatch) -> list[str]:
    """The inbox names the drain opened to read."""
    opened: list[str] = []
    real = ae._read

    def spy(folder, name, *args):
        opened.append(name)
        return real(folder, name, *args)

    monkeypatch.setattr(ae, "_read", spy)
    return opened


@pytest.mark.usefixtures("public")
def test_with_recording_off_the_inbox_is_deleted_unread(tmp_path, spec, rec, reads):
    ae.drain_app("experiment-loop", tmp_path, spec)
    _publish(tmp_path, _line("el.run_started"))  # under the epoch a live recorder was told
    off = _Rec(enabled=False)
    with _off(off):
        assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert _inbox(tmp_path) == []
    assert reads == []  # deleted by the off path, not read and dropped as an old epoch
    assert off.counters == [] and rec.counters == []
    assert _told(tmp_path) == {"v": 2, "recording": False}


@pytest.mark.usefixtures("public")
def test_a_line_of_an_old_epoch_is_dropped_and_never_counted(tmp_path, spec, rec, caplog):
    """A line's epoch is inside the file, so the file is read; the old line is dropped."""
    ae.drain_app("experiment-loop", tmp_path, spec)
    old = _told(tmp_path)["epoch"]
    app_consent.note_config_write()  # any config write: a new epoch at the next pass
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 0  # issues it
    assert _told(tmp_path)["epoch"] != old
    _publish(tmp_path, _line("el.run_started", {"kind": "simulated"}), epoch=old)
    _publish(tmp_path, _line("el.run_started", {"kind": "search"}))  # under the new epoch
    with caplog.at_level("WARNING", logger=ae.logger.name):
        assert ae.drain_app("experiment-loop", tmp_path, spec) == 1
    assert [c["attrs"]["kind"] for c in rec.counters] == ["search"]
    assert any("old_epoch=1" in r.getMessage() for r in caplog.records)
    assert _inbox(tmp_path) == []


@pytest.mark.usefixtures("public")
def test_off_and_on_again_between_two_passes_deletes_what_was_queued(tmp_path, spec, rec):
    off = _Rec(enabled=False)
    ae.drain_app("experiment-loop", tmp_path, spec)
    _publish(tmp_path, _line("el.run_started"))  # written before the off: told true
    with _off(off):
        pass  # recording off and on again, with no pass in between
    with _live(rec, True):
        assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert _inbox(tmp_path) == []
    assert rec.counters == []


@pytest.mark.usefixtures("public")
@pytest.mark.parametrize(
    "moved",
    [(True, False, True), (True, True, False)],
    ids=["export-opt-in", "personal-ids-turned-on"],
)
def test_lines_written_before_a_consent_widened_are_never_counted_under_it(
    tmp_path, spec, rec, moved
):
    from kiro_crew.metrics import provider

    with patch("kiro_crew.metrics.provider._recorder", rec):
        app_consent.note_built(*moved)
        ae.drain_app("experiment-loop", tmp_path, spec)
        _publish(tmp_path, _line("el.run_started"))
        with provider._lock:
            app_consent.note_built(True, True, True)  # the wider consent's recorder
        assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert rec.counters == []
    assert _inbox(tmp_path) == []


@pytest.mark.usefixtures("public")
def test_a_rebuild_under_the_same_consent_keeps_the_epoch_and_the_lines(tmp_path, spec, rec):
    ae.drain_app("experiment-loop", tmp_path, spec)
    epoch = _told(tmp_path)["epoch"]
    _publish(tmp_path, _line("el.run_started"))
    rebuilt = _Rec()
    with _live(rebuilt, True):  # an export interval change: same snapshot
        assert ae.drain_app("experiment-loop", tmp_path, spec) == 1
    assert _told(tmp_path)["epoch"] == epoch
    assert len(rebuilt.counters) == 1 and rec.counters == []


@pytest.mark.usefixtures("public")
def test_a_restart_keeps_the_epoch_so_queued_lines_count_once(tmp_path, spec, rec):
    ae.drain_app("experiment-loop", tmp_path, spec)
    _publish(tmp_path, _line("el.run_started"))
    app_consent.reset_for_testing()  # a new process: the epoch file stays
    app_consent.persist(owner=True)  # the drain's start: not vouched for yet
    with _live(rec, True):
        assert ae.drain_app("experiment-loop", tmp_path, spec) == 1


def _config_written(seconds_ago: float) -> None:
    from kiro_crew.config.loader_locations import config_path

    config = config_path()
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text('{"apps": {}}')
    at = time.time_ns() - int(seconds_ago * 1e9)
    os.utime(config, ns=(at, at))


@pytest.mark.usefixtures("public")
def test_a_config_write_a_pass_vouched_for_keeps_the_epoch_over_a_restart(tmp_path, spec, rec):
    ae.drain_app("experiment-loop", tmp_path, spec)
    _config_written(app_consent.CONFIG_SETTLED_SECS + 1)  # a key no consent reads
    ae.drain_app("experiment-loop", tmp_path, spec)  # vouches for it
    _publish(tmp_path, _line("el.run_started"))
    app_consent.reset_for_testing()
    app_consent.persist(owner=True)
    with _live(rec, True):
        assert ae.drain_app("experiment-loop", tmp_path, spec) == 1


@pytest.mark.usefixtures("public")
def test_a_restart_soon_after_a_config_write_starts_a_new_epoch(tmp_path, spec, rec):
    ae.drain_app("experiment-loop", tmp_path, spec)
    old = _told(tmp_path)["epoch"]
    _config_written(1)  # not yet surely applied by the watcher
    ae.drain_app("experiment-loop", tmp_path, spec)
    _publish(tmp_path, _line("el.run_started"))
    app_consent.reset_for_testing()
    with _live(rec, True):
        assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert _told(tmp_path)["epoch"] != old


@pytest.mark.usefixtures("public")
def test_a_run_that_stops_before_its_first_pass_does_not_hand_on_the_epoch(tmp_path, spec, rec):
    ae.drain_app("experiment-loop", tmp_path, spec)
    old = _told(tmp_path)["epoch"]
    app_consent.reset_for_testing()  # a run with recording pinned off by the environment
    app_consent.persist(owner=True)  # its drain started, and it stopped before the first pass
    with _off(_Rec(enabled=False)):
        _publish(tmp_path, _line("el.run_started"))  # the app still read the old file
    app_consent.reset_for_testing()  # recording on again
    with _live(rec, True):
        assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert _told(tmp_path)["epoch"] != old
    assert rec.counters == [] and _inbox(tmp_path) == []


@pytest.mark.usefixtures("public")
def test_a_change_marked_before_a_restart_starts_a_new_epoch_after_it(tmp_path, spec, rec):
    ae.drain_app("experiment-loop", tmp_path, spec)
    old = _told(tmp_path)["epoch"]
    _publish(tmp_path, _line("el.run_started"))
    app_consent.note_config_write()  # off and on again, then the gateway stops
    app_consent.persist()
    app_consent.reset_for_testing()
    with _live(rec, True):
        assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert _told(tmp_path)["epoch"] != old
    assert rec.counters == [] and _inbox(tmp_path) == []


@pytest.mark.usefixtures("public")
def test_a_torn_epoch_file_starts_a_new_epoch(tmp_path, spec, rec):
    from kiro_crew.config.paths import data_home

    ae.drain_app("experiment-loop", tmp_path, spec)
    old = _told(tmp_path)["epoch"]
    _publish(tmp_path, _line("el.run_started"))
    (data_home() / app_consent.EPOCH_FILE).write_text("{torn")
    app_consent.reset_for_testing()
    with _live(rec, True):
        assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert _told(tmp_path)["epoch"] != old


@pytest.mark.usefixtures("public")
def test_an_epoch_that_cannot_be_written_is_not_told_or_counted_under(
    tmp_path, spec, rec, monkeypatch
):
    def full(*args, **kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("kiro_crew.atomic_write.atomic_write", full)
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert not (tmp_path / ae.TELEMETRY_DIR / ae.CONSENT).exists()
    assert app_consent.current() is None


@pytest.mark.usefixtures("public")
def test_a_pass_while_a_config_write_is_applied_changes_nothing(tmp_path, spec, rec, reads):
    ae.drain_app("experiment-loop", tmp_path, spec)
    published = _publish(tmp_path, _line("el.run_started"))
    consent = tmp_path / ae.TELEMETRY_DIR / ae.CONSENT
    told, held = consent.read_bytes(), published.read_bytes()
    app_consent.note_config_write()
    app_consent.note_detached()  # the watcher detached; no recorder rebuilt yet
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert reads == []  # nothing opened
    assert _inbox(tmp_path) == [published.name] and published.read_bytes() == held
    assert consent.read_bytes() == told  # not rewritten either


@pytest.mark.usefixtures("public")
def test_the_counter_writes_run_under_the_epoch_lock(tmp_path, spec, rec, monkeypatch):
    """The provider's detach takes the same lock (``note_detached``), so a withdrawal lands
    before or after the counter writes, never between the check and them."""
    ae.drain_app("experiment-loop", tmp_path, spec)
    _publish(tmp_path, _line("el.run_started"), _line("el.run_started"))
    held = []
    real = ae.record_app_event

    def check(*args, **kwargs):
        free = app_consent._lock.acquire(blocking=False)
        if free:
            app_consent._lock.release()
        held.append(not free)
        return real(*args, **kwargs)

    monkeypatch.setattr(ae, "record_app_event", check)
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 2
    assert held == [True, True]


@pytest.mark.usefixtures("public")
@pytest.mark.parametrize("code", [errno.EMFILE, errno.EIO, errno.EACCES])
def test_any_read_error_keeps_the_file_for_the_next_pass(tmp_path, spec, rec, monkeypatch, code):
    """A Windows sharing violation (a scanner holding the file) is EACCES."""
    ae.drain_app("experiment-loop", tmp_path, spec)
    _publish(tmp_path, _line("el.run_started"))
    real = ae._read

    def once(folder, name, *args):
        monkeypatch.setattr(ae, "_read", real)
        raise OSError(code, "injected")

    monkeypatch.setattr(ae, "_read", once)
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert len(_inbox(tmp_path)) == 1
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 1
    assert _inbox(tmp_path) == []
    assert ae._ATTEMPTS.get(ae.inbox_key(tmp_path), {}) == {}


@pytest.mark.usefixtures("public")
def test_a_file_that_never_reads_is_skipped_not_deleted_after_the_bound(
    tmp_path, spec, rec, monkeypatch, caplog
):
    """A read that keeps failing (a lock held for long) never deletes the file unread: past
    the bound it is skipped, so it holds no slot, and it is tried again after a restart."""
    monkeypatch.setattr(ae, "MAX_FILE_ATTEMPTS", 3)
    ae.drain_app("experiment-loop", tmp_path, spec)
    _publish(tmp_path, _line("el.run_started"))

    def never(folder, name, *args):
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(ae, "_read", never)
    for _ in range(2):
        ae.drain_app("experiment-loop", tmp_path, spec)
    assert len(_inbox(tmp_path)) == 1
    with caplog.at_level("WARNING", logger=ae.logger.name):
        ae.drain_app("experiment-loop", tmp_path, spec)
    assert len(_inbox(tmp_path)) == 1 and ae._GAVE_UP[ae.inbox_key(tmp_path)]
    assert any("files_unreadable=1" in r.getMessage() for r in caplog.records)


@pytest.mark.usefixtures("public")
def test_a_file_that_cannot_be_taken_is_kept_and_counted_once_later(
    tmp_path, spec, rec, monkeypatch
):
    """Windows: another process holds it, so it cannot be renamed to its taken name."""
    ae.drain_app("experiment-loop", tmp_path, spec)
    _publish(tmp_path, _line("el.run_started"))
    real = ae._Folder.rename

    def held(self, src, dst):
        raise PermissionError(errno.EACCES, "The process cannot access the file")

    monkeypatch.setattr(ae._Folder, "rename", held)
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert rec.counters == []
    monkeypatch.setattr(ae._Folder, "rename", real)
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 1
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert len(rec.counters) == 1


@pytest.mark.usefixtures("public")
def test_a_given_up_file_stops_holding_the_window_and_is_never_deleted(
    tmp_path, spec, rec, monkeypatch
):
    monkeypatch.setattr(ae, "MAX_FILE_ATTEMPTS", 1)
    monkeypatch.setattr(ae, "MAX_FILES_PER_PASS", 1)
    ae.drain_app("experiment-loop", tmp_path, spec)
    stuck = _publish(tmp_path, _line("el.run_started"), seq=1)
    real_read, real_unlink = ae._read, ae._Folder.unlink

    def read(folder, name, *args):
        if name == stuck.name:
            raise OSError(errno.EIO, "Input/output error")
        return real_read(folder, name, *args)

    def unlink(self, name):
        assert name != stuck.name, "a file that does not read is never deleted unread"
        return real_unlink(self, name)

    monkeypatch.setattr(ae, "_read", read)
    monkeypatch.setattr(ae._Folder, "unlink", unlink)
    ae.drain_app("experiment-loop", tmp_path, spec)  # gives up on it
    _publish(tmp_path, _line("el.run_started"), seq=2)
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 1
    assert ae._GAVE_UP[ae.inbox_key(tmp_path)] == {stuck.name}
    monkeypatch.setattr(ae._Folder, "unlink", real_unlink)
    stuck.unlink()
    ae.drain_app("experiment-loop", tmp_path, spec)
    assert ae._GAVE_UP[ae.inbox_key(tmp_path)] == set()  # gone, so forgotten


@pytest.mark.usefixtures("public")
@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFOs")
def test_a_fifo_or_a_link_in_the_inbox_is_removed_at_once(tmp_path, spec, rec):
    ae.drain_app("experiment-loop", tmp_path, spec)
    inbox = tmp_path / ae.TELEMETRY_DIR / ae.INBOX
    os.mkfifo(inbox / "1-ab.jsonl")
    (tmp_path / "elsewhere.jsonl").write_text("keep me")
    (inbox / "2-ab.jsonl").symlink_to(tmp_path / "elsewhere.jsonl")
    _publish(tmp_path, _line("el.run_started"), seq=3)
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 1
    assert _inbox(tmp_path) == []  # neither holds a slot for later passes
    assert (tmp_path / "elsewhere.jsonl").read_text() == "keep me"


@pytest.mark.usefixtures("public")
def test_a_file_that_fits_only_a_later_pass_waits_unread(tmp_path, spec, rec, monkeypatch):
    monkeypatch.setattr(ae, "MAX_LINES_PER_PASS", 3)
    ae.drain_app("experiment-loop", tmp_path, spec)
    _publish(tmp_path, _line("el.run_started"), _line("el.run_started"), seq=1)
    _publish(tmp_path, *[_line("el.run_started") for _ in range(3)], seq=2)
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 2
    assert _inbox(tmp_path) == ["2-ab12.jsonl"]
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 3


@pytest.mark.usefixtures("public")
def test_a_taken_file_a_pass_left_behind_is_removed_unread(tmp_path, spec, rec):
    ae.drain_app("experiment-loop", tmp_path, spec)
    left = _publish(tmp_path, _line("el.run_started"))
    left.rename(left.with_name(ae.TAKEN_PREFIX + left.name))  # rename-ok: a crashed pass
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert _inbox(tmp_path) == [] and rec.counters == []


@pytest.mark.usefixtures("public")
def test_a_file_a_rebuild_stopped_while_it_was_taken_goes_back_whole(
    tmp_path, spec, rec, monkeypatch
):
    from kiro_crew.metrics import provider

    ae.drain_app("experiment-loop", tmp_path, spec)
    _publish(tmp_path, _line("el.run_started"))
    real = ae._parse_lines

    def rebuild_meanwhile(*args, **kwargs):
        with provider._lock:  # the same consent: the epoch stays, the recorder moves
            app_consent.note_detached()
            app_consent.note_built(True, True, True)
        return real(*args, **kwargs)

    monkeypatch.setattr(ae, "_parse_lines", rebuild_meanwhile)
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert len(_inbox(tmp_path)) == 1 and not _inbox(tmp_path)[0].startswith(".")
    assert rec.counters == []
    monkeypatch.setattr(ae, "_parse_lines", real)
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 1


@pytest.mark.usefixtures("public")
def test_one_pass_looks_at_a_bounded_number_of_names(tmp_path, spec, rec, monkeypatch):
    monkeypatch.setattr(ae, "MAX_NAMES_SCANNED", 3)
    ae.drain_app("experiment-loop", tmp_path, spec)
    for _ in range(5):
        _publish(tmp_path, _line("el.run_started"))
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 3
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 2


@pytest.mark.parametrize("after_detach", [False, True], ids=["live", "after-a-detach"])
@pytest.mark.parametrize("what", ["harness", "endpoints"])
def test_a_rebuild_for_a_harness_keeps_the_epoch_and_one_for_endpoints_moves_it(
    monkeypatch, what, after_detach
):
    """The consent worker rebuilds for a moved harness or OTLP endpoint too. A harness is no
    consent change, so what apps queued under the epoch still counts; moved endpoints send
    the points elsewhere, so the epoch goes stale."""
    from types import SimpleNamespace

    from kiro_crew.metrics import provider

    for name in (
        "_recorder",
        "_provider",
        "_initialized",
        "_built_consent",
        "_built_outbound",
        "_built_agent_key",
        "_built_endpoints_key",
        "_consent_checked_at",
        "_check_in_flight",
        "_build_generation",
    ):
        monkeypatch.setattr(provider, name, getattr(provider, name))
    monkeypatch.setattr(provider, "_built_consent", True)
    monkeypatch.setattr(provider, "_built_agent_key", "old")
    monkeypatch.setattr(provider, "_built_endpoints_key", "old")
    cfg = SimpleNamespace(telemetry=SimpleNamespace())
    monkeypatch.setattr(provider, "KiroCrewConfig", SimpleNamespace(load=lambda: cfg))
    monkeypatch.setattr(provider, "_held_consent", lambda full, consent: True)
    monkeypatch.setattr(provider, "_consent_enabled", lambda tel: True)
    monkeypatch.setattr(provider, "_agent_key", lambda c: "new" if what == "harness" else "old")
    monkeypatch.setattr(
        provider, "_endpoints_key", lambda t: "new" if what == "endpoints" else "old"
    )
    monkeypatch.setattr(provider, "_build_recorder", lambda: (_ for _ in ()).throw(RuntimeError))
    monkeypatch.setattr(app_consent, "persist", lambda: None)
    with provider._lock:
        app_consent.note_built(True, True, True)  # the recorder being replaced
    if after_detach:
        monkeypatch.setattr(provider, "_built_consent", None)  # a watcher detach cleared it
    with pytest.raises(RuntimeError):  # the rebuild itself is not this test's business
        provider._consent_worker(provider._build_generation)
    assert app_consent._stale is (what == "endpoints")


@pytest.mark.parametrize(
    ("changed", "stale"),
    [
        ({"telemetry.export_interval_seconds"}, False),
        ({"agent.provider", "telemetry.local_dir"}, False),
        ({"dashboard.theme", "agent.acp_backend"}, False),  # no consent input outside telemetry
        ({"telemetry"}, True),  # the whole section replaced
        ({"telemetry.enabled"}, True),
        ({"telemetry.personal_app_ids"}, True),
        ({"telemetry.otlp_endpoints.0.url"}, True),
        ({"telemetry.max_total_mb", "telemetry.enabled"}, True),
        (None, True),  # a change that names no paths
    ],
)
def test_only_a_config_write_that_can_move_consent_makes_the_epoch_stale(changed, stale):
    from types import SimpleNamespace

    change = (
        SimpleNamespace(new=None)
        if changed is None
        else SimpleNamespace(changed=frozenset(changed))
    )
    app_consent.note_config_write(change)
    assert app_consent._stale is stale


@pytest.mark.usefixtures("public")
def test_an_epoch_that_cannot_be_written_is_warned_about_once(
    tmp_path, spec, rec, monkeypatch, caplog
):
    def full(*args, **kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("kiro_crew.atomic_write.atomic_write", full)
    with caplog.at_level("WARNING", logger=app_consent.logger.name):
        for _ in range(3):
            ae.drain_app("experiment-loop", tmp_path, spec)
    assert (
        sum(
            r.name == app_consent.logger.name
            and "could not be read or written in the data home" in r.getMessage()
            for r in caplog.records
        )
        == 1
    )


@pytest.mark.usefixtures("public")
@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="POSIX links")
def test_an_odd_entry_that_cannot_be_removed_stops_holding_a_slot(tmp_path, spec, rec, monkeypatch):
    monkeypatch.setattr(ae, "MAX_FILES_PER_PASS", 1)
    ae.drain_app("experiment-loop", tmp_path, spec)
    inbox = tmp_path / ae.TELEMETRY_DIR / ae.INBOX
    (inbox / "1-ab.jsonl").symlink_to(tmp_path / "nowhere")
    _publish(tmp_path, _line("el.run_started"), seq=2)
    real = ae._Folder.unlink

    def stuck(self, name):
        if name == "1-ab.jsonl":
            raise PermissionError(errno.EACCES, "held")
        return real(self, name)

    monkeypatch.setattr(ae._Folder, "unlink", stuck)
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 1  # the odd entry is skipped now


@pytest.mark.usefixtures("public")
def test_a_rebuild_mid_file_puts_back_the_rows_not_yet_recorded(tmp_path, spec, rec, monkeypatch):
    """Rows are recorded a few per hold; a recorder replaced under the same consent between
    two holds leaves the rest for the next pass, which counts each once."""
    from kiro_crew.metrics import provider

    monkeypatch.setattr(ae, "ROWS_PER_HOLD", 2)
    ae.drain_app("experiment-loop", tmp_path, spec)
    _publish(tmp_path, *[_line("el.run_started") for _ in range(5)])
    real = app_consent.held
    holds = []

    def rebuild_before_the_second_hold(epoch, generation):
        holds.append(1)
        if len(holds) == 2:  # another thread replaces the recorder between two holds
            with provider._lock:
                app_consent.note_detached()
                app_consent.note_built(True, True, True)  # the same snapshot: the epoch stays
        return real(epoch, generation)

    monkeypatch.setattr(app_consent, "held", rebuild_before_the_second_hold)
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 2
    assert len(_inbox(tmp_path)) == 1  # the three rows not recorded, under the file's own name
    monkeypatch.setattr(app_consent, "held", real)
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 3
    assert len(rec.counters) == 5 and _inbox(tmp_path) == []


@pytest.mark.usefixtures("public")
def test_a_config_write_made_while_no_gateway_ran_starts_a_new_epoch(tmp_path, spec, rec):
    from kiro_crew.config.loader_locations import config_path

    ae.drain_app("experiment-loop", tmp_path, spec)
    old = _told(tmp_path)["epoch"]
    _publish(tmp_path, _line("el.run_started"))
    config = config_path()
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text('{"telemetry": {"enabled": true}}')  # off and on again meanwhile
    old_at = time.time_ns() - int(10 * app_consent.CONFIG_SETTLED_SECS * 1e9)
    os.utime(config, ns=(old_at, old_at))  # long settled: only the time differs
    app_consent.reset_for_testing()  # a new process
    with _live(rec, True):
        assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert _told(tmp_path)["epoch"] != old
    assert rec.counters == []


@pytest.mark.usefixtures("public")
def test_rows_that_cannot_be_put_back_are_counted_as_dropped(
    tmp_path, spec, rec, monkeypatch, caplog
):
    from kiro_crew.metrics import provider

    ae.drain_app("experiment-loop", tmp_path, spec)
    _publish(tmp_path, *[_line("el.run_started") for _ in range(3)])
    real_parse, real_rename = ae._parse_lines, ae._Folder.rename

    def rebuild_meanwhile(*args, **kwargs):
        with provider._lock:  # a rebuild under the same consent: the rows could still count
            app_consent.note_detached()
            app_consent.note_built(True, True, True)
        return real_parse(*args, **kwargs)

    def no_way_back(self, src, dst):
        if src.startswith(ae.TAKEN_PREFIX):
            raise OSError(errno.EIO, "Input/output error")
        return real_rename(self, src, dst)

    monkeypatch.setattr(ae, "_parse_lines", rebuild_meanwhile)
    monkeypatch.setattr(ae._Folder, "rename", no_way_back)
    with caplog.at_level("WARNING", logger=ae.logger.name):
        assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert any("rows_not_put_back=3" in r.getMessage() for r in caplog.records)  # every row


@pytest.mark.usefixtures("public")
def test_rows_a_moved_epoch_stopped_go_as_old_epoch_not_back(
    tmp_path, spec, rec, monkeypatch, caplog
):
    ae.drain_app("experiment-loop", tmp_path, spec)
    _publish(tmp_path, *[_line("el.run_started") for _ in range(3)])
    real_parse = ae._parse_lines

    def move_meanwhile(*args, **kwargs):
        app_consent.note_config_write()  # consent may have moved: the epoch never counts again
        return real_parse(*args, **kwargs)

    monkeypatch.setattr(ae, "_parse_lines", move_meanwhile)
    with caplog.at_level("WARNING", logger=ae.logger.name):
        assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert _inbox(tmp_path) == []  # not rewritten for the next pass to delete
    assert any("old_epoch=3" in r.getMessage() for r in caplog.records)
    assert rec.counters == []


@pytest.mark.usefixtures("public")
def test_an_off_reaches_the_apps_even_when_no_epoch_can_be_written(
    tmp_path, spec, rec, monkeypatch
):
    ae.drain_app("experiment-loop", tmp_path, spec)
    _publish(tmp_path, _line("el.run_started"))

    import kiro_crew.atomic_write as aw

    real = aw.atomic_write

    def full(path, *args, **kwargs):
        # Only the epoch file fails: on Windows the consent file goes through atomic_write too.
        if Path(path).name == app_consent.EPOCH_FILE:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(aw, "atomic_write", full)
    off = _Rec(enabled=False)
    with _off(off):
        assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert _told(tmp_path) == {"v": 2, "recording": False}
    assert _inbox(tmp_path) == []


@pytest.mark.usefixtures("public")
def test_an_unreadable_epoch_file_is_warned_about_once(tmp_path, spec, rec, caplog):
    from kiro_crew.config.paths import data_home

    (data_home() / app_consent.EPOCH_FILE).mkdir(parents=True)  # a folder at the name
    with caplog.at_level("WARNING", logger=app_consent.logger.name):
        for _ in range(3):
            assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert (
        sum(
            r.name == app_consent.logger.name and "could not be read or written" in r.getMessage()
            for r in caplog.records
        )
        == 1
    )


def test_a_stale_mark_that_cannot_be_written_is_warned_about(monkeypatch, caplog):
    def full(*args, **kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("kiro_crew.atomic_write.atomic_write", full)
    monkeypatch.setattr(app_consent, "_owner", True)  # the gateway, which drains
    app_consent.note_config_write()
    with caplog.at_level("WARNING", logger=app_consent.logger.name):
        app_consent.persist()
    assert any("could not be written" in r.getMessage() for r in caplog.records)


def test_a_stale_mark_over_an_unreadable_epoch_file_is_warned_about(monkeypatch, caplog):
    def unreadable(self):
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(app_consent, "_owner", True)
    monkeypatch.setattr(type(app_consent._path()), "read_bytes", unreadable)
    app_consent.note_config_write()
    with caplog.at_level("WARNING", logger=app_consent.logger.name):
        app_consent.persist()
    assert any("could not be read or written" in r.getMessage() for r in caplog.records)


def test_a_process_that_does_not_drain_never_writes_the_epoch_file():
    app_consent.note_config_write()  # the MCP daemon's consent worker saw a change
    app_consent.persist()
    assert not app_consent._path().exists()


def test_a_data_folder_linked_outside_the_app_is_left_alone(tmp_path, spec, rec):
    outside = tmp_path / "outside"
    _publish(outside, _line("el.run_started"), epoch="0" * 16)
    root = tmp_path / "app"
    root.mkdir()
    make_dir_link(root / "data", outside)  # a junction on Windows
    assert ae.drain_app("experiment-loop", root / "data", spec, app_root=root) == 0
    assert len(_inbox(outside)) == 1
    assert not (outside / ae.TELEMETRY_DIR / ae.CONSENT).exists()


@pytest.mark.usefixtures("public")
@pytest.mark.parametrize("at", [ae.TELEMETRY_DIR, f"{ae.TELEMETRY_DIR}/{ae.INBOX}"])
def test_a_link_at_the_telemetry_folder_or_inbox_is_left_alone(tmp_path, spec, rec, at):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "1-ab.jsonl").write_text("keep me")
    data = tmp_path / "app" / "data"
    (data / at).parent.mkdir(parents=True, exist_ok=True)
    make_dir_link(data / at, outside)  # a junction on Windows
    root = tmp_path / "app"
    assert ae.drain_app("experiment-loop", data, spec, app_root=root) == 0
    assert sorted(p.name for p in outside.iterdir()) == ["1-ab.jsonl"]
    ae.stop_app(data, root)
    assert sorted(p.name for p in outside.iterdir()) == ["1-ab.jsonl"]


@pytest.mark.usefixtures("public")
@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="POSIX links")
def test_an_inbox_swapped_for_a_link_mid_pass_leads_no_read_or_delete_outside(
    tmp_path, spec, rec, monkeypatch
):
    """Every op of a pass goes through the descriptor checked at its start."""
    root = tmp_path / "app"
    data = root / "data"
    data.mkdir(parents=True)
    ae.drain_app("experiment-loop", data, spec, app_root=root)
    _publish(data, _line("el.run_started"), seq=1)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "1-ab12.jsonl").write_text("keep me")
    inbox = data / ae.TELEMETRY_DIR / ae.INBOX
    moved = data / ae.TELEMETRY_DIR / "moved"
    real = ae._published

    def swap_then_list(folder, run):
        names = real(folder, run)
        inbox.rename(moved)  # rename-ok: the swap under test; no handle is held on it
        inbox.symlink_to(outside)
        return names

    monkeypatch.setattr(ae, "_published", swap_then_list)
    assert ae.drain_app("experiment-loop", data, spec, app_root=root) == 1
    assert (outside / "1-ab12.jsonl").read_text() == "keep me"
    assert list(moved.iterdir()) == []  # the file it read was the one in the checked folder


@pytest.mark.usefixtures("public")
@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="POSIX links")
@pytest.mark.parametrize("swapped", ["telemetry", "data"])
def test_a_folder_swapped_for_a_link_mid_pass_gets_every_write_in_the_checked_folder(
    tmp_path, spec, rec, monkeypatch, swapped
):
    """The consent write, the take, the put-back write and the deletes all go through the
    descriptors opened at the pass's start, whichever folder above the inbox is swapped."""
    from kiro_crew.metrics import provider

    monkeypatch.setattr(ae, "ROWS_PER_HOLD", 1)
    root = tmp_path / "app"
    data = root / "data"
    data.mkdir(parents=True)
    ae.drain_app("experiment-loop", data, spec, app_root=root)
    _publish(data, _line("el.run_started"), _line("el.run_started"), seq=1)
    target = data / ae.TELEMETRY_DIR if swapped == "telemetry" else data
    moved = target.with_name(target.name + "-moved")
    decoy = tmp_path / "decoy"
    (decoy / ae.INBOX).mkdir(parents=True)  # what a link would offer: both shapes at once
    (decoy / ae.TELEMETRY_DIR / ae.INBOX).mkdir(parents=True)
    before = sorted(str(p.relative_to(decoy)) for p in decoy.rglob("*"))
    real_state, real_held = ae._recording_state, app_consent.held
    holds = []

    def swap_then_state():
        target.rename(moved)  # rename-ok: the swap under test; the pass holds its descriptors
        target.symlink_to(decoy)
        return real_state()

    def rebuild_before_the_second_hold(epoch, generation):
        holds.append(1)
        if len(holds) == 2:  # the second row goes back through inbox.write_text
            with provider._lock:
                app_consent.note_detached()
                app_consent.note_built(True, True, True)
        return real_held(epoch, generation)

    monkeypatch.setattr(ae, "_recording_state", swap_then_state)
    monkeypatch.setattr(app_consent, "held", rebuild_before_the_second_hold)
    assert ae.drain_app("experiment-loop", data, spec, app_root=root) == 1
    assert sorted(str(p.relative_to(decoy)) for p in decoy.rglob("*")) == before  # untouched
    tdir = moved / ae.TELEMETRY_DIR if swapped == "data" else moved
    assert json.loads((tdir / ae.CONSENT).read_text())["recording"] is True
    assert [p.name for p in (tdir / ae.INBOX).iterdir()] == ["1-ab12.jsonl"]  # put back
    assert len((tdir / ae.INBOX / "1-ab12.jsonl").read_text().splitlines()) == 1


@pytest.mark.usefixtures("public")
def test_one_pass_reads_a_bounded_number_of_files(tmp_path, spec, rec, monkeypatch):
    monkeypatch.setattr(ae, "MAX_FILES_PER_PASS", 2)
    ae.drain_app("experiment-loop", tmp_path, spec)
    for _ in range(3):
        _publish(tmp_path, _line("el.run_started"))
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 2
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 1


@pytest.mark.usefixtures("public")
def test_one_pass_reads_a_bounded_number_of_lines(tmp_path, spec, rec, monkeypatch):
    monkeypatch.setattr(ae, "MAX_LINES_PER_PASS", 3)
    ae.drain_app("experiment-loop", tmp_path, spec)
    _publish(tmp_path, "junk\n", "junk\n", _line("el.run_started"), _line("el.run_started"))
    _publish(tmp_path, _line("el.run_started"))  # waits: the pass's lines are used up
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 1  # rejected lines count too
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 1


@pytest.mark.usefixtures("public")
def test_one_pass_records_a_bounded_number_of_shapes(tmp_path, spec, rec, monkeypatch):
    monkeypatch.setattr(ae, "MAX_SERIES_PER_APP", 1)
    ae.drain_app("experiment-loop", tmp_path, spec)
    _publish(
        tmp_path,
        _line("el.run_started", {"kind": "search"}),
        _line("el.run_started", {"kind": "search"}),
        _line("el.run_started", {"kind": "simulated"}),
    )
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 2


@pytest.mark.usefixtures("public")
def test_the_shape_cap_holds_across_passes(tmp_path, spec, rec, monkeypatch):
    monkeypatch.setattr(ae, "_SHAPES", {})
    monkeypatch.setattr(ae, "MAX_SERIES_PER_APP", 1)
    ae.drain_app("experiment-loop", tmp_path, spec)
    _publish(tmp_path, _line("el.run_started", {"kind": "search"}))
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 1
    _publish(tmp_path, _line("el.run_started", {"kind": "simulated"}))  # a new shape, later
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    _publish(tmp_path, _line("el.run_started", {"kind": "search"}))  # a known one still counts
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 1
    key = next(iter(ae._SHAPES))
    ae._prune(set(), {key})  # disabled: its shapes stay, so a re-enable keeps the cap
    assert set(ae._SHAPES) == {key}
    ae._prune(set(), set())  # uninstalled: what was kept for it goes
    assert ae._SHAPES == {}


@pytest.mark.usefixtures("public")
def test_an_inbox_past_its_queue_cap_loses_its_newest_files(
    tmp_path, spec, rec, monkeypatch, caplog
):
    monkeypatch.setattr(ae, "MAX_QUEUED_FILES", 3)
    monkeypatch.setattr(ae, "MAX_FILES_PER_PASS", 2)
    ae.drain_app("experiment-loop", tmp_path, spec)
    for seq in range(1, 6):
        _publish(tmp_path, _line("el.run_started"), seq=seq)
    with caplog.at_level("WARNING", logger=ae.logger.name):
        assert ae.drain_app("experiment-loop", tmp_path, spec) == 2  # files 1 and 2
    assert _inbox(tmp_path) == ["3-ab12.jsonl"]  # 4 and 5 were past the cap
    assert any("inbox_full=2" in r.getMessage() for r in caplog.records)


@pytest.mark.usefixtures("public")
def test_the_queue_cap_holds_while_no_recorder_is_live(tmp_path, spec, rec, monkeypatch):
    monkeypatch.setattr(ae, "MAX_QUEUED_FILES", 2)
    ae.drain_app("experiment-loop", tmp_path, spec)
    for seq in range(1, 5):
        _publish(tmp_path, _line("el.run_started"), seq=seq)
    app_consent.note_detached()  # a rebuild under way: nothing is counted
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert _inbox(tmp_path) == ["1-ab12.jsonl", "2-ab12.jsonl"]


@pytest.mark.usefixtures("public")
@pytest.mark.parametrize(
    "newest_first, left",
    [
        # Listed oldest first: the window keeps 1 and 2; 5 to 8 are newer, 9 and 10 unlisted.
        (False, [1, 2, 9, 10]),
        # Listed newest first: the window keeps 7 and 8; 3 to 6 are older, so they wait.
        (True, [1, 2, 3, 4, 5, 6, 7, 8]),
    ],
)
def test_the_queue_cap_reaches_files_listed_past_the_scan_window(
    tmp_path, spec, rec, monkeypatch, newest_first, left
):
    monkeypatch.setattr(ae, "MAX_QUEUED_FILES", 2)
    monkeypatch.setattr(ae, "MAX_NAMES_SCANNED", 4)
    listing = ae._Folder.iter_names

    def ordered(self):
        names = list(listing(self))
        names.sort(key=lambda n: int(n[0].split("-")[0]) if n[0][0].isdigit() else 0)
        return iter(names[::-1] if newest_first else names)

    monkeypatch.setattr(ae._Folder, "iter_names", ordered)
    ae.drain_app("experiment-loop", tmp_path, spec)
    for seq in range(1, 11):
        _publish(tmp_path, _line("el.run_started"), seq=seq)
    app_consent.note_detached()  # nothing counted: only the cap moves files
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert sorted(int(n.split("-")[0]) for n in _inbox(tmp_path)) == left


def test_a_failed_personal_id_read_keeps_the_apps_files(tmp_path, spec, rec, monkeypatch, caplog):
    """A restart with lines queued for a personal app, then a personal scan that fails:
    the app's identity is unknown, not private, so its files wait for a scan that reads."""
    from kiro_crew.metrics import personal_app_ids

    named = {"experiment-loop": "personal.0123456789abcdef"}
    monkeypatch.setattr("kiro_crew.apps.store_origin.public_app_ids", lambda: {})
    monkeypatch.setattr(fu, "_personal_ids_wanted", True)
    monkeypatch.setattr(fu, "_personal_app_ids_filled", True)
    monkeypatch.setattr(fu, "_personal_app_ids", dict(named))
    ae.drain_app("experiment-loop", tmp_path, spec)
    told = _told(tmp_path)
    _publish(tmp_path, _line("el.run_started"))
    monkeypatch.setattr(fu, "_personal_app_ids_filled", False)  # a restart: nothing read yet
    monkeypatch.setattr(fu, "_personal_app_ids", {})

    def unreadable(_public):
        raise OSError("apps folder not listed")

    monkeypatch.setattr(personal_app_ids, "personal_installs", unreadable)
    with caplog.at_level("WARNING", logger=fu.logger.name):
        fu.refresh_public_app_ids()
        fu.refresh_public_app_ids()  # the same streak: one warning
    assert fu.personal_app_ids_known() is False
    held = [
        r
        for r in caplog.records
        if r.name == fu.logger.name and "install records could not be read" in r.getMessage()
    ]
    assert len(held) == 1
    monkeypatch.setattr(fu, "_personal_ids_wanted", False)  # turned off, then on: a new streak
    fu.refresh_public_app_ids()
    monkeypatch.setattr(fu, "_personal_ids_wanted", True)
    with caplog.at_level("WARNING", logger=fu.logger.name):
        fu.refresh_public_app_ids()
    held = [
        r
        for r in caplog.records
        if r.name == fu.logger.name and "install records could not be read" in r.getMessage()
    ]
    assert len(held) == 2
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert len(_inbox(tmp_path)) == 1 and _told(tmp_path) == told
    monkeypatch.setattr(personal_app_ids, "personal_installs", lambda _public: {"x": "t"})
    monkeypatch.setattr(personal_app_ids, "ids_for", lambda _installs: dict(named))
    fu.refresh_public_app_ids()  # the scan reads again
    assert fu.personal_app_ids_known() is True
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 1


def _scan(monkeypatch, ids: dict) -> None:
    """The install records name *ids* now (app -> version), as ``refresh_public_app_ids`` reads."""
    monkeypatch.setattr("kiro_crew.apps.store_origin.public_app_ids", lambda: dict(ids))
    fu.refresh_public_app_ids()


def test_an_uninstall_drops_only_that_apps_queued_rows(tmp_path, spec, rec, monkeypatch):
    """Two apps queue rows; one is uninstalled before the next pass: the other's still count."""
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    _scan(monkeypatch, {"app-a": "1.0.0", "app-b": "1.0.0"})
    ae.drain_app("app-a", a, spec)
    ae.drain_app("app-b", b, spec)
    _publish(a, _line("el.run_started"))
    _publish(b, _line("el.run_started"))
    _scan(monkeypatch, {"app-a": "1.0.0"})  # app-b uninstalled (its data kept)
    assert ae.drain_app("app-a", a, spec) == 1
    assert ae.drain_app("app-b", b, spec) == 0
    assert _inbox(a) == [] and _inbox(b) == []


def test_a_name_moved_and_back_voids_only_that_apps_lines(tmp_path, spec, rec, monkeypatch):
    """Lines a careless app wrote under its old token, while it was private, never count once
    it is public again; another app's lines are untouched."""
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    _scan(monkeypatch, {"app-a": "1.0.0", "app-b": "1.0.0"})
    ae.drain_app("app-a", a, spec)
    ae.drain_app("app-b", b, spec)
    old_token = _told(a)["epoch"]
    _publish(b, _line("el.run_started"))
    _scan(monkeypatch, {"app-b": "1.0.0"})  # app-a to dev mode: private
    _scan(monkeypatch, {"app-a": "1.0.0", "app-b": "1.0.0"})  # and back
    _publish(a, _line("el.run_started"), epoch=old_token)  # written while private
    assert ae.drain_app("app-a", a, spec) == 0
    assert _told(a)["epoch"] != old_token
    assert ae.drain_app("app-b", b, spec) == 1


def test_an_apps_name_moves_are_kept_across_a_restart(tmp_path, spec, rec, monkeypatch):
    _scan(monkeypatch, {"app-a": "1.0.0"})
    app_consent.refresh()
    _scan(monkeypatch, {})
    _scan(monkeypatch, {"app-a": "1.0.0"})
    assert app_consent.name_moves("app-a") == 2
    app_consent.persist(owner=True)
    app_consent.reset_for_testing()  # a restart: the epoch file stays
    assert app_consent._load() and app_consent.name_moves("app-a") == 2


def test_a_move_the_epoch_file_does_not_hold_yet_tells_no_token(tmp_path, spec, rec, monkeypatch):
    """While the epoch file cannot be written, an app whose name moves is told no token from
    the count in memory and its rows wait; a restart then reads the file as it was, and the
    row the app wrote under the token it was told counts once."""
    import kiro_crew.atomic_write as aw

    real = aw.atomic_write

    def full(path, *args, **kwargs):
        if Path(path).name == app_consent.EPOCH_FILE:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(path, *args, **kwargs)

    _scan(monkeypatch, {"app-a": "1.0.0"})
    ae.drain_app("app-a", tmp_path, spec)
    told = _told(tmp_path)
    monkeypatch.setattr(aw, "atomic_write", full)
    _scan(monkeypatch, {})  # dev mode: private
    _scan(monkeypatch, {"app-a": "1.0.0"})  # and back: two moves, neither written
    assert app_consent.name_moves("app-a") == 2 and app_consent.written_moves("app-a") is None
    _publish(tmp_path, _line("el.run_started"))
    assert ae.drain_app("app-a", tmp_path, spec) == 0
    assert _told(tmp_path) == told and len(_inbox(tmp_path)) == 1
    app_consent.reset_for_testing()  # a restart: the file still says no move
    monkeypatch.setattr(aw, "atomic_write", real)
    app_consent.persist(owner=True)
    with _live(rec, True):
        _scan(monkeypatch, {"app-a": "1.0.0"})
        assert ae.drain_app("app-a", tmp_path, spec) == 1
    assert _told(tmp_path) == told and _inbox(tmp_path) == []


def test_a_drain_waits_for_an_app_whose_record_did_not_read(tmp_path, spec, rec, monkeypatch):
    monkeypatch.setattr(fu, "_public_app_ids", {"experiment-loop": "0.47.0"})
    ae.drain_app("experiment-loop", tmp_path, spec)
    told = _told(tmp_path)
    _publish(tmp_path, _line("el.run_started"))
    monkeypatch.setattr(fu, "_public_app_ids", {})
    monkeypatch.setattr(fu, "_unread_app_ids", frozenset({"experiment-loop"}))
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert len(_inbox(tmp_path)) == 1 and _told(tmp_path) == told
    monkeypatch.setattr(fu, "_public_app_ids", {"experiment-loop": "0.47.0"})
    monkeypatch.setattr(fu, "_unread_app_ids", frozenset())
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 1


def test_an_unread_app_waits_whatever_name_it_had(tmp_path, spec, rec, monkeypatch):
    """A personal id kept from an earlier read is no name for an app whose record did not
    read this scan: it may be public now. Its rows wait, and nothing goes as ``personal.``."""
    monkeypatch.setattr(fu, "_personal_ids_wanted", True)
    monkeypatch.setattr(fu, "_personal_app_ids_filled", True)
    monkeypatch.setattr(fu, "_personal_app_ids", {"weather-app": "personal.0123456789abcdef"})
    ae.drain_app("weather-app", tmp_path, spec)
    told = _told(tmp_path)
    _publish(tmp_path, _line("el.run_started"))
    monkeypatch.setattr(fu, "_unread_app_ids", frozenset({"weather-app"}))
    assert ae.drain_app("weather-app", tmp_path, spec) == 0
    assert len(_inbox(tmp_path)) == 1 and _told(tmp_path) == told and rec.counters == []


@pytest.mark.usefixtures("public")
def test_rows_put_back_keep_the_bytes_they_were_written_with(tmp_path, spec, rec, monkeypatch):
    """A row whose line fits the cap as written must still fit once put back: re-encoding
    escapes each non-ASCII character to six bytes."""
    from kiro_crew.metrics import provider

    monkeypatch.setattr(ae, "ROWS_PER_HOLD", 1)
    ae.drain_app("experiment-loop", tmp_path, spec)
    epoch = _told(tmp_path)["epoch"]
    wide = {"epoch": epoch, **_line("el.run_started", {"kind": "search", "pad": "\u00e9" * 1500})}
    line = json.dumps(wide, ensure_ascii=False)
    assert len(line.encode()) < ae.MAX_LINE_BYTES < len(json.dumps(wide).encode())
    _publish(tmp_path, _line("el.run_started"), line + "\n")
    real = app_consent.held
    holds = []

    def rebuild_before_the_second_hold(epoch, generation):
        holds.append(1)
        if len(holds) == 2:
            with provider._lock:
                app_consent.note_detached()
                app_consent.note_built(True, True, True)  # the same snapshot: the epoch stays
        return real(epoch, generation)

    monkeypatch.setattr(app_consent, "held", rebuild_before_the_second_hold)
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 1
    (back,) = _inbox(tmp_path)
    assert (tmp_path / ae.TELEMETRY_DIR / ae.INBOX / back).read_bytes() == line.encode() + b"\n"
    monkeypatch.setattr(app_consent, "held", real)
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 1  # the wide row, counted


@pytest.mark.usefixtures("public")
def test_a_partial_put_back_still_reports_what_its_read_cut(
    tmp_path, spec, rec, monkeypatch, caplog
):
    from kiro_crew.metrics import provider

    monkeypatch.setattr(ae, "ROWS_PER_HOLD", 1)
    ae.drain_app("experiment-loop", tmp_path, spec)
    too_long = json.dumps({"pad": "x" * ae.MAX_LINE_BYTES})
    _publish(tmp_path, _line("el.run_started"), too_long + "\n", _line("el.run_started"))
    real = app_consent.held
    holds = []

    def rebuild_before_the_second_hold(epoch, generation):
        holds.append(1)
        if len(holds) == 2:
            with provider._lock:
                app_consent.note_detached()
                app_consent.note_built(True, True, True)  # the same snapshot: the epoch stays
        return real(epoch, generation)

    monkeypatch.setattr(app_consent, "held", rebuild_before_the_second_hold)
    with caplog.at_level("WARNING", logger=ae.logger.name):
        assert ae.drain_app("experiment-loop", tmp_path, spec) == 1
    assert any("long_lines=1" in r.getMessage() for r in caplog.records)
    assert len(_inbox(tmp_path)) == 1  # the second row, put back alone


@pytest.mark.usefixtures("public")
def test_one_pass_adds_a_bounded_amount(tmp_path, spec, rec, monkeypatch):
    monkeypatch.setattr(ae, "MAX_AMOUNT_PER_PASS", 5.0)
    ae.drain_app("experiment-loop", tmp_path, spec)
    _publish(tmp_path, *[_line("el.run_credits", amount=2.0) for _ in range(3)])
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 2


@pytest.mark.usefixtures("public")
@pytest.mark.parametrize("deep", [False, True], ids=["huge-int-amount", "nested-past-the-decoder"])
def test_one_odd_row_costs_only_itself(tmp_path, spec, rec, monkeypatch, deep):
    ae.drain_app("experiment-loop", tmp_path, spec)
    epoch = _told(tmp_path)["epoch"]
    odd = '{"v": 2, "epoch": "%s", "event": "el.run_credits", "amount": %s}' % (epoch, "9" * 400)
    if deep:
        # Whether a 4 KiB line can reach the decoder's depth limit depends on the build, so
        # the module's own json binding raises the RecursionError a deep one would.
        real = json.loads

        def loads(text, *args, **kwargs):
            if b"[[[[" in text:
                raise RecursionError("maximum recursion depth exceeded")
            return real(text, *args, **kwargs)

        monkeypatch.setattr(ae, "json", type("J", (), {"loads": loads, "dumps": json.dumps}))
        odd = '{"v": 2, "epoch": "%s", "event": "el.run_started", "attrs": %s}' % (
            epoch,
            "[" * 1000 + "]" * 1000,
        )
    _publish(tmp_path, _line("el.run_started"), odd + "\n", _line("el.run_credits", amount=2.0))
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 2
    assert [c["name"] for c in rec.counters] == [ae.APP_EVENT, ae.APP_AMOUNT]


@pytest.mark.usefixtures("public")
def test_a_row_that_is_not_a_reading_is_not_reported_as_over_the_series_cap(
    tmp_path, spec, rec, monkeypatch, caplog
):
    monkeypatch.setattr(ae, "MAX_SERIES_PER_APP", 1)
    ae.drain_app("experiment-loop", tmp_path, spec)
    _publish(
        tmp_path,
        _line("el.run_started", {"kind": "search"}),
        _line("el.run_credits", {"kind": "simulated"}, amount="lots"),
    )
    with caplog.at_level("WARNING", logger=ae.logger.name):
        assert ae.drain_app("experiment-loop", tmp_path, spec) == 1
    assert not any("series_over_cap" in r.getMessage() for r in caplog.records)


@pytest.mark.usefixtures("public")
def test_what_the_caps_drop_is_counted_and_reported_once_per_pass(
    tmp_path, spec, rec, monkeypatch, caplog
):
    monkeypatch.setattr(ae, "MAX_AMOUNT_PER_PASS", 5.0)
    monkeypatch.setattr(ae, "MAX_SERIES_PER_APP", 1)
    ae.drain_app("experiment-loop", tmp_path, spec)
    old = _told(tmp_path)["epoch"]
    first = json.dumps({"epoch": old, **_line("el.run_credits", amount=4.0)}) + "\n"
    monkeypatch.setattr(ae, "MAX_FILE_BYTES", 3 * len(first))
    _publish(
        tmp_path,
        first,
        json.dumps({"epoch": old, **_line("el.run_credits", amount=4.0)}) + "\n",
        json.dumps({"epoch": old, **_line("el.run_started", {"kind": "search"})}) + "\n",
        "x" * (ae.MAX_LINE_BYTES + 1) + "\n",
        json.dumps({"epoch": "f" * 16, **_line("el.run_started")}) + "\n",
    )
    with caplog.at_level("WARNING", logger=ae.logger.name):
        assert ae.drain_app("experiment-loop", tmp_path, spec) == 1
    (report,) = [r.getMessage() for r in caplog.records if "caps dropped" in r.getMessage()]
    assert "amounts_over_cap=1" in report
    assert "series_over_cap=1" in report
    assert "bytes_over_cap=" in report


@pytest.mark.usefixtures("public")
def test_the_drain_makes_the_folders_so_the_consent_reaches_the_app(tmp_path, spec, rec):
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert (tmp_path / ae.TELEMETRY_DIR / ae.INBOX).is_dir()
    assert _told(tmp_path)["recording"] is True


def test_an_app_that_is_not_drained_is_told_nothing_is_recorded(tmp_path, spec, rec):
    tdir = tmp_path / ae.TELEMETRY_DIR
    tdir.mkdir()
    (tdir / ae.CONSENT).write_text(json.dumps({"v": 2, "recording": True, "epoch": "0" * 16}))
    ae.stop_app(tmp_path)
    assert _told(tmp_path) == {"v": 2, "recording": False}
    ae.stop_app(tmp_path / "missing")
    assert not (tmp_path / "missing").exists()


@pytest.mark.usefixtures("public")
def test_a_finished_build_that_cannot_record_keeps_the_inbox(tmp_path, spec, monkeypatch):
    """No SDK, or a failed build: consent on, no build running, a no-op recorder. Not a
    withdrawal: nothing is read, told or deleted."""
    monkeypatch.setattr("kiro_crew.metrics.provider._check_in_flight", False)
    standin = _Rec(enabled=False)
    with _live(standin, True):
        ae.drain_app("experiment-loop", tmp_path, spec)
        assert app_consent.current() is not None  # an epoch a recording build would count
        _publish(tmp_path, _line("el.run_started"), epoch=app_consent._epoch)
        monkeypatch.setattr(ae, "_read", lambda *a: pytest.fail("read while it cannot record"))
        assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert len(_inbox(tmp_path)) == 1
    assert not (tmp_path / ae.TELEMETRY_DIR / ae.CONSENT).exists()


def test_a_private_apps_published_lines_are_drained_and_dropped(tmp_path, spec, rec, monkeypatch):
    monkeypatch.setattr(fu, "_public_app_ids", {})
    ae.drain_app("experiment-loop", tmp_path, spec)
    _publish(tmp_path, _line("el.run_started"), _line("el.run_credits", amount=2))
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert rec.counters == []
    assert _inbox(tmp_path) == []
    assert _told(tmp_path) == {"v": 2, "recording": False}  # it queues nothing while private


def test_a_personal_apps_lines_wait_until_its_id_is_read(tmp_path, spec, rec, monkeypatch):
    named = {"experiment-loop": "personal.0123456789abcdef"}
    monkeypatch.setattr(fu, "_public_app_ids", {})
    monkeypatch.setattr(fu, "_personal_ids_wanted", True)
    monkeypatch.setattr(fu, "_personal_app_ids_filled", True)
    monkeypatch.setattr(fu, "_personal_app_ids", dict(named))
    ae.drain_app("experiment-loop", tmp_path, spec)
    told = _told(tmp_path)
    _publish(tmp_path, _line("el.run_started"), epoch=told["epoch"])
    # Personal ids just turned on (this pass built the recorder): the id is not read yet.
    monkeypatch.setattr(fu, "_personal_app_ids_filled", False)
    monkeypatch.setattr(fu, "_personal_app_ids", {})
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert len(_inbox(tmp_path)) == 1 and _told(tmp_path) == told
    monkeypatch.setattr(fu, "_personal_app_ids_filled", True)
    monkeypatch.setattr(fu, "_personal_app_ids", dict(named))
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 1
    assert _inbox(tmp_path) == []


@pytest.mark.usefixtures("public")
def test_consent_unknown_changes_nothing(tmp_path, spec):
    unknown = _Rec(enabled=False)
    with _live(unknown, None):
        assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert not (tmp_path / ae.TELEMETRY_DIR / ae.CONSENT).exists()


@pytest.mark.usefixtures("public")
def test_drain_once_reads_only_enabled_apps_and_forgets_apps_that_left(tmp_path, rec, monkeypatch):
    apps = [
        {"name": "experiment-loop", "enabled": True, "manifest": {"telemetry": BLOCK}},
        {"name": "off-app", "enabled": False, "manifest": {"telemetry": BLOCK}},
        {"name": "bad-app", "enabled": True, "manifest": {"telemetry": {"events": {}}}},
        {"name": "plain-app", "enabled": True, "manifest": {}},
    ]
    monkeypatch.setattr("kiro_crew.apps.manager.list_apps", lambda **_: apps)
    monkeypatch.setattr("kiro_crew.apps.manager.app_dir", lambda name: tmp_path / name)
    monkeypatch.setattr(
        "kiro_crew.apps.manager._read_installed",
        lambda name, **_: SimpleNamespace(name=name, version="1.0.0", enabled=name != "off-app"),
    )
    monkeypatch.setattr(  # each folder's own app.json says what its listing says
        "kiro_crew.apps.manager.get_app_manifest",
        lambda name: SimpleNamespace(extra=next(a["manifest"] for a in apps if a["name"] == name)),
    )
    monkeypatch.setattr(fu, "_public_app_ids", {a["name"]: "1.0.0" for a in apps})
    refreshed = []
    monkeypatch.setattr(fu, "refresh_public_app_ids", lambda: refreshed.append(1) or {})
    for app in apps:
        (tmp_path / app["name"] / "data").mkdir(parents=True)
    ae.drain_once()
    epoch = _told(tmp_path / "experiment-loop" / "data")["epoch"]
    for app in apps:
        _publish(tmp_path / app["name"] / "data", _line("el.run_started"), epoch=epoch)
    assert ae.drain_once() == 1
    assert {c["attrs"]["app"] for c in rec.counters} == {"experiment-loop"}
    assert refreshed, "the app labels are read before the drain counts"
    assert _told(tmp_path / "off-app" / "data")["recording"] is False
    assert len(_inbox(tmp_path / "off-app" / "data")) == 1
    assert not (tmp_path / "plain-app" / "data" / ae.TELEMETRY_DIR / ae.CONSENT).exists()
    # An app's retry state goes once it is not drained (uninstalled).
    key = ae.inbox_key(tmp_path / "experiment-loop" / "data")
    ae._ATTEMPTS[key] = {"1-ab.jsonl": 1}
    ae._GAVE_UP[key] = {"2-ab.jsonl"}
    apps.pop(0)
    ae.drain_once()
    assert key not in ae._ATTEMPTS and key not in ae._GAVE_UP


def test_the_spec_cache_keeps_only_fixed_size_keys(monkeypatch):
    monkeypatch.setattr(ae, "_SPECS", {})
    huge = {"events": {f"e{i}": {} for i in range(5000)}}
    assert ae._spec_of(huge) is None
    assert ae._spec_of(BLOCK) is not None
    assert {len(k) for k in ae._SPECS} == {64}


def test_the_provider_marks_each_install_and_detach_for_the_epoch(monkeypatch):
    from kiro_crew.metrics import provider
    from kiro_crew.metrics.recorder import MetricsRecorder
    from kiro_crew.metrics.recorder_build import _Build

    for name in (
        "_recorder",
        "_provider",
        "_initialized",
        "_built_consent",
        "_built_outbound",
        "_built_agent_key",
        "_built_endpoints_key",
        "_consent_checked_at",
        "_ever_built",
        "_build_generation",
    ):
        monkeypatch.setattr(provider, name, getattr(provider, name))
    monkeypatch.setattr(fu, "set_personal_ids_wanted", lambda wanted: None)
    with provider._lock:
        provider._install_locked(_Build(MetricsRecorder(None), None, True, None, None, True, False))
    assert app_consent._live == (True, f"{app_consent.EXPORT_OPTED_IN}:", False)
    with provider._lock:  # the built-in destination alone, with no explicit opt-in
        provider._install_locked(
            _Build(MetricsRecorder(None), None, True, None, None, False, exports="kiro")
        )
    assert app_consent._live == (True, f"{app_consent.EXPORT_BUILTIN}:kiro", False)
    with provider._lock:
        provider._take_provider_locked()
    assert app_consent._live is None


def test_a_withdrawal_the_consent_worker_applies_marks_and_writes_the_epoch_stale(monkeypatch):
    from types import SimpleNamespace

    from kiro_crew.metrics import provider

    for name in (
        "_recorder",
        "_provider",
        "_initialized",
        "_built_consent",
        "_built_outbound",
        "_built_agent_key",
        "_built_endpoints_key",
        "_consent_checked_at",
        "_check_in_flight",
        "_build_generation",
    ):
        monkeypatch.setattr(provider, name, getattr(provider, name))
    monkeypatch.setattr(provider, "_built_consent", True)
    cfg = SimpleNamespace(telemetry=SimpleNamespace())
    monkeypatch.setattr(provider, "KiroCrewConfig", SimpleNamespace(load=lambda: cfg))
    monkeypatch.setattr(provider, "_held_consent", lambda full, consent: False)
    monkeypatch.setattr(provider, "_consent_enabled", lambda tel: False)
    monkeypatch.setattr(provider, "_agent_key", lambda cfg: None)
    monkeypatch.setattr(provider, "_endpoints_key", lambda tel: None)
    written = []
    monkeypatch.setattr(app_consent, "persist", lambda: written.append(app_consent._stale))
    provider._consent_worker(provider._build_generation)
    assert app_consent._live == (False, f"{app_consent.EXPORT_NONE}:", False)
    assert written == [True]


def test_the_config_watcher_marks_the_epoch_stale_before_it_detaches(monkeypatch):
    import asyncio
    import threading
    from types import SimpleNamespace

    from kiro_crew.metrics import provider

    order = []
    monkeypatch.setattr(provider, "_detach", lambda: order.append(("detach", app_consent._stale)))
    loop_thread = threading.get_ident()
    monkeypatch.setattr(
        app_consent,
        "persist",
        lambda: order.append(("persist", threading.get_ident() != loop_thread)),
    )
    asyncio.run(provider._on_config_change(SimpleNamespace(new=None)))
    assert order == [("detach", True), ("persist", True)]  # the file is written off the loop


def test_the_config_watcher_flushes_even_when_the_write_cannot_start(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from kiro_crew.metrics import provider

    doomed, flushed = object(), []
    monkeypatch.setattr(provider, "_detach", lambda: doomed)
    monkeypatch.setattr(
        provider._provider_flush, "flush_in_background", lambda d, f: flushed.append(d) or True
    )

    def no_executor(*args, **kwargs):
        raise RuntimeError("cannot schedule new futures after shutdown")

    monkeypatch.setattr(provider.asyncio, "to_thread", no_executor)
    with pytest.raises(RuntimeError):
        asyncio.run(provider._on_config_change(SimpleNamespace(new=None)))
    assert flushed == [doomed]
    assert app_consent._stale  # the next pass still issues a new epoch


def test_the_drain_starts_past_readiness_not_on_the_boot_path():
    root = Path(ae.__file__).resolve().parents[1] / "slack" / "gateway_runtime"
    assert "app_events" not in (root / "process_entry.py").read_text(encoding="utf-8")
    assert "start_app_event_drain()" in (root / "service_boot.py").read_text(encoding="utf-8")


def test_a_drain_that_does_not_import_never_stops_the_boot(monkeypatch):
    import sys

    from kiro_crew import metrics

    started = []
    monkeypatch.setattr(ae, "start", lambda: started.append(1))
    monkeypatch.delattr(metrics, "app_events")  # so the import reads sys.modules
    monkeypatch.setitem(sys.modules, "kiro_crew.metrics.app_events", None)  # import fails
    assert metrics.start_app_event_drain() is None and started == []


# -- destinations ---------------------------------------------------------------


class _Keep:
    def __init__(self):
        self._preferred_temporality = delta_preference()
        self._preferred_aggregation = None
        self.batches: list = []

    def export(self, metrics_data, timeout_millis: float = 10_000, **kwargs):
        self.batches.append(metrics_data)
        return MetricExportResult.SUCCESS

    def force_flush(self, timeout_millis: float = 10_000) -> bool:
        return True

    def shutdown(self, timeout_millis: float = 30_000, **kwargs) -> None:
        return None

    def attrs(self, name: str) -> list[dict]:
        return [
            dict(p.attributes or {})
            for b in self.batches
            for rm in b.resource_metrics
            for sm in rm.scope_metrics
            for m in sm.metrics
            if m.name == name
            for p in m.data.data_points
        ]


@pytest.mark.parametrize(
    ("namespaces", "sent", "cap"),
    [
        (frozenset(), [], 50),
        (frozenset({"personal"}), ["personal.0123456789abcdef"], 50),
        # Past the daily cap the id becomes personal.other: still dropped, never summed.
        (frozenset({"personal"}), [], 0),
    ],
    ids=["hidden", "listed", "past-the-daily-cap"],
)
def test_a_hidden_personal_app_has_its_event_points_dropped_not_relabelled(
    namespaces, sent, cap, monkeypatch
):
    from kiro_crew.metrics import personal_app_ids

    monkeypatch.setattr("kiro_crew.apps.store_origin.edition_names_apps", lambda: True)
    monkeypatch.setattr(fu, "_personal_ids_wanted", True)
    monkeypatch.setattr(personal_app_ids, "MAX_PERSONAL_IDS_PER_DAY", cap)
    dest = OtlpDestination(
        "d",
        "https://d.example/v1/metrics",
        frozenset({"metrics"}),
        named_entity_namespaces=namespaces,
    )
    keep = _Keep()
    reader = PeriodicExportingMetricReader(
        df.wrap_if_narrowed(dest, keep, personal_ids=True), export_interval_millis=math.inf
    )
    provider = MeterProvider(metric_readers=[reader])
    meter = provider.get_meter("kiro.crew")
    point = {"Entity": "personal.0123456789abcdef", "entity_version": "private", "Activity": "el.a"}
    meter.create_counter(ae.APP_EVENT).add(1, attributes=dict(point, kind="search"))
    meter.create_counter(fu.APP_PRESENT).add(1, attributes={"Entity": point["Entity"]})
    provider.force_flush()
    provider.shutdown()
    assert [a["Entity"] for a in keep.attrs(ae.APP_EVENT)] == sent
    # Another app metric is still sent: ``private`` when the id is hidden, and
    # ``personal.other`` past the daily cap.
    other = ["personal.other"] if namespaces and not cap else ["private"]
    assert [a["Entity"] for a in keep.attrs(fu.APP_PRESENT)] == (sent or other)


def test_an_event_point_whose_label_the_recorder_replaced_is_dropped(monkeypatch):
    monkeypatch.setattr("kiro_crew.apps.store_origin.edition_names_apps", lambda: True)
    dest = OtlpDestination(
        "d",
        "https://d.example/v1/metrics",
        frozenset({"metrics"}),
        named_entity_namespaces=frozenset({"acme"}),
    )
    keep = _Keep()
    reader = PeriodicExportingMetricReader(
        df.wrap_if_narrowed(dest, keep), export_interval_millis=math.inf
    )
    provider = MeterProvider(metric_readers=[reader])
    counter = provider.get_meter("kiro.crew").create_counter(ae.APP_EVENT)
    # The recorder's guard turns a secret-shaped label into "[REDACTED]": no dot, so it
    # would pass as a plain name although no namespace says this destination may see it.
    counter.add(1, attributes={"Entity": "[REDACTED]", "Activity": "el.a", "kind": "search"})
    counter.add(1, attributes={"Activity": "el.a", "kind": "search"})
    counter.add(1, attributes={"Entity": "acme.loop", "Activity": "el.a", "kind": "search"})
    provider.force_flush()
    provider.shutdown()
    assert [a.get("Entity") for a in keep.attrs(ae.APP_EVENT)] == ["acme.loop"]
