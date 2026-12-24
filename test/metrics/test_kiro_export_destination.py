"""The Kiro telemetry destination the public build ships (``metrics/kiro_export.py``).

In the public, non-LTS build it exports whenever local recording is on, the
recording default included, with no acknowledgement waited for. What must keep
working, pinned here:

* An operator's own entries still need the written opt-in, and keep their place
  first (``TestWhoSends``, ``TestProvider``).
* Every off switch builds no reader (``TestWhoSends``).
* The Settings switch and ``kirocrew telemetry enable`` still turn recording on;
  only an operator entry makes them refuse (``TestSwitches``).
* An LTS build, CI runners and non-default homes do not list it; a policy
  ``otlp_hosts`` list can refuse its host (``TestProvider``).

The last test drives the real public provider and the real build against a
loopback receiver standing in for the endpoint.
"""

from __future__ import annotations

import dataclasses
import gzip
import hashlib
import http.server
import io
import json
import socketserver
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_crew import beacon, workload_identity
from kiro_crew.config.loader import KiroCrewConfig, TelemetryConfig
from kiro_crew.metrics import kiro_export
from kiro_crew.metrics import provider as pm
from kiro_crew.metrics.product_metrics import PRODUCT_METRICS
from kiro_crew.platform.defaults import DefaultTelemetryProvider

OPS = "https://collector.example.com/v1/metrics"

_ENV_VARS = (
    "KIROCREW_TELEMETRY",
    "KIROCREW_TELEMETRY_DISABLED",
    "DO_NOT_TRACK",
    "OTEL_EXPORTER_OTLP_HEADERS",
    "OTEL_EXPORTER_OTLP_METRICS_HEADERS",
    workload_identity.ENV_MODE,
    *beacon._CI_ENV_VARS,
)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A private data home, no telemetry or CI env vars, the destination on."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    for name in _ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(kiro_export, "_suppressed_for_tests", False)
    monkeypatch.setattr(kiro_export, "_session", None)
    monkeypatch.setattr(pm, "_telemetry_provider", DefaultTelemetryProvider)
    monkeypatch.setattr(pm, "_policy_ceiling", lambda: None)
    _write_config(tmp_path, {})
    pm.reset_for_testing()
    yield tmp_path
    pm.reset_for_testing()


def _write_config(home: Path, telemetry: dict, dashboard: "dict | None" = None) -> None:
    """Write *telemetry* (and *dashboard*, when given) as the whole config file."""
    doc: dict = {"telemetry": telemetry}
    if dashboard is not None:
        doc["dashboard"] = dashboard
    (home / "config.json").write_text(json.dumps(doc), encoding="utf-8")


def _built(monkeypatch, home: Path) -> "tuple[bool, list[str]]":
    """Run the real build; return (recording, names of the readers it built)."""
    built: list = []
    monkeypatch.setattr(pm, "_build_otlp_reader", lambda d, c, **_: built.append(d.name) or None)
    with patch.object(pm, "_default_metrics_dir", return_value=home / "metrics"):
        with patch("kiro_crew.sel.sel"):
            recording = pm.get_recorder().enabled
    return recording, built


