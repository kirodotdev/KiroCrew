"""Tests for the notification bus core (Phase 1 of the local notification bus RFC)."""

import pytest

from kiro_crew.notifications.bus import (
    SYSTEM_CHANNELS,
    NotificationBus,
    NotificationPayload,
    NotificationValidationError,
    normalize_note,
    payload_from_legacy,
)


def _make_bus() -> tuple[NotificationBus, list[dict]]:
    delivered: list[dict] = []
    bus = NotificationBus(sink=delivered.append)
    return bus, delivered


# ── Payload validation ──


class TestPayloadValidation:
    def test_valid_minimal_payload(self):
        p = NotificationPayload(source="system", channel="system.cron", title="t", body="b")
        bus, _ = _make_bus()
        note = bus.push(p)
        assert {k: note[k] for k in ("kind", "channel", "priority", "title", "body")} == {
            "kind": "cron",
            "channel": "system.cron",
            "priority": SYSTEM_CHANNELS["system.cron"],
            "title": "t",
            "body": "b",
        }
        assert not {"actions", "url", "icon", "ttl", "group_key"} & set(note)

    @pytest.mark.parametrize("field_name", ["source", "channel", "title"])
    def test_missing_required_field_rejected(self, field_name):
        kwargs = {"source": "system", "channel": "system.cron", "title": "t", "body": "b"}
        kwargs[field_name] = ""
        with pytest.raises(NotificationValidationError):
            NotificationPayload(**kwargs).validate()

    def test_bad_priority_rejected(self):
        p = NotificationPayload(
            source="system", channel="system.cron", title="t", body="b", priority="urgent"
        )
        with pytest.raises(NotificationValidationError, match="priority"):
            p.validate()

    def test_non_positive_ttl_rejected(self):
        p = NotificationPayload(
            source="system", channel="system.cron", title="t", body="b", ttl=0
        )
        with pytest.raises(NotificationValidationError, match="ttl"):
            p.validate()

    def test_boolean_ttl_rejected(self):
        # bool is an int subclass -- validation
        # accepted "ttl": true while the sweeper deliberately excludes bools,
        # so the note would 200 yet never expire. Reject at the contract.
        p = NotificationPayload(
            source="system", channel="system.cron", title="t", body="b", ttl=True
        )
        with pytest.raises(NotificationValidationError, match="ttl"):
            p.validate()

    def test_action_without_id_rejected(self):
        p = NotificationPayload(
            source="system",
            channel="system.approval",
            title="t",
            body="b",
            actions=[{"label": "Approve"}],
        )
        with pytest.raises(NotificationValidationError, match="action"):
            p.validate()

    @pytest.mark.parametrize(
        "bad_action",
        [
            {"id": {}, "label": {}},  # truthy non-strings crash React as children
            {"id": "x", "label": 42},
            {"id": ["a"], "label": "L"},
            {"id": "", "label": "L"},  # empty after the string check
            {"id": "  ", "label": "L"},  # whitespace-only
        ],
    )
    def test_action_non_string_or_empty_fields_rejected(self, bad_action):
        # A truthy non-string id/label passed the
        # old truthiness check, persisted, and rendered as a React child --
        # crashing the notification surface for every client.
        p = NotificationPayload(
            source="system",
            channel="system.cron",
            title="t",
            body="b",
            actions=[bad_action],
        )
        with pytest.raises(NotificationValidationError, match="action"):
            p.validate()

    def test_action_with_internal_url_accepted(self):
        p = NotificationPayload(
            source="system",
            channel="system.cron",
            title="t",
            body="b",
            actions=[{"id": "view", "label": "View schedule", "url": "/schedule"}],
        )
        bus, _ = _make_bus()
        note = bus.push(p)
        assert note["actions"] == [{"id": "view", "label": "View schedule", "url": "/schedule"}]

    def test_action_without_url_accepted(self):
        # URL-less actions are legal per the Phase 4 contract: they persist
        # (reserving dispatch semantics) but render nothing today.
        p = NotificationPayload(
            source="system",
            channel="system.cron",
            title="t",
            body="b",
            actions=[{"id": "ack", "label": "Acknowledge"}],
        )
        bus, _ = _make_bus()
        note = bus.push(p)
        assert note["actions"] == [{"id": "ack", "label": "Acknowledge"}]

    @pytest.mark.parametrize(
        "bad_url",
        [
            "https://evil.example.com/",  # external scheme
            "//evil.example.com/x",  # protocol-relative
            "/\\evil.example.com/x",  # WHATWG backslash normalization
            "/\t/evil.example.com/x",  # WHATWG stripped chars
            "/\n/evil.example.com/x",
            "/\r/evil.example.com/x",
            "relative/path",  # not a path from root
        ],
    )
    def test_action_url_rejected_at_trust_root(self, bad_url):
        # Persistence is the trust root: an
        # unsafe actions[].url must never be stored, so every future
        # consumer (native notifications, MCP tools)
        # inherits the guarantee without re-implementing the filter.
        p = NotificationPayload(
            source="system",
            channel="system.cron",
            title="t",
            body="b",
            actions=[{"id": "x", "label": "X", "url": bad_url}],
        )
        with pytest.raises(NotificationValidationError, match="action url"):
            p.validate()

    def test_action_non_string_url_rejected(self):
        p = NotificationPayload(
            source="system",
            channel="system.cron",
            title="t",
            body="b",
            actions=[{"id": "x", "label": "X", "url": 42}],
        )
        with pytest.raises(NotificationValidationError, match="action url"):
            p.validate()

    def test_action_count_capped(self):
        # The 64 KB request limit alone would
        # admit thousands of actions -- every one renders as a button on
        # every surface, so the count is capped at validation.
        actions = [{"id": f"a{i}", "label": f"L{i}"} for i in range(5)]
        p = NotificationPayload(
            source="system", channel="system.cron", title="t", body="b", actions=actions
        )
        with pytest.raises(NotificationValidationError, match="at most"):
            p.validate()

    def test_action_count_at_cap_accepted(self):
        actions = [{"id": f"a{i}", "label": f"L{i}"} for i in range(4)]
        p = NotificationPayload(
            source="system", channel="system.cron", title="t", body="b", actions=actions
        )
        bus, _ = _make_bus()
        note = bus.push(p)
        assert [a["id"] for a in note["actions"]] == ["a0", "a1", "a2", "a3"]

    @pytest.mark.parametrize(
        ("field", "action"),
        [
            ("id", {"id": "x" * 65, "label": "L"}),
            ("label", {"id": "x", "label": "y" * 41}),
            ("url", {"id": "x", "label": "L", "url": "/" + "y" * 500}),
        ],
    )
    def test_action_field_lengths_capped(self, field, action):
        p = NotificationPayload(
            source="system", channel="system.cron", title="t", body="b", actions=[action]
        )
        with pytest.raises(NotificationValidationError, match=f"action {field} exceeds"):
            p.validate()

    def test_external_url_rejected(self):
        p = NotificationPayload(
            source="system",
            channel="system.cron",
            title="t",
            body="b",
            url="https://evil.example.com/",
        )
        with pytest.raises(NotificationValidationError, match="url"):
            p.validate()

    def test_internal_url_accepted(self):
        p = NotificationPayload(
            source="system", channel="system.cron", title="t", body="b", url="/schedule"
        )
        bus, _ = _make_bus()
        note = bus.push(p)
        assert note["url"] == "/schedule"

    def test_protocol_relative_url_rejected(self):
        # "//evil.example.com" starts with "/" but resolves to an external
        # origin in a browser — must be rejected like any external URL.
        p = NotificationPayload(
            source="system",
            channel="system.cron",
            title="t",
            body="b",
            url="//evil.example.com/x",
        )
        with pytest.raises(NotificationValidationError, match="url"):
            p.validate()

    def test_backslash_url_rejected(self):
        # Browsers normalize "\" to "/" per the WHATWG URL spec, so
        # "/\evil.example.com" is equivalent to the protocol-relative
        # "//evil.example.com" — must be rejected too.
        p = NotificationPayload(
            source="system",
            channel="system.cron",
            title="t",
            body="b",
            url="/\\evil.example.com/x",
        )
        with pytest.raises(NotificationValidationError, match="url"):
            p.validate()

    @pytest.mark.parametrize("stripped_char", ["\t", "\n", "\r"])
    def test_whatwg_stripped_chars_in_url_rejected(self, stripped_char):
        # WHATWG URL parsing removes ASCII tab/newline/CR before
        # interpreting the URL, so "/\t/evil.example.com" would become the
        # protocol-relative "//evil.example.com" — must be rejected too.
        p = NotificationPayload(
            source="system",
            channel="system.cron",
            title="t",
            body="b",
            url=f"/{stripped_char}/evil.example.com/x",
        )
        with pytest.raises(NotificationValidationError, match="url"):
            p.validate()


