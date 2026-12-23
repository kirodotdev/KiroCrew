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
from unittest.mock import patch

import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import MetricExportResult, PeriodicExportingMetricReader

from kiro_crew.apps import telemetry_block as mt
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.metrics import app_events as ae
from kiro_crew.metrics import consent_pins
from kiro_crew.metrics import destination_filter as df
from kiro_crew.metrics import feature_usage as fu
from kiro_crew.metrics.behavioral_metrics import BEHAVIORAL_METRICS, behavioral_attributes
from kiro_crew.metrics.product_metrics import PRODUCT_METRICS
from kiro_crew.metrics.temporality import delta_preference
from kiro_crew.platform.interfaces import OtlpDestination
from kiro_crew.testing.clock import ManualClock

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


def _live(recorder: "_Rec", consent: bool | None):
    """The provider's live recorder and the consent it was built with, as the drain reads
    them (``get_recorder()``, then ``_recorder`` / ``_built_consent`` under the lock)."""
    stack = contextlib.ExitStack()
    stack.enter_context(patch("kiro_crew.metrics.provider.get_recorder", return_value=recorder))
    stack.enter_context(patch("kiro_crew.metrics.provider._recorder", recorder))
    stack.enter_context(patch("kiro_crew.metrics.provider._built_consent", consent))
    return stack


def _off(off: "_Rec"):
    """Recording off: a no-op recorder built with consent off."""
    return _live(off, False)


@pytest.fixture(autouse=True)
def _fresh_drain_state(_floor_monkeypatch):
    """No count carried over, and every folder seen by this process at count 0.

    The drain discards what waits in a folder this process has not cleared yet (a
    restart); most tests here are about one running gateway, so the folders they
    make count as already cleared. The restart test uses a plain dict instead.
    """
    consent_pins.reset_for_testing()
    _floor_monkeypatch.setattr(ae, "_OFF", set())
    _floor_monkeypatch.setattr(ae, "_SEEN_OPT_OUTS", _SeenAtZero())


class _SeenAtZero(dict):
    """``_SEEN_OPT_OUTS`` for one running gateway: a folder not cleared yet reads as 0."""

    def get(self, key, default=None):
        return super().get(key, 0)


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


# -- the outbox drain ---------------------------------------------------------------


#: Row ids: distinct and the same on every run, so a count never rests on a random draw.
_IDS = itertools.count(1)


def _line(event: str, attrs: dict | None = None, *, amount: object = None, rid: str = "") -> str:
    row: dict = {"v": 1, "id": rid or f"{next(_IDS):032x}", "event": event, "attrs": attrs or {}}
    if amount is not None:
        row["amount"] = amount
    return json.dumps(row) + "\n"


def _tdir(data_dir: Path, *, consent: bool = True) -> Path:
    """The telemetry folder, made, with the consent file a recording pass leaves."""
    tdir = data_dir / ae.TELEMETRY_DIR
    tdir.mkdir(parents=True, exist_ok=True)
    if consent:
        (tdir / ae.CONSENT).write_text(json.dumps({"v": 1, "recording": True}))
    return tdir


def _outbox(data_dir: Path, *lines: str, consent: bool = True) -> Path:
    tdir = _tdir(data_dir, consent=consent)
    path = tdir / ae.OUTBOX
    with open(path, "a", encoding="utf-8", newline="\n") as fh:  # the same bytes on Windows
        fh.writelines(lines)
    return path


def _later() -> float:
    """A time every claim made so far has settled by, whatever the runner's pauses."""
    return time.time() + ae.SETTLE_SECS + 300


@pytest.mark.usefixtures("public")
def test_a_drain_counts_each_line_once_and_empties_the_outbox(tmp_path, spec, rec):
    _outbox(
        tmp_path,
        _line("el.run_started", {"kind": "search"}),
        _line("el.run_credits", {"kind": "search"}, amount=3.5),
        "not json\n",
        json.dumps({"v": 1, "id": "short", "event": "el.run_started"}) + "\n",
        _line("el.undeclared"),
    )
    ae.drain_app("experiment-loop", tmp_path, spec)  # claims; the claim settles first
    assert rec.counters == []
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 2
    assert [c["name"] for c in rec.counters] == [ae.APP_EVENT, ae.APP_AMOUNT]
    tdir = tmp_path / ae.TELEMETRY_DIR
    assert not (tdir / ae.OUTBOX).exists()
    assert not list(tdir.glob(ae.CLAIM_PREFIX + "*"))
    assert json.loads((tdir / ae.CONSENT).read_text()) == {"v": 1, "recording": True}
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
    assert len(rec.counters) == 2


@pytest.mark.usefixtures("public")
def test_a_line_seen_before_is_not_counted_again(tmp_path, spec, rec):
    rid = "ab" * 16
    _outbox(tmp_path, _line("el.run_started", rid=rid), _line("el.run_started", rid=rid))
    ae.drain_app("experiment-loop", tmp_path, spec)
    ae.drain_app("experiment-loop", tmp_path, spec, now=_later())
    # A pass that died after the ledger write leaves its claim; the next one re-reads it.
    _outbox(tmp_path, _line("el.run_started", rid=rid))
    ae.drain_app("experiment-loop", tmp_path, spec)
    ae.drain_app("experiment-loop", tmp_path, spec, now=_later())
    assert len(rec.counters) == 1


@pytest.mark.usefixtures("public")
def test_lines_written_after_a_claim_go_to_a_new_outbox(tmp_path, spec, rec):
    first, second = _line("el.run_started"), _line("el.run_started")
    _outbox(tmp_path, first)
    ae.drain_app("experiment-loop", tmp_path, spec)
    outbox = _outbox(tmp_path, second)
    tdir = tmp_path / ae.TELEMETRY_DIR
    (claim,) = tdir.glob(ae.CLAIM_PREFIX + "*")
    assert claim.read_text() == first
    assert outbox.read_text() == second
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 2


@pytest.mark.usefixtures("public")
def test_free_text_in_the_outbox_never_reaches_the_recorder(tmp_path, spec, rec):
    lines = [_line("el.run_started", {"kind": t, "agents": t, "note": t}) for t in FREE_TEXT]
    _outbox(tmp_path, *lines)
    ae.drain_app("experiment-loop", tmp_path, spec)
    ae.drain_app("experiment-loop", tmp_path, spec, now=_later())
    assert len(rec.counters) == len(FREE_TEXT)
    sent = json.dumps(rec.counters)
    for text in FREE_TEXT:
        assert text not in sent


@pytest.mark.usefixtures("public")
def test_with_recording_off_the_outbox_is_deleted_unread(tmp_path, spec):
    off = _Rec(enabled=False)
    _outbox(tmp_path, _line("el.run_started"))
    with _off(off):
        ae.drain_app("experiment-loop", tmp_path, spec)
        ae.drain_app("experiment-loop", tmp_path, spec, now=_later())
    tdir = tmp_path / ae.TELEMETRY_DIR
    assert off.counters == []
    assert not (tdir / ae.OUTBOX).exists()
    assert not list(tdir.glob(ae.CLAIM_PREFIX + "*"))
    assert not (tdir / ae.LEDGER).exists()
    assert json.loads((tdir / ae.CONSENT).read_text()) == {"v": 1, "recording": False}