class TestWhoSends:
    """One row per line of the table in docs/guides/telemetry-otlp-export.md."""

    def test_a_new_install_exports_with_no_acknowledgement(self, home, monkeypatch):
        assert _built(monkeypatch, home) == (True, [kiro_export.DESTINATION_NAME])

    @pytest.mark.parametrize("ack", [0, 2, 3, 4])
    def test_a_stored_acknowledgement_changes_nothing(self, home, monkeypatch, ack):
        """Configs written by builds that showed a dashboard notice still load."""
        dashboard = {"privacy_acked": False, "privacy_ack_version": ack}
        dashboard["kiro_telemetry_ack_version"] = ack
        _write_config(home, {}, dashboard)
        assert _built(monkeypatch, home) == (True, [kiro_export.DESTINATION_NAME])

    def test_an_upgrade_with_the_heartbeat_on_exports(self, home, monkeypatch):
        _write_config(home, {"beacon_enabled": True})
        assert _built(monkeypatch, home) == (True, [kiro_export.DESTINATION_NAME])

    def test_an_upgrade_with_the_heartbeat_off_records_nothing(self, home, monkeypatch):
        _write_config(home, {"beacon_enabled": False})
        assert _built(monkeypatch, home) == (False, [])

    def test_a_written_true_exports(self, home, monkeypatch):
        _write_config(home, {"enabled": True})
        assert _built(monkeypatch, home) == (True, [kiro_export.DESTINATION_NAME])

    def test_the_env_opt_in_exports(self, home, monkeypatch):
        monkeypatch.setenv("KIROCREW_TELEMETRY", "1")
        assert _built(monkeypatch, home) == (True, [kiro_export.DESTINATION_NAME])

    @pytest.mark.parametrize("value", [False, "true", 1, None])
    def test_a_written_false_or_non_bool_records_nothing(self, home, monkeypatch, value):
        _write_config(home, {"enabled": value})
        assert _built(monkeypatch, home) == (False, [])

    @pytest.mark.parametrize(
        ("name", "value"), [("DO_NOT_TRACK", "1"), ("KIROCREW_TELEMETRY", "0")]
    )
    def test_an_env_opt_out_wins(self, home, monkeypatch, name, value):
        _write_config(home, {"enabled": True})
        monkeypatch.setenv(name, value)
        assert _built(monkeypatch, home) == (False, [])

    def test_ci_records_but_does_not_list_or_export_it(self, home, monkeypatch):
        monkeypatch.setenv("CI", "true")
        assert _built(monkeypatch, home) == (True, [])

    def test_an_operator_entry_still_needs_the_written_opt_in(self, home, monkeypatch):
        _write_config(home, {"otlp_endpoints": [{"name": "ops", "endpoint": OPS}]})
        assert _built(monkeypatch, home) == (True, [kiro_export.DESTINATION_NAME])

    def test_with_the_written_opt_in_the_operator_entry_is_built_first(self, home, monkeypatch):
        _write_config(home, {"enabled": True, "otlp_endpoints": [{"name": "ops", "endpoint": OPS}]})
        assert _built(monkeypatch, home) == (True, ["ops", kiro_export.DESTINATION_NAME])

    def test_the_rebuild_fingerprint_ignores_the_dashboard_section(self, home):
        before = pm._endpoints_key(TelemetryConfig())
        _write_config(home, {}, {"privacy_ack_version": 4, "kiro_telemetry_ack_version": 4})
        assert pm._endpoints_key(TelemetryConfig()) == before


class TestSwitches:
    def test_the_built_in_destination_does_not_refuse_the_enable(self, home):
        assert pm.otlp_egress_active(TelemetryConfig()) is True
        assert kiro_export.egress_needs_written_opt_in(TelemetryConfig()) is False

    def test_an_operator_entry_still_refuses_it(self, home):
        cfg = TelemetryConfig(otlp_endpoints=[{"name": "ops", "endpoint": OPS}])
        assert kiro_export.egress_needs_written_opt_in(cfg) is True

    def test_the_collection_status_reports_it(self, home):
        from kiro_crew.dashboard.handlers.telemetry import _telemetry_cfg

        state = _telemetry_cfg()
        assert state.otlp_configured is True
        assert state.enable_refused is False
        # The operator opt-in; the built-in destination is named by its row.
        assert state.export_permitted is False
        assert state.otlp_destinations == (
            {"name": "kiro-telemetry", "source": "provider", "locked": True},
        )

    def test_a_kept_recorder_discloses_its_kiro_export(self, home, monkeypatch):
        """Consent unreadable keeps the live recorder; its export must still show."""
        monkeypatch.setattr(pm, "_built_consent", True)
        monkeypatch.setattr(pm, "_built_outbound", False)
        monkeypatch.setattr(kiro_export, "_last_build_kept", True)
        assert pm.live_recorder_state() == (True, True)
        monkeypatch.setattr(kiro_export, "_last_build_kept", False)
        assert pm.live_recorder_state() == (True, False)

    def test_a_build_records_whether_it_kept_it(self, home, monkeypatch):
        _built(monkeypatch, home)
        assert kiro_export.last_build_kept() is True
        pm.reset_for_testing()
        monkeypatch.setenv("CI", "true")
        _built(monkeypatch, home)
        assert kiro_export.last_build_kept() is False

    def test_cli_enable_turns_recording_on_and_names_it(self, home, monkeypatch, capsys):
        """It writes the two switches and records no acknowledgement."""
        import argparse

        from kiro_crew import cli_commands as cc

        monkeypatch.setattr(beacon, "is_governance_pinned_off", lambda **kw: False)
        _write_config(home, {"enabled": False})
        cc._telemetry(argparse.Namespace(telemetry_action="enable"))
        stored = json.loads((home / "config.json").read_text(encoding="utf-8"))
        assert stored["telemetry"] == {"enabled": True, "beacon_enabled": True}
        assert "dashboard" not in stored
        assert "sent to Kiro telemetry" in capsys.readouterr().out

    def test_cli_enable_beside_a_waiting_collector_names_the_kiro_export(
        self, home, monkeypatch, capsys
    ):
        import argparse

        from kiro_crew import cli_commands as cc

        monkeypatch.setattr(beacon, "is_governance_pinned_off", lambda **kw: False)
        _write_config(home, {"otlp_endpoints": [{"name": "ops", "endpoint": OPS}]})
        cc._telemetry(argparse.Namespace(telemetry_action="enable"))
        out = capsys.readouterr().out
        assert "nothing is exported until" in out
        assert "Product usage metrics are sent to Kiro telemetry" in out


