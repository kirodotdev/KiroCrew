"""Channel switching and the standalone gateway restart.

* ``POST /api/update/channel`` switches release lane. The name becomes a feed URL
  path segment and an installer argument, so the allowlist is asserted directly.
* ``POST /api/restart`` restarts the gateway WITHOUT updating, so a wheel install
  can reload after running the installer command in a terminal.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import Callable
from unittest.mock import DEFAULT, MagicMock, patch

import pytest
from aiohttp import web

from kiro_crew.dashboard.handlers import updates, updates_apply
from kiro_crew.platform import update_layout
from kiro_crew.platform.update_layout import InstallLayout

_UPDATES_LOGGER = "kiro_crew.dashboard.handlers.updates"


@pytest.fixture(autouse=True)
def _isolated_channel_home(monkeypatch, tmp_path):
    """Point the channel file at a tmp dir so no test touches the real data home."""
    monkeypatch.setattr(update_layout, "data_home", lambda: tmp_path)
    return tmp_path


def _request(body: object) -> web.Request:
    """A minimal request stub: only ``.json()`` and ``app["state"]`` are read."""
    req = MagicMock()

    async def _json() -> object:
        if isinstance(body, Exception):
            raise body
        return body

    req.json = _json
    state = MagicMock()
    state._gateway_restart_task = None
    state._gateway_restart_in_progress = False
    state.owner_id = ""  # no owner configured: the local bootstrap subject is the owner
    req.app = {"state": state}
    # Both routes are owner-gated: model the dashboard owner's claims.
    claims = {"app": "", "user": "local-app"}
    req.__contains__.side_effect = lambda key: key in claims
    req.__getitem__.side_effect = lambda key: claims[key] if key in claims else DEFAULT
    req.get.side_effect = lambda key, *default: claims[key] if key in claims else DEFAULT
    return req


class TestSetReleaseChannel:
    """The writer that owns the channel file."""

    def test_round_trips_every_published_channel(self, _isolated_channel_home):
        for channel in update_layout.RELEASE_CHANNELS:
            assert update_layout.set_release_channel(channel) == channel
            assert update_layout.release_channel() == channel

    def test_normalizes_case_and_whitespace(self, _isolated_channel_home):
        assert update_layout.set_release_channel("  Insider \n") == "insider"
        assert update_layout.release_channel() == "insider"

    def test_writes_the_same_byte_format_cli_sh_writes(self, _isolated_channel_home):
        # cli.sh does `printf '%s\n' "$CHANNEL"`. Matching it keeps the two
        # writers interchangeable; a missing newline would still read back fine
        # but would make the files differ for no reason.
        update_layout.set_release_channel("nightly")
        assert (_isolated_channel_home / "channel").read_text(encoding="utf-8") == "nightly\n"

    @pytest.mark.parametrize(
        "junk",
        [
            "",
            "   ",
            "beta",
            "../../etc/passwd",
            "stable/../nightly",
            "stable\nnightly",
            "https://evil.example/feed",
        ],
    )
    def test_rejects_anything_off_the_allowlist(self, junk, _isolated_channel_home):
        # REJECT, never sanitize: the value lands in a feed URL path segment and
        # in a shell command. A traversal or newline that merely got stripped
        # would still prove the guard is a filter rather than a gate.
        with pytest.raises(ValueError):
            update_layout.set_release_channel(junk)
        assert not (_isolated_channel_home / "channel").exists()

    def test_a_rejected_write_leaves_a_prior_channel_intact(self, _isolated_channel_home):
        update_layout.set_release_channel("insider")
        with pytest.raises(ValueError):
            update_layout.set_release_channel("beta")
        assert update_layout.release_channel() == "insider"

    def test_leaves_no_temp_file_behind(self, _isolated_channel_home):
        update_layout.set_release_channel("stable")
        assert [p.name for p in _isolated_channel_home.iterdir()] == ["channel"]


class TestChannelEndpoint:
    """``POST /api/update/channel``."""

    def _feed_layout(self) -> InstallLayout:
        return InstallLayout(
            kind="wheel", proj="", is_git=False, is_externally_managed=False, guidance=""
        )

    def test_switches_and_rechecks_against_the_new_feed(self, _isolated_channel_home):
        update_layout.set_release_channel("stable")
        checked: list[None] = []

        async def _fake_check() -> None:
            checked.append(None)

        with (
            patch.object(updates, "detect_install_layout", return_value=self._feed_layout()),
            patch.object(updates, "_do_update_check", _fake_check),
        ):
            resp = asyncio.run(updates.api_update_channel(_request({"channel": "insider"})))

        assert resp.status == 200
        assert update_layout.release_channel() == "insider"
        # The re-check is what stops the panel from presenting the PREVIOUS
        # lane's verdict as this lane's answer.
        assert len(checked) == 1

    def test_switch_response_carries_the_recheck_stamp(self, _isolated_channel_home, monkeypatch):
        """The same stamp the status frame carries, so the panel can order the two."""
        update_layout.set_release_channel("stable")

        async def _fake_check() -> None:
            monkeypatch.setattr(updates, "_last_update_check", 1_700_000_456.0)

        with (
            patch.object(updates, "detect_install_layout", return_value=self._feed_layout()),
            patch.object(updates, "_do_update_check", _fake_check),
        ):
            resp = asyncio.run(updates.api_update_channel(_request({"channel": "insider"})))

        assert json.loads(resp.body.decode())["last_checked_at"] == 1_700_000_456.0

    def test_switch_response_carries_the_folded_display_sibling(self, _isolated_channel_home):
        """The switch response is the check contract re-run against the new
        lane, and the panel adopts it wholesale — so it must carry the same
        display-only ``latest_version_display`` sibling as ``api_update_check``
        (folded on stable, verbatim elsewhere) or a switch would blank the
        clean display back to the raw promoted stamp."""
        update_layout.set_release_channel("insider")

        async def _fake_check() -> None:
            # What the real re-check leaves behind after a stable switch finds
            # the promoted candidate: the raw stamp, never pre-folded.
            updates._set_update_info(
                update_available=True, latest_version="0.4.0rc14", channel="stable"
            )

        try:
            with (
                patch.object(updates, "detect_install_layout", return_value=self._feed_layout()),
                patch.object(updates, "_do_update_check", _fake_check),
            ):
                resp = asyncio.run(updates.api_update_channel(_request({"channel": "stable"})))

            assert resp.status == 200
            body = json.loads(resp.text)
            # Raw for arm/apply, folded for humans — per the NEW channel.
            assert body["latest_version"] == "0.4.0rc14"
            assert body["latest_version_display"] == "0.4.0"
        finally:
            updates._set_update_info()

    def test_the_switch_never_reads_the_channel_file_on_the_event_loop(
        self, _isolated_channel_home
    ):
        """The invalidation must not re-read ``$KIROCREW_HOME/channel``.

        ``release_channel()`` is a sync ``read_text`` on a data home that may be on
        NFS, so it can freeze the loop; the validated channel is already in hand.
        """
        update_layout.set_release_channel("stable")

        def _explode() -> str:  # pragma: no cover - must not be called
            raise AssertionError("release_channel() must not be read on the event loop")

        async def _fake_check() -> None:
            return None

        with (
            patch.object(updates, "detect_install_layout", return_value=self._feed_layout()),
            patch.object(updates, "_do_update_check", _fake_check),
            patch.object(updates, "_release_channel", _explode),
        ):
            resp = asyncio.run(updates.api_update_channel(_request({"channel": "insider"})))

        assert resp.status == 200
        # The channel the user just chose still has to reach the client: carrying
        # it through the reset is what keeps the switcher from blanking.
        assert json.loads(resp.text)["channel"] == "insider"

    def test_the_superseded_branch_never_reads_the_channel_on_the_loop(
        self, _isolated_channel_home
    ):
        """The discard path must offload its channel read, not block the loop.

        Same hazard as the invalidation: ``release_channel()`` is a synchronous
        read of the data home, which can be an NFS/SMB mount. Here the value cannot
        simply be passed in — the file is the authority on which lane the install
        now follows — so it has to move off the loop instead.
        """
        update_layout.set_release_channel("stable")
        reads: list[str] = []

        def _tracked_read() -> str:
            # Records the CALLING thread: the whole point is that this does not run
            # on the loop's thread.
            reads.append(threading.current_thread().name)
            return "nightly"

        started = asyncio.Event()
        release = asyncio.Event()

        async def _slow_feed_check(*_a, **_k):
            started.set()
            await release.wait()
            return {"update_available": True, "latest_version": "9.9.9"}

        async def _scenario() -> None:
            loop_thread = threading.current_thread().name
            with (
                patch.object(updates, "detect_install_layout", return_value=self._feed_layout()),
                patch.object(updates, "_check_release_feed", _slow_feed_check),
                patch.object(updates, "_release_channel", _tracked_read),
            ):
                slow = asyncio.create_task(updates._do_update_check())
                await started.wait()
                updates._invalidate_update_check("nightly")
                release.set()
                await slow

            assert reads, "the discard path must still resolve the current channel"
            assert (
                loop_thread not in reads
            ), f"the channel read ran on the event loop thread: {reads}"

        asyncio.run(_scenario())

    def test_the_guard_is_held_across_the_awaited_cleanup(self, _isolated_channel_home):
        """A newer verdict must not be erased by the check it superseded.

        The discard path awaits a channel read. If the single-flight guard were
        released BEFORE that await, a status poll could start and finish a fresh
        check while this one is parked, and the reset would then land on top of the
        newer answer.
        """
        update_layout.set_release_channel("stable")
        seen: list[bool] = []

        def _slow_read() -> str:
            # Sampled from the worker thread while the coroutine is parked on it:
            # this is exactly the window a second check could squeeze into.
            seen.append(updates._check_task is not None)
            return "nightly"

        started = asyncio.Event()
        release = asyncio.Event()

        async def _slow_feed_check(*_a, **_k):
            started.set()
            await release.wait()
            return {"update_available": True, "latest_version": "9.9.9"}

        async def _scenario() -> None:
            with (
                patch.object(updates, "detect_install_layout", return_value=self._feed_layout()),
                patch.object(updates, "_check_release_feed", _slow_feed_check),
                patch.object(updates, "_release_channel", _slow_read),
            ):
                slow = asyncio.create_task(updates._do_update_check())
                await started.wait()
                updates._invalidate_update_check("nightly")
                release.set()
                await slow

        asyncio.run(_scenario())
        assert seen == [True], (
            "the single-flight guard was already released during the awaited "
            f"cleanup, so a concurrent check could interleave: {seen}"
        )
        # And it must not stay held afterwards — that leak stops every future check.
        assert updates._check_task is None

    def test_a_failure_in_cleanup_still_releases_task_ownership(self, _isolated_channel_home):
        """A cleanup exception must not leave a finished task as the owner."""
        update_layout.set_release_channel("stable")

        def _explode() -> str:
            raise OSError("channel file unreadable")

        started = asyncio.Event()
        release = asyncio.Event()

        async def _slow_feed_check(*_a, **_k):
            started.set()
            await release.wait()
            return {"update_available": False}

        async def _scenario() -> None:
            with (
                patch.object(updates, "detect_install_layout", return_value=self._feed_layout()),
                patch.object(updates, "_check_release_feed", _slow_feed_check),
                patch.object(updates, "_release_channel", _explode),
            ):
                slow = asyncio.create_task(updates._do_update_check())
                await started.wait()
                updates._invalidate_update_check("nightly")
                release.set()
                with pytest.raises(OSError):
                    await slow

        asyncio.run(_scenario())
        assert updates._check_task is None, (
            "finished task ownership leaked on the error path, so later checks "
            "would keep joining a dead worker"
        )

    def test_channel_switch_reruns_after_waiting_for_the_previous_generation(
        self, _isolated_channel_home
    ):
        """A channel switch waits for the old task, then checks the new channel."""
        update_layout.set_release_channel("stable")
        updates._set_update_info(
            update_available=True, latest_version="9.9.9", check_status="succeeded"
        )
        old_generation = updates._check_generation
        checked_channels: list[str] = []

        async def _scenario():
            release = asyncio.Event()

            async def _existing_check() -> None:
                await release.wait()

            async def _fresh_check() -> None:
                checked_channels.append(update_layout.release_channel())
                updates._set_update_info(
                    channel="nightly",
                    update_available=False,
                    latest_version="",
                    check_status="succeeded",
                )

            shared = asyncio.create_task(_existing_check())
            with (
                patch.object(updates, "detect_install_layout", return_value=self._feed_layout()),
                patch.object(updates, "_check_task", shared),
                patch.object(updates, "_check_task_generation", old_generation),
                patch.object(updates, "_run_update_check", _fresh_check),
            ):
                pending = asyncio.create_task(
                    updates.api_update_channel(_request({"channel": "nightly"}))
                )
                await asyncio.sleep(0)
                assert not pending.done()
                release.set()
                return await pending

        resp = asyncio.run(_scenario())

        assert resp.status == 200
        assert checked_channels == ["nightly"]
        assert updates._update_info["check_status"] == "succeeded"
        assert updates._update_info["update_available"] is False
        assert updates._update_info["latest_version"] == ""
        payload = json.loads(resp.body.decode())
        assert payload["channel"] == "nightly"
        assert "--channel nightly" in payload["update_command"]

    @pytest.mark.parametrize("junk", ["beta", "../../etc/passwd", ""])
    def test_rejects_an_unknown_channel_without_writing(self, junk, _isolated_channel_home):
        with patch.object(updates, "detect_install_layout", return_value=self._feed_layout()):
            resp = asyncio.run(updates.api_update_channel(_request({"channel": junk})))
        assert resp.status == 400
        assert not (_isolated_channel_home / "channel").exists()

    def test_rejects_a_non_string_channel(self, _isolated_channel_home):
        with patch.object(updates, "detect_install_layout", return_value=self._feed_layout()):
            resp = asyncio.run(updates.api_update_channel(_request({"channel": ["insider"]})))
        assert resp.status == 400

    def test_rejects_invalid_json(self, _isolated_channel_home):
        resp = asyncio.run(updates.api_update_channel(_request(ValueError("bad json"))))
        assert resp.status == 400

    @pytest.mark.parametrize("body", [[], "insider", 7, None, True])
    def test_rejects_a_non_object_body_with_400_not_500(self, body, _isolated_channel_home):
        """A JSON array or scalar parses fine and then has no ``.get``.

        Without an explicit type check the handler raises AttributeError and
        answers 500 to an authenticated caller, where 400 is the honest answer.
        """
        with patch.object(updates, "detect_install_layout", return_value=self._feed_layout()):
            resp = asyncio.run(updates.api_update_channel(_request(body)))
        assert resp.status == 400
        assert not (_isolated_channel_home / "channel").exists()

    def test_a_check_superseded_by_a_switch_reruns_the_new_channel(self, _isolated_channel_home):
        """A superseded shared check is followed by one for the new channel."""
        update_layout.set_release_channel("stable")
        checked_channels: list[str] = []

        async def _scenario() -> None:
            started = asyncio.Event()
            release = asyncio.Event()

            async def _slow_feed_check(capability: object) -> None:
                channel = update_layout.release_channel()
                checked_channels.append(channel)
                if len(checked_channels) == 1:
                    started.set()
                    await release.wait()
                updates._set_update_info(
                    managed_by="kirocrew",
                    channel=channel,
                    update_available=channel == "stable",
                    latest_version="1.2.3" if channel == "stable" else "",
                    check_status="succeeded",
                )

            with (
                patch.object(updates, "detect_install_layout", return_value=self._feed_layout()),
                patch.object(updates, "_check_release_feed", _slow_feed_check),
            ):
                slow = asyncio.create_task(updates._do_update_check())
                await started.wait()
                updates._invalidate_update_check("nightly")
                update_layout.set_release_channel("nightly")
                release.set()
                await slow

        asyncio.run(_scenario())

        assert checked_channels == ["stable", "nightly"]
        assert updates._update_info["check_status"] == "succeeded"
        assert updates._update_info["channel"] == "nightly"
        assert updates._update_info["update_available"] is False
        assert updates._update_info["latest_version"] == ""
        assert updates._last_update_check > 0.0

    def test_refuses_a_git_checkout(self, _isolated_channel_home):
        # A git checkout follows its remote; writing a channel file would be a
        # control that appears to work and changes nothing.
        layout = InstallLayout(
            kind="git", proj="/x", is_git=True, is_externally_managed=False, guidance=""
        )
        with patch.object(updates, "detect_install_layout", return_value=layout):
            resp = asyncio.run(updates.api_update_channel(_request({"channel": "insider"})))
        assert resp.status == 409
        assert not (_isolated_channel_home / "channel").exists()

    @pytest.mark.parametrize("kind", ["dmg", "appimage", "nsis", "docker"])
    def test_refuses_an_externally_managed_install(self, kind, _isolated_channel_home):
        layout = InstallLayout(
            kind=kind,
            proj="",
            is_git=False,
            is_externally_managed=True,
            guidance=update_layout.EXTERNALLY_MANAGED[kind],
        )
        with patch.object(updates, "detect_install_layout", return_value=layout):
            resp = asyncio.run(updates.api_update_channel(_request({"channel": "insider"})))
        assert resp.status == 409
        assert not (_isolated_channel_home / "channel").exists()
        # A Windows desktop install's channel has one writer, the app's Settings.
        error = json.loads(resp.body)["error"]
        assert ("desktop app's Settings" in error) == (kind == "nsis")

    def test_refuses_a_command_managed_install(self, _isolated_channel_home):
        """A policy-pinned provider never reads the channel file — refuse, don't lie.

        The layout probe is booby-trapped: the refusal must fire BEFORE the git
        shell-out, because a command-managed host owes the caller the same
        answer regardless of what the install tree happens to look like.
        """
        from kiro_crew.platform.update_provider import CommandProvider

        provider = CommandProvider(check_command="check-cmd")
        with (
            patch.object(updates, "resolve_provider", return_value=provider),
            patch.object(
                updates,
                "detect_install_layout",
                side_effect=AssertionError("layout probe must not run"),
            ),
        ):
            resp = asyncio.run(updates.api_update_channel(_request({"channel": "insider"})))
        assert resp.status == 409
        assert json.loads(resp.body)["code"] == "channel_not_applicable_command_managed"
        assert not (_isolated_channel_home / "channel").exists()

    def test_reports_a_write_failure_instead_of_claiming_success(self, _isolated_channel_home):
        with (
            patch.object(updates, "detect_install_layout", return_value=self._feed_layout()),
            patch.object(updates, "set_release_channel", side_effect=OSError("read-only fs")),
        ):
            resp = asyncio.run(updates.api_update_channel(_request({"channel": "insider"})))
        assert resp.status == 500


class TestUpdateRevalidate:
    """``POST /api/update/revalidate`` — the CLI's post-update badge reconcile.

    Auth is loopback + local secret, NOT the owner gate: an ``X-Local-Secret`` call
    has no owner identity and would get 403. A wrong secret or remote origin is refused.
    """

    @staticmethod
    def _cli_request(secret: str, *, remote: str = "127.0.0.1", header: str | None = None):
        """A request stub carrying the CLI's loopback origin + local-secret header."""
        req = MagicMock()
        req.remote = remote
        req.headers = {"X-Local-Secret": header if header is not None else secret}
        state = MagicMock()
        req.app = {"state": state, "local_secret": secret}
        return req

    def test_invalidates_then_rechecks_in_order(self, _isolated_channel_home):
        """On valid CLI auth the endpoint drops the cache, THEN re-runs the check.

        Order matters: a re-check that ran before the invalidation would just
        re-pin the stale verdict. The check re-derives against the channel this
        install follows, so the invalidation is passed that same channel.
        """
        update_layout.set_release_channel("stable")
        calls: list[str] = []

        def _fake_invalidate(channel: str) -> None:
            calls.append(f"invalidate:{channel}")

        async def _fake_check() -> None:
            calls.append("recheck")
            updates._set_update_info(
                channel="stable",
                update_available=False,
                latest_version="",
                check_status="succeeded",
            )

        with (
            patch.object(updates, "_invalidate_update_check", _fake_invalidate),
            patch.object(updates, "_do_update_check", _fake_check),
        ):
            resp = asyncio.run(updates.api_update_revalidate(self._cli_request("s3cret")))

        assert resp.status == 200
        assert calls == ["invalidate:stable", "recheck"]
        payload = json.loads(resp.body.decode())
        assert payload == {"ok": True}

    def test_wrong_secret_is_refused_without_rechecking(self, _isolated_channel_home):
        called: list[str] = []

        async def _fake_check() -> None:
            called.append("recheck")

        with (
            patch.object(updates, "_invalidate_update_check", lambda ch: called.append("inv")),
            patch.object(updates, "_do_update_check", _fake_check),
        ):
            resp = asyncio.run(
                updates.api_update_revalidate(self._cli_request("s3cret", header="wrong"))
            )
        assert resp.status == 403
        assert called == [], "a refused caller still reached the cache"

    def test_non_loopback_is_refused(self, _isolated_channel_home):
        called: list[str] = []
        with patch.object(updates, "_invalidate_update_check", lambda ch: called.append("inv")):
            resp = asyncio.run(
                updates.api_update_revalidate(self._cli_request("s3cret", remote="10.0.0.5"))
            )
        assert resp.status == 403
        assert called == []

    def test_kernel_attested_unix_peer_is_admitted(self, _isolated_channel_home):
        """The CLI's owner-verified send prefers the owner-only AF_UNIX socket,
        where ``request.remote`` is empty; a same-user peer the kernel confirms
        (``check_peer_is_self`` MATCH) is admitted, the secret still required."""
        from kiro_crew.mcp_gateway.socketsec import PeerCredResult

        called: list[str] = []

        async def _fake_check() -> None:
            called.append("recheck")

        with (
            patch("kiro_crew.dashboard.token_auth.request_is_unix_socket", lambda _r: True),
            patch(
                "kiro_crew.dashboard.handlers.core.check_peer_is_self",
                lambda _s: PeerCredResult.MATCH,
            ),
            patch.object(updates, "_invalidate_update_check", lambda ch: called.append("inv")),
            patch.object(updates, "_do_update_check", _fake_check),
        ):
            resp = asyncio.run(
                updates.api_update_revalidate(self._cli_request("s3cret", remote=""))
            )
        assert resp.status == 200
        assert called == ["inv", "recheck"]

    def test_foreign_unix_peer_is_refused(self, _isolated_channel_home):
        from kiro_crew.mcp_gateway.socketsec import PeerCredResult

        called: list[str] = []
        with (
            patch("kiro_crew.dashboard.token_auth.request_is_unix_socket", lambda _r: True),
            patch(
                "kiro_crew.dashboard.handlers.core.check_peer_is_self",
                lambda _s: PeerCredResult.MISMATCH,
            ),
            patch.object(updates, "_invalidate_update_check", lambda ch: called.append("inv")),
        ):
            resp = asyncio.run(
                updates.api_update_revalidate(self._cli_request("s3cret", remote=""))
            )
        assert resp.status == 403
        assert json.loads(resp.body.decode())["code"] == "loopback_only"
        assert called == []

    def test_non_ascii_secret_is_refused_not_crashed(self, _isolated_channel_home):
        """A non-ASCII X-Local-Secret must be an audited 403, never a TypeError/500.

        hmac.compare_digest raises TypeError on a str carrying a non-ASCII char,
        and this header is attacker-controllable on the tokenless bypass path, so
        a str compare would turn the auditable denial into an unaudited 500.
        """
        called: list[str] = []
        with patch.object(updates, "_invalidate_update_check", lambda ch: called.append("inv")):
            resp = asyncio.run(
                updates.api_update_revalidate(self._cli_request("s3cret", header="wröng"))
            )
        assert resp.status == 403
        assert called == [], "a refused non-ASCII secret still reached the cache"

    @pytest.mark.parametrize(
        "header",
        ["s3cret\udcff", "\udcff", "wröng\udc80"],
        ids=["trailing-surrogate", "only-surrogate", "non-ascii-and-surrogate"],
    )
    def test_a_lone_surrogate_secret_is_refused_and_audited(self, _isolated_channel_home, header):
        """aiohttp decodes a header value with ``surrogateescape``, so a non-UTF-8
        byte in ``X-Local-Secret`` arrives as a lone surrogate. A strict encode
        raises on it; the endpoint must answer its own audited 403 instead."""
        called: list[str] = []
        audited: list[dict[str, object]] = []

        async def fake_audit(request: object, **kwargs: object) -> None:
            audited.append(kwargs)

        with (
            patch.object(updates, "_invalidate_update_check", lambda ch: called.append("inv")),
            patch.object(updates, "_audit_update_event", fake_audit),
        ):
            resp = asyncio.run(
                updates.api_update_revalidate(self._cli_request("s3cret", header=header))
            )
        assert resp.status == 403
        assert json.loads(resp.body.decode())["code"] == "invalid_secret"
        assert audited == [
            {"operation": "update.revalidate", "outcome": "denied", "resources": "invalid-secret"}
        ]
        assert called == [], "a refused surrogate secret still reached the cache"

    def test_an_empty_secret_is_refused_and_audited(self, _isolated_channel_home):
        audited: list[dict[str, object]] = []

        async def fake_audit(request: object, **kwargs: object) -> None:
            audited.append(kwargs)

        with patch.object(updates, "_audit_update_event", fake_audit):
            resp = asyncio.run(
                updates.api_update_revalidate(self._cli_request("s3cret", header=""))
            )
        assert resp.status == 403
        assert [a["resources"] for a in audited] == ["invalid-secret"]


