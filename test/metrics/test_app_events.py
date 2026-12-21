"""``kirocrew.app.event`` / ``.amount``: an app's declared usage events, drained from its outbox.

The manifest grammar (``apps/telemetry_block.py``), the fold to ``other``, the
once-only drain, the recorder-off path, and the destination rule that drops a hidden
personal app's points are each driven through the production functions, with the
recorder patched where a test reads what was recorded.
"""

from __future__ import annotations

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
    with patch("kiro_crew.metrics.provider.get_recorder", return_value=r):
        yield r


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
    with open(path, "a", encoding="utf-8") as fh:
        fh.writelines(lines)
    return path


def _later() -> float:
    return time.time() + ae.SETTLE_SECS + 1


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
    with patch("kiro_crew.metrics.provider.get_recorder", return_value=off):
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

    def flaky(raw, limit=None):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("poisoned")
        return real(raw, limit)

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

    def full(path, obj):
        if path.name == ae.LEDGER:
            raise OSError(28, "No space left on device")
        real(path, obj)

    monkeypatch.setattr(ae, "_write_json", full)
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
    monkeypatch.setattr(ae, "_write_json", real)
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 1
    assert len(rec.counters) == 1


@pytest.mark.usefixtures("public")
def test_a_ledger_that_cannot_be_opened_keeps_the_claim(tmp_path, spec, rec):
    _outbox(tmp_path, _line("el.run_started"))
    ae.drain_app("experiment-loop", tmp_path, spec)
    ledger = tmp_path / ae.TELEMETRY_DIR / ae.LEDGER
    ledger.mkdir()
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
    assert list((tmp_path / ae.TELEMETRY_DIR).glob(ae.CLAIM_PREFIX + "*"))
    ledger.rmdir()
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 1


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
    with patch("kiro_crew.metrics.provider.get_recorder", return_value=off):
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
    assert ae._claimed_at(future) <= time.time()
    odd = tdir / f"{ae.CLAIM_PREFIX}\u00b2-1.jsonl"
    odd.write_text(_line("el.run_started"))
    assert ae._claimed_at(odd) == odd.lstat().st_mtime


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
    with patch("kiro_crew.metrics.provider.get_recorder", return_value=off):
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

    def refuse(path, obj):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(ae, "_write_json", refuse)
    with patch("kiro_crew.metrics.provider.get_recorder", return_value=off):
        ae.drain_app("experiment-loop", tmp_path, spec)
    monkeypatch.setattr(ae, "_write_json", real)
    _outbox(tmp_path, _line("el.run_started"))  # the stale file still says true
    ae.drain_app("experiment-loop", tmp_path, spec)
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
    assert rec.counters == []


@pytest.mark.usefixtures("public")
def test_a_consent_file_that_cannot_be_read_now_deletes_nothing(tmp_path, spec, rec):
    tdir = _tdir(tmp_path, consent=False)
    (tdir / ae.CONSENT).mkdir()  # an open of it fails with an OSError, not "missing"
    claim = tdir / f"{ae.CLAIM_PREFIX}0001.jsonl"
    claim.write_text(_line("el.run_started"))
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later()) == 0
    assert claim.exists()


def test_the_spec_cache_keeps_only_fixed_size_keys(monkeypatch):
    monkeypatch.setattr(ae, "_SPECS", {})
    huge = {"events": {f"e{i}": {} for i in range(5000)}}
    assert ae._spec_of(huge) is None
    assert ae._spec_of(BLOCK) is not None
    assert {len(k) for k in ae._SPECS} == {64}


@pytest.mark.usefixtures("public")
def test_a_junction_at_the_telemetry_folder_is_left_alone(tmp_path, spec, rec, monkeypatch):
    from kiro_crew import platform_compat

    _outbox(tmp_path, _line("el.run_started"))
    tdir = tmp_path / ae.TELEMETRY_DIR
    real = platform_compat.is_link_or_junction
    monkeypatch.setattr(
        platform_compat,
        "is_link_or_junction",
        lambda p: Path(p) == tdir or real(p),
    )
    before = (tdir / ae.CONSENT).read_text()
    assert ae.drain_app("experiment-loop", tmp_path, spec, app_root=tmp_path) == 0
    assert ae.drain_app("experiment-loop", tmp_path, spec, now=_later(), app_root=tmp_path) == 0
    assert (tdir / ae.OUTBOX).exists()
    assert (tdir / ae.CONSENT).read_text() == before
    ae.stop_app(tmp_path, tmp_path)
    assert (tdir / ae.CONSENT).read_text() == before


@pytest.mark.usefixtures("public")
def test_a_pass_holds_both_folders_open(tmp_path, spec, rec, monkeypatch):
    from kiro_crew import platform_compat

    pinned = []
    real = platform_compat.pin_directory
    monkeypatch.setattr(
        platform_compat, "pin_directory", lambda p, **kw: pinned.append(Path(p)) or real(p, **kw)
    )
    ae.drain_app("experiment-loop", tmp_path, spec)
    assert pinned == [tmp_path, tmp_path / ae.TELEMETRY_DIR]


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
    ("namespaces", "sent"),
    [(frozenset(), []), (frozenset({"personal"}), ["personal.0123456789abcdef"])],
)
def test_a_hidden_personal_app_has_its_event_points_dropped_not_relabelled(
    namespaces, sent, monkeypatch
):
    monkeypatch.setattr("kiro_crew.apps.store_origin.edition_names_apps", lambda: True)
    monkeypatch.setattr(fu, "_personal_ids_wanted", True)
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
    # Another app metric is still sent, as ``private`` when the id is hidden.
    assert [a["Entity"] for a in keep.attrs(fu.APP_PRESENT)] == (sent or ["private"])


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