class TestNotice:
    """The start-up line is a disclosure, never a gate on this destination."""

    def test_a_start_names_it_and_stamps_it(self, home):
        from kiro_crew.metrics import notice

        out = io.StringIO()
        assert notice.maybe_print_notice(stream=out) is True
        assert out.getvalue().strip() == notice.NOTICE_TEXT_KIRO
        assert notice.stamped_version() == beacon.PRIVACY_NOTICE_VERSION
        assert notice.maybe_print_notice(stream=io.StringIO()) is False

    def test_export_does_not_wait_for_the_line(self, home, monkeypatch):
        from kiro_crew.metrics import notice

        assert notice.stamped_version() == 0
        assert _built(monkeypatch, home) == (True, [kiro_export.DESTINATION_NAME])

    def test_a_failed_print_still_stamps_and_exports(self, home, monkeypatch):
        from kiro_crew.metrics import notice

        class _Closed:
            def write(self, _text):
                raise BrokenPipeError

            def flush(self):
                raise BrokenPipeError

        assert notice.maybe_print_notice(stream=_Closed()) is True
        assert _built(monkeypatch, home) == (True, [kiro_export.DESTINATION_NAME])

    def test_the_local_only_line_where_it_is_not_listed(self, home, monkeypatch):
        from kiro_crew.metrics import notice

        monkeypatch.setenv("CI", "true")
        out = io.StringIO()
        assert notice.maybe_print_notice(stream=out) is True
        assert out.getvalue().strip() == notice.NOTICE_TEXT

    def test_an_older_stamp_prints_again(self, home):
        from kiro_crew.metrics import notice

        (home / notice.NOTICE_STAMP_FILE).write_text("1\n")
        assert notice.maybe_print_notice(stream=io.StringIO()) is True

    def test_a_current_stored_acknowledgement_counts_as_told(self, home):
        from kiro_crew.metrics import notice

        _write_config(home, {}, {"privacy_ack_version": beacon.PRIVACY_NOTICE_VERSION})
        assert notice.maybe_print_notice(stream=io.StringIO()) is False

    @pytest.mark.parametrize("value", [False, None])
    def test_recording_off_prints_nothing(self, home, value):
        """A written false (an older build's default included) stays off, unasked."""
        from kiro_crew.metrics import notice

        _write_config(home, {"enabled": value})
        out = io.StringIO()
        assert notice.maybe_print_notice(stream=out) is False
        assert out.getvalue() == ""
        stored = json.loads((home / "config.json").read_text(encoding="utf-8"))
        assert stored["telemetry"]["enabled"] is value

    def test_the_removed_gates_are_gone(self):
        from kiro_crew.metrics import notice

        for name in ("notice_shown", "off_offer_due", "NOTICE_VERSION"):
            assert not hasattr(kiro_export, name)
        for name in ("KIRO_NOTICE_STAMP_FILE", "OFFER_TEXT", "OFFER_STAMP_FILE"):
            assert not hasattr(notice, name)