class TestRestartEndpoint:
    """``POST /api/restart``."""

    def test_replies_before_restarting(self):
        """The response must be produced without awaiting the restart.

        ``os.execv`` replaces the process image, so a restart performed inline
        would tear down the connection mid-response and the client could not tell
        "restarting" from "the request failed".
        """
        started = asyncio.Event()

        async def _fake_restart(_state: object, **_kwargs: object) -> None:
            started.set()

        async def _run() -> web.Response:
            req = _request({})
            req.app["state"]._background_tasks = set()
            with patch.object(updates, "_restart_gateway", _fake_restart):
                resp = await updates.api_gateway_restart(req)
                # Not yet restarted when the response is handed back.
                assert not started.is_set()
                await asyncio.sleep(0.4)
                assert started.is_set()
            return resp

        resp = asyncio.run(_run())
        assert resp.status == 200

    def test_a_restart_failure_is_surfaced_not_swallowed(self, caplog):
        caplog.set_level(logging.ERROR, logger=_UPDATES_LOGGER)

        async def _boom(_state: object, **_kwargs: object) -> None:
            raise RuntimeError("exec failed")

        async def _run() -> MagicMock:
            req = _request({})
            req.app["state"]._background_tasks = set()
            with patch.object(updates, "_restart_gateway", _boom):
                await updates.api_gateway_restart(req)
                await asyncio.sleep(0.4)
            return req.app["state"]

        state = asyncio.run(_run())
        # The user is told, rather than left watching a spinner that never ends.
        assert state.push_update_progress.called
        logged = [r for r in caplog.records if r.name == _UPDATES_LOGGER]
        assert [r.getMessage() for r in logged] == ["Gateway restart failed"]
        assert str(logged[0].exc_info[1]) == "exec failed"

    def test_duplicate_requests_share_one_restart_task(self):
        """Double-clicks cannot race two successors for one gateway port."""
        calls = 0
        release = asyncio.Event()

        async def _fake_restart(_state: object, **_kwargs: object) -> None:
            nonlocal calls
            calls += 1
            await release.wait()

        async def _run() -> tuple[web.Response, web.Response]:
            req = _request({})
            req.app["state"]._background_tasks = set()
            with patch.object(updates, "_restart_gateway", _fake_restart):
                first = await updates.api_gateway_restart(req)
                second = await updates.api_gateway_restart(req)
                assert json.loads(second.body)["already_in_progress"] is True
                await asyncio.sleep(0.3)
                assert calls == 1
                release.set()
                await asyncio.sleep(0)
            return first, second

        first, second = asyncio.run(_run())
        assert first.status == 200
        assert second.status == 200

    @staticmethod
    def _refused(
        *, answered: Callable[[], object] | None = None, **patches: object
    ) -> tuple[web.Response, MagicMock]:
        """POST /api/restart with the pre-drain checks patched.

        Returns the state as the handler leaves it: whether a restart task was
        recorded is settled when the handler returns, so no sleep is needed.
        ``answered`` runs as soon as the handler returns, before ``asyncio.run``
        waits for the worker threads it started.
        """

        async def _no_restart(_state: object) -> None:
            raise AssertionError("a refused restart reached _restart_gateway")

        async def _run() -> tuple[web.Response, MagicMock]:
            req = _request({})
            req.app["state"]._background_tasks = set()
            with (
                patch.object(updates, "_restart_gateway", _no_restart),
                patch.multiple(updates, create=False, **patches),
            ):
                resp = await updates.api_gateway_restart(req)
            if answered is not None:
                answered()
            return resp, req.app["state"]

        return asyncio.run(_run())

    def test_a_broken_launcher_is_refused_before_the_200(self):
        """A refusal after the 200 would reach a restart control only as a
        progress step it never reads, so the endpoint answers it on the request."""

        def _broken() -> str:
            raise ValueError("launcher is not executable")

        resp, state = self._refused(resolve_restart_launcher=_broken)
        assert resp.status == 409
        body = json.loads(resp.body)
        assert body["error"] == "Cannot restart: invalid gateway launcher path"
        assert body["code"] == "restart_launcher_invalid"
        assert state._gateway_restart_task is None, "a refused restart still recorded a task"
        assert not state._background_tasks

    def test_a_missing_interpreter_is_refused_before_the_200(self):
        platform_compat = MagicMock()
        platform_compat.execv_target_available.return_value = False
        with (
            patch("kiro_crew.platform.wheel_engine.respawn_executable", lambda: "/gone/python"),
            patch.object(updates.update_ownership, "clear_restart_deferral") as cleared,
        ):
            resp, state = self._refused(
                resolve_restart_launcher=lambda: None, platform_compat=platform_compat
            )
        assert resp.status == 409
        body = json.loads(resp.body)
        assert body["error"] == "Cannot restart: invalid Python executable path"
        assert body["code"] == "restart_interpreter_missing"
        platform_compat.execv_target_available.assert_called_once_with("/gone/python")
        # The same refusal `_restart_gateway` makes, with the same release of a
        # deferred restart whose bundle went with the pruned tree.
        cleared.assert_called_once_with()
        assert state._gateway_restart_task is None
        assert not state._background_tasks

    @pytest.mark.parametrize("stuck", ["launcher", "resolver", "exec_check"])
    def test_a_stuck_restart_target_check_is_refused_with_a_reason(self, stuck):
        """Each worker-thread check runs under the deadline, and running out of it
        refuses the restart with a sentence the page shows instead of a hang."""
        release = threading.Event()

        def _blocks(value: object) -> object:
            # Released once the handler answers. A tree without the deadline never
            # answers first, so the bound expires and the stuck check fails loudly.
            if not release.wait(30):
                raise AssertionError("the restart waited on its target check with no deadline")
            return value

        def _launcher() -> None:
            return _blocks(None) if stuck == "launcher" else None

        def _resolver() -> str:
            return _blocks("/python") if stuck == "resolver" else "/python"

        platform_compat = MagicMock()
        platform_compat.execv_target_available.side_effect = lambda _exe: (
            _blocks(True) if stuck == "exec_check" else True
        )
        try:
            with (
                patch("kiro_crew.platform.wheel_engine.respawn_executable", _resolver),
                patch.object(updates.update_ownership, "clear_restart_deferral") as cleared,
                # On the owner, which reads it: through the facade, create=True would
                # delete the name from every holder on exit. create=True makes a tree
                # without the deadline fail on the 200 it answers, not on the patch.
                patch.object(updates_apply, "_RESTART_TARGET_TIMEOUT_SECS", 0.05, create=True),
            ):
                resp, state = self._refused(
                    answered=release.set,
                    resolve_restart_launcher=_launcher,
                    platform_compat=platform_compat,
                )
        finally:
            release.set()
        assert resp.status == 409
        body = json.loads(resp.body)
        assert body["code"] == "restart_target_timeout"
        assert body["error"].startswith("Cannot restart: ")
        assert "0.05 seconds" in body["error"]
        # A slow check proves nothing is missing, so a deferred restart is kept.
        cleared.assert_not_called()
        assert state._gateway_restart_task is None
        assert not state._background_tasks
