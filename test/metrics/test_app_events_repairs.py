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


@pytest.mark.parametrize("minimum", ["", "0.19.9", "nonsense"])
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
    [(True, BLOCK, "0.20.0"), (True, BLOCK, "1.0.0"), (False, BLOCK, ""), (True, None, "")],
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


@pytest.mark.usefixtures("public")
@pytest.mark.parametrize("batch_size", [2, 3])
def test_recovered_slow_batch_gets_first_slot_after_budget_deferral(
    tmp_path, monkeypatch, spec, rec, batch_size  # noqa: F811 -- imported fixtures
):
    monkeypatch.setattr(ae, "MAX_LINES_PER_PASS", 2)
    monkeypatch.setattr(ae, "MAX_FILE_ATTEMPTS", 1)
    monkeypatch.setattr(ae, "SLOW_RETRY_PASSES", 2)
    ae.drain_app("experiment-loop", tmp_path, spec)
    batch = _publish(tmp_path, *[_line("el.run_started")] * batch_size, seq=1)
    read = ae._read

    def fail_batch(folder, name, *args):
        if name == batch.name:
            raise OSError(errno.EIO, "injected")
        return read(folder, name, *args)

    monkeypatch.setattr(ae, "_read", fail_batch)
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    monkeypatch.setattr(ae, "_read", read)
    for seq in (2, 3):
        _publish(tmp_path, _line("el.run_started"), seq=seq)
        assert ae.drain_app("experiment-loop", tmp_path, spec) == 1
    assert batch.exists()  # due retry was readable, but only one line slot remained
    key = ae.inbox_key(tmp_path)
    assert ae._DEFERRED[key] == batch.name
    _publish(tmp_path, _line("el.run_started"), seq=4)
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 2
    assert not batch.exists()  # first-file exception also handles an oversized batch
    assert key not in ae._DEFERRED
    ae._DEFERRED[key] = "gone.jsonl"
    ae._prune(set(), set())
    assert ae._DEFERRED == {}


@pytest.mark.usefixtures("public")
def test_failed_slow_retry_keeps_its_cooldown(tmp_path, monkeypatch, spec, rec):  # noqa: F811
    monkeypatch.setattr(ae, "MAX_FILE_ATTEMPTS", 1)
    monkeypatch.setattr(ae, "SLOW_RETRY_PASSES", 3)
    ae.drain_app("experiment-loop", tmp_path, spec)
    batch = _publish(tmp_path, _line("el.run_started"))
    read = ae._read
    tried = []

    def fail_batch(folder, name, *args):
        if name == batch.name:
            tried.append(name)
            raise OSError(errno.EIO, "injected")
        return read(folder, name, *args)

    monkeypatch.setattr(ae, "_read", fail_batch)
    ae.drain_app("experiment-loop", tmp_path, spec)
    for _ in range(2):
        ae.drain_app("experiment-loop", tmp_path, spec)
    assert len(tried) == 1
    ae.drain_app("experiment-loop", tmp_path, spec)
    assert len(tried) == 2
    ae.drain_app("experiment-loop", tmp_path, spec)
    assert len(tried) == 2


@pytest.mark.usefixtures("public")
@pytest.mark.parametrize("gate", ["admission", "identity"])
def test_known_opt_out_wipes_before_unknown_gates(tmp_path, monkeypatch, rec, gate):  # noqa: F811
    data = _listing(monkeypatch, tmp_path, {"telemetry": BLOCK})
    ae.drain_once()
    ae.drain_once()
    queued = _publish(data, _line("el.run_started"))
    if gate == "admission":
        monkeypatch.setattr(ae, "_admitted", lambda *args: None)
    else:
        monkeypatch.setattr(fu, "refresh_public_app_ids", lambda: None)
    monkeypatch.setattr(ae, "_recording_state", lambda: (False, "", 0, rec))
    ae.drain_once()
    assert _told(data) == {"v": 2, "recording": False}
    assert not queued.exists() and rec.counters == []


@pytest.mark.usefixtures("public")
def test_same_version_update_revision_voids_queued_rows(
    tmp_path, monkeypatch, spec, rec, caplog  # noqa: F811
):
    from types import SimpleNamespace

    meta = SimpleNamespace(
        name="experiment-loop",
        origin="registry",
        enabled=True,
        version="0.47.0",
        installedAt="2026-01-01T00:00:00Z",
        updatedAt="2026-01-01T00:00:00Z",
        sourceCommit="a" * 40,
    )
    monkeypatch.setattr(manager, "_read_installed", lambda *args, **kwargs: meta)
    ae.drain_app("experiment-loop", tmp_path, spec)
    old = _told(tmp_path)["epoch"]
    _publish(tmp_path, _line("el.run_started"))
    meta.sourceCommit = "b" * 40
    with caplog.at_level("WARNING", logger=ae.logger.name):
        assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert _told(tmp_path)["epoch"] != old and rec.counters == []
    assert "old_epoch=1" in caplog.text