@pytest.mark.usefixtures("public")
@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="POSIX links")
def test_a_linked_outbox_is_not_followed(tmp_path, spec, rec):
    target = tmp_path / "elsewhere.jsonl"
    target.write_text(_line("el.run_started"))
    tdir = _tdir(tmp_path / "data")
    (tdir / ae.OUTBOX).symlink_to(target)
    ae.drain_app("experiment-loop", tmp_path / "data", spec)
    ae.drain_app("experiment-loop", tmp_path / "data", spec, now=_later())
    assert rec.counters == []
    assert target.read_text()


@pytest.mark.usefixtures("public")
def test_one_pass_reads_a_bounded_number_of_claims(tmp_path, spec, rec):
    tdir = _tdir(tmp_path)
    for i in range(ae.MAX_CLAIMS_PER_PASS + 3):
        (tdir / f"{ae.CLAIM_PREFIX}{i:04d}.jsonl").write_text(_line("el.run_started"))
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == ae.MAX_CLAIMS_PER_PASS
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 3


def test_the_drain_makes_the_folder_so_the_consent_reaches_the_app(tmp_path, spec, rec):
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    consent = tmp_path / ae.TELEMETRY_DIR / ae.CONSENT
    assert json.loads(consent.read_text()) == {"v": 1, "recording": True}


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="POSIX links")
def test_a_data_folder_linked_outside_the_app_is_left_alone(tmp_path, spec, rec):
    outside = tmp_path / "outside"
    _outbox(outside, _line("el.run_started"), consent=False)
    root = tmp_path / "app"
    root.mkdir()
    (root / "data").symlink_to(outside)
    assert ae.drain_app("experiment-loop", root / "data", spec, app_root=root) == 0
    assert (outside / ae.TELEMETRY_DIR / ae.OUTBOX).exists()
    assert not (outside / ae.TELEMETRY_DIR / ae.CONSENT).exists()


@pytest.mark.usefixtures("public")
@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFOs")
def test_a_fifo_in_place_of_a_claim_does_not_hold_the_drain(tmp_path, spec, rec):
    tdir = _tdir(tmp_path)
    os.mkfifo(tdir / f"{ae.CLAIM_PREFIX}0000.jsonl")
    (tdir / f"{ae.CLAIM_PREFIX}0001.jsonl").write_text(_line("el.run_started"))
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 1
    assert not list(tdir.glob(ae.CLAIM_PREFIX + "*"))


@pytest.mark.usefixtures("public")
def test_a_claim_that_cannot_be_read_is_dropped_and_the_rest_are_counted(
    tmp_path, spec, rec, monkeypatch
):
    tdir = _tdir(tmp_path)
    (tdir / f"{ae.CLAIM_PREFIX}0000.jsonl").write_text(_line("el.run_started"))
    (tdir / f"{ae.CLAIM_PREFIX}0001.jsonl").write_text(_line("el.run_started"))
    real = ae._parse_lines
    calls = []

    def flaky(raw, limit=None, dropped=None):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("poisoned")
        return real(raw, limit, dropped)

    monkeypatch.setattr(ae, "_parse_lines", flaky)
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 1
    assert not list(tdir.glob(ae.CLAIM_PREFIX + "*"))


@pytest.mark.usefixtures("public")
def test_a_claim_whose_ledger_cannot_be_written_waits_for_the_next_pass(
    tmp_path, spec, rec, monkeypatch
):
    _outbox(tmp_path, _line("el.run_started"))
    ae.drain_app("experiment-loop", tmp_path, spec)
    real = ae._write_json

    def full(folder, name, obj):
        if name == ae.LEDGER:
            raise OSError(28, "No space left on device")
        real(folder, name, obj)

    monkeypatch.setattr(ae, "_write_json", full)
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
    monkeypatch.setattr(ae, "_write_json", real)
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 1
    assert len(rec.counters) == 1


@pytest.mark.usefixtures("public")
def test_a_ledger_that_cannot_be_opened_keeps_the_claim(tmp_path, spec, rec, monkeypatch):
    _outbox(tmp_path, _line("el.run_started"))
    ae.drain_app("experiment-loop", tmp_path, spec)
    real_read = ae._read
    _ledger_fails(monkeypatch)
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
    assert list((tmp_path / ae.TELEMETRY_DIR).glob(ae.CLAIM_PREFIX + "*"))
    monkeypatch.setattr(ae, "_read", real_read)
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 1


def _ledger_fails(monkeypatch):
    """The ledger read fails with an error that may pass (EIO), not a missing file."""
    real = ae._read

    def flaky(folder, name, *args):
        if name == ae.LEDGER:
            raise OSError(errno.EIO, "Input/output error")
        return real(folder, name, *args)

    monkeypatch.setattr(ae, "_read", flaky)


@pytest.mark.usefixtures("public")
def test_a_folder_at_the_ledger_name_is_removed_rather_than_holding_every_claim(
    tmp_path, spec, rec
):
    _outbox(tmp_path, _line("el.run_started"))
    ae.drain_app("experiment-loop", tmp_path, spec)
    ledger = tmp_path / ae.TELEMETRY_DIR / ae.LEDGER
    ledger.mkdir()
    # Never read as an empty ledger: it is removed and the claim waits one pass.
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
    assert not ledger.exists()
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 1
    assert ledger.is_file()


@pytest.mark.usefixtures("public")
def test_a_ledger_that_fails_with_a_not_a_file_error_is_never_removed(
    tmp_path, spec, rec, monkeypatch
):
    """A regular ledger keeps its ids whatever error its open raised."""
    _outbox(tmp_path, _line("el.run_started"))
    ae.drain_app("experiment-loop", tmp_path, spec)
    ae.drain_app("experiment-loop", tmp_path, spec, now=_later())  # writes the ledger
    ledger = tmp_path / ae.TELEMETRY_DIR / ae.LEDGER
    before = ledger.read_text()
    _outbox(tmp_path, _line("el.run_started"))
    ae.drain_app("experiment-loop", tmp_path, spec)
    real = ae._read

    def odd_error(folder, name, *args):
        if name == ae.LEDGER:
            raise OSError(errno.EINVAL, "Invalid argument")
        return real(folder, name, *args)

    monkeypatch.setattr(ae, "_read", odd_error)
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
    assert ledger.read_text() == before
    assert list((tmp_path / ae.TELEMETRY_DIR).glob(ae.CLAIM_PREFIX + "*"))


@pytest.mark.usefixtures("public")
def test_a_torn_ledger_is_replaced_and_the_drain_goes_on(tmp_path, spec, rec):
    _outbox(tmp_path, _line("el.run_started"))
    ae.drain_app("experiment-loop", tmp_path, spec)
    (tmp_path / ae.TELEMETRY_DIR / ae.LEDGER).write_text("{torn")
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 1


@pytest.mark.usefixtures("public")
def test_a_claim_name_the_app_chose_cannot_stop_the_pass(tmp_path, spec, rec):
    tdir = _tdir(tmp_path)
    (tdir / f"{ae.CLAIM_PREFIX}{'9' * 30}-1.jsonl").write_text(_line("el.run_started"))
    os.utime(tdir / f"{ae.CLAIM_PREFIX}{'9' * 30}-1.jsonl", (1000, 1000))
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=2000.0) == 1


def test_with_recording_off_claims_are_deleted_even_if_consent_cannot_be_written(tmp_path, spec):
    off = _Rec(enabled=False)
    tdir = tmp_path / ae.TELEMETRY_DIR
    tdir.mkdir()
    (tdir / ae.CONSENT).mkdir()
    (tdir / f"{ae.CLAIM_PREFIX}0001.jsonl").write_text(_line("el.run_started"))
    with _off(off):
        ae.drain_app("experiment-loop", tmp_path, spec, now=_later())
    assert not list(tdir.glob(ae.CLAIM_PREFIX + "*"))