class TestProvider:
    def test_it_follows_the_operator_entries_and_is_narrowed(self, home):
        dests = DefaultTelemetryProvider().otlp_destinations(TelemetryConfig(otlp_endpoint=OPS))
        assert [d.name for d in dests] == ["telemetry.otlp_endpoint", "kiro-telemetry"]
        kiro = dests[1]
        assert kiro.endpoint == kiro_export.ENDPOINT
        assert kiro.allow == PRODUCT_METRICS
        # No install id in this fresh home yet, so no machineId (TestIdentity).
        assert dict(kiro.point_attributes) == {"ClientType": "kiro-crew"}
        assert "service.instance.id" not in kiro.resource_allow
        assert "os.type" not in kiro.resource_allow
        assert not any(key.startswith("host.") for key in kiro.resource_allow)
        assert kiro.process_env_credentials is False
        assert kiro.headers_env == {}

    def test_an_operator_entry_with_its_name_is_not_it(self, home):
        cfg = TelemetryConfig(otlp_endpoints=[{"name": "kiro-telemetry", "endpoint": OPS}])
        rows = pm.otlp_egress_listing(cfg)
        assert [(r.destination.name, kiro_export.is_builtin(r.destination)) for r in rows] == [
            ("kiro-telemetry", False),
            ("kiro-telemetry", True),
        ]

    def test_the_disclosure_names_it_as_included_by_the_build(self, home):
        rows = pm.otlp_egress_listing(TelemetryConfig())
        assert [(r.destination.name, r.source, r.locked) for r in rows] == [
            ("kiro-telemetry", "provider", True)
        ]

    def test_telemetry_status_names_it(self, home):
        from kiro_crew.cli_commands import _format_recording_status

        text = _format_recording_status(KiroCrewConfig.load())
        assert "Collectors:  kiro-telemetry (included by this build)" in text
        assert "also sent to the metrics destination" in text

    def test_the_switch_help_names_it(self):
        """The help the config schema serves for both switches names the export."""
        helps = {f.name: f.metadata["help"] for f in dataclasses.fields(TelemetryConfig)}
        assert "Kiro telemetry" in helps["enabled"]
        assert "no network egress" not in helps["enabled"]
        assert "Kiro telemetry" in helps["beacon_enabled"]

    @pytest.mark.parametrize("hidden_by", ["ci", "lts", "tests"])
    def test_it_is_not_listed_where_it_must_not_send(self, home, monkeypatch, hidden_by):
        if hidden_by == "ci":
            monkeypatch.setenv("GITHUB_ACTIONS", "true")
        elif hidden_by == "lts":
            monkeypatch.setattr("kiro_crew.edition.EDITION", "lts")
        else:
            monkeypatch.setattr(kiro_export, "_suppressed_for_tests", True)
        assert kiro_export.destinations() == ()
        assert DefaultTelemetryProvider().otlp_destinations(TelemetryConfig()) == ()

    def test_a_non_default_home_gets_it(self, home):
        """A dev home, a pod or a worktree preview exports like any other home."""
        assert beacon.is_default_home() is False
        assert [d.name for d in kiro_export.destinations()] == ["kiro-telemetry"]

    def test_an_lts_policy_collector_is_the_only_destination(self, home, monkeypatch):
        from kiro_crew import edition_locks
        from kiro_crew.platform import context as pc
        from kiro_crew.platform.governance import parse_policy

        admin = "https://otel.corp.example/v1/metrics"
        monkeypatch.setattr("kiro_crew.edition.EDITION", "lts")
        edition_locks.reset_logged()
        ctx = SimpleNamespace(
            governance=parse_policy(
                {
                    "version": 1,
                    "boot": {"fail_closed": True},
                    "capabilities": {"telemetry": {"enabled": True, "otlp_endpoint": admin}},
                }
            )
        )
        monkeypatch.setattr(pc, "current_context", lambda: ctx)
        monkeypatch.setattr(pm, "current_context", lambda: ctx)
        monkeypatch.setattr(pm, "_policy_ceiling", lambda: ctx.governance)
        with patch("kiro_crew.sel.sel"):
            dests = pm._otlp_destinations(TelemetryConfig())
        assert [(d.name, d.endpoint) for d in dests] == [("policy", admin)]
        edition_locks.reset_logged()

    def test_a_policy_host_list_can_refuse_it(self, home, monkeypatch):
        from kiro_crew.platform.governance import parse_policy

        ceiling = parse_policy(
            {
                "version": 1,
                "boot": {"fail_closed": True},
                "capabilities": {
                    "telemetry": {
                        "scopes": {
                            "otlp_hosts": {"mode": "allow", "allow": ["collector.example.com"]}
                        }
                    }
                },
            }
        )
        monkeypatch.setattr(pm, "_policy_ceiling", lambda: ceiling)
        with patch("kiro_crew.sel.sel"):
            dests = pm._otlp_destinations(TelemetryConfig(otlp_endpoint=OPS), ceiling)
        assert [d.name for d in dests] == ["telemetry.otlp_endpoint"]

    def test_the_session_is_built_once(self, home):
        first = kiro_export.destinations()[0].session
        assert kiro_export.destinations()[0].session is first