@pytest.mark.usefixtures("public")
def test_an_activation_timestamp_keeps_queued_rows(tmp_path, monkeypatch, spec, rec):  # noqa: F811
    from types import SimpleNamespace

    meta = SimpleNamespace(
        name="experiment-loop",
        origin="registry",
        enabled=True,
        version="0.47.0",
        installedAt="2026-01-01T00:00:00Z",
        updatedAt="2026-01-01T00:00:00Z",
        sourceCommit="a" * 40,
    )
    monkeypatch.setattr(manager, "_read_installed", lambda *args, **kwargs: meta)
    ae.drain_app("experiment-loop", tmp_path, spec)
    old = _told(tmp_path)["epoch"]
    _publish(tmp_path, _line("el.run_started"))
    meta.updatedAt = "2026-01-02T00:00:00Z"  # disable, enable or a grant approval wrote it
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 1
    assert _told(tmp_path)["epoch"] == old and len(rec.counters) == 1


def test_rewrite_verdicts_are_reused_within_one_parse_only(monkeypatch):
    from kiro_crew.metrics import schema

    guard = schema.validate_attrs
    checked = []

    def counted(attrs, *args, **kwargs):
        checked.extend(attrs.values())
        return guard(attrs, *args, **kwargs)

    monkeypatch.setattr(schema, "validate_attrs", counted)
    block = {"events": {"e": {"attributes": {"a": ["same"], "b": ["same"]}}}}
    assert telemetry_block.parse(block)[1] == []
    assert checked.count("same") == 1
    assert telemetry_block.parse(block)[1] == []
    assert checked.count("same") == 2


def test_oversized_telemetry_stops_before_reading_later_attributes(monkeypatch):
    monkeypatch.setattr(telemetry_block, "MAX_TOTAL_VALUES", 1)
    block = {"events": {"e": {"attributes": {"a": ["x", "y"], "b": ["BAD VALUE"]}}}}
    parsed, errors = telemetry_block.parse(block)
    assert parsed is None
    assert errors == ["telemetry: more than 1 values in all"]


def test_public_label_redaction_is_cached_per_label(monkeypatch):
    from kiro_crew.metrics import schema

    checked = []
    guard = schema.validate_attrs

    def counted(attrs, *args, **kwargs):
        checked.extend(attrs.values())
        return guard(attrs, *args, **kwargs)

    monkeypatch.setattr(schema, "validate_attrs", counted)
    monkeypatch.setattr(fu, "_public_app_ids", {"r2-cache-probe": "1.0.0"})
    for _ in range(5):
        assert ae._label("r2-cache-probe") == "r2-cache-probe"
    assert checked.count("r2-cache-probe") == 1


def test_stale_epoch_documentation_describes_read_and_discard():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    for relative in (
        "docs/app-kit/manifest-reference.md",
        "docs/guides/telemetry-otlp-export.md",
        "docs/system-specs/modules/app-kit-platform.md",
        "docs/system-specs/modules/metrics.md",
    ):
        text = " ".join((root / relative).read_text().split())
        for stale in (
            "old one are deleted unread",
            "restart are deleted unread",
            "any other epoch are deleted unread",
            "is deleted unread too",
            "deletes lines of any other epoch unread",
        ):
            assert stale not in text, relative


@pytest.mark.parametrize("block", [False, {"events": {}}, {"events": {"e": {"unit": ""}}}])
@pytest.mark.parametrize("recording", [False, True])
def test_invalid_declaration_never_touches_app_owned_telemetry(
    tmp_path, monkeypatch, block, recording
):
    data = _listing(monkeypatch, tmp_path, {"telemetry": block})
    telemetry = data / ae.TELEMETRY_DIR
    inbox = telemetry / ae.INBOX
    inbox.mkdir(parents=True)
    own = {
        telemetry / ae.CONSENT: b"app-owned consent\x00\n",
        inbox / "notes.txt": b"keep notes\n",
        inbox / "1-ab12.jsonl": b"app-owned data\n",
    }
    for path, content in own.items():
        path.write_bytes(content)
    monkeypatch.setattr(ae, "_recording_state", lambda: (recording, "test", 0, object()))
    ae.drain_once()
    ae.drain_once()  # a second pass must not run the stray-file cleanup either
    assert all(path.exists() and path.read_bytes() == content for path, content in own.items())
    assert set(inbox.iterdir()) == {inbox / "notes.txt", inbox / "1-ab12.jsonl"}