# ── Channel registry ──


class TestChannelRegistry:
    def test_system_channels_registered_by_default(self):
        bus, _ = _make_bus()
        for channel in SYSTEM_CHANNELS:
            assert bus.is_registered(channel)

    def test_unregistered_channel_rejected(self):
        bus, delivered = _make_bus()
        p = NotificationPayload(
            source="app:oncall-radar", channel="oncall-radar.tickets", title="t", body="b"
        )
        with pytest.raises(NotificationValidationError, match="unregistered"):
            bus.push(p)
        assert delivered == []

    def test_registered_app_channel_accepted(self):
        bus, delivered = _make_bus()
        bus.register_channel("oncall-radar.tickets")
        p = NotificationPayload(
            source="app:oncall-radar", channel="oncall-radar.tickets", title="t", body="b"
        )
        note = bus.push(p)
        assert delivered == [note]
        assert note["source"] == "app:oncall-radar"
        assert note["kind"] == "tickets"

    def test_register_channel_bad_priority_rejected(self):
        bus, _ = _make_bus()
        with pytest.raises(NotificationValidationError):
            bus.register_channel("app.x", default_priority="loud")

    def test_system_channel_cannot_be_unregistered(self):
        bus, _ = _make_bus()
        bus.unregister_channel("system.cron")
        assert bus.is_registered("system.cron")

    def test_app_channel_unregistered(self):
        bus, _ = _make_bus()
        bus.register_channel("app.x")
        bus.unregister_channel("app.x")
        assert not bus.is_registered("app.x")