class TestIdentity:
    @pytest.fixture
    def install_id(self, monkeypatch):
        monkeypatch.setattr(beacon, "install_id", lambda create=True: "a" * 32)
        return hashlib.sha256(
            ("kirocrew-metrics-machine-id-v1:" + "a" * 32).encode("utf-8")
        ).hexdigest()

    def test_only_the_machine_id_is_sent(self, home, install_id):
        assert kiro_export.identity_headers() == {"x-kiro-machineid": install_id}

    def test_the_points_carry_the_header_hash(self, home, install_id):
        """The endpoint does not copy the header onto stored points; a point with
        no identity is dropped downstream, so the same hash rides on each point."""
        (dest,) = kiro_export.destinations()
        assert dict(dest.point_attributes) == {"ClientType": "kiro-crew", "machineId": install_id}
        assert (
            dest.point_attributes["machineId"] == kiro_export.identity_headers()["x-kiro-machineid"]
        )

    def test_it_is_still_builtin_when_the_install_id_appears_later(self, home, monkeypatch):
        """A descriptor from before the id was minted and one from after are one
        destination; an operator entry of the same name still is not."""
        monkeypatch.setattr(beacon, "install_id", lambda create=True: "")
        (before,) = kiro_export.destinations()
        assert "machineId" not in before.point_attributes
        monkeypatch.setattr(beacon, "install_id", lambda create=True: "a" * 32)
        (after,) = kiro_export.destinations()
        assert "machineId" in after.point_attributes
        assert before != after
        assert kiro_export.is_builtin(before) and kiro_export.is_builtin(after)
        monkeypatch.setattr(beacon, "install_id", lambda create=True: "")
        assert kiro_export.is_builtin(after)
        cfg = TelemetryConfig(otlp_endpoints=[{"name": "kiro-telemetry", "endpoint": OPS}])
        operator = pm.otlp_egress_listing(cfg)[0].destination
        assert not kiro_export.is_builtin(operator)
        assert not kiro_export.is_builtin(None)

    def test_a_stored_sign_in_is_never_sent(self, home, monkeypatch, install_id):
        from kiro_crew.auth.store import KasToken, TokenStore

        token = KasToken(
            access_token="tok",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            provider="BuilderId",
            identity="builder_id",
        )
        monkeypatch.setattr(TokenStore, "resolve", lambda self: token)
        assert kiro_export.identity_headers() == {"x-kiro-machineid": install_id}

    def test_no_install_id_sends_nothing(self, home, monkeypatch):
        monkeypatch.setattr(beacon, "install_id", lambda create=True: "")
        assert kiro_export.identity_headers() == {}
        session = kiro_export.build_session()
        with patch("requests.Session.send") as send:
            response = session.post(kiro_export.ENDPOINT, data=b"x")
        assert response.status_code == 401
        send.assert_not_called()

    def test_another_url_is_never_sent(self, home, install_id):
        session = kiro_export.build_session()
        with patch("requests.Session.send") as send:
            response = session.post(OPS, data=b"x")
        assert response.status_code == 401
        send.assert_not_called()


def _sign_in(identity: str, provider: str, start_url: str = ""):
    from kiro_crew.auth.store import KasToken

    return KasToken(
        access_token="tok",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        provider=provider,
        identity=identity,
        refresh_token="rt",
        profile_arn="arn:aws:codewhisperer:us-east-1:1:profile/x",
        extra={"start_url": start_url} if start_url else {},
    )


COMPANY_IDC = ("identity_center", "Enterprise", "https://acme.awsapps.com/start")
OPTED_OUT = {"isContentCollectionOptIn": "false"}