@pytest.mark.usefixtures("public")
@pytest.mark.parametrize("scan_window", [3, 20])
def test_queue_overflow_evicts_oldest_given_up_files_before_new_files(
    tmp_path, monkeypatch, spec, rec, scan_window  # noqa: F811 -- imported fixtures
):
    monkeypatch.setattr(ae, "MAX_QUEUED_FILES", 3)
    monkeypatch.setattr(ae, "MAX_NAMES_SCANNED", scan_window)
    monkeypatch.setattr(ae, "MAX_FILE_ATTEMPTS", 1)
    ae.drain_app("experiment-loop", tmp_path, spec)
    old = [_publish(tmp_path, _line("el.run_started"), seq=i) for i in (1, 2, 3)]
    read = ae._read
    listing = ae._Folder.iter_names

    def ordered(folder):
        return iter(sorted(listing(folder)))

    def unread(folder, name, *args):
        if name in {path.name for path in old}:
            raise OSError(errno.EIO, "injected")
        return read(folder, name, *args)

    monkeypatch.setattr(ae._Folder, "iter_names", ordered)
    monkeypatch.setattr(ae, "_read", unread)
    ae.drain_app("experiment-loop", tmp_path, spec)
    fresh = [_publish(tmp_path, _line("el.run_started"), seq=i) for i in (4, 5)]
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 2
    assert not old[0].exists() and not old[1].exists() and old[2].exists()
    assert all(not path.exists() for path in fresh)
    key = ae.inbox_key(tmp_path)
    assert ae._GAVE_UP[key] == {old[2].name}
    assert set(ae._ATTEMPTS[key]) == {old[2].name}
    assert len(rec.counters) == 2


@pytest.mark.parametrize(
    "origin, shipped, admitted",
    [("builtin", True, True), ("registry", True, False), ("builtin", False, False)],
)
def test_event_admission_honors_only_shipped_builtin_signature_exemption(
    tmp_path, monkeypatch, origin, shipped, admitted
):
    from kiro_crew.apps import admission, execution
    from kiro_crew.apps.manager import InstalledApp

    manifest = AppManifest.from_dict(
        {
            "name": "builtin-demo",
            "version": "1.0.0",
            "displayName": "Demo",
            "description": "d",
            "telemetry": BLOCK,
        }
    )
    record = InstalledApp(name="builtin-demo", version="1.0.0", origin=origin)
    monkeypatch.setattr(manager, "_read_installed", lambda *args, **kwargs: record)
    monkeypatch.setattr(manager, "_app_activation_denied", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        execution, "shipped_builtin_app_root", lambda name: tmp_path if shipped else None
    )
    monkeypatch.setattr(
        admission,
        "load_app_admission_policy",
        lambda: admission.AppAdmissionPolicy(require_signature=True),
    )
    assert (
        admission.app_admission_denied("builtin-demo", manifest=manifest, action="boot") is not None
    )
    assert ae._admitted("builtin-demo", manifest) is admitted


@pytest.mark.usefixtures("public")
@pytest.mark.parametrize("drain_while_denied", [False, True])
def test_live_collector_policy_restoration_voids_queued_app_rows(
    tmp_path, monkeypatch, spec, rec, caplog, drain_while_denied  # noqa: F811
):
    from dataclasses import replace
    from types import SimpleNamespace

    from opentelemetry.sdk.metrics.export import MetricExportResult

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.metrics import otlp_governance
    from kiro_crew.platform import context, governance, policy_distribution
    from kiro_crew.platform.bootstrap import build_default_context

    def policy(allowed):
        return governance.parse_policy(
            {
                "version": 1,
                "boot": {"fail_closed": True},
                "capabilities": {
                    "telemetry": {"scopes": {"otlp_hosts": {"mode": "allow", "allow": [allowed]}}}
                },
            }
        )

    permitted = policy("collector.example")
    denied = policy("other.example")
    context.set_context(replace(build_default_context(KiroCrewConfig()), governance=permitted))
    monkeypatch.setattr(governance, "compose_installed_ceiling", lambda candidate: candidate)
    exporter = SimpleNamespace(export=lambda data, **kwargs: "sent")
    otlp_governance.gate_exporter(
        exporter,
        "https://collector.example/v1/metrics",
        lambda: context.current_context().governance,
    )
    from kiro_crew.metrics import app_consent

    app_consent.note_attached([SimpleNamespace(endpoint="https://collector.example/v1/metrics")])
    ae.drain_app("experiment-loop", tmp_path, spec)
    initial = _told(tmp_path)["epoch"]
    assert exporter.export("before") == "sent"
    policy_distribution.apply_ceiling(denied)
    assert exporter.export("denied") is MetricExportResult.FAILURE
    if drain_while_denied:
        ae.drain_app("experiment-loop", tmp_path, spec)
    _publish(tmp_path, _line("el.run_started"))
    policy_distribution.apply_ceiling(permitted)
    assert exporter.export("restored") == "sent"  # same exporter, no rebuild
    with caplog.at_level("WARNING", logger=ae.logger.name):
        assert ae.drain_app("experiment-loop", tmp_path, spec) == 0
    assert rec.counters == [] and _told(tmp_path)["epoch"] != initial
    assert "old_epoch=1" in caplog.text