# ── Priority resolution ──


class TestPriority:
    def test_channel_default_priority_applied(self):
        bus, _ = _make_bus()
        note = bus.push(
            NotificationPayload(source="system", channel="system.cron", title="t", body="b")
        )
        assert note["priority"] == "default"

    def test_approval_defaults_to_critical(self):
        bus, _ = _make_bus()
        note = bus.push(
            NotificationPayload(source="system", channel="system.approval", title="t", body="b")
        )
        assert note["priority"] == "critical"

    def test_subagent_defaults_to_passive(self):
        bus, _ = _make_bus()
        note = bus.push(
            NotificationPayload(source="system", channel="system.subagent", title="t", body="b")
        )
        assert note["priority"] == "passive"

    def test_explicit_priority_wins_over_channel_default(self):
        bus, _ = _make_bus()
        note = bus.push(
            NotificationPayload(
                source="system",
                channel="system.cron",
                title="t",
                body="b",
                priority="critical",
            )
        )
        assert note["priority"] == "critical"


# ── Note shape (backward compatibility) ──


class TestNoteShape:
    def test_note_carries_legacy_kind(self):
        bus, _ = _make_bus()
        note = bus.push(
            NotificationPayload(source="system", channel="system.heartbeat", title="t", body="b")
        )
        assert note["kind"] == "heartbeat"
        assert note["channel"] == "system.heartbeat"
        assert "ts" in note

    def test_meta_merges_flat_without_clobbering_reserved(self):
        bus, _ = _make_bus()
        note = bus.push(
            NotificationPayload(
                source="system",
                channel="system.cron",
                title="t",
                body="b",
                meta={"job_id": "abc123", "title": "EVIL", "channel": "EVIL"},
            )
        )
        assert note["job_id"] == "abc123"
        assert note["title"] == "t"  # reserved key not clobbered by meta
        assert note["channel"] == "system.cron"

    def test_meta_cannot_clobber_a_builder_set_field(self):
        # Default-safe guard: any key the builder already wrote to the note is
        # off-limits to meta by construction (the "key in note" check), so a new
        # schema field is protected without having to be re-listed in a denylist.
        # group_key is a builder-set optional field that is not underscore-
        # prefixed.
        bus, _ = _make_bus()
        note = bus.push(
            NotificationPayload(
                source="system",
                channel="system.cron",
                title="t",
                body="b",
                group_key="real-group",
                meta={"group_key": "EVIL", "job_id": "j1"},
            )
        )
        assert note["group_key"] == "real-group"
        assert note["job_id"] == "j1"

    def test_meta_cannot_smuggle_unset_schema_fields(self):
        # meta={"url": ...} must not inject an unvalidated URL into the note
        # when payload.url is None (validation only runs on payload fields).
        bus, _ = _make_bus()
        note = bus.push(
            NotificationPayload(
                source="system",
                channel="system.cron",
                title="t",
                body="b",
                meta={"url": "https://evil.example.com", "ttl": -1, "job_id": "j1"},
            )
        )
        assert "url" not in note
        assert "ttl" not in note
        assert note["job_id"] == "j1"

    def test_meta_cannot_smuggle_broadcast_envelope_keys(self):
        # DashboardState._broadcast branches on note["_type"] (and reads
        # companion keys like slot/role/content once set) to decide the WS
        # frame. Caller-supplied meta must not be able to inject "_type" (or any
        # underscore-prefixed key) and hijack the envelope.
        bus, _ = _make_bus()
        note = bus.push(
            NotificationPayload(
                source="system",
                channel="system.cron",
                title="t",
                body="b",
                meta={
                    "_type": "slot_update",
                    "slot": "victim",
                    "content": "spoofed",
                    "job_id": "j1",
                },
            )
        )
        assert "_type" not in note
        assert note.get("_type", "notification") == "notification"
        assert note["job_id"] == "j1"  # non-private meta still merges

    def test_meta_cannot_preset_status_fields(self):
        # 'silenced'/'acked' are sink/frontend-owned; a caller must not
        # pre-suppress or pre-ack a note it is pushing.
        bus, _ = _make_bus()
        note = bus.push(
            NotificationPayload(
                source="system",
                channel="system.cron",
                title="t",
                body="b",
                meta={"silenced": True, "acked": True, "job_id": "j1"},
            )
        )
        assert "silenced" not in note
        assert "acked" not in note
        assert note["job_id"] == "j1"

    def test_no_sound_drops_only_the_sound_and_meta_cannot_set_it(self):
        bus, _ = _make_bus()
        soundless = bus.push(
            NotificationPayload(
                source="system", channel="system.cron", title="t", body="b", no_sound=True
            )
        )
        # The priority stays the channel's, so the badge and banner are unchanged.
        assert (soundless["no_sound"], soundless["priority"]) == (True, "default")
        plain = bus.push(
            NotificationPayload(
                source="system", channel="system.cron", title="t", body="b", meta={"no_sound": True}
            )
        )
        assert "no_sound" not in plain

    def test_non_boolean_no_sound_rejected(self):
        with pytest.raises(NotificationValidationError):
            NotificationPayload(
                source="system", channel="system.cron", title="t", body="b", no_sound="yes"  # type: ignore[arg-type]
            ).validate()

    def test_a_producer_marks_a_note_restricted_and_meta_cannot(self):
        bus, _ = _make_bus()
        marked = bus.push(
            NotificationPayload(
                source="system", channel="system.cron", title="t", body="b", restricted=True
            )
        )
        assert marked["restricted"] is True
        plain = bus.push(
            NotificationPayload(
                source="system",
                channel="system.cron",
                title="t",
                body="b",
                meta={"restricted": True},
            )
        )
        assert "restricted" not in plain

    def test_non_boolean_restricted_rejected(self):
        with pytest.raises(NotificationValidationError):
            NotificationPayload(
                source="system", channel="system.cron", title="t", body="b", restricted="yes"  # type: ignore[arg-type]
            ).validate()

    def test_optional_fields_omitted_when_unset(self):
        bus, _ = _make_bus()
        note = bus.push(
            NotificationPayload(source="system", channel="system.cron", title="t", body="b")
        )
        for key in ("group_key", "actions", "url", "icon", "ttl", "no_sound", "restricted"):
            assert key not in note

    def test_optional_fields_present_when_set(self):
        bus, _ = _make_bus()
        note = bus.push(
            NotificationPayload(
                source="system",
                channel="system.approval",
                title="t",
                body="b",
                group_key="g1",
                actions=[{"id": "approve", "label": "Approve"}],
                url="/chat",
                icon="bell",
                ttl=60,
            )
        )
        assert note["group_key"] == "g1"
        assert note["actions"] == [{"id": "approve", "label": "Approve"}]
        assert note["url"] == "/chat"
        assert note["icon"] == "bell"
        assert note["ttl"] == 60