class TestOrganizationSignIn:
    """``isContentCollectionOptIn=false`` follows the active sign-in: the vault's, or
    kiro-cli's while the vault holds none."""

    @pytest.fixture
    def store(self, home, monkeypatch):
        from kiro_crew.auth.bridge import default_token_store

        monkeypatch.setattr(kiro_export, "_sign_in_read", None)
        return default_token_store()

    @pytest.mark.parametrize(
        ("sign_in", "expected"),
        [
            (COMPANY_IDC, OPTED_OUT),
            (("external_idp", "ExternalIdp"), OPTED_OUT),
            (("identity_center", "Enterprise", "https://amzn.awsapps.com/start"), {}),
            (("builder_id", "BuilderId"), {}),
            (("social", "Google"), {}),
            (("social", "Github"), {}),
        ],
    )
    def test_only_an_organizations_sign_in_is_marked(self, store, sign_in, expected):
        store.save(_sign_in(*sign_in))
        assert kiro_export.sign_in_attributes() == expected

    def test_no_sign_in_is_not_marked(self, store):
        assert kiro_export.sign_in_attributes() == {}

    def test_an_identity_center_sign_in_with_no_start_url_is_not_marked(self, store):
        """It cannot be told apart from Amazon's own start URL: left unchanged."""
        store.save(_sign_in("identity_center", "Enterprise"))
        assert kiro_export.sign_in_attributes() == {}

    def test_a_sign_in_change_applies_at_the_next_read(self, store):
        store.save(_sign_in(*COMPANY_IDC))
        assert kiro_export.sign_in_attributes() == OPTED_OUT
        store.delete("identity_center")
        store.save(_sign_in("builder_id", "BuilderId"))
        assert kiro_export.sign_in_attributes() == {}
        store.save(_sign_in("external_idp", "ExternalIdp"))
        assert kiro_export.sign_in_attributes() == OPTED_OUT
        store.delete("external_idp")
        store.delete("builder_id")
        assert kiro_export.sign_in_attributes() == {}

    def test_an_unchanged_vault_is_not_read_again(self, store, monkeypatch):
        from kiro_crew.auth import bridge

        store.save(_sign_in(*COMPANY_IDC))
        assert kiro_export.sign_in_attributes() == OPTED_OUT
        monkeypatch.setattr(bridge, "vault_identity_claims", lambda: pytest.fail("vault read"))
        assert kiro_export.sign_in_attributes() == OPTED_OUT

    def test_an_unreadable_vault_is_retried_without_a_store_write(
        self, store, monkeypatch, manual_clock
    ):
        from kiro_crew.auth import bridge

        manual_clock.install(monkeypatch, kiro_export, time=False, datetime=True)
        store.save(_sign_in(*COMPANY_IDC))
        stamp = store.write_stamp()
        with patch.object(
            bridge, "vault_identity_claims", wraps=bridge.vault_identity_claims
        ) as read:
            read.side_effect = lambda: ("", {})
            assert kiro_export.sign_in_attributes() == {}
            read.assert_called_once()
            read.side_effect = None
            manual_clock.advance(59)
            assert kiro_export.sign_in_attributes() == {}
            read.assert_called_once()
            manual_clock.advance(1)
            assert kiro_export.sign_in_attributes() == OPTED_OUT
            assert read.call_count == 2
            manual_clock.advance(120)
            assert kiro_export.sign_in_attributes() == OPTED_OUT
            assert read.call_count == 2
        assert store.write_stamp() == stamp

    def test_the_descriptor_reads_it_at_each_export(self, home):
        (dest,) = kiro_export.destinations()
        assert dest.point_attributes_now is kiro_export.sign_in_attributes
        assert kiro_export.is_builtin(dest)

    def test_recording_off_builds_no_reader_for_an_organizations_sign_in(
        self, store, monkeypatch, home
    ):
        store.save(_sign_in(*COMPANY_IDC))
        _write_config(home, {"enabled": False})
        assert _built(monkeypatch, home) == (False, [])

    # ── kiro-cli's sign-in, used while the vault holds none ──

    @pytest.fixture
    def kiro_cli(self, tmp_path, monkeypatch):
        """Write a kiro-cli store with one token row under *key*; return its path."""
        import sqlite3

        from kiro_crew import lts_sign_in

        path = tmp_path / "kiro-cli" / "data.sqlite3"
        monkeypatch.setattr(lts_sign_in, "_kiro_cli_store", lambda: path)

        def save(key: str, start_url: str = "") -> Path:
            path.parent.mkdir(parents=True, exist_ok=True)
            expires = datetime.now(timezone.utc) + timedelta(hours=1)
            row = {"access_token": "cli", "expires_at": expires.isoformat()}
            if start_url:
                row["start_url"] = start_url
            con = sqlite3.connect(path)
            con.execute("CREATE TABLE auth_kv (key TEXT PRIMARY KEY, value TEXT)")
            con.execute("INSERT INTO auth_kv VALUES (?, ?)", (key, json.dumps(row)))
            con.commit()
            con.close()
            return path

        return save

    def test_a_company_idp_sign_in_through_kiro_cli_is_marked(self, store, kiro_cli):
        kiro_cli("kirocli:external-idp:token")
        assert kiro_export.sign_in_attributes() == OPTED_OUT

    @pytest.mark.parametrize(
        ("start_url", "expected"),
        [
            ("https://acme.awsapps.com/start", OPTED_OUT),
            ("", {}),
            ("https://view.awsapps.com/start", {}),
            ("https://view.awsapps.com/start/#/", {}),
            ("https://amzn.awsapps.com/start", {}),
            ("https://amzn.awsapps.com/start/#/", {}),
        ],
    )
    def test_a_kiro_cli_sso_sign_in_is_marked_only_on_a_company_start_url(
        self, store, kiro_cli, start_url, expected
    ):
        """kiro-cli's rules: no start URL or Builder ID's is Builder ID; Amazon's is Amazon's."""
        kiro_cli("kirocli:odic:token", start_url)
        assert kiro_export.sign_in_attributes() == expected

    def test_an_unreadable_kiro_cli_store_is_not_marked(self, store, kiro_cli):
        kiro_cli("kirocli:external-idp:token").write_bytes(b"not a database")
        assert kiro_export.sign_in_attributes() == {}

    def test_a_failed_kiro_cli_read_is_retried_without_a_store_write(
        self, store, kiro_cli, monkeypatch, manual_clock
    ):
        from kiro_crew import lts_sign_in

        manual_clock.install(monkeypatch, lts_sign_in, time=False, datetime=True)
        manual_clock.install(monkeypatch, kiro_export, time=False, datetime=True)
        kiro_cli("kirocli:external-idp:token")
        vault_stamp = store.write_stamp()
        cli_stamp = kiro_export._kiro_cli_store_stamp()
        with patch.object(
            lts_sign_in, "_read_kiro_cli_entry", wraps=lts_sign_in._read_kiro_cli_entry
        ) as read:
            read.side_effect = OSError("audit unavailable")
            assert kiro_export.sign_in_attributes() == {}
            read.assert_called_once()
            read.side_effect = None
            manual_clock.advance(59)
            assert kiro_export.sign_in_attributes() == {}
            read.assert_called_once()
            manual_clock.advance(1)
            assert kiro_export.sign_in_attributes() == OPTED_OUT
            assert read.call_count == 2
            manual_clock.advance(120)
            assert kiro_export.sign_in_attributes() == OPTED_OUT
            assert read.call_count == 2
        assert store.write_stamp() == vault_stamp
        assert kiro_export._kiro_cli_store_stamp() == cli_stamp

    def test_a_vault_sign_in_wins_over_kiro_cli(self, store, kiro_cli, monkeypatch):
        from kiro_crew import lts_sign_in

        kiro_cli("kirocli:external-idp:token")
        store.save(_sign_in("builder_id", "BuilderId"))
        monkeypatch.setattr(
            lts_sign_in, "_read_kiro_cli_entry", lambda: pytest.fail("kiro-cli read")
        )
        assert kiro_export.sign_in_attributes() == {}

    def test_kiro_cli_selection_is_read_again_at_its_expiry_margin(
        self, store, kiro_cli, monkeypatch, manual_clock
    ):
        import sqlite3

        from kiro_crew import lts_sign_in

        manual_clock.install(monkeypatch, lts_sign_in, time=False, datetime=True)
        manual_clock.install(monkeypatch, kiro_export, time=False, datetime=True)
        path = kiro_cli("kirocli:odic:token")
        con = sqlite3.connect(path)
        try:
            for key, seconds in (
                ("kirocli:odic:token", 120),
                ("kirocli:external-idp:token", 3600),
            ):
                expires = manual_clock.now(timezone.utc) + timedelta(seconds=seconds)
                con.execute(
                    "INSERT OR REPLACE INTO auth_kv VALUES (?, ?)",
                    (key, json.dumps({"access_token": "cli", "expires_at": expires.isoformat()})),
                )
            con.commit()
        finally:
            con.close()
        vault_stamp = store.write_stamp()
        cli_stamp = kiro_export._kiro_cli_store_stamp()
        with patch.object(
            lts_sign_in, "_read_kiro_cli_entry", wraps=lts_sign_in._read_kiro_cli_entry
        ) as read:
            assert kiro_export.sign_in_attributes() == {}
            read.assert_called_once()
            manual_clock.advance(59)
            assert kiro_export.sign_in_attributes() == {}
            read.assert_called_once()
            manual_clock.advance(31)
            assert kiro_export.sign_in_attributes() == OPTED_OUT
            assert read.call_count == 2
            assert kiro_export.sign_in_attributes() == OPTED_OUT
            assert read.call_count == 2
        assert store.write_stamp() == vault_stamp
        assert kiro_export._kiro_cli_store_stamp() == cli_stamp

    def test_an_unchanged_kiro_cli_store_is_not_read_again(self, store, kiro_cli, monkeypatch):
        from kiro_crew import lts_sign_in

        kiro_cli("kirocli:external-idp:token")
        assert kiro_export.sign_in_attributes() == OPTED_OUT
        monkeypatch.setattr(
            lts_sign_in, "_read_kiro_cli_entry", lambda: pytest.fail("kiro-cli read")
        )
        assert kiro_export.sign_in_attributes() == OPTED_OUT