@pytest.mark.usefixtures("public")
def test_a_fresh_claim_settles_from_its_claim_time_not_its_old_mtime(tmp_path, spec, rec):
    outbox = _outbox(tmp_path, _line("el.run_started"))
    os.utime(outbox, (1, 1))
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 1


@pytest.mark.usefixtures("public")
def test_one_pass_records_a_bounded_number_of_shapes(tmp_path, spec, rec, monkeypatch):
    monkeypatch.setattr(ae, "MAX_SERIES_PER_PASS", 2)
    kinds = ["search", "simulated", "x1", "x2"]
    _outbox(tmp_path, *[_line("el.run_started", {"kind": k}) for k in kinds])
    ae.drain_app("experiment-loop", tmp_path, spec)
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 2


@pytest.mark.usefixtures("public")
def test_a_folder_in_a_claims_name_is_not_counted_against_the_budget(tmp_path, spec, rec):
    tdir = _tdir(tmp_path)
    for i in range(ae.MAX_CLAIMS_PER_PASS):
        (tdir / f"{ae.CLAIM_PREFIX}0{i}.jsonl").mkdir()
    (tdir / f"{ae.CLAIM_PREFIX}9.jsonl").write_text(_line("el.run_started"))
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 1


@pytest.mark.usefixtures("public")
def test_many_folders_in_claim_names_cannot_starve_a_real_claim(tmp_path, spec, rec):
    tdir = _tdir(tmp_path)
    for i in range(8 * ae.MAX_CLAIMS_PER_PASS):
        (tdir / f"{ae.CLAIM_PREFIX}0{i:04d}.jsonl").mkdir()  # sort before any real claim
    (tdir / f"{ae.CLAIM_PREFIX}9.jsonl").write_text(_line("el.run_started"))
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 1


@pytest.mark.usefixtures("public")
def test_one_pass_adds_a_bounded_amount_and_ignores_a_future_claim_time(
    tmp_path, spec, rec, monkeypatch
):
    monkeypatch.setattr(ae, "MAX_AMOUNT_PER_PASS", 10.0)
    _outbox(tmp_path, *[_line("el.run_credits", amount=4.0) for _ in range(4)])
    ae.drain_app("experiment-loop", tmp_path, spec)
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 2
    tdir = tmp_path / ae.TELEMETRY_DIR
    future = tdir / f"{ae.CLAIM_PREFIX}{time.time_ns() * 10}-1.jsonl"
    future.write_text(_line("el.run_started"))
    odd = tdir / f"{ae.CLAIM_PREFIX}\u00b2-1.jsonl"
    odd.write_text(_line("el.run_started"))
    with ae._opened(tmp_path, None, create=False) as folder:
        assert ae._claimed_at(folder, future.name) <= time.time()
        assert ae._claimed_at(folder, odd.name) == odd.lstat().st_mtime


@pytest.mark.usefixtures("public")
def test_one_pass_counts_a_bounded_number_of_lines(tmp_path, spec, rec, monkeypatch):
    monkeypatch.setattr(ae, "MAX_LINES_PER_PASS", 3)
    _outbox(tmp_path, *[_line("el.run_started") for _ in range(5)])
    ae.drain_app("experiment-loop", tmp_path, spec)
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 3


def test_an_app_that_is_not_drained_is_told_nothing_is_recorded(tmp_path, spec, rec):
    tdir = tmp_path / ae.TELEMETRY_DIR
    tdir.mkdir()
    (tdir / ae.CONSENT).write_text(json.dumps({"v": 1, "recording": True}))
    ae.stop_app(tmp_path)
    assert json.loads((tdir / ae.CONSENT).read_text()) == {"v": 1, "recording": False}
    ae.stop_app(tmp_path / "missing")
    assert not (tmp_path / "missing").exists()


@pytest.mark.usefixtures("public")
def test_drain_once_reads_only_enabled_apps_with_a_valid_block(tmp_path, rec, monkeypatch):
    apps = [
        {"name": "experiment-loop", "enabled": True, "manifest": {"telemetry": BLOCK}},
        {"name": "off-app", "enabled": False, "manifest": {"telemetry": BLOCK}},
        {"name": "bad-app", "enabled": True, "manifest": {"telemetry": {"events": {}}}},
        {"name": "plain-app", "enabled": True, "manifest": {}},
    ]
    for app in apps:
        _outbox(
            tmp_path / app["name"] / "data",
            _line("el.run_started"),
            consent=app["name"] != "plain-app",
        )
    monkeypatch.setattr("kiro_crew.apps.manager.list_apps", lambda **_: apps)
    monkeypatch.setattr("kiro_crew.apps.manager.app_dir", lambda name: tmp_path / name)
    monkeypatch.setattr(fu, "_public_app_ids", {a["name"]: "1.0.0" for a in apps})
    refreshed = []
    monkeypatch.setattr(fu, "refresh_public_app_ids", lambda: refreshed.append(1) or {})
    clock = ManualClock(start=time.time())
    clock.install(monkeypatch, ae)
    ae.drain_once()
    clock.advance(ae.SETTLE_SECS + 1)
    assert ae.drain_once() == 1
    assert {c["attrs"]["app"] for c in rec.counters} == {"experiment-loop"}
    assert refreshed, "the app labels are read before the drain counts"
    off = tmp_path / "off-app" / "data" / ae.TELEMETRY_DIR
    assert (off / ae.OUTBOX).exists()
    assert json.loads((off / ae.CONSENT).read_text())["recording"] is False
    assert not (tmp_path / "plain-app" / "data" / ae.TELEMETRY_DIR / ae.CONSENT).exists()


@pytest.mark.usefixtures("public")
@pytest.mark.parametrize("deep", [False, True], ids=["huge-int-amount", "nested-past-the-decoder"])
def test_one_odd_row_costs_only_itself(tmp_path, spec, rec, monkeypatch, deep):
    odd = '{"v": 1, "id": "%s", "event": "el.run_credits", "amount": %s}' % ("cd" * 16, "9" * 400)
    if deep:
        # Whether a 4 KiB line can reach the decoder's depth limit depends on the build, so
        # the module's own json binding raises the RecursionError a deep one would.
        real = json.loads

        def loads(text, *args, **kwargs):
            if b"[[[[" in text:
                raise RecursionError("maximum recursion depth exceeded")
            return real(text, *args, **kwargs)

        monkeypatch.setattr(ae, "json", type("J", (), {"loads": loads, "dumps": json.dumps}))
        odd = '{"v": 1, "id": "%s", "event": "el.run_started", "attrs": %s}' % (
            "ce" * 16,
            "[" * 1000 + "]" * 1000,
        )
    _outbox(tmp_path, _line("el.run_started"), odd + "\n", _line("el.run_credits", amount=2.0))
    ae.drain_app("experiment-loop", tmp_path, spec)
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 2
    assert [c["name"] for c in rec.counters] == [ae.APP_EVENT, ae.APP_AMOUNT]


@pytest.mark.usefixtures("public")
def test_rejected_lines_use_up_the_pass_line_allowance(tmp_path, spec, rec, monkeypatch):
    monkeypatch.setattr(ae, "MAX_LINES_PER_PASS", 3)
    tdir = _tdir(tmp_path)
    (tdir / f"{ae.CLAIM_PREFIX}0001.jsonl").write_text("junk\n" * 3)
    (tdir / f"{ae.CLAIM_PREFIX}0002.jsonl").write_text(_line("el.run_started"))
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 1