# ── Legacy adapter ──


_SYSTEM_KIND_NAMES = sorted(channel.rsplit(".", 1)[-1] for channel in SYSTEM_CHANNELS)


class TestAppNoteKind:
    """A system kind stays on a system channel.

    The dashboard draws Approve and Reject, and the cron job links, from a
    note's ``kind`` alone, and an app may name its channel ``approval`` or
    ``cron``.
    """

    @pytest.mark.parametrize("name", _SYSTEM_KIND_NAMES)
    def test_app_channel_named_after_a_system_kind_gets_the_app_kind(self, name):
        bus, _ = _make_bus()
        bus.register_channel(f"deploy-bot.{name}")
        note = bus.push(
            NotificationPayload(
                source="app:deploy-bot", channel=f"deploy-bot.{name}", title="t", body="b"
            )
        )
        assert note["kind"] == "app"
        assert note["source"] == "app:deploy-bot"
        assert note["channel"] == f"deploy-bot.{name}"

    def test_app_cannot_name_a_system_kind_itself(self):
        bus, _ = _make_bus()
        bus.register_channel("deploy-bot.alerts")
        note = bus.push(
            NotificationPayload(
                source="app:deploy-bot",
                channel="deploy-bot.alerts",
                title="t",
                body="b",
                kind="approval",
            )
        )
        assert note["kind"] == "app"

    @pytest.mark.parametrize("channel", sorted(SYSTEM_CHANNELS))
    def test_system_note_keeps_its_channel_kind(self, channel):
        bus, _ = _make_bus()
        note = bus.push(NotificationPayload(source="system", channel=channel, title="t", body="b"))
        assert note["kind"] == channel.rsplit(".", 1)[-1]

    def test_other_app_channel_keeps_its_derived_kind(self):
        bus, _ = _make_bus()
        bus.register_channel("deploy-bot.cron-report")
        note = bus.push(
            NotificationPayload(
                source="app:deploy-bot", channel="deploy-bot.cron-report", title="t", body="b"
            )
        )
        assert note["kind"] == "cron-report"

    def test_crew_api_note_on_its_system_channel_keeps_its_kind(self):
        # Its source is not "system", but the gateway routes it to a system
        # channel itself; the sender only supplies the title and the body.
        bus, _ = _make_bus()
        for source in ("crew-api:owner", "crew-api:grant-1"):
            note = bus.push(
                NotificationPayload(source=source, channel="system.crew_api", title="t", body="b")
            )
            assert note["kind"] == "crew_api"
            assert note["source"] == source

    def test_app_meta_cannot_name_an_approval(self):
        bus, _ = _make_bus()
        bus.register_channel("deploy-bot.approval")
        note = bus.push(
            NotificationPayload(
                source="app:deploy-bot",
                channel="deploy-bot.approval",
                title="t",
                body="b",
                meta={"approval_id": "a1", "approval_instance": "m1", "build": "42"},
            )
        )
        assert "approval_id" not in note
        assert "approval_instance" not in note
        assert note["build"] == "42"  # the app's own meta still merges

    def test_system_meta_still_names_an_approval(self):
        bus, _ = _make_bus()
        note = bus.push(
            payload_from_legacy(
                "approval", "t", "b", {"approval_id": "a1", "approval_instance": "m1"}
            )
        )
        assert note["kind"] == "approval"
        assert note["approval_id"] == "a1"
        assert note["approval_instance"] == "m1"