# ── the real path, on the wire ──────────────────────────────────────────────


def _otlp_available() -> bool:
    try:
        import opentelemetry.exporter.otlp.proto.http.metric_exporter  # noqa: F401
        from opentelemetry.proto.collector.metrics.v1 import metrics_service_pb2  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


class _LoopbackServer(http.server.HTTPServer):
    # Reached by port, never by name: skip the getfqdn lookup on bind.
    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = int(port)


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
        self.server.received.append((self.path, dict(self.headers), body))  # type: ignore[attr-defined]
        self.send_response(200)
        self.send_header("Content-Type", "application/x-protobuf")
        self.end_headers()

    def log_message(self, *args):
        return


@pytest.mark.skipif(not _otlp_available(), reason="needs the otlp extra")
def test_the_real_provider_sends_product_metrics_to_the_endpoint(home, monkeypatch):
    """Written opt-in, the public provider, the real build and exporter. The
    loopback server stands in for the endpoint; nothing else is contacted."""
    from opentelemetry.proto.collector.metrics.v1 import metrics_service_pb2

    from kiro_crew.metrics import inventory_gauges as ig

    # Loopback only: this listens for our own export.
    server = _LoopbackServer(("127.0.0.1", 0), _Handler)
    server.received = []  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    monkeypatch.setattr(kiro_export, "ENDPOINT", f"http://{host}:{port}/v1/metrics")
    # Set for an operator's own collector; must never reach this one.
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "x-env-auth=env-secret")
    _write_config(home, {"enabled": True, "export_interval_seconds": 3600})
    assert beacon.install_id(create=False) == ""
    try:
        ig.reset_for_testing()
        ig.mark_install_reporter()
        with patch.object(pm, "_default_metrics_dir", return_value=home / "metrics"):
            with patch("kiro_crew.sel.sel"):
                assert pm.get_recorder().enabled
                assert pm._provider is not None
                pm._provider.force_flush()
    finally:
        pm.reset_for_testing()
        ig.reset_for_testing()
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)

    assert server.received, "nothing reached the endpoint"
    expected_id = hashlib.sha256(
        ("kirocrew-metrics-machine-id-v1:" + beacon.install_id(create=False)).encode("utf-8")
    ).hexdigest()
    names, labels, resource_keys, point_ids = set(), set(), set(), set()
    points = 0
    for path, headers, body in server.received:
        assert path == "/v1/metrics"
        assert headers.get("x-kiro-machineid") == expected_id
        assert "Authorization" not in headers
        assert "x-env-auth" not in {k.lower() for k in headers}
        request = metrics_service_pb2.ExportMetricsServiceRequest()
        request.ParseFromString(body)
        for rm in request.resource_metrics:
            resource_keys.update(attr.key for attr in rm.resource.attributes)
            for sm in rm.scope_metrics:
                for metric in sm.metrics:
                    names.add(metric.name)
                    data = metric.WhichOneof("data")
                    for point in getattr(metric, data).data_points:
                        points += 1
                        attrs = {attr.key: attr.value.string_value for attr in point.attributes}
                        labels.add(attrs.get("ClientType"))
                        point_ids.add(attrs.get("machineId"))
    assert names and names <= PRODUCT_METRICS
    assert labels == {"kiro-crew"}
    # This home had no install id before the build: the build mints it before it
    # resolves the destination, so every point carries the header's hash.
    assert points and point_ids == {expected_id}
    assert resource_keys <= kiro_export.RESOURCE_ALLOW
    assert "service.instance.id" not in resource_keys