@pytest.mark.usefixtures("public")
def test_lines_written_while_recording_was_off_are_never_counted(tmp_path, spec, rec):
    tdir = tmp_path / ae.TELEMETRY_DIR
    off = _Rec(enabled=False)
    _outbox(tmp_path, _line("el.run_started"))
    ae.drain_app("experiment-loop", tmp_path, spec)  # claimed while on, not settled yet
    _outbox(tmp_path, _line("el.run_started"), consent=False)  # a writer that read "true" late
    with _off(off):
        ae.drain_app("experiment-loop", tmp_path, spec)
    # Off: the outbox and the unsettled claim are gone at once, not on a later pass.
    assert not (tdir / ae.OUTBOX).exists()
    assert not list(tdir.glob(ae.CLAIM_PREFIX + "*"))
    _outbox(tmp_path, _line("el.run_started"), consent=False)  # still told false
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
    assert not (tdir / ae.OUTBOX).exists()
    assert json.loads((tdir / ae.CONSENT).read_text()) == {"v": 1, "recording": True}
    ae.drain_app("experiment-loop", tmp_path, spec, now=_later())
    assert rec.counters == []
    _outbox(tmp_path, _line("el.run_started"), consent=False)  # written after "true"
    ae.drain_app("experiment-loop", tmp_path, spec)
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 1


@pytest.mark.usefixtures("public")
def test_an_off_pass_whose_consent_write_failed_still_blocks_a_late_count(
    tmp_path, spec, rec, monkeypatch
):
    off = _Rec(enabled=False)
    _outbox(tmp_path, _line("el.run_started"))
    real = ae._write_json

    def refuse(folder, name, obj):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(ae, "_write_json", refuse)
    with _off(off):
        ae.drain_app("experiment-loop", tmp_path, spec)
    monkeypatch.setattr(ae, "_write_json", real)
    _outbox(tmp_path, _line("el.run_started"))  # the stale file still says true
    ae.drain_app("experiment-loop", tmp_path, spec)
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
    assert rec.counters == []


@pytest.mark.usefixtures("public")
def test_a_consent_file_that_cannot_be_read_now_deletes_nothing(tmp_path, spec, rec, monkeypatch):
    tdir = _tdir(tmp_path)
    claim = tdir / f"{ae.CLAIM_PREFIX}0001.jsonl"
    claim.write_text(_line("el.run_started"))
    real = ae._read

    def flaky(folder, name, *args):
        if name == ae.CONSENT:
            raise OSError(errno.EIO, "Input/output error")  # may pass by the next pass
        return real(folder, name, *args)

    monkeypatch.setattr(ae, "_read", flaky)
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
    assert claim.exists()


@pytest.mark.usefixtures("public")
def test_a_folder_at_the_consent_name_says_no_rather_than_stalling(tmp_path, spec, rec):
    tdir = _tdir(tmp_path, consent=False)
    (tdir / ae.CONSENT).mkdir()  # stays there: waiting for it would stall the drain
    claim = tdir / f"{ae.CLAIM_PREFIX}0001.jsonl"
    claim.write_text(_line("el.run_started"))
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
    assert not claim.exists()
    assert rec.counters == []


def test_the_spec_cache_keeps_only_fixed_size_keys(monkeypatch):
    monkeypatch.setattr(ae, "_SPECS", {})
    huge = {"events": {f"e{i}": {} for i in range(5000)}}
    assert ae._spec_of(huge) is None
    assert ae._spec_of(BLOCK) is not None
    assert {len(k) for k in ae._SPECS} == {64}


@pytest.mark.usefixtures("public")
@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="POSIX links")
def test_a_link_at_the_telemetry_folder_is_left_alone(tmp_path, spec, rec):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / ae.OUTBOX).write_text(_line("el.run_started"))
    (outside / ae.CONSENT).write_text(json.dumps({"v": 1, "recording": True}))
    before = (outside / ae.CONSENT).read_text()
    data = tmp_path / "app" / "data"
    data.mkdir(parents=True)
    (data / ae.TELEMETRY_DIR).symlink_to(outside)
    root = tmp_path / "app"
    assert ae.drain_app("experiment-loop", data, spec, app_root=root) == 0
    assert ae.drain_app("experiment-loop", data, spec, now=_later(), app_root=root) == 0
    assert (outside / ae.OUTBOX).exists()
    assert (outside / ae.CONSENT).read_text() == before
    ae.stop_app(data, root)
    assert (outside / ae.CONSENT).read_text() == before


@pytest.mark.usefixtures("public")
@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="POSIX links")
def test_a_folder_swapped_for_a_link_mid_pass_leads_no_write_or_delete_outside(
    tmp_path, spec, rec, monkeypatch
):
    """Finding 3: every op of a pass goes through the descriptor checked at its start."""
    root = tmp_path / "app"
    data = root / "data"
    _outbox(data, _line("el.run_started"))
    ae.drain_app("experiment-loop", data, spec, app_root=root)  # claims the outbox
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "victim.jsonl").write_text("keep me")
    (outside / f"{ae.CLAIM_PREFIX}0001.jsonl").write_text("keep me too")
    tdir = data / ae.TELEMETRY_DIR
    moved = data / "moved"
    real = ae._consent_said_on

    def swap_then_read(folder):
        # The app swaps its folder for a link after the drain opened it.
        tdir.rename(moved)  # rename-ok: the swap under test; no handle is held on it
        tdir.symlink_to(outside)
        return real(folder)

    monkeypatch.setattr(ae, "_consent_said_on", swap_then_read)
    assert ae.drain_app("experiment-loop", data, spec, now=_later(), app_root=root) == 1
    assert sorted(p.name for p in outside.iterdir()) == [
        f"{ae.CLAIM_PREFIX}0001.jsonl",
        "victim.jsonl",
    ]
    assert (outside / "victim.jsonl").read_text() == "keep me"
    # The writes and the claim's removal landed in the folder that was checked.
    assert (moved / ae.LEDGER).exists()
    assert json.loads((moved / ae.CONSENT).read_text()) == {"v": 1, "recording": True}
    assert not list(moved.glob(ae.CLAIM_PREFIX + "*"))


@pytest.mark.usefixtures("public")
def test_off_and_on_again_between_two_passes_discards_what_waits(tmp_path, spec, rec):
    """Finding 1: the off never reached a pass, but the provider counted it."""
    tdir = tmp_path / ae.TELEMETRY_DIR
    ae.drain_app("experiment-loop", tmp_path, spec)  # a normal on pass: the app is told true
    _outbox(tmp_path, _line("el.run_started"))  # written while the owner had it off
    consent_pins.note_built(False)  # the provider installed an off recorder...
    consent_pins.note_built(True)  # ...and an on one again, both between two passes
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
    assert not (tdir / ae.OUTBOX).exists()
    assert not list(tdir.glob(ae.CLAIM_PREFIX + "*"))
    assert json.loads((tdir / ae.CONSENT).read_text()) == {"v": 1, "recording": True}
    ae.drain_app("experiment-loop", tmp_path, spec, now=_later())
    assert rec.counters == []
    _outbox(tmp_path, _line("el.run_started"))  # written after the drain said true again
    ae.drain_app("experiment-loop", tmp_path, spec)
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 1


