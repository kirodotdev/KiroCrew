"""Tests for the shared link helpers in ``messaging.link``.

Covers the two-level DM session-key builder — the canonical channel-first shape,
generation rotation, dmScope isolation vs unification, safe fallback on an unknown
scope, and the reserved ``group`` chat-type slot — plus the automatic origin-mirror
bind the DM dispatchers share.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from kiro_crew.messaging.link import (
    CHAT_TYPE_DIRECT,
    CHAT_TYPE_FORUM,
    DEFAULT_DM_SCOPE,
    DM_SCOPE_PER_CHANNEL_PEER,
    DM_SCOPE_UNIFIED,
    UNBIND_REASON_ORIGIN_REBIND,
    ChannelLink,
    bind_origin_mirror,
    build_dm_session_key,
    legacy_dashboard_mirror_key,
    rebind_conversation_location,
    should_rotate_generation,
    split_dm_session_key,
)
from kiro_crew.session_map import ConversationOwnershipConflict


class TestBuildDmSessionKey:
    def test_per_channel_peer_is_channel_first(self) -> None:
        assert (
            build_dm_session_key("telegram", "kirocrew", "123")
            == "telegram:kirocrew:direct:123"
        )

    def test_default_scope_is_per_channel_peer(self) -> None:
        assert DEFAULT_DM_SCOPE == DM_SCOPE_PER_CHANNEL_PEER
        assert build_dm_session_key(
            "telegram", "kirocrew", "123"
        ) == build_dm_session_key(
            "telegram", "kirocrew", "123", dm_scope=DM_SCOPE_PER_CHANNEL_PEER
        )

    def test_generation_zero_is_bare_bucket(self) -> None:
        assert build_dm_session_key("telegram", "a", "1", gen=0) == "telegram:a:direct:1"

    def test_generation_rotates_and_keeps_bucket_prefix(self) -> None:
        bucket = build_dm_session_key("telegram", "a", "1")
        g2 = build_dm_session_key("telegram", "a", "1", gen=2)
        assert g2 == "telegram:a:direct:1:gen2"
        assert g2.startswith(bucket)

    def test_per_channel_peer_isolates_channels(self) -> None:
        assert build_dm_session_key("telegram", "a", "1") != build_dm_session_key(
            "wecom", "a", "1"
        )

    def test_unified_collapses_channel_and_user(self) -> None:
        a = build_dm_session_key("telegram", "kirocrew", "1", dm_scope=DM_SCOPE_UNIFIED)
        b = build_dm_session_key("wecom", "kirocrew", "999", dm_scope=DM_SCOPE_UNIFIED)
        assert a == b == "unified:kirocrew"

    def test_unified_with_generation(self) -> None:
        assert (
            build_dm_session_key("telegram", "a", "1", gen=3, dm_scope=DM_SCOPE_UNIFIED)
            == "unified:a:gen3"
        )

    def test_split_standard_and_unified_generations(self) -> None:
        assert split_dm_session_key("telegram:a:direct:1:gen3") == (
            "telegram:a:direct:1",
            3,
        )
        assert split_dm_session_key("unified:a:gen4") == ("unified:a", 4)
        assert split_dm_session_key("unified:a") == ("unified:a", 0)

    def test_split_rejects_noncanonical_unified_shapes(self) -> None:
        assert split_dm_session_key("unified") is None
        assert split_dm_session_key("unified::gen2") is None
        assert split_dm_session_key("unified:a:extra:gen2") is None

    @pytest.mark.parametrize(
        "key,agent",
        [
            ("whatsapp:shop-helper:direct:447700900000@s.whatsapp.net", "shop-helper"),
            ("whatsapp:kirocrew-guest:forum:12345-67890@g.us:guest:gen2", "kirocrew-guest"),
            ("unified:sales:gen4", "sales"),
            ("slack:1785370133.085469", ""),
            ("dashboard:chat-1-1", ""),
            ("", ""),
        ],
    )
    def test_the_key_names_the_agent_it_was_built_under(self, key: str, agent: str) -> None:
        from kiro_crew.messaging.link import session_key_agent

        assert session_key_agent(key) == agent

    def test_unknown_scope_falls_back_to_per_channel_peer(self) -> None:
        assert build_dm_session_key(
            "telegram", "a", "1", dm_scope="bogus"
        ) == build_dm_session_key("telegram", "a", "1")

    def test_group_chat_type_uses_reserved_slot(self) -> None:
        assert (
            build_dm_session_key("telegram", "a", "1", chat_type="group")
            == "telegram:a:group:1"
        )

    def test_unified_scopes_only_direct_dms_not_forum(self) -> None:
        # SECURITY: dm_scope=unified must NOT
        # collapse a forum Topic into the shared DM bucket — that would leak
        # private DM content into a group Topic (and vice versa). A forum route
        # keeps its FULL bucket regardless of dm_scope.
        key = build_dm_session_key(
            "telegram",
            "kirocrew",
            "-1001234567890:5",
            dm_scope=DM_SCOPE_UNIFIED,
            chat_type=CHAT_TYPE_FORUM,
        )
        assert key == "telegram:kirocrew:forum:-1001234567890:5"
        assert not key.startswith(f"{DM_SCOPE_UNIFIED}:")

    def test_unified_still_collapses_direct_dm(self) -> None:
        # Regression: a direct (1:1) DM under unified still collapses to the
        # single shared bucket (cross-surface continuity preserved).
        assert (
            build_dm_session_key(
                "telegram",
                "kirocrew",
                "123",
                dm_scope=DM_SCOPE_UNIFIED,
                chat_type=CHAT_TYPE_DIRECT,
            )
            == "unified:kirocrew"
        )


def _local_epoch(year: int, month: int, day: int, hour: int, minute: int = 0) -> float:
    """Epoch seconds for a local wall-clock time (DST auto-resolved)."""
    return time.mktime((year, month, day, hour, minute, 0, 0, 0, -1))


class TestShouldRotateGeneration:
    def test_first_message_never_rotates(self) -> None:
        assert should_rotate_generation(0.0, 1_000_000.0, idle_minutes=30) is False

    def test_idle_fires_at_threshold(self) -> None:
        assert should_rotate_generation(1000.0, 1000.0 + 30 * 60, idle_minutes=30) is True

    def test_idle_not_reached(self) -> None:
        assert should_rotate_generation(1000.0, 1000.0 + 29 * 60, idle_minutes=30) is False

    def test_idle_disabled(self) -> None:
        assert should_rotate_generation(1000.0, 1000.0 + 10_000, idle_minutes=0) is False

    def test_daily_boundary_crossed(self) -> None:
        last = _local_epoch(2026, 7, 9, 3, 0)
        now = _local_epoch(2026, 7, 10, 5, 0)
        assert should_rotate_generation(last, now, daily_reset_hour=4) is True

    def test_daily_same_day_after_boundary_no_rotate(self) -> None:
        last = _local_epoch(2026, 7, 10, 5, 0)
        now = _local_epoch(2026, 7, 10, 7, 0)
        assert should_rotate_generation(last, now, daily_reset_hour=4) is False

    def test_daily_disabled(self) -> None:
        last = _local_epoch(2026, 7, 9, 3, 0)
        now = _local_epoch(2026, 7, 10, 5, 0)
        assert should_rotate_generation(last, now, daily_reset_hour=-1) is False


class TestShouldRotateGenerationDst:
    """The daily boundary is the configured local wall-clock hour, even on a 23h/25h day.

    America/New_York springs forward on Mar 8 (02:00 EST -> 03:00 EDT) and
    falls back on Nov 1 (02:00 EDT -> 01:00 EST) in 2026. The ordinary-day
    cases are the control.
    """

    @staticmethod
    def _ny(year: int, month: int, day: int, hour: int, minute: int = 0) -> float:
        from datetime import datetime
        from zoneinfo import ZoneInfo

        zone = ZoneInfo("America/New_York")
        return datetime(year, month, day, hour, minute, tzinfo=zone).timestamp()

    @pytest.mark.parametrize(
        ("last", "now", "hour", "expected"),
        [
            # Control: an ordinary 24h day.
            ((2026, 10, 26, 23, 30), (2026, 10, 27, 5, 0), 0, True),
            ((2026, 10, 27, 0, 30), (2026, 10, 27, 5, 0), 0, False),
            ((2026, 10, 27, 0, 30), (2026, 10, 27, 5, 0), 1, True),
            # Control: yesterday's boundary across a month end (day 0 normalizes).
            ((2026, 2, 28, 3, 0), (2026, 3, 1, 0, 30), 4, True),
            # Fall back: midnight already passed at 00:30 EDT, no second reset.
            ((2026, 11, 1, 0, 30), (2026, 11, 1, 5, 0), 0, False),
            # Fall back: yesterday's 23:00 passed before 23:30, so no reset at 05:00.
            ((2026, 10, 31, 23, 30), (2026, 11, 1, 5, 0), 23, False),
            # Spring forward: midnight lies between 23:30 and 05:00.
            ((2026, 3, 7, 23, 30), (2026, 3, 8, 5, 0), 0, True),
            # Spring forward: 01:00 lies between 00:30 and 05:00.
            ((2026, 3, 8, 0, 30), (2026, 3, 8, 5, 0), 1, True),
            # Fall back, reset hour 1 (the repeated hour): one reset across the night.
            ((2026, 10, 31, 23, 30), (2026, 11, 1, 1, 30), 1, True),
            ((2026, 11, 1, 1, 30), (2026, 11, 2, 0, 30), 1, False),
            # Spring forward, reset hour 2 (the skipped hour): one reset across the gap.
            ((2026, 3, 8, 1, 30), (2026, 3, 8, 3, 30), 2, True),
            ((2026, 3, 8, 3, 30), (2026, 3, 9, 1, 0), 2, False),
        ],
        ids=[
            "control-crossed-midnight",
            "control-after-midnight",
            "control-crossed-1am",
            "control-yesterday-across-month-end",
            "fall-back-no-second-reset",
            "fall-back-yesterday-23h-already-passed",
            "spring-forward-midnight",
            "spring-forward-1am",
            "fall-back-repeated-hour-resets",
            "fall-back-repeated-hour-resets-once",
            "spring-forward-skipped-hour-resets",
            "spring-forward-skipped-hour-resets-once",
        ],
    )
    def test_daily_boundary_is_local_wall_clock_hour(
        self,
        local_tz: Any,
        last: tuple[int, ...],
        now: tuple[int, ...],
        hour: int,
        expected: bool,
    ) -> None:
        local_tz("America/New_York")
        result = should_rotate_generation(self._ny(*last), self._ny(*now), daily_reset_hour=hour)
        assert result is expected


class _Sessions:
    """The narrow session-manager surface :func:`bind_origin_mirror` touches."""

    def __init__(self, *, raise_on_set: BaseException | None = None) -> None:
        self.mirror_links: dict[str, ChannelLink] = {}
        self.opt_outs: set[str] = set()
        self.writes = 0
        self._raise_on_set = raise_on_set

    def mirror_opt_out(self, key: str) -> bool:
        return key in self.opt_outs

    def get_mirror_link(self, key: str) -> ChannelLink | None:
        return self.mirror_links.get(key)

    def set_mirror_link(self, key: str, link: ChannelLink) -> None:
        if self._raise_on_set is not None:
            raise self._raise_on_set
        self.writes += 1
        self.mirror_links[key] = link


_HERE = ChannelLink("discord", channel_id="c1")


class TestBindOriginMirror:
    def test_an_unbound_conversation_is_bound_to_itself(self) -> None:
        sess = _Sessions()
        assert bind_origin_mirror(sess, key="discord:kirocrew:direct:u1", location=_HERE) is True
        assert sess.mirror_links == {"discord:kirocrew:direct:u1": _HERE}

    def test_the_steady_state_is_a_read(self) -> None:
        """The re-assert runs per turn, so the repeating path must not write.

        A mutation rewrites the whole session map on the event loop; a per-turn
        write would put that stall on every message.
        """
        sess = _Sessions()
        for _ in range(5):
            bind_origin_mirror(sess, key="k", location=_HERE)
        assert sess.writes == 1

    def test_an_explicit_bind_to_another_location_is_not_repointed(self) -> None:
        """Nothing repoints a binding — a swept or rival-claimed one is REMOVED.

        So a binding naming another conversation on this channel is deliberate
        (the dashboard can bind a surfaced session anywhere), and re-pointing it
        at the origin would undo an explicit action with no signal.
        """
        sess = _Sessions()
        chosen = ChannelLink("discord", channel_id="c-elsewhere")
        sess.mirror_links["k"] = chosen
        assert bind_origin_mirror(sess, key="k", location=_HERE) is False
        assert sess.mirror_links["k"] == chosen

    def test_an_explicit_bind_on_ANOTHER_CHANNEL_is_preserved(self) -> None:
        """The dashboard can aim a session's mirror at any surface.

        A Discord conversation whose owner pointed its dashboard mirror at a
        Telegram chat must keep that target: overwriting it on the next Discord
        message would silently redirect their replies into this chat.
        """
        sess = _Sessions()
        chosen = ChannelLink("telegram", channel_id="7", thread_id=None)
        sess.mirror_links["k"] = chosen
        assert bind_origin_mirror(sess, key="k", location=_HERE) is False
        assert sess.mirror_links["k"] == chosen

    def test_a_real_slack_mirror_is_preserved(self) -> None:
        """The exception is the missing THREAD, not the channel type.

        A Slack mirror that names its thread is routable and deliberate.
        """
        sess = _Sessions()
        chosen = ChannelLink("slack", channel_id="C123", thread_id="1785370133.085469")
        sess.mirror_links["k"] = chosen
        assert bind_origin_mirror(sess, key="k", location=_HERE) is False
        assert sess.mirror_links["k"] == chosen

    def test_the_first_turns_bucket_row_does_not_block_the_bind(
        self, tmp_path, monkeypatch
    ) -> None:
        """``set_channel`` writes the namespaced bucket into ``slack_channel_id``
        with no thread, so every new channel session carries that row on its first
        turn. It is not a binding: an empty thread is Slack's own clear sentinel and
        never enters the reverse index, so nothing can be delivered through it. The
        STORE reads it as no mirror -- ``SessionMap.get_mirror_link`` never
        synthesizes a Slack mirror without a thread -- so this reader carries no
        copy of that rule and sees ``None``. A Slack binding that names a thread is
        deliberate and is left alone like any other.
        """
        from kiro_crew.session_map import SessionMap

        monkeypatch.setattr("kiro_crew.session_map.config_dir", lambda: tmp_path)
        store = SessionMap()
        sess = _Sessions()
        sess.get_mirror_link = store.get_mirror_link  # type: ignore[method-assign]
        sess.set_mirror_link = store.set_mirror_link  # type: ignore[method-assign]
        key = "discord:kirocrew:direct:u1"
        store.set_slack_link(key, "", "discord:u1")
        assert store.get_mirror_link(key) is None
        assert bind_origin_mirror(sess, key=key, location=_HERE) is True
        assert store.get_mirror_link(key) == _HERE

        threaded = "discord:kirocrew:direct:u2"
        store.set_slack_link(threaded, "1786300000.000100", "C0OPS")
        assert bind_origin_mirror(sess, key=threaded, location=_HERE) is False
        assert store.get_mirror_link(threaded) == ChannelLink(
            "slack", channel_id="C0OPS", thread_id="1786300000.000100"
        )

    def test_a_unified_bucket_is_never_bound(self) -> None:
        """``dm_scope="unified"`` collapses every user's DMs into one bucket.

        The channel and the user drop out of the key, so "the origin conversation"
        has no single answer and a binding there would deliver one user's
        dashboard replies into another user's chat.
        """
        sess = _Sessions()
        assert bind_origin_mirror(sess, key="unified:kirocrew", location=_HERE) is False
        assert bind_origin_mirror(sess, key="unified:kirocrew:gen4", location=_HERE) is False
        assert sess.mirror_links == {}

    def test_a_per_channel_bucket_under_the_same_config_is_bound(self) -> None:
        """The guard is read off the KEY, so only the collapsed shape is excluded.

        A forum/thread route keeps its full bucket under any scope.
        """
        sess = _Sessions()
        assert (
            bind_origin_mirror(sess, key="discord:kirocrew:group:t9", location=_HERE) is True
        )

    def test_an_opted_out_conversation_is_not_bound(self) -> None:
        sess = _Sessions()
        sess.opt_outs.add("k")
        assert bind_origin_mirror(sess, key="k", location=_HERE) is False
        assert sess.mirror_links == {}

    def test_the_opt_out_never_clears_a_binding_it_finds(self) -> None:
        """Declining is ALL it does: an explicit dashboard link must survive."""
        sess = _Sessions()
        sess.opt_outs.add("k")
        chosen = ChannelLink("discord", channel_id="c-elsewhere")
        sess.mirror_links["k"] = chosen
        assert bind_origin_mirror(sess, key="k", location=_HERE) is False
        assert sess.mirror_links["k"] == chosen

    def test_a_refused_claim_does_not_drop_the_turn(self) -> None:
        """This runs on the turn path: an uncaught raise answers the user nothing.

        Reachable for a transport declaring ``supports_session_resume`` — a
        dashboard session resumed into this conversation holds the location while
        the transport's in-memory resume registry is cold after a restart.
        """
        sess = _Sessions(raise_on_set=ConversationOwnershipConflict("held"))
        assert bind_origin_mirror(sess, key="k", location=_HERE) is False
        assert sess.mirror_links == {}

    def test_no_exception_from_the_claim_escapes(self) -> None:
        sess = _Sessions(raise_on_set=RuntimeError("session map on fire"))
        assert bind_origin_mirror(sess, key="k", location=_HERE) is False


class _RebindSessions:
    """The session-manager surface :func:`rebind_conversation_location` touches."""

    def __init__(self, *, occupied_by: str | None = None) -> None:
        self.mirror_links: dict[str, ChannelLink] = {}
        self.opt_outs: set[str] = set()
        self.cleared: list[tuple[str, str]] = []
        self.reasons: list[str] = []
        self.batch_depth = 0
        #: One entry per mutation, recording whether a batch was open for it.
        self.batched: list[bool] = []
        self._occupied_by = occupied_by

    @contextmanager
    def batched_save(self) -> Iterator[None]:
        self.batch_depth += 1
        try:
            yield
        finally:
            self.batch_depth -= 1

    def set_mirror_link(self, key: str, link: Any, *, reason: str = "") -> None:
        # Interface parity with the real map: an inbound-committed occupant makes
        # the conversation exclusive, and the claim is refused BEFORE it mutates.
        if self._occupied_by is not None and self._occupied_by != key:
            raise ConversationOwnershipConflict("conversation is already held")
        self.batched.append(self.batch_depth > 0)
        self.reasons.append(reason)
        self.mirror_links[key] = link

    def set_mirror_opt_out(self, key: str, opted_out: bool) -> None:
        self.batched.append(self.batch_depth > 0)
        if opted_out:
            self.opt_outs.add(key)
        else:
            self.opt_outs.discard(key)

    def clear_mirror_link(self, key: str, *, reason: str = "") -> bool:
        self.batched.append(self.batch_depth > 0)
        self.cleared.append((key, reason))
        return self.mirror_links.pop(key, None) is not None

    def clear_older_mirror_spelling(self, key: str, *, reason: str = "") -> bool:
        return self.clear_mirror_link(legacy_dashboard_mirror_key(key), reason=reason)


_KEY = "telegram:kirocrew:direct:7"


class TestRebindConversationLocation:
    """The in-channel ``/link``, shared by every DM channel.

    The counterpart of ``release_conversation_location``: that one frees the
    location and returns the unlink reply, this one claims it and returns the link
    reply. Three channels carried byte-identical copies of the sequence.
    """

    def test_the_location_is_claimed_and_the_refusal_withdrawn(self) -> None:
        # Withdrawing the opt-out is the load-bearing half: a rebind without it is
        # undone by the next automatic bind check.
        sess = _RebindSessions()
        sess.opt_outs.add(_KEY)
        here = ChannelLink("telegram", channel_id="7")
        rebind_conversation_location(sess, key=_KEY, location=here, unlink_command="/unlink")
        assert sess.mirror_links == {_KEY: here}
        assert sess.opt_outs == set()

    def test_the_legacy_spelling_is_cleared_with_the_audited_reason(self) -> None:
        # A pre-unification row still answers a clear, so leaving it behind lets a
        # stale binding outlive the rebind.
        sess = _RebindSessions()
        rebind_conversation_location(
            sess,
            key=_KEY,
            location=ChannelLink("telegram", channel_id="7"),
            unlink_command="/unlink",
        )
        assert sess.cleared == [(legacy_dashboard_mirror_key(_KEY), UNBIND_REASON_ORIGIN_REBIND)]
        assert sess.reasons == [UNBIND_REASON_ORIGIN_REBIND]

    def test_every_mutation_lands_in_one_batched_write(self) -> None:
        # Three mutations, each of which would otherwise rewrite the entire
        # session map on the event loop for one user-visible action.
        sess = _RebindSessions()
        rebind_conversation_location(
            sess,
            key=_KEY,
            location=ChannelLink("telegram", channel_id="7"),
            unlink_command="/unlink",
        )
        assert sess.batched == [True, True, True]
        assert sess.batch_depth == 0

    def test_a_refused_claim_persists_nothing(self) -> None:
        """The ordering guard: the claim goes first inside the batch.

        ``batched_save`` writes on the way out even when the block raises, so a
        refusal raised after the opt-out withdrawal would persist that withdrawal
        for a link that never happened — silently turning mirroring back on.
        """
        sess = _RebindSessions(occupied_by="dashboard:chat-1")
        sess.opt_outs.add(_KEY)
        try:
            rebind_conversation_location(
                sess,
                key=_KEY,
                location=ChannelLink("telegram", channel_id="7"),
                unlink_command="/unlink",
            )
        except ConversationOwnershipConflict:
            pass
        else:  # pragma: no cover - the fake refuses, so this is a broken test
            raise AssertionError("an occupied location must refuse the claim")
        assert sess.opt_outs == {_KEY}, "a refused link withdrew the refusal anyway"
        assert sess.batched == [], "a refused link wrote something"

    def test_the_reply_differs_only_in_the_channels_own_unlink_command(self) -> None:
        # The sentence is user-facing and identical everywhere; only the command
        # token is the channel's, which is why it is the one parameter.
        sess = _RebindSessions()
        here = ChannelLink("telegram", channel_id="7")
        plain = rebind_conversation_location(
            sess, key=_KEY, location=here, unlink_command="/unlink"
        )
        coded = rebind_conversation_location(
            sess, key=_KEY, location=here, unlink_command="`!unlink`"
        )
        assert plain == (
            "✅ Linked. Replies from the dashboard for this conversation will also "
            "show up here. Send /unlink to stop."
        )
        assert coded == plain.replace("/unlink", "`!unlink`")


class TestUnbindReasonVocabulary:
    """The audited reason strings are a closed set with one home.

    A call site that invents a spelling fragments the audit trail into groups
    nothing can join, and a duplicate value makes two causes indistinguishable in
    it. Both are cheap to pin and impossible to notice by reading a diff.
    """

    def test_the_vocabulary_is_closed_and_unambiguous(self) -> None:
        from kiro_crew.messaging import link as link_mod

        declared = [
            value
            for name, value in vars(link_mod).items()
            if name.startswith("UNBIND_REASON_") and isinstance(value, str)
        ]
        # Closed set, and no two causes share a spelling — a duplicate would make
        # them indistinguishable in the audit.
        assert set(declared) == set(link_mod.UNBIND_REASONS)
        assert len(declared) == len(set(declared))

    def test_no_call_site_passes_a_bare_reason_literal(self) -> None:
        """A literal at a binding call site bypasses the vocabulary entirely.

        Scoped by AST to the methods that actually carry an unbind reason —
        ``reason=`` is an ordinary kwarg name elsewhere in the package (autonudge
        stop reasons, history archive reasons), and a text scan would flag those.
        The planted sample proves the scanner fires at all.
        """
        import ast

        from source_corpus import parsed_candidates, src_root

        binding_calls = {
            "clear_mirror_link",
            "clear_mirror_links_at",
            "set_mirror_link",
            "delete",
        }

        def _bare_reasons(tree: ast.AST) -> list[int]:
            hits = []
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                if name not in binding_calls:
                    continue
                for kw in node.keywords:
                    if kw.arg == "reason" and isinstance(kw.value, ast.Constant):
                        hits.append(kw.value.lineno)
            return hits

        planted = ast.parse('s.clear_mirror_link(key, reason="made_up")\n')
        assert len(_bare_reasons(planted)) == 1, "the scanner does not fire"

        pkg = src_root()
        # A flagged call names a binding method and passes ``reason=``, so only the
        # files whose text holds both are parsed.
        candidates = parsed_candidates(
            require_all=("reason",), require_any=sorted(binding_calls), skip_syntax_errors=False
        )
        offenders = [
            f"{path.relative_to(pkg)}:{line}"
            for path, _text, tree in candidates
            if "_vendor" not in path.parts
            for line in _bare_reasons(tree)
        ]
        assert not offenders, (
            "unbind reasons must come from messaging.link's UNBIND_REASON_* "
            f"constants, not bare literals: {offenders}"
        )


class TestChannelLinkPrincipal:
    """``ChannelLink.principal``: recorded beside the location, never part of it."""

    def test_equality_is_the_location_alone(self) -> None:
        """Every binding match in the map and the resume paths compares links by
        value, so a recorded peer must not make one location read as two."""
        bare = ChannelLink("discord", channel_id="dm-9")
        recorded = ChannelLink("discord", channel_id="dm-9", principal="42")
        other_peer = ChannelLink("discord", channel_id="dm-9", principal="77")
        assert bare == recorded == other_peer
        assert recorded != ChannelLink("discord", channel_id="dm-8", principal="42")

    def test_the_record_serializes_only_when_present(self) -> None:
        bare = ChannelLink("discord", channel_id="dm-9")
        assert bare.to_dict() == {
            "channel_type": "discord",
            "channel_id": "dm-9",
            "thread_id": None,
        }
        recorded = ChannelLink("discord", channel_id="dm-9", principal="42")
        assert recorded.to_dict()["principal"] == "42"

    def test_the_record_survives_a_round_trip(self) -> None:
        recorded = ChannelLink("discord", channel_id="dm-9", principal="42")
        back = ChannelLink.from_dict(recorded.to_dict())
        assert back == recorded and back.principal == "42"

    def test_a_row_written_without_the_field_reads_as_naming_nobody(self) -> None:
        legacy = {"channel_type": "discord", "channel_id": "dm-9", "thread_id": None}
        assert ChannelLink.from_dict(legacy).principal is None
        # An empty string stored by any writer is the same absence, not a peer.
        assert ChannelLink.from_dict({**legacy, "principal": ""}).principal is None

    def test_the_admission_rides_with_the_record_and_outside_equality(self) -> None:
        """The gateway's MAC over the row travels like the principal: emitted only
        when set, read back verbatim, and never part of the location's identity."""
        bare = ChannelLink("discord", channel_id="dm-9")
        assert "admission" not in bare.to_dict()
        signed = ChannelLink("discord", channel_id="dm-9", principal="42", admission="ab" * 32)
        assert signed.to_dict()["admission"] == "ab" * 32
        back = ChannelLink.from_dict(signed.to_dict())
        assert back.admission == "ab" * 32 and back.principal == "42"
        assert back == bare
        assert ChannelLink.from_dict({**bare.to_dict(), "admission": ""}).admission is None

    def test_same_row_is_the_whole_row_where_equality_is_the_location(self) -> None:
        """A rollback's ownership guard asks "is this still the row I wrote?", and
        two rows at one location under different admissions -- a re-link after a key
        rotation -- are different rows even though they are the same binding."""
        mine = ChannelLink("discord", channel_id="dm-9", principal="42", admission="ab" * 32)
        refreshed = ChannelLink("discord", channel_id="dm-9", principal="42", admission="cd" * 32)
        other_peer = ChannelLink("discord", channel_id="dm-9", principal="55", admission="ab" * 32)
        bare = ChannelLink("discord", channel_id="dm-9")
        assert mine == refreshed == other_peer == bare, "location equality is unchanged"
        assert mine.same_row(ChannelLink.from_dict(mine.to_dict()))
        assert bare.same_row(ChannelLink("discord", channel_id="dm-9"))
        assert not mine.same_row(refreshed)
        assert not mine.same_row(other_peer)
        assert not mine.same_row(bare) and not bare.same_row(mine)
        assert not mine.same_row(ChannelLink("discord", channel_id="dm-10", principal="42"))
        assert not mine.same_row(None) and not mine.same_row(mine.to_dict())
