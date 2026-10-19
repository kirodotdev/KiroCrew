"""Channel readiness: the roster-driven answer to "would this channel start".

Derived from descriptor DATA, not a branch per channel, so ``kirocrew doctor`` flags
e.g. ``telegram.enabled: true`` with no token, and a new channel needs only a descriptor.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from default_data_home_helpers import default_data_home  # noqa: F401

from kiro_crew.channels import ChannelReadiness, builtin_channel_descriptors, channel_readiness


def _cfg(**sections: Any) -> Any:
    return SimpleNamespace(**sections)


class TestDescriptorData:
    def test_every_channel_declares_its_credentials(self) -> None:
        by_name = {d.channel_type: d for d in builtin_channel_descriptors()}
        # Each of these cannot connect without the named keys, so a diagnostic
        # that loops the roster can say WHICH one is missing.
        assert by_name["telegram"].credentials == ("TELEGRAM_BOT_TOKEN",)
        assert by_name["discord"].credentials == ("DISCORD_BOT_TOKEN",)
        assert by_name["webex"].credentials == ("WEBEX_BOT_TOKEN",)
        assert by_name["weixin"].credentials == ("WEIXIN_TOKEN",)
        # Two-credential channels: BOTH are required, so both are listed.
        assert set(by_name["wecom"].credentials) == {"WECOM_BOT_ID", "WECOM_SECRET"}
        assert set(by_name["teams"].credentials) == {
            "MICROSOFT_APP_ID",
            "MICROSOFT_APP_PASSWORD",
        }
        # The Teams tenant is restart-relevant but NOT a readiness credential:
        # an unset tenant is the supported multi-tenant mode, so it must not
        # read as missing. It lives in restart_credentials, which the live-reload
        # matcher unions in but readiness ignores.
        assert by_name["teams"].restart_credentials == ("MICROSOFT_APP_TENANT_ID",)
        assert "MICROSOFT_APP_TENANT_ID" not in by_name["teams"].credentials
        assert set(by_name["slack"].credentials) == {"SLACK_APP_TOKEN", "SLACK_BOT_TOKEN"}

    def test_imessage_declares_no_credential_because_it_has_none(self) -> None:
        # Its transport IS the operator's own Messages.app: nothing to store, and
        # an empty tuple must read as "nothing missing", not "not configured".
        by_name = {d.channel_type: d for d in builtin_channel_descriptors()}
        assert by_name["imessage"].credentials == ()
        row = ChannelReadiness("imessage", enabled=True, missing_credentials=())
        assert row.ready is True

    def test_signal_needs_no_credential_but_does_need_its_account(self) -> None:
        # signal-cli keeps its own key store, so there is nothing to store here; but
        # the gateway cannot launch signal-cli without the account number, so an
        # enabled channel with none must read as not ready and name the key.
        by_name = {d.channel_type: d for d in builtin_channel_descriptors()}
        assert by_name["signal"].credentials == ()
        assert by_name["signal"].required_config == ("account",)
        rows = {
            r.channel_type: r
            for r in channel_readiness(_cfg(signal=SimpleNamespace(enabled=True, account="")), {})
        }
        assert rows["signal"].ready is False
        assert rows["signal"].missing_config == ("account",)
        rows = {
            r.channel_type: r
            for r in channel_readiness(
                _cfg(signal=SimpleNamespace(enabled=True, account="+15550100")), {}
            )
        }
        assert rows["signal"].ready is True


class TestReadiness:
    def test_an_enabled_channel_with_no_token_is_not_ready_and_says_which(self) -> None:
        rows = {
            r.channel_type: r
            for r in channel_readiness(_cfg(telegram=SimpleNamespace(enabled=True)), {})
        }
        assert rows["telegram"].enabled is True
        assert rows["telegram"].ready is False
        assert rows["telegram"].missing_credentials == ("TELEGRAM_BOT_TOKEN",)

    def test_an_enabled_channel_with_its_token_is_ready(self) -> None:
        rows = {
            r.channel_type: r
            for r in channel_readiness(
                _cfg(telegram=SimpleNamespace(enabled=True)), {"TELEGRAM_BOT_TOKEN": "1:AA"}
            )
        }
        assert rows["telegram"].ready is True

    def test_teams_is_ready_without_a_tenant_multi_tenant_mode(self) -> None:
        # Tenant unset is the supported multi-tenant mode, so Teams with its app
        # id and password is READY even though no tenant is set -- the tenant is
        # a restart_credentials entry, not a readiness credential.
        rows = {
            r.channel_type: r
            for r in channel_readiness(
                _cfg(teams=SimpleNamespace(enabled=True, app_id="")),
                {"MICROSOFT_APP_ID": "app", "MICROSOFT_APP_PASSWORD": "pw"},
            )
        }
        assert rows["teams"].ready is True
        assert "MICROSOFT_APP_TENANT_ID" not in rows["teams"].missing_credentials

    def test_a_two_credential_channel_reports_only_what_is_missing(self) -> None:
        rows = {
            r.channel_type: r
            for r in channel_readiness(
                _cfg(wecom=SimpleNamespace(enabled=True)), {"WECOM_BOT_ID": "b"}
            )
        }
        assert rows["wecom"].missing_credentials == ("WECOM_SECRET",)

    def test_a_disabled_channel_is_not_reported_as_a_problem(self) -> None:
        rows = {
            r.channel_type: r
            for r in channel_readiness(_cfg(telegram=SimpleNamespace(enabled=False)), {})
        }
        assert rows["telegram"].enabled is False and rows["telegram"].ready is False

    def test_slack_opts_in_through_its_credentials_not_a_flag(self) -> None:
        # There is no slack.enabled: configuring the tokens IS the opt-in.
        both = {"SLACK_APP_TOKEN": "xapp", "SLACK_BOT_TOKEN": "xoxb"}
        rows = {r.channel_type: r for r in channel_readiness(_cfg(), both)}
        assert rows["slack"].enabled is True and rows["slack"].ready is True
        rows = {r.channel_type: r for r in channel_readiness(_cfg(), {})}
        assert rows["slack"].enabled is False

    def test_a_config_predating_a_channel_degrades_instead_of_raising(self) -> None:
        # An older config has no section for a newly added channel; reading it as
        # disabled keeps the diagnostic that reports it alive.
        rows = channel_readiness(_cfg(), {})
        assert len(rows) == len(builtin_channel_descriptors())
        # No section and no credentials: every channel reads as off, and nothing
        # raises. iMessage is off too — it needs no credential, but it does need
        # its own enabled flag, which an absent section cannot supply.
        assert all(r.enabled is False for r in rows)

    def test_the_roster_order_is_preserved(self) -> None:
        names = [d.channel_type for d in builtin_channel_descriptors()]
        assert [r.channel_type for r in channel_readiness(_cfg(), {})] == names

    def test_an_empty_credential_value_counts_as_missing(self) -> None:
        # A blank .env line is the common shape of "I meant to set this".
        rows = {
            r.channel_type: r
            for r in channel_readiness(
                _cfg(telegram=SimpleNamespace(enabled=True)), {"TELEGRAM_BOT_TOKEN": ""}
            )
        }
        assert rows["telegram"].missing_credentials == ("TELEGRAM_BOT_TOKEN",)


class TestStatusPayload:
    def test_every_channel_reaches_the_status_payload(self) -> None:
        # Only slack_connected reached /api/status before, so System > Services was
        # silent about a channel that failed to start.
        from kiro_crew.dashboard.state import DashboardState

        state = object.__new__(DashboardState)
        state.slack_client = None
        state.slack_socket_connected = False
        for name in (
            "telegram",
            "discord",
            "webex",
            "wecom",
            "teams",
            "weixin",
            "imessage",
            "signal",
        ):
            setattr(state, f"{name}_connected", False)
            setattr(state, f"{name}_connect_error", "")
        state.telegram_connected = True
        state.discord_connect_error = "invalid_auth"

        status = state.channel_status()
        names = {d.channel_type for d in builtin_channel_descriptors()}
        assert set(status) == names
        assert status["telegram"] == {"connected": True, "error": ""}
        assert status["discord"] == {"connected": False, "error": "invalid_auth"}
        assert status["slack"]["connected"] is False

    def test_a_reconnect_loop_cannot_publish_an_unbounded_reason(self) -> None:
        from kiro_crew.dashboard.state import DashboardState

        state = object.__new__(DashboardState)
        state.slack_client = None
        state.slack_socket_connected = False
        for name in (
            "telegram",
            "discord",
            "webex",
            "wecom",
            "teams",
            "weixin",
            "imessage",
            "signal",
        ):
            setattr(state, f"{name}_connected", False)
            setattr(state, f"{name}_connect_error", "")
        state.telegram_connect_error = "x" * 5000
        assert len(state.channel_status()["telegram"]["error"]) == 120

    def test_a_channel_with_no_flags_yet_reads_as_not_connected(self) -> None:
        from kiro_crew.dashboard.state import DashboardState

        state = object.__new__(DashboardState)
        state.slack_client = None
        state.slack_socket_connected = False
        status = state.channel_status()
        assert status["telegram"] == {"connected": False, "error": ""}


class TestDoctorSection:
    @pytest.mark.parametrize(
        "enabled,token,expect",
        [
            (True, "", "missing TELEGRAM_BOT_TOKEN"),
            (True, "1:AA", "credentials present"),
            (False, "", "none enabled"),
        ],
    )
    def test_the_doctor_reports_each_enabled_channel(
        self, capsys: pytest.CaptureFixture[str], enabled: bool, token: str, expect: str
    ) -> None:
        # Drives the section's own logic with the shared readiness data rather than
        # the whole doctor, which needs a live host.
        rows = channel_readiness(
            _cfg(telegram=SimpleNamespace(enabled=enabled)),
            {"TELEGRAM_BOT_TOKEN": token} if token else {},
        )
        printed: list[str] = []
        others = [r for r in rows if r.channel_type != "slack"]
        if not any(r.enabled for r in others):
            printed.append("  status:      ⏭  none enabled (optional)")
        for row in others:
            if not row.enabled:
                continue
            if row.ready:
                printed.append(f"  {row.channel_type + ':':12} ✅ enabled, credentials present")
            else:
                printed.append(
                    f"  {row.channel_type + ':':12} ❌ enabled but missing "
                    f"{', '.join(row.missing_credentials)}"
                )
        assert any(expect in line for line in printed), printed


class TestRequiredConfig:
    """Non-secret config a channel also needs to start.

    Reported separately from the credentials because they live in different files:
    a secret belongs in `.env`, an account id in `config.json`. Folding one into
    `missing_credentials` would name something that is not a credential and send
    the operator looking in the wrong place.
    """

    def test_weixin_needs_its_account_id_to_be_ready(self) -> None:
        # weixin/gateway.py refuses to start on either half missing, so readiness
        # that checked only the token would report a channel as ready that the
        # gateway then silently skips.
        rows = {
            r.channel_type: r
            for r in channel_readiness(
                _cfg(weixin=SimpleNamespace(enabled=True, token="tk", account_id="")),
                {"WEIXIN_TOKEN": "tk"},
            )
        }
        assert rows["weixin"].missing_credentials == ()
        assert rows["weixin"].missing_config == ("account_id",)
        assert rows["weixin"].ready is False

    def test_both_halves_present_is_ready(self) -> None:
        rows = {
            r.channel_type: r
            for r in channel_readiness(
                _cfg(weixin=SimpleNamespace(enabled=True, token="tk", account_id="acc")),
                {"WEIXIN_TOKEN": "tk"},
            )
        }
        assert rows["weixin"].ready is True

    @pytest.mark.parametrize(
        ("token", "account_id", "want"),
        [
            ("tk", "", ["config"]),
            ("", "acc", ["credential"]),
            ("", "", ["credential", "config"]),
        ],
        ids=["config-only", "credential-only", "both"],
    )
    @pytest.mark.usefixtures("default_data_home")
    def test_doctor_sends_each_missing_value_to_the_file_it_is_read_from(
        self, capsys, token: str, account_id: str, want: list[str]
    ) -> None:
        # weixin.account_id is read from config.json only, so a remedy naming .env
        # for it sends the operator to a file that cannot fix the channel.
        from kiro_crew.doctor_checks.channels import _doctor_other_channels

        lines = {
            "credential": (
                "Set WEIXIN_TOKEN in Settings > Messaging Channels, or in ~/.kiro/crew/.env"
            ),
            "config": (
                "Set weixin.account_id in Settings > Messaging Channels (saved to config.json)"
            ),
        }
        cfg = _cfg(weixin=SimpleNamespace(enabled=True, token=token, account_id=account_id))

        _doctor_other_channels(cfg, {"WEIXIN_TOKEN": token} if token else {}, [])

        out = capsys.readouterr().out
        remedies = [line.strip() for line in out.splitlines() if line.strip().startswith("Set ")]
        assert remedies == [lines[kind] for kind in want]

    def test_a_channel_with_no_required_config_is_unaffected(self) -> None:
        rows = {
            r.channel_type: r
            for r in channel_readiness(
                _cfg(telegram=SimpleNamespace(enabled=True, bot_token="1:AA")), {}
            )
        }
        assert rows["telegram"].missing_config == ()
        assert rows["telegram"].ready is True

    def test_every_declared_required_config_names_a_real_field(self) -> None:
        # A typo'd attribute would read as permanently missing, so the channel would
        # never be reported ready no matter what the operator set.
        from dataclasses import fields

        from kiro_crew.config.loader import KiroCrewConfig

        cfg = KiroCrewConfig()
        broken: list[str] = []
        for d in builtin_channel_descriptors():
            section = getattr(cfg, d.channel_type, None)
            if section is None:
                continue
            names = {f.name for f in fields(section)}
            broken += [f"{d.channel_type}.{a}" for a in d.required_config if a not in names]
        assert not broken, f"required_config names no such field: {broken}"


def _credentials_the_gateway_requires() -> dict[str, set[str]]:
    """``channel -> {CRED_* names}`` its ``_<channel>_enabled`` expression requires.

    DERIVED from the gateway, since a hand list can drift from the enablement. Read
    statically so no vendor client is imported.

    Walks ``self._<ch>_enabled = bool(... self._x ... self._y ...)`` and maps each
    attribute it reads back to the ``creds.get(CRED_*)`` that assigned it.
    """
    import ast
    import re
    from pathlib import Path

    import kiro_crew as kiro_crew_pkg

    # The facade and the owners it composes (the hoists live in
    # gateway_runtime/channel_boot.py), read as one.
    facade = Path(kiro_crew_pkg.__file__).parent / "slack" / "gateway.py"
    trees = [
        ast.parse(path.read_text(encoding="utf-8"))
        for path in (facade, *sorted((facade.parent / "gateway_runtime").glob("*.py")))
    ]
    cred_of: dict[str, str] = {}
    required: dict[str, set[str]] = {}
    for node in (node for tree in trees for node in ast.walk(tree)):
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        name = getattr(node.targets[0], "attr", None)
        if not name:
            continue
        value = node.value
        if isinstance(value, ast.Call) and getattr(value.func, "attr", "") == "get" and value.args:
            first = value.args[0]
            if isinstance(first, ast.Name) and first.id.startswith("CRED_"):
                cred_of[name] = first.id
        match = re.fullmatch(r"_(\w+)_enabled", name)
        if match:
            reads = {n.attr for n in ast.walk(value) if isinstance(n, ast.Attribute)}
            required[match.group(1)] = reads
    return {
        channel: {cred_of[attr] for attr in reads if attr in cred_of}
        for channel, reads in required.items()
    }


class TestDescriptorsMatchWhatTheGatewayNeeds:
    def test_the_derivation_finds_the_gateway_at_all(self) -> None:
        """A walker that matched nothing would make the next test vacuous."""
        derived = _credentials_the_gateway_requires()
        # Named, not counted: these three check their credentials inside the
        # enablement expression, which is the shape the walker reads.
        assert {"slack", "wecom", "feishu"} <= set(derived)
        assert derived["feishu"], "feishu's enablement does require credentials"

    def test_every_credential_the_enablement_requires_is_declared(self) -> None:
        """One direction only, and deliberately.

        A REQUIRED credential must be declared, or readiness says ready for a channel
        that never starts. Declaring more is fine: some check tokens in `maybe_start_*`.
        """
        import kiro_crew.config.loader as loader

        derived = _credentials_the_gateway_requires()
        declared = {d.channel_type: set(d.credentials) for d in builtin_channel_descriptors()}
        missing: list[str] = []
        for channel, needed in sorted(derived.items()):
            if channel not in declared:
                continue
            for const in sorted(needed):
                key = getattr(loader, const)
                if key not in declared[channel]:
                    missing.append(f"{channel} requires {const} ({key}) but does not declare it")
        assert not missing, (
            "these channels would report ready and then silently not start: " f"{missing}"
        )


class TestTheServicesPageCoversEveryChannel:
    """The dashboard's Services list walks its OWN label map, not the payload.

    A channel with no label there is INVISIBLE even when connected or failing. The
    roster is Python and the map TypeScript, so only this check spans both; the TSX
    is read as SOURCE.
    """

    @staticmethod
    def _label_map_keys() -> set[str]:
        import re
        from pathlib import Path

        # From THIS file, not from the package: `kiro_crew.__file__` points into
        # `src/`, and an installed wheel has no `website/` above it at all, so
        # deriving the repo root from the test's own path is both shorter and the
        # only spelling that cannot silently resolve to a directory that is not
        # there. A skip that fires because the path was wrong looks exactly like a
        # skip that fires because the sources are absent.
        tsx = (
            Path(__file__).resolve().parents[1]
            / "website"
            / "src"
            / "pages"
            / "system"
            / "ServicesTab.tsx"
        )
        if not tsx.is_file():
            pytest.skip("frontend sources are not present in this checkout")
        body = tsx.read_text(encoding="utf-8")
        block = re.search(
            r"const CHANNEL_LABEL_KEY: Record<string, string> = \{(.*?)\n\}", body, re.S
        )
        assert block, "the label map is no longer where this gate reads it"
        return set(re.findall(r"^\s*(\w+):\s*'", block.group(1), re.M))

    def test_the_map_is_found_and_populated(self) -> None:
        """A regex that matched nothing would make the next test vacuous."""
        keys = self._label_map_keys()
        assert len(keys) >= 9, f"parsed only {sorted(keys)}"

    def test_every_rostered_channel_has_a_label(self) -> None:
        rostered = {d.channel_type for d in builtin_channel_descriptors()}
        missing = sorted(rostered - self._label_map_keys())
        assert not missing, (
            "these channels are invisible on the dashboard's Services page even when "
            f"connected or failing: {missing}. Add each to CHANNEL_LABEL_KEY in "
            "website/src/pages/system/ServicesTab.tsx plus its locale entries."
        )

    def test_the_map_names_no_channel_that_does_not_exist(self) -> None:
        # The other direction: a label for a removed channel renders a row that can
        # never report anything, and is the residue a rename leaves behind.
        rostered = {d.channel_type for d in builtin_channel_descriptors()}
        stale = sorted(self._label_map_keys() - rostered)
        assert not stale, f"CHANNEL_LABEL_KEY names channels the roster does not: {stale}"