@pytest.mark.usefixtures("public")
def test_an_allowlist_edit_that_keeps_every_attached_collector_keeps_queued_rows(
    tmp_path, monkeypatch, spec, rec  # noqa: F811
):
    from dataclasses import replace
    from types import SimpleNamespace

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.metrics import app_consent
    from kiro_crew.platform import context, governance, policy_distribution
    from kiro_crew.platform.bootstrap import build_default_context

    def policy(*allowed):
        return governance.parse_policy(
            {
                "version": 1,
                "boot": {"fail_closed": True},
                "capabilities": {
                    "telemetry": {
                        "scopes": {"otlp_hosts": {"mode": "allow", "allow": list(allowed)}}
                    }
                },
            }
        )

    context.set_context(
        replace(build_default_context(KiroCrewConfig()), governance=policy("collector.example"))
    )
    monkeypatch.setattr(governance, "compose_installed_ceiling", lambda candidate: candidate)
    app_consent.note_attached([SimpleNamespace(endpoint="https://collector.example/v1/metrics")])
    ae.drain_app("experiment-loop", tmp_path, spec)
    initial = _told(tmp_path)["epoch"]
    _publish(tmp_path, _line("el.run_started"))
    policy_distribution.apply_ceiling(policy("collector.example", "unused.example"))
    assert ae.drain_app("experiment-loop", tmp_path, spec) == 1
    assert _told(tmp_path)["epoch"] == initial and len(rec.counters) == 1


@pytest.mark.usefixtures("public")
@pytest.mark.parametrize("source", ["foreign", "issued", "previous-process", "another-app"])
def test_keep_data_uninstall_rewrites_only_this_apps_issued_epoch(
    tmp_path, monkeypatch, spec, rec, source  # noqa: F811
):
    import json

    from kiro_crew.metrics import app_consent

    app = "experiment-loop"
    data = _listing(monkeypatch, tmp_path, {"telemetry": BLOCK})
    ae.drain_once()
    ae.drain_once()
    consent = data / ae.TELEMETRY_DIR / ae.CONSENT
    if source == "foreign":
        consent.write_bytes(b'{ "v": 2, "recording": true, "epoch": "app-owned-epoch" }\n')
    elif source == "another-app":
        monkeypatch.setattr(fu, "_public_app_ids", {app: "0.47.0", "other-app": "0.47.0"})
        other = tmp_path / "other-app" / "data"
        other.mkdir(parents=True)
        ae.drain_app("other-app", other, spec)
        consent.write_bytes(json.dumps(_told(other)).encode())
    elif source == "previous-process":
        app_consent.reset_for_testing()
        with app_consent.publishing() as named:
            named({app}, lambda name: name)
    original = consent.read_bytes()
    monkeypatch.setattr(fu, "_public_app_ids", {})
    ae._forget_removed(lambda name: tmp_path / name)
    if source == "issued":
        assert json.loads(consent.read_bytes()) == {"v": 2, "recording": False}
    else:
        assert consent.read_bytes() == original


def test_policy_update_blocks_refresh_without_holding_lock_across_callbacks():
    from types import SimpleNamespace

    from kiro_crew.metrics import app_consent

    before = SimpleNamespace(controls={"capabilities.telemetry": "same", "apps": "before"})
    after = SimpleNamespace(controls={"capabilities.telemetry": "same", "apps": "after"})
    app_consent.note_built(True, True)
    app_consent.refresh()
    epoch = app_consent.current()[0]
    with app_consent.policy_changing(before, after):
        acquired = app_consent._lock.acquire(blocking=False)
        if acquired:
            app_consent._lock.release()
        assert acquired  # set_context invokes hooks which may read the recorder
        assert app_consent.current() is None
        app_consent.refresh()
        assert app_consent._epoch == epoch
        assert not app_consent._stale
    assert app_consent.current()[0] == epoch


@pytest.mark.usefixtures("public")
def test_failed_consent_write_claims_no_token_ownership(
    tmp_path, monkeypatch, spec, rec  # noqa: F811 -- imported fixtures
):
    from kiro_crew.metrics import app_consent

    def cannot_write(*args):
        raise OSError(errno.ENOSPC, "injected")

    monkeypatch.setattr(ae, "_write_consent", cannot_write)
    ae.drain_app("experiment-loop", tmp_path, spec)
    assert "experiment-loop" not in app_consent._issued
