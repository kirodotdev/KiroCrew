"""The suite's in-memory Slack client and the per-test resets of Slack
module state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own and ``from conftest import ...`` keeps working;
see the import block there. Plain module, never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard

from kiro_crew.slack.client import SlackClientOps


@per_test_guard
def _clean_sender_trust_grants():
    """Start and end each test with no per-sender Trust grant.

    ``messaging.session_trust._trusted_senders`` holds, process-wide, the shared
    users whose own turns on a session skip the tool prompt (``!trust`` from a shared
    user). Tests reuse session keys and user ids, so a grant one test made would run
    a later test's tool call without asking. Cleared in place: the turn drivers read
    the module's own dict.
    """

    def clear():
        session_trust = sys.modules.get("kiro_crew.messaging.session_trust")
        senders = getattr(session_trust, "_trusted_senders", None)
        if senders is not None:
            senders.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_options_control_state():
    """Clear the per-message OPTIONS registries between tests.

    ``kiro_crew.slack.outbound`` holds two process-global maps keyed by
    ``(channel, ts)``: the per-message edit lock, and the once-only answer claim
    that stops a second Send click dispatching a duplicate turn. Both are
    correct as process state in the gateway, where a control's ts is unique and
    lives as long as the message does.

    Tests are the opposite: fixtures reuse a fixed pair like ``("CH1", "msg1")``
    across unrelated cases, so without this the first test to submit claims the
    control and every later test's click is silently dropped as a duplicate.
    Reset per test rather than making production defensive about it.
    """
    from kiro_crew.slack import outbound

    outbound._ANSWERED.clear()
    outbound._EDIT_LOCKS.clear()
    outbound._LOCK_USERS.clear()
    yield
    outbound._ANSWERED.clear()
    outbound._EDIT_LOCKS.clear()
    outbound._LOCK_USERS.clear()


@per_test_guard
def _reset_code_channel_audience():
    """Forget every ``conversations.info`` reading the code-channel audience holds.

    ``kiro_crew.slack.code_channels.audience`` keeps process-global share, archive and
    privacy readings keyed by channel id. A Conductor thread's dispatch is admitted or
    refused on the privacy reading, and tests reuse channel ids, so a reading one test
    left would decide the next one's verdict. Looked up in ``sys.modules`` so a run
    that never imported it pays nothing.
    """

    def clear() -> None:
        module = sys.modules.get("kiro_crew.slack.code_channels.audience")
        if module is not None:
            module.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_code_channel_senders():
    """Forget the dispatch exemption's Slack-author records and Stop marks.

    ``code_channel_exemption`` keeps, per slot key, who drove the conversation from Slack
    and which slots a Conductor thread's Stop fenced. Tests reuse slot keys, so a mark one
    test left would refuse the next one's dispatch. Looked up in ``sys.modules`` so a run
    that never imported it pays nothing.
    """

    def forget() -> None:
        module = sys.modules.get("kiro_crew.dashboard.session_control_parts.code_channel_exemption")
        if module is not None:
            module.forget_senders()

    forget()
    try:
        yield
    finally:
        forget()


@per_test_guard
def _reset_thread_board():
    """Forget the Conductor-thread board's refresh state (its running refreshes, the
    rooms asked to run again and the newest binding each trigger carried).

    ``kiro_crew.slack.code_channels.board.thread_board`` keeps them process-global,
    keyed by room, and tests reuse channel and anchor ids, so one left over would
    coalesce the next test's refresh into a finished one. The publisher's rooms whose
    old board Slack would not delete (``_move_refused``) are keyed the same way, and
    one left over would keep the next test's board from moving. The canvas of a
    channel's Conductor work (``board.canvas``) is keyed by channel: a pointer, a
    refusal or a section left over would make the next test edit an old canvas, or
    none. The board package's crew-log subscription (``board._bus``) is taken on the
    event loop of whichever test first prepared a workspace or read a board: left
    over, its loop is closed and ``board.subscribe()`` returns early on it, so the
    next test that subscribes is told of no ledger write. Looked up in
    ``sys.modules`` so a run that never imported them pays nothing.
    """

    def clear() -> None:
        module = sys.modules.get("kiro_crew.slack.code_channels.board.thread_board")
        if module is not None:
            module.reset_for_tests()
        publisher = sys.modules.get("kiro_crew.slack.code_channels.board.publisher")
        refused = getattr(publisher, "_move_refused", None)
        if refused is not None:
            refused.clear()
        canvas = sys.modules.get("kiro_crew.slack.code_channels.board.canvas")
        if canvas is not None:
            canvas.reset_for_tests()
        board = sys.modules.get("kiro_crew.slack.code_channels.board")
        subscription = getattr(board, "_bus", None)
        if subscription is not None and subscription["dispose"] is not None:
            subscription["dispose"]()
            subscription["dispose"] = subscription["loop"] = None

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _no_board_host_name_lookup(_floor_monkeypatch) -> None:
    """Pin the board scrubber's host names for every test, so none asks DNS for them.

    ``board.model._host_names`` reads this machine's names once per process, to take
    them out of every code-channel and Conductor-thread board row, and its
    ``socket.getfqdn`` is a reverse DNS lookup. Unpinned, the first test on a worker
    to render a row waits on the host's resolver, and later ones read the names it
    cached, a stubbed lookup's names too. The pinned names are made up (``.invalid``
    is a reserved name) and no test's text holds them, so a row reads as it does on a
    machine whose names are not in it. Patched by dotted name rather than looked up
    in ``sys.modules``: a test can reach the board through a lazy import. A test about
    particular names pins its own on top of this one; the lookup's own test captures
    the real function at import and patches it back.
    """
    _floor_monkeypatch.setattr(
        "kiro_crew.slack.code_channels.board.model._host_names",
        lambda: ("suite-host.invalid", "suite-host"),
        raising=True,
    )


@per_test_guard
def _reset_board_short_home_memo():
    """Forget the board scrubber's 8.3 short spellings of the home.

    ``board.model._SHORT_HOME_MEMO`` keeps ``GetShortPathNameW``'s last answer for the
    home, keyed by its long spellings. Tests reuse homes and stub the lookup, so an
    answer one test left would be read by the next. Looked up in ``sys.modules`` so a
    run that never imported the board pays nothing.
    """

    def clear() -> None:
        module = sys.modules.get("kiro_crew.slack.code_channels.board.model")
        memo = getattr(module, "_SHORT_HOME_MEMO", None)
        if memo is not None:
            memo.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_conductor_thread_notices():
    """Forget which people a Conductor thread already told it is the owner's.

    ``kiro_crew.slack.conductor_thread`` tells each non-owner once per thread and keeps
    that in a process-global map keyed by ``(channel, thread, user)``; tests reuse those
    ids, so a notice one test sent would suppress the next test's. Looked up in
    ``sys.modules`` so a run that never imported it pays nothing.
    """

    def clear() -> None:
        module = sys.modules.get("kiro_crew.slack.conductor_thread")
        if module is not None:
            module.forget_told()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_thread_messages():
    """Forget which threads a message landed in.

    ``kiro_crew.slack.stream_window`` keeps that process-global, keyed by
    ``(channel, thread)``, and a turn's step list moves below a message recorded
    after its stream opened. Tests reuse those ids, so each starts with no thread
    recorded. Looked up in ``sys.modules`` so a run that never imported it pays
    nothing.
    """

    def clear() -> None:
        module = sys.modules.get("kiro_crew.slack.stream_window")
        if module is not None:
            module._thread_message_no.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_thread_openers():
    """Forget the thread openers left unanswered.

    ``kiro_crew.slack.thread_opener`` keeps them process-global, keyed by
    ``(channel, ts)``, and thread-follow admits a reply in a remembered thread.
    Tests reuse those ids, so each starts with none. Looked up in ``sys.modules``
    so a run that never imported it pays nothing.
    """

    def clear() -> None:
        module = sys.modules.get("kiro_crew.slack.thread_opener")
        if module is not None:
            module._openers.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_permission_cards():
    """Forget who opened which turn and every waiting permission card.

    ``kiro_crew.slack.permission_cards`` keeps three process-global records, and its
    ``reset()`` clears all of them: ``_openers`` (the owner's Slack message that
    opened a session's running turn), ``_waiting`` (the cards waiting for a press)
    and ``_posted_by_turn`` (how many cards a turn has posted). The Slack doors fill
    the first on every routed message, and tests reuse session keys, so each starts
    with none. Looked up in ``sys.modules`` so a run that never imported it pays
    nothing.
    """

    def clear() -> None:
        module = sys.modules.get("kiro_crew.slack.permission_cards")
        if module is not None:
            module.reset()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_change_card_channel():
    """Forget every change card a channel shows, every Discord owner turn and every press token.

    ``kiro_crew.dashboard.change_card_channel_posts.reset()`` clears ``_shown`` (the
    message that shows each card, and its revision), ``_redrawing``, ``_dirty`` and
    ``_tasks``; ``kiro_crew.discord.change_card_turns.reset()`` clears ``_turns`` (the
    owner's typed message that opened each session's running turn);
    ``kiro_crew.dashboard.change_card_press_token.reset()`` clears ``_unspent`` (the
    tokens minted and not yet spent, with the request each is for). Tests reuse card
    ids and keys, so each starts with none. Looked up in ``sys.modules`` so a run that
    never imported them pays nothing.
    """

    def clear() -> None:
        for name in (
            "kiro_crew.dashboard.change_card_channel_posts",
            "kiro_crew.discord.change_card_turns",
            "kiro_crew.dashboard.change_card_press_token",
        ):
            module = sys.modules.get(name)
            if module is not None:
                module.reset()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_channel_handler_locks(_floor_monkeypatch):
    """A channel's claim lock binds to the loop that first contends it; each test has its own."""
    from kiro_crew.slack import channel_handler

    _floor_monkeypatch.setattr(channel_handler, "_locks", {})


@per_test_guard
def _reset_channel_handler_threads(_floor_monkeypatch):
    """The threads each channel's handler chat answered are process state; each test starts empty."""
    from kiro_crew.slack import channel_handler

    _floor_monkeypatch.setattr(channel_handler, "_answered", {})


@per_test_guard
def _enterprise_bypass(_floor_monkeypatch) -> None:
    """Set a default validated team_id so _route_message doesn't reject messages."""
    _floor_monkeypatch.setattr("kiro_crew.slack.enterprise._validated_team_id", "TTEST")
    _floor_monkeypatch.setattr("kiro_crew.slack.enterprise._validated_enterprise_id", "ETEST")
    _floor_monkeypatch.setattr("kiro_crew.slack.enterprise._allowed_team_ids", {"TTEST"})
    # No Slack connection is up until a test's own connect says so.
    _floor_monkeypatch.setattr("kiro_crew.slack.enterprise._workspace_connected", False)


@per_test_guard
def _clean_emojis():
    """Reset _PHASE_EMOJIS to defaults before each test (suppresses local config)."""
    # Imported here, not at module level: ``kiro_crew.slack.handler`` reaches
    # most of the package, and a module-level import made every collection pay
    # for it (test/test_conftest_import_budget.py holds that line).
    from kiro_crew.slack.handler import _PHASE_EMOJIS, _build_phase_emojis

    original = dict(_PHASE_EMOJIS)
    _PHASE_EMOJIS.clear()
    _PHASE_EMOJIS.update(_build_phase_emojis({})[0])
    yield
    _PHASE_EMOJIS.clear()
    _PHASE_EMOJIS.update(original)


@per_test_guard
def _clean_slack_thread_state():
    """Reset the ``handler`` module-global thread-state maps between tests.

    ``handler`` keeps process-global maps for per-thread privacy and routing
    state: ``_thread_temporary`` / ``_thread_incognito`` (drive
    ``_is_slack_restricted`` — the memory-write gate consulted by ``!title``,
    consolidation, etc.), ``_titled_threads`` (auto-title claim), and
    ``_thread_agents`` (per-thread agent override). Nothing clears these
    globally, so a test that marks a thread restricted — including one that
    drives the real ``handle_message_transport`` drain path against a
    ``MagicMock`` session map, whose ``_hydrate_conv_flags`` reads truthy mock
    flags and calls ``_mark_incognito`` / ``_mark_temporary`` — leaves e.g.
    ``"thread1"`` in ``_thread_incognito`` forever. Under ``pytest -n auto``
    (``--dist load`` interleaves tests across files on each worker) a later
    ``test_title_updates_conversation_log`` then sees
    ``_is_slack_restricted("thread1") is True`` and skips ``set_title``,
    failing with no production-code change — a classic order-dependent flake.
    Clearing before and after every test makes each hermetic regardless of
    scheduling. Idempotent with per-file fixtures that already clear a subset.
    """
    from kiro_crew.slack import handler as _h
    from kiro_crew.slack import thread_override_slots as _slots

    _maps = (
        _h._thread_temporary,
        _h._thread_incognito,
        _h._titled_threads,
        _h._thread_agents,
        _slots._order,
        _slots._pinned,
    )
    for _m in _maps:
        _m.clear()
    yield
    for _m in _maps:
        _m.clear()


@per_test_guard
def _no_slack_orch_cfg_carried(_floor_monkeypatch):
    """Give every test a Slack handler with no config installed.

    ``handler.slack_cfg()`` reads ``handler._orch_cfg`` before the live config
    snapshot. ``set_orch_cfg``, which the gateway's Slack start
    (``events.prepare_slack``) calls, keeps that config for the life of the
    process. So a test that installs one hands it to every later Slack read on the
    worker, over the snapshot a later test patched: ``test_bot_channels.py``'s
    sender views then read a share list with nobody on it. Read through
    ``sys.modules``: a test that never loads the module has nothing to leave.
    """
    handler = sys.modules.get("kiro_crew.slack.handler")
    if handler is not None:
        _floor_monkeypatch.setattr(handler, "_orch_cfg", None)


class MockSlackClient(SlackClientOps):
    """In-memory mock for testing."""

    def __init__(self):
        self.actions: list[tuple[str, dict]] = []
        self._next_ts = 1000000
        self._fetch_message_result: str | None = None
        self._fetch_thread_replies_result: list[dict] = []

    async def post_message(self, channel, text, thread_ts=None):
        ts = f"{self._next_ts}.000000"
        self._next_ts += 1
        self.actions.append(
            ("post", {"channel": channel, "text": text, "thread_ts": thread_ts, "ts": ts})
        )
        return ts

    async def post_blocks(self, channel, blocks, text, thread_ts=None):
        ts = f"{self._next_ts}.000000"
        self._next_ts += 1
        self.actions.append(
            (
                "blocks",
                {
                    "channel": channel,
                    "blocks": blocks,
                    "text": text,
                    "thread_ts": thread_ts,
                    "ts": ts,
                },
            )
        )
        return ts

    async def update_message(self, channel, ts, text="", blocks=None):
        self.actions.append(("update", {"channel": channel, "ts": ts, "text": text}))

    async def delete_message(self, channel, ts):
        self.actions.append(("delete", {"channel": channel, "ts": ts}))

    async def add_reaction(self, channel, ts, emoji, raise_on_error=False):
        self.actions.append(("react", {"channel": channel, "ts": ts, "emoji": emoji}))

    async def remove_reaction(self, channel, ts, emoji, raise_on_error=False):
        self.actions.append(("unreact", {"channel": channel, "ts": ts, "emoji": emoji}))

    async def open_dm(self, user_id):
        self.actions.append(("open_dm", {"user_id": user_id}))
        return f"D{user_id}"

    async def post_ephemeral(self, channel, user_id, text, blocks=None, thread_ts=None):
        self.actions.append(
            (
                "ephemeral",
                {
                    "channel": channel,
                    "user_id": user_id,
                    "text": text,
                    "blocks": blocks,
                    "thread_ts": thread_ts,
                },
            )
        )

    async def views_publish(self, user_id, view):
        self.actions.append(("views_publish", {"user_id": user_id, "view": view}))

    async def views_open(self, trigger_id, view):
        self.actions.append(("views_open", {"trigger_id": trigger_id, "view": view}))

    async def views_update(self, view_id, view):
        self.actions.append(("views_update", {"view_id": view_id, "view": view}))

    async def upload_file(self, channel, thread_ts, file, filename, title, initial_comment=None):
        self.actions.append(
            (
                "upload_file",
                {
                    "channel": channel,
                    "thread_ts": thread_ts,
                    "file": file,
                    "filename": filename,
                    "title": title,
                    "initial_comment": initial_comment,
                },
            )
        )

    async def start_stream(self, channel, thread_ts, initial_text=None, team_id=None, user_id=None):
        if not getattr(self, "_stream_enabled", False) or getattr(
            self, "_start_stream_fails", False
        ):
            return None
        ts = f"{self._next_ts}.000000"
        self._next_ts += 1
        self.actions.append(
            (
                "start_stream",
                {
                    "channel": channel,
                    "thread_ts": thread_ts,
                    "text": initial_text,
                    "ts": ts,
                },
            )
        )
        return ts

    async def append_stream(self, channel, ts, text):
        self.actions.append(("append_stream", {"channel": channel, "ts": ts, "text": text}))
        return True

    async def append_task(self, channel, ts, task_id, title, status, details="", output=""):
        self.actions.append(
            (
                "append_task",
                {
                    "channel": channel,
                    "ts": ts,
                    "task_id": task_id,
                    "title": title,
                    "status": status,
                    "details": details,
                },
            )
        )
        return True

    async def stop_stream(self, channel, ts, final_text=None, blocks=None):
        action = {"channel": channel, "ts": ts, "text": final_text}
        if blocks is not None:
            action["blocks"] = blocks
        self.actions.append(("stop_stream", action))
        return True

    async def set_thread_title(self, channel, thread_ts, title):
        self.actions.append(
            ("set_thread_title", {"channel": channel, "thread_ts": thread_ts, "title": title})
        )

    async def set_thread_status(self, channel, thread_ts, status):
        self.actions.append(
            ("set_thread_status", {"channel": channel, "thread_ts": thread_ts, "status": status})
        )

    async def fetch_message(self, channel: str, ts: str) -> str | None:
        self.actions.append(("fetch_message", {"channel": channel, "ts": ts}))
        return self._fetch_message_result

    async def fetch_thread_replies(
        self, channel: str, thread_ts: str, limit: int = 200, warn_on_pagination: bool = True
    ) -> list[dict]:
        self.actions.append(
            (
                "fetch_thread_replies",
                {
                    "channel": channel,
                    "thread_ts": thread_ts,
                    "limit": limit,
                    "warn_on_pagination": warn_on_pagination,
                },
            )
        )
        return self._fetch_thread_replies_result