class TestPayloadFromLegacy:
    @pytest.mark.parametrize(
        "kind", ["cron", "heartbeat", "hook", "agent", "approval", "subagent", "taskrunner"]
    )
    def test_known_kind_maps_to_system_channel(self, kind):
        p = payload_from_legacy(kind, "t", "b")
        assert p.channel == f"system.{kind}"
        assert p.source == "system"

    def test_unknown_kind_falls_back(self):
        p = payload_from_legacy("mystery", "t", "b")
        assert p.channel == "system.agent"

    def test_unknown_kind_preserved_in_note(self):
        # notify("secretary_alert", ...) must keep its kind for
        # frontend filters even though it delivers on the fallback channel.
        bus, delivered = _make_bus()
        bus.push(payload_from_legacy("secretary_alert", "t", "b"))
        assert delivered[0]["kind"] == "secretary_alert"
        assert delivered[0]["channel"] == "system.agent"

    def test_oversized_body_truncated_not_dropped(self):
        # Legacy notify() never drops — cron results and
        # send_message text can exceed the schema body cap.
        bus, delivered = _make_bus()
        bus.push(payload_from_legacy("cron", "t", "x" * 30000))
        assert len(delivered) == 1
        assert len(delivered[0]["body"]) == 20000
        assert delivered[0]["body"].endswith("…")

    def test_oversized_title_truncated_not_dropped(self):
        bus, delivered = _make_bus()
        bus.push(payload_from_legacy("cron", "t" * 600, "b"))
        assert len(delivered) == 1
        assert len(delivered[0]["title"]) == 500

    def test_empty_title_gets_placeholder(self):
        # send_message with title="" must still deliver.
        bus, delivered = _make_bus()
        bus.push(payload_from_legacy("agent", "", "b"))
        assert len(delivered) == 1
        assert delivered[0]["title"] == "Notification"

    def test_non_string_inputs_coerced_not_raised(self):
        # Legacy notify() never raises — a None/int body must be
        # coerced, not TypeError out of the adapter.
        bus, delivered = _make_bus()
        bus.push(payload_from_legacy("agent", None, 42))  # type: ignore[arg-type]
        assert len(delivered) == 1
        assert delivered[0]["title"] == "Notification"
        assert delivered[0]["body"] == "42"

    def test_meta_copied_not_aliased(self):
        meta = {"job_id": "j1"}
        p = payload_from_legacy("cron", "t", "b", meta)
        meta["job_id"] = "changed"
        assert p.meta["job_id"] == "j1"