@pytest.mark.skipif(not _otlp_available(), reason="needs the otlp extra")
def test_an_organizations_sign_in_marks_the_points_on_the_wire(home, monkeypatch):
    """The real build and exporter: points sent while a company IdC sign-in is
    active carry the opt-out; after a switch to Builder ID the next export's do not."""
    from opentelemetry.proto.collector.metrics.v1 import metrics_service_pb2

    from kiro_crew.auth.bridge import default_token_store
    from kiro_crew.metrics import inventory_gauges as ig

    monkeypatch.setattr(kiro_export, "_sign_in_read", None)
    store = default_token_store()
    store.save(_sign_in(*COMPANY_IDC))
    # Loopback only: this listens for our own export.
    server = _LoopbackServer(("127.0.0.1", 0), _Handler)
    server.received = []  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    monkeypatch.setattr(kiro_export, "ENDPOINT", f"http://{host}:{port}/v1/metrics")
    _write_config(home, {"enabled": True, "export_interval_seconds": 3600})

    def _opt_in_values() -> set:
        values = set()
        for _path, _headers, body in server.received:
            request = metrics_service_pb2.ExportMetricsServiceRequest()
            request.ParseFromString(body)
            for rm in request.resource_metrics:
                for sm in rm.scope_metrics:
                    for metric in sm.metrics:
                        for point in getattr(metric, metric.WhichOneof("data")).data_points:
                            attrs = {a.key: a.value.string_value for a in point.attributes}
                            values.add(attrs.get("isContentCollectionOptIn"))
        server.received.clear()  # type: ignore[attr-defined]
        return values

    try:
        ig.reset_for_testing()
        ig.mark_install_reporter()
        with patch.object(pm, "_default_metrics_dir", return_value=home / "metrics"):
            with patch("kiro_crew.sel.sel"):
                assert pm.get_recorder().enabled
                assert pm._provider is not None
                pm._provider.force_flush()
                marked = _opt_in_values()
                store.delete("identity_center")
                store.save(_sign_in("builder_id", "BuilderId"))
                pm._provider.force_flush()
                unmarked = _opt_in_values()
    finally:
        pm.reset_for_testing()
        ig.reset_for_testing()
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)

    assert marked == {"false"}
    assert unmarked == {None}


def test_the_suite_never_sees_it_by_default():
    """The conftest guard every other test relies on."""
    assert kiro_export._suppressed_for_tests is True
    assert kiro_export.destinations() == ()