@pytest.mark.usefixtures("public")
def test_recording_stays_off_for_the_app_until_every_file_is_discarded(
    tmp_path, spec, rec, monkeypatch
):
    """Finding 1: a file a writer still holds (Windows) blocks ``true`` and any count."""
    tdir = _tdir(tmp_path)
    _outbox(tmp_path, _line("el.run_started"))
    held = tdir / f"{ae.CLAIM_PREFIX}0001.jsonl"
    held.write_text(_line("el.run_started"))
    with _off(_Rec(enabled=False)):
        real_unlink = ae._Folder.unlink

        def sharing_violation(self, name):
            if name == held.name:
                raise PermissionError(32, "The process cannot access the file")
            real_unlink(self, name)

        monkeypatch.setattr(ae._Folder, "unlink", sharing_violation)
        ae.drain_app("experiment-loop", tmp_path, spec)
    assert held.exists()
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
    assert held.exists()
    assert json.loads((tdir / ae.CONSENT).read_text()) == {"v": 1, "recording": False}
    assert rec.counters == []
    monkeypatch.setattr(ae._Folder, "unlink", real_unlink)
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
    assert not held.exists()
    assert json.loads((tdir / ae.CONSENT).read_text()) == {"v": 1, "recording": True}
    assert rec.counters == []


@pytest.mark.usefixtures("public")
@pytest.mark.parametrize(
    ("consent", "live"), [(None, False), (True, False)], ids=["detached", "opt-in-building"]
)
def test_a_recorder_that_is_not_known_off_leaves_the_queue_and_consent_alone(
    tmp_path, spec, consent, live, monkeypatch
):
    """Finding 2: a no-op recorder during a rebuild is not an opt-out."""
    monkeypatch.setattr("kiro_crew.metrics.provider._check_in_flight", True)  # a build runs
    tdir = _tdir(tmp_path)
    _outbox(tmp_path, _line("el.run_started"))
    claim = tdir / f"{ae.CLAIM_PREFIX}0001.jsonl"
    claim.write_text(_line("el.run_started"))
    before = (tdir / ae.CONSENT).read_text()
    standin = _Rec(enabled=live)
    with _live(standin, consent):
        assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
    assert (tdir / ae.OUTBOX).exists()
    assert claim.exists()
    assert (tdir / ae.CONSENT).read_text() == before
    assert standin.counters == []
    rec = _Rec()
    with _live(rec, True):
        ae.drain_app("experiment-loop", tmp_path, spec)
        assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 2


@pytest.mark.usefixtures("public")
def test_a_finished_build_that_cannot_record_tells_the_app_false(tmp_path, spec, monkeypatch):
    """No SDK, or a failed build: consent on, no build running, a no-op recorder."""
    tdir = _tdir(tmp_path)
    _outbox(tmp_path, _line("el.run_started"))
    monkeypatch.setattr("kiro_crew.metrics.provider._check_in_flight", False)
    standin = _Rec(enabled=False)
    with _live(standin, True):
        assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
    assert not (tdir / ae.OUTBOX).exists()
    assert json.loads((tdir / ae.CONSENT).read_text()) == {"v": 1, "recording": False}


def test_the_provider_counts_each_recorder_it_installs_with_recording_off(monkeypatch):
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
    ):
        monkeypatch.setattr(provider, name, getattr(provider, name))
    monkeypatch.setattr(fu, "set_personal_ids_wanted", lambda wanted: None)
    for consent, count in ((True, 0), (None, 0), (False, 1), (False, 2), (True, 2)):
        with provider._lock:
            provider._install_locked(_Build(MetricsRecorder(None), None, consent))
        assert consent_pins.opt_out_count() == count


def test_a_withdrawal_the_consent_worker_applies_is_counted(monkeypatch):
    """The usual off: the worker sets the no-op itself, without an install."""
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
        "_build_generation",
        "_check_in_flight",
    ):
        monkeypatch.setattr(provider, name, getattr(provider, name))
    cfg = SimpleNamespace(telemetry=SimpleNamespace(enabled=False))
    monkeypatch.setattr(provider.KiroCrewConfig, "load", classmethod(lambda cls: cfg))
    monkeypatch.setattr(provider, "_consent_enabled", lambda tel: False)
    monkeypatch.setattr(provider, "_held_consent", lambda full, consent: consent)
    monkeypatch.setattr(provider, "_agent_key", lambda full: None)
    monkeypatch.setattr(provider, "_endpoints_key", lambda tel: None)
    monkeypatch.setattr(provider, "_built_consent", True)
    monkeypatch.setattr(provider, "_provider", None)
    provider._consent_worker(provider._build_generation)
    assert provider._built_consent is False
    assert consent_pins.opt_out_count() == 1


@pytest.mark.parametrize(("enabled", "count"), [(False, 1), (True, 0)])
def test_a_config_write_that_turns_recording_off_is_counted_at_once(monkeypatch, enabled, count):
    """An off and on again written before the consent worker reads the config."""
    import asyncio
    from types import SimpleNamespace

    from kiro_crew.metrics import provider

    monkeypatch.setattr(provider, "_detach", lambda: None)
    monkeypatch.setattr(provider, "_consent_enabled", lambda tel: tel.enabled)
    monkeypatch.setattr(provider, "_held_consent", lambda full, consent: consent)
    monkeypatch.setattr(consent_pins, "_consent_enabled", lambda tel: tel.enabled)
    monkeypatch.setattr(consent_pins, "_held_consent", lambda full, consent: consent)
    new = SimpleNamespace(telemetry=SimpleNamespace(enabled=enabled))
    asyncio.run(provider._on_config_change(SimpleNamespace(old=None, new=new, changed=frozenset())))
    assert consent_pins.opt_out_count() == count


@pytest.mark.usefixtures("public")
def test_a_row_that_is_not_a_reading_is_not_reported_as_over_the_series_cap(
    tmp_path, spec, rec, monkeypatch, caplog
):
    monkeypatch.setattr(ae, "MAX_SERIES_PER_PASS", 1)
    _outbox(
        tmp_path,
        _line("el.run_started"),
        _line("el.run_credits", amount=-1),
        _line("el.run_credits", amount="5"),
    )
    ae.drain_app("experiment-loop", tmp_path, spec)
    with caplog.at_level("WARNING", logger=ae.logger.name):
        assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 1
    assert not [r for r in caplog.records if "caps dropped" in r.getMessage()]


@pytest.mark.usefixtures("public")
def test_the_first_pass_after_a_restart_discards_what_waits(tmp_path, spec, rec, monkeypatch):
    """A withdrawal before a restart is not remembered, so what waits cannot be trusted."""
    monkeypatch.setattr(ae, "_SEEN_OPT_OUTS", {})  # a fresh process: no folder cleared yet
    tdir = _tdir(tmp_path)  # the consent file a previous run left says true
    _outbox(tmp_path, _line("el.run_started"))
    (tdir / f"{ae.CLAIM_PREFIX}0001.jsonl").write_text(_line("el.run_started"))
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
    assert not (tdir / ae.OUTBOX).exists()
    assert not list(tdir.glob(ae.CLAIM_PREFIX + "*"))
    assert json.loads((tdir / ae.CONSENT).read_text()) == {"v": 1, "recording": True}
    _outbox(tmp_path, _line("el.run_started"))  # written after this process said true
    ae.drain_app("experiment-loop", tmp_path, spec)
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 1