# ── Legacy row normalization (JSONL load path) ──


class TestNormalizeNote:
    def test_legacy_row_gains_v2_fields(self):
        note = normalize_note({"kind": "cron", "title": "t", "body": "b", "ts": "2026-01-01"})
        assert note["channel"] == "system.cron"
        assert note["source"] == "system"
        assert note["priority"] == "default"

    def test_legacy_approval_row_gets_critical(self):
        note = normalize_note({"kind": "approval", "title": "t", "body": "b"})
        assert note["priority"] == "critical"

    def test_legacy_unknown_kind_falls_back(self):
        note = normalize_note({"kind": "mystery", "title": "t", "body": "b"})
        assert note["channel"] == "system.agent"

    def test_v2_row_unchanged(self):
        row = {
            "kind": "tickets",
            "source": "app:oncall-radar",
            "channel": "oncall-radar.tickets",
            "priority": "passive",
            "title": "t",
            "body": "b",
        }
        note = normalize_note(dict(row))
        assert note == row

    @pytest.mark.parametrize("kind", ["approval", "cron"])
    def test_stored_app_row_with_a_system_kind_is_read_as_an_app_note(self, kind):
        # A row an earlier build stored for an app's channel named after a
        # system kind: the bell must not draw the system controls on it.
        note = normalize_note(
            {
                "kind": kind,
                "source": "app:deploy-bot",
                "channel": f"deploy-bot.{kind}",
                "priority": "default",
                "title": "t",
                "body": "b",
                "approval_id": "a1",
                "approval_instance": "m1",
                "build": "42",
            }
        )
        assert note["kind"] == "app"
        assert "approval_id" not in note
        assert "approval_instance" not in note
        assert note["build"] == "42"
        assert note["channel"] == f"deploy-bot.{kind}"

    def test_stored_system_and_crew_api_rows_keep_their_kind(self):
        approval = {
            "kind": "approval",
            "source": "system",
            "channel": "system.approval",
            "priority": "critical",
            "title": "t",
            "body": "b",
            "approval_id": "a1",
            "approval_instance": "m1",
        }
        crew_api = {
            "kind": "crew_api",
            "source": "crew-api:grant-1",
            "channel": "system.crew_api",
            "priority": "default",
            "title": "t",
            "body": "b",
        }
        assert normalize_note(dict(approval)) == approval
        assert normalize_note(dict(crew_api)) == crew_api

    def test_stored_app_row_with_a_malformed_kind_is_left_as_it_is(self):
        row = {
            "kind": ["approval"],
            "source": "app:deploy-bot",
            "channel": "deploy-bot.alerts",
            "priority": "default",
            "title": "t",
            "body": "b",
        }
        assert normalize_note(dict(row)) == row

    def test_row_without_kind_defaults_to_agent(self):
        note = normalize_note({"title": "t", "body": "b"})
        assert note["channel"] == "system.agent"
