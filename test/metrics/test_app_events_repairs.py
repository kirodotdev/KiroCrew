"""Regression cases for app telemetry attribution, consent, and recovery."""

import errno
import os

import pytest

from kiro_crew.apps import manager, store_origin, telemetry_block
from kiro_crew.apps.execution import UnreadDenial
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.metrics import app_events as ae
from kiro_crew.metrics import feature_usage as fu

from .test_app_events import (  # noqa: F401 -- shared fixtures
    BLOCK,
    _fresh_drain_state,
    _line,
    _publish,
    _told,
    public,
    rec,
    spec,
)
from .test_app_events_pool import _listing

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the app-event drain is POSIX only")


@pytest.mark.usefixtures("public")
@pytest.mark.parametrize("unread", [False, True])
def test_governance_refusal_stops_export_and_unread_holds_consent(
    tmp_path, monkeypatch, rec, unread  # noqa: F811 -- imported fixtures
):
    data = _listing(monkeypatch, tmp_path, {"telemetry": BLOCK})
    ae.drain_once()
    ae.drain_once()
    told = _told(data)
    assert told["recording"]
    queued = _publish(data, _line("el.run_started"))
    calls = []

    def refuse(name, *, fail_closed=False):
        calls.append(fail_closed)
        return UnreadDenial("policy unread") if unread else "governance refused"

    monkeypatch.setattr(manager, "_app_activation_denied", refuse)
    assert ae.drain_once() == 0
    assert calls == [True]
    assert rec.counters == [] and queued.exists()
    assert _told(data) == (told if unread else {"v": 2, "recording": False})


@pytest.mark.parametrize("delta, later", [(0.0, False), (0.9, False), (1.0, True)])
def test_catalog_in_install_second_is_inconclusive(delta, later):
    from datetime import datetime, timezone

    when = datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert store_origin._listed_after(when.isoformat(), when.timestamp() + delta) is later


@pytest.mark.usefixtures("public")
def test_given_up_file_recovers_without_displacing_new_files(
    tmp_path, monkeypatch, spec, rec  # noqa: F811 -- imported fixtures
):
    monkeypatch.setattr(ae, "MAX_FILE_ATTEMPTS", 1)
    monkeypatch.setattr(ae, "MAX_FILES_PER_PASS", 1)
    ae.drain_app("experiment-loop", tmp_path, spec)
    queued = _publish(tmp_path, _line("el.run_started"), seq=1)
    read = ae._read

    def fail_old(folder, name, *args):
        if name == queued.name:
            raise OSError(errno.EIO, "injected read error")
        return read(folder, name, *args)

    monkeypatch.setattr(ae, "_read", fail_old)
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    monkeypatch.setattr(ae, "_read", read)
    # The retry cadence is bounded, not a permanent skip. New files get first claim.
    for sequence in range(2, 42):
        fresh = _publish(tmp_path, _line("el.run_started"), seq=sequence)
        ae.drain_app("experiment-loop", tmp_path, spec)
        assert not fresh.exists()
    assert not queued.exists()
    assert len(rec.counters) == 41
    ae._prune(set(), set())
    assert ae._GAVE_UP == {} and ae._ATTEMPTS == {}


def test_a_public_id_the_recorder_rewrites_gets_no_token_or_point(
    tmp_path, monkeypatch, spec, rec  # noqa: F811 -- imported fixtures
):
    ids = store_origin.PublicAppIds(
        {"demo-app": "1.0.0"}, {"demo-app": "abcdefghij.abcdefghij.abcdefghij"}
    )
    monkeypatch.setattr(fu, "_public_app_ids", ids)
    assert ae._label("demo-app") is None
    ae.drain_app("demo-app", tmp_path, spec)
    assert _told(tmp_path) == {"v": 2, "recording": False}
    assert not ae.record_app_event("demo-app", spec, "el.run_started", recorder=rec)
    assert rec.counters == []


@pytest.mark.parametrize(
    "secret", ["secret pasted into a list", "abcdefghij.abcdefghij.abcdefghij"]
)
@pytest.mark.parametrize(
    "slot", ["value", "list-value", "event", "list", "attribute", "unknown", "event-unknown"]
)
def test_validation_errors_never_echo_rejected_content(secret, slot):
    if slot == "value":
        block = {"events": {"e": {"attributes": {"k": ["ok", secret]}}}}
    elif slot == "list-value":
        block = {
            "lists": {"values": ["ok", secret]},
            "events": {"e": {"attributes": {"k": "values"}}},
        }
    elif slot == "event":
        block = {"events": {secret: {"unit": "bad"}}}
    elif slot == "list":
        block = {"lists": {secret: ["ok"]}, "events": {"e": {}}}
    elif slot == "attribute":
        block = {"events": {"e": {"attributes": {secret: ["ok"]}}}}
    elif slot == "unknown":
        block = {"events": {"e": {}}, secret: True}
    else:
        block = {"events": {"e": {secret: True}}}
    parsed, errors = telemetry_block.parse(block)
    assert parsed is None and errors
    assert secret not in "\n".join(errors)
    if slot in ("value", "list-value"):
        assert any("[1]" in error for error in errors)


def test_an_explicit_empty_unit_is_not_a_count():
    parsed, errors = telemetry_block.parse({"events": {"e": {"unit": ""}}})
    assert parsed is None and errors


@pytest.mark.parametrize("minimum", ["", "0.18.9", "nonsense"])
def test_signed_telemetry_requires_the_signing_version_floor(minimum):
    manifest = AppManifest.from_dict(
        {
            "name": "demo-app",
            "version": "1.0.0",
            "displayName": "Demo",
            "description": "d",
            "signature": "test-signature",
            "minKiroCrewVersion": minimum,
            "telemetry": BLOCK,
        }
    )
    assert any("minKiroCrewVersion" in error for error in manifest.validate())


@pytest.mark.parametrize(
    "signed, block, minimum",
    [(True, BLOCK, "0.19.0"), (True, BLOCK, "1.0.0"), (False, BLOCK, ""), (True, None, "")],
)
def test_signing_version_floor_preserves_compatible_manifests(signed, block, minimum):
    manifest = AppManifest.from_dict(
        {
            "name": "demo-app",
            "version": "1.0.0",
            "displayName": "Demo",
            "description": "d",
            "signature": "test-signature" if signed else "",
            "minKiroCrewVersion": minimum,
            "telemetry": block,
        }
    )
    assert manifest.validate() == []


@pytest.mark.usefixtures("public")
def test_slow_retries_are_fair_when_the_oldest_files_stay_unreadable(
    tmp_path, monkeypatch, spec, rec  # noqa: F811 -- imported fixtures
):
    monkeypatch.setattr(ae, "MAX_FILE_ATTEMPTS", 1)
    monkeypatch.setattr(ae, "MAX_FILES_PER_PASS", 20)
    ae.drain_app("experiment-loop", tmp_path, spec)
    files = [_publish(tmp_path, _line("el.run_started"), seq=i) for i in range(1, 21)]
    attempts = []
    read = ae._read

    def unread(folder, name, *args):
        if name.endswith(".jsonl"):
            attempts.append(name)
            raise OSError(errno.EIO, "injected read error")
        return read(folder, name, *args)

    monkeypatch.setattr(ae, "_read", unread)
    ae.drain_app("experiment-loop", tmp_path, spec)
    attempts.clear()
    for _ in range(40):
        ae.drain_app("experiment-loop", tmp_path, spec)
    assert set(attempts) == {file.name for file in files}
    assert len(attempts) <= 40  # at most one slow retry each pass