@pytest.mark.parametrize(
    ("installs", "count"),
    [
        ([(True, True), (True, True)], 0),  # a rebuild that keeps exporting
        ([(True, None), (True, True)], 1),  # a destination opted into
        ([(True, False), (True, True)], 1),  # export permission granted
        ([(True, True), (True, False), (True, True)], 1),  # off and on again
        ([(True, None), (True, None)], 0),  # local only throughout
    ],
)
def test_an_install_that_newly_exports_is_counted(installs, count):
    """Lines queued while they could not leave the machine are not sent after an opt-in."""
    for consent, outbound in installs:
        consent_pins.note_built(consent, outbound)
    assert consent_pins.opt_out_count() == count


@pytest.mark.usefixtures("public")
def test_lines_queued_before_an_export_opt_in_are_discarded(tmp_path, spec, rec):
    tdir = tmp_path / ae.TELEMETRY_DIR
    consent_pins.note_built(True, False)  # recording on, export not permitted
    ae.drain_app("experiment-loop", tmp_path, spec)
    _outbox(tmp_path, _line("el.run_started"))  # queued while export was off
    consent_pins.note_built(True, True)  # the owner opts into export
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
    assert not (tdir / ae.OUTBOX).exists()
    assert rec.counters == []


@pytest.mark.parametrize(("personal_ids", "count"), [(False, 1), (True, 0)])
def test_a_config_write_that_turns_personal_ids_off_makes_the_next_naming_count(
    monkeypatch, personal_ids, count
):
    """Off and on again between two builds: what was queued while off is not named."""
    from types import SimpleNamespace

    monkeypatch.setattr(consent_pins, "_consent_enabled", lambda tel: True)
    monkeypatch.setattr(consent_pins, "_held_consent", lambda full, consent: consent)
    monkeypatch.setattr(consent_pins, "outbound_consented", lambda cfg: True)
    consent_pins.note_built(True, True, True)
    written = SimpleNamespace(telemetry=SimpleNamespace(personal_app_ids=personal_ids))
    consent_pins.note_change(SimpleNamespace(new=written))
    assert consent_pins.opt_out_count() == 0
    consent_pins.note_built(True, True, True)  # the rebuild after the write turned back on
    assert consent_pins.opt_out_count() == count


def test_a_config_write_that_leaves_export_off_makes_the_next_export_count(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(consent_pins, "_consent_enabled", lambda tel: True)
    monkeypatch.setattr(consent_pins, "_held_consent", lambda full, consent: consent)
    monkeypatch.setattr(consent_pins, "outbound_consented", lambda cfg: False)
    consent_pins.note_built(True, True)
    consent_pins.note_change(SimpleNamespace(new=SimpleNamespace(telemetry=None)))
    assert consent_pins.opt_out_count() == 0
    consent_pins.note_built(True, True)  # the rebuild after an off and on of export
    assert consent_pins.opt_out_count() == 1


@pytest.mark.usefixtures("public")
def test_an_install_that_lands_during_the_consent_read_makes_the_pass_discard(
    tmp_path, spec, rec, monkeypatch
):
    tdir = tmp_path / ae.TELEMETRY_DIR
    ae.drain_app("experiment-loop", tmp_path, spec)
    _outbox(tmp_path, _line("el.run_started"))
    ae.drain_app("experiment-loop", tmp_path, spec)  # claimed, settles before the next pass
    real = ae._recording_consent

    def opt_in_meanwhile():
        consent_pins.note_built(True, False)
        consent_pins.note_built(True, True)  # an export opt-in between the two reads
        return real()

    monkeypatch.setattr(ae, "_recording_consent", opt_in_meanwhile)
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
    assert not list(tdir.glob(ae.CLAIM_PREFIX + "*"))
    assert rec.counters == []
    # The consent read may describe the old recorder: the app is not told true yet.
    assert json.loads((tdir / ae.CONSENT).read_text()) == {"v": 1, "recording": False}
    monkeypatch.setattr(ae, "_recording_consent", real)
    ae.drain_app("experiment-loop", tmp_path, spec, now=_later())
    assert json.loads((tdir / ae.CONSENT).read_text()) == {"v": 1, "recording": True}


@pytest.mark.usefixtures("public")
def test_a_pass_while_a_config_change_is_being_counted_changes_nothing(tmp_path, spec, rec):
    tdir = _tdir(tmp_path)
    _outbox(tmp_path, _line("el.run_started"))
    before = (tdir / ae.CONSENT).read_text()
    ticket = consent_pins.begin_change()  # the watcher detached; its count runs off the loop
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
    assert (tdir / ae.OUTBOX).exists()
    assert (tdir / ae.CONSENT).read_text() == before
    consent_pins.end_change(ticket)  # the count is in: the change ends
    consent_pins.end_change(ticket)  # ending it again changes nothing
    assert not consent_pins.change_in_flight()


def test_the_config_watcher_detaches_before_it_counts(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from kiro_crew.metrics import provider

    order = []
    monkeypatch.setattr(provider, "_detach", lambda: order.append("detach"))
    real = consent_pins.note_change
    monkeypatch.setattr(
        consent_pins,
        "note_change",
        lambda change: order.append(("count", consent_pins.change_in_flight())) or real(change),
    )
    asyncio.run(provider._on_config_change(SimpleNamespace(new=None)))
    assert order == ["detach", ("count", True)]
    assert not consent_pins.change_in_flight()


def test_the_config_watcher_detaches_even_when_the_count_fails(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from kiro_crew.metrics import provider

    doomed = object()
    detached, flushed = [], []
    monkeypatch.setattr(provider, "_detach", lambda: detached.append(1) or doomed)
    monkeypatch.setattr(
        provider._provider_flush, "flush_in_background", lambda d, f: flushed.append(d) or True
    )

    def broken(change):
        raise RuntimeError("executor gone")

    monkeypatch.setattr(consent_pins, "note_change", broken)
    with pytest.raises(RuntimeError):
        asyncio.run(provider._on_config_change(SimpleNamespace(new=None)))
    assert detached == [1]
    assert flushed == [doomed]
    assert not consent_pins.change_in_flight()  # a failed count never stops the drain


def test_a_cancelled_watcher_leaves_the_change_in_flight_until_the_count_is_in(monkeypatch):
    import asyncio
    import threading
    from types import SimpleNamespace

    from kiro_crew.metrics import provider
    from kiro_crew.testing.wait import async_wait_until

    monkeypatch.setattr(provider, "_detach", lambda: None)
    started, release, seen = threading.Event(), threading.Event(), []

    def slow(change):
        started.set()
        assert release.wait(timeout=60), "the test never released the count"
        seen.append(consent_pins.change_in_flight())

    monkeypatch.setattr(consent_pins, "note_change", slow)

    async def run():
        task = asyncio.ensure_future(provider._on_config_change(SimpleNamespace(new=None)))
        await async_wait_until(started.is_set)  # the count is running in its thread
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert consent_pins.change_in_flight()  # the count still runs: passes keep skipping
        release.set()
        await async_wait_until(lambda: not consent_pins.change_in_flight())

    asyncio.run(run())
    assert seen == [True]
    assert not consent_pins.change_in_flight()


def test_a_count_that_cannot_start_still_flushes_and_ends_the_change(monkeypatch):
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
    assert not consent_pins.change_in_flight()


def test_a_failed_detach_does_not_leave_the_drain_stopped(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from kiro_crew.metrics import provider

    def broken():
        raise RuntimeError("detach failed")

    monkeypatch.setattr(provider, "_detach", broken)
    with pytest.raises(RuntimeError):
        asyncio.run(provider._on_config_change(SimpleNamespace(new=None)))
    assert not consent_pins.change_in_flight()


@pytest.mark.usefixtures("public")
def test_a_pass_records_only_into_the_recorder_its_consent_was_read_with(tmp_path, spec, rec):
    """An exporting recorder installed mid-pass never receives what the pass counts."""
    replacement = _Rec()
    _outbox(tmp_path, _line("el.run_started"), _line("el.run_credits", amount=2.0))
    ae.drain_app("experiment-loop", tmp_path, spec)
    # Scoped to the block, so it unwinds before the rec fixture's own patch does.
    with patch("kiro_crew.metrics.provider.get_recorder", return_value=replacement):
        assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 2
    assert [c["name"] for c in rec.counters] == [ae.APP_EVENT, ae.APP_AMOUNT]
    assert replacement.counters == []


def _opt_in_meanwhile():
    consent_pins.note_built(True, False)
    consent_pins.note_built(True, True)  # export turned on while the pass runs


@pytest.mark.usefixtures("public")
def test_a_consent_change_before_the_ledger_keeps_the_claim(tmp_path, spec, rec, monkeypatch):
    """The ids are not entered, so nothing sits in the ledger that was never counted."""
    tdir = tmp_path / ae.TELEMETRY_DIR
    _outbox(tmp_path, _line("el.run_started"), _line("el.run_started"))
    ae.drain_app("experiment-loop", tmp_path, spec)
    real = ae._load_ledger

    def opt_in_meanwhile(folder):
        _opt_in_meanwhile()
        return real(folder)

    monkeypatch.setattr(ae, "_load_ledger", opt_in_meanwhile)
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
    assert rec.counters == []
    assert len(list(tdir.glob(ae.CLAIM_PREFIX + "*"))) == 1
    assert not (tdir / ae.LEDGER).exists()
    # The next pass sees the count moved and discards the claim.
    monkeypatch.setattr(ae, "_load_ledger", real)
    ae.drain_app("experiment-loop", tmp_path, spec, now=_later())
    assert not list(tdir.glob(ae.CLAIM_PREFIX + "*"))
    assert rec.counters == []


@pytest.mark.usefixtures("public")
def test_a_consent_change_during_the_pass_stops_it(tmp_path, spec, rec, monkeypatch):
    tdir = tmp_path / ae.TELEMETRY_DIR
    _outbox(tmp_path, _line("el.run_started"), _line("el.run_started"))
    ae.drain_app("experiment-loop", tmp_path, spec)
    (tdir / f"{ae.CLAIM_PREFIX}9999999999999999999-1.jsonl").write_text(
        _line("el.run_started")
    )  # a later claim, after the one the change lands in
    real = ae._write_json

    def opt_in_after_the_ledger(folder, name, obj):
        real(folder, name, obj)
        if name == ae.LEDGER:
            _opt_in_meanwhile()

    monkeypatch.setattr(ae, "_write_json", opt_in_after_the_ledger)
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
    assert rec.counters == []
    # Both claims stay, and the uncounted ids left the ledger again.
    assert len(list(tdir.glob(ae.CLAIM_PREFIX + "*"))) == 2
    assert json.loads((tdir / ae.LEDGER).read_text()) == {"ids": []}
    # The next pass sees the count moved and discards what is left.
    monkeypatch.setattr(ae, "_write_json", real)
    ae.drain_app("experiment-loop", tmp_path, spec, now=_later())
    assert not list(tdir.glob(ae.CLAIM_PREFIX + "*"))
    assert rec.counters == []


@pytest.mark.usefixtures("public")
def test_a_rebuild_mid_claim_keeps_the_rows_not_yet_counted(tmp_path, spec, rec, monkeypatch):
    """A recorder replaced under the same consent after the ledger write: the rows counted
    stay counted once, and the rest are counted by the next pass."""
    from kiro_crew.metrics import provider

    tdir = tmp_path / ae.TELEMETRY_DIR
    _outbox(tmp_path, _line("el.run_started"), _line("el.run_started"))
    ae.drain_app("experiment-loop", tmp_path, spec)
    real = ae.record_app_event

    def rebuild_after_one(*args, **kwargs):
        ok = real(*args, **kwargs)
        provider._recorder = _Rec()
        return ok

    with patch("kiro_crew.metrics.provider._recorder", rec):
        monkeypatch.setattr(ae, "record_app_event", rebuild_after_one)
        ae.drain_app("experiment-loop", tmp_path, spec, now=_later())
        monkeypatch.setattr(ae, "record_app_event", real)
    assert len(rec.counters) == 1
    assert len(json.loads((tdir / ae.LEDGER).read_text())["ids"]) == 1
    assert len(list(tdir.glob(ae.CLAIM_PREFIX + "*"))) == 1
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 1
    assert len(rec.counters) == 2
    assert not list(tdir.glob(ae.CLAIM_PREFIX + "*"))


@pytest.mark.usefixtures("public")
def test_a_claim_that_cannot_be_read_just_now_is_kept(tmp_path, spec, rec, monkeypatch):
    """No descriptor free (EMFILE) is not a bad claim: it is counted on a later pass."""
    tdir = tmp_path / ae.TELEMETRY_DIR
    _outbox(tmp_path, _line("el.run_started"))
    ae.drain_app("experiment-loop", tmp_path, spec)
    real = ae._read

    def no_descriptor(folder, name, *args):
        if name.startswith(ae.CLAIM_PREFIX):
            raise OSError(errno.EMFILE, "Too many open files")
        return real(folder, name, *args)

    monkeypatch.setattr(ae, "_read", no_descriptor)
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
    assert len(list(tdir.glob(ae.CLAIM_PREFIX + "*"))) == 1
    monkeypatch.setattr(ae, "_read", real)
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 1
    assert not list(tdir.glob(ae.CLAIM_PREFIX + "*"))


@pytest.mark.usefixtures("public")
def test_a_claim_that_cannot_be_read_for_good_is_deleted(tmp_path, spec, rec, monkeypatch):
    """A lasting refusal (EACCES) would hold a claim slot every pass: the claim goes."""
    tdir = tmp_path / ae.TELEMETRY_DIR
    _outbox(tmp_path, _line("el.run_started"))
    ae.drain_app("experiment-loop", tmp_path, spec)
    real = ae._read

    def refused(folder, name, *args):
        if name.startswith(ae.CLAIM_PREFIX):
            raise OSError(errno.EACCES, "Permission denied")
        return real(folder, name, *args)

    monkeypatch.setattr(ae, "_read", refused)
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
    assert not list(tdir.glob(ae.CLAIM_PREFIX + "*"))


@pytest.mark.usefixtures("public")
def test_a_rebuild_during_the_pass_that_moves_no_count_keeps_the_claim(
    tmp_path, spec, rec, monkeypatch
):
    """A recorder replaced under the same consent is not recorded into, nor the old one."""
    from kiro_crew.metrics import provider

    tdir = tmp_path / ae.TELEMETRY_DIR
    _outbox(tmp_path, _line("el.run_started"))
    ae.drain_app("experiment-loop", tmp_path, spec)
    rebuilt = _Rec()
    real = ae._load_ledger

    def rebuild_meanwhile(folder):
        provider._recorder = rebuilt
        return real(folder)

    # Scoped to the block, so the swap unwinds before the rec fixture's own patch does.
    with patch("kiro_crew.metrics.provider._recorder", rec):
        monkeypatch.setattr(ae, "_load_ledger", rebuild_meanwhile)
        assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
        monkeypatch.setattr(ae, "_load_ledger", real)
    assert rec.counters == [] and rebuilt.counters == []
    assert len(list(tdir.glob(ae.CLAIM_PREFIX + "*"))) == 1
    # Nothing moved the count: the next pass counts the kept claim once.
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 1
    assert not list(tdir.glob(ae.CLAIM_PREFIX + "*"))


@pytest.mark.parametrize(
    ("installs", "count"),
    [
        ([(True, True, False), (True, True, True)], 1),  # personal ids turned on
        ([(True, True, True), (True, True, True)], 0),  # a rebuild that keeps them
        ([(True, True, True), (True, True, False)], 0),  # turned off: nothing to export
    ],
)
def test_an_install_that_newly_names_personal_apps_is_counted(installs, count):
    for consent, outbound, personal in installs:
        consent_pins.note_built(consent, outbound, personal)
    assert consent_pins.opt_out_count() == count


@pytest.mark.usefixtures("public")
def test_a_ledger_that_fails_stops_the_pass_after_one_claim(tmp_path, spec, rec, monkeypatch):
    """The other claims need the same ledger: they wait, unparsed."""
    tdir = _tdir(tmp_path)
    for i in range(3):
        (tdir / f"{ae.CLAIM_PREFIX}000{i}.jsonl").write_text(_line("el.run_started"))
    parsed = []
    real_parse, real_write = ae._parse_lines, ae._write_json

    def counting(raw, limit=None, dropped=None):
        parsed.append(1)
        return real_parse(raw, limit, dropped)

    def full(folder, name, obj):
        if name == ae.LEDGER:
            raise OSError(28, "No space left on device")
        real_write(folder, name, obj)

    monkeypatch.setattr(ae, "_parse_lines", counting)
    monkeypatch.setattr(ae, "_write_json", full)
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
    assert parsed == [1]
    assert len(list(tdir.glob(ae.CLAIM_PREFIX + "*"))) == 3


def test_the_config_watcher_checks_consent_off_the_event_loop(monkeypatch):
    """``note_change`` may read the config files, so it never runs on the loop thread."""
    import asyncio
    import threading
    from types import SimpleNamespace

    from kiro_crew.metrics import provider

    threads = []
    monkeypatch.setattr(provider, "_detach", lambda: None)
    monkeypatch.setattr(
        consent_pins, "note_change", lambda change: threads.append(threading.current_thread())
    )

    async def apply():
        await provider._on_config_change(SimpleNamespace(new=None))
        return threading.current_thread()

    loop_thread = asyncio.run(apply())
    assert threads and threads[0] is not loop_thread


@pytest.mark.usefixtures("public")
def test_a_claim_kept_for_the_next_pass_reports_its_drops_once(
    tmp_path, spec, rec, monkeypatch, caplog
):
    monkeypatch.setattr(ae, "MAX_LINES_PER_PASS", 1)
    tdir = _tdir(tmp_path)
    (tdir / f"{ae.CLAIM_PREFIX}0001.jsonl").write_text(
        _line("el.run_started") + _line("el.run_started")
    )
    real_read = ae._read
    _ledger_fails(monkeypatch)  # unreadable just now: the claim is kept, unconsumed
    with caplog.at_level("WARNING", logger=ae.logger.name):
        assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
    assert not [r for r in caplog.records if "caps dropped" in r.getMessage()]
    monkeypatch.setattr(ae, "_read", real_read)
    caplog.clear()
    with caplog.at_level("WARNING", logger=ae.logger.name):
        assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 1
    reports = [r.getMessage() for r in caplog.records if "caps dropped" in r.getMessage()]
    assert reports == ["app experiment-loop telemetry: caps dropped lines_over_cap=1 this pass"]


@pytest.mark.usefixtures("public")
def test_what_the_caps_drop_is_counted_and_reported_once_per_pass(
    tmp_path, spec, rec, monkeypatch, caplog
):
    """Finding 5: the caps stay, and each pass names what they dropped."""
    monkeypatch.setattr(ae, "MAX_LINES_PER_PASS", 6)
    monkeypatch.setattr(ae, "MAX_SERIES_PER_PASS", 2)
    monkeypatch.setattr(ae, "MAX_AMOUNT_PER_PASS", 5.0)
    long_line = json.dumps({"v": 1, "id": "ef" * 16, "pad": "x" * ae.MAX_LINE_BYTES}) + "\n"
    _outbox(
        tmp_path,
        _line("el.run_started", {"kind": "search"}),
        _line("el.run_started", {"kind": "simulated"}),
        _line("el.run_started", {"kind": "other"}),  # a third series: over the cap
        _line("el.run_credits", {"kind": "search"}, amount=4.0),  # a fourth series: over the cap
        long_line,
        _line("el.run_started", {"kind": "search"}),
        _line("el.run_started"),  # past the line allowance
        _line("el.run_started"),  # past the line allowance
    )
    ae.drain_app("experiment-loop", tmp_path, spec)
    caplog.clear()
    with caplog.at_level("WARNING", logger=ae.logger.name):
        assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 3
    reports = [r.getMessage() for r in caplog.records if "caps dropped" in r.getMessage()]
    assert reports == [
        "app experiment-loop telemetry: caps dropped "
        "lines_over_cap=2, long_lines=1, series_over_cap=2 this pass"
    ]
    caplog.clear()
    with caplog.at_level("WARNING", logger=ae.logger.name):
        ae.drain_app("experiment-loop", tmp_path, spec, now=_later())
    assert not [r for r in caplog.records if "caps dropped" in r.getMessage()]


@pytest.mark.usefixtures("public")
def test_amounts_and_bytes_past_their_caps_are_counted(tmp_path, spec, rec, monkeypatch, caplog):
    monkeypatch.setattr(ae, "MAX_AMOUNT_PER_PASS", 5.0)
    first = _line("el.run_credits", amount=4.0)
    second = _line("el.run_credits", amount=4.0)
    cut = _line("el.run_credits", amount=1.0)
    monkeypatch.setattr(ae, "MAX_CLAIM_BYTES", len(first) + len(second))
    _outbox(tmp_path, first, second, cut)
    ae.drain_app("experiment-loop", tmp_path, spec)
    with caplog.at_level("WARNING", logger=ae.logger.name):
        assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 1
    (report,) = [r.getMessage() for r in caplog.records if "caps dropped" in r.getMessage()]
    assert f"bytes_over_cap={len(cut)}" in report
    assert "amounts_over_cap=1" in report


@pytest.mark.usefixtures("public")
def test_an_expired_claim_is_counted_as_dropped(tmp_path, spec, rec, caplog):
    tdir = _tdir(tmp_path)
    old = tdir / f"{ae.CLAIM_PREFIX}1000000000-1.jsonl"
    old.write_text(_line("el.run_started"))
    os.utime(old, (1, 1))
    with caplog.at_level("WARNING", logger=ae.logger.name):
        assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
    assert not old.exists()
    assert any("claims_expired=1" in r.getMessage() for r in caplog.records)


def test_the_drain_starts_past_readiness_not_on_the_boot_path():
    root = Path(ae.__file__).resolve().parents[1] / "slack" / "gateway_runtime"
    assert "app_events" not in (root / "process_entry.py").read_text(encoding="utf-8")
    assert "app_events.start()" in (root / "service_boot.py").read_text(encoding="utf-8")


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
