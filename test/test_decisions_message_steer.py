"""``message.steer``: the two paths, the fallback, and what the question carries.

The load-bearing groups here are :class:`TestEveryRefusalKeepsTheShippedPath` --
the reason this point is safe on the path that accepts a message into a busy slot
-- and :class:`TestTheRunningTurnIsSpentOutOfTheConsentedCeiling`, which pins that
the one new kind of egress this point wants (what the agent is doing right now) is
capped by the same keystone budget prior turns are, so an install with no
consented ceiling sends the new message alone.

The handler wiring -- which path a ``steer: "auto"`` send actually takes -- is
``test_decisions_message_steer_apply.py``.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from redaction_structured_cases import aws_secret, github_classic, session_token

from kiro_crew.decisions import gate as gate_mod
from kiro_crew.decisions import log as log_mod
from kiro_crew.decisions.points import message_steer as ms
from kiro_crew.decisions.types import Answer

#: A GitHub token with a valid checksum, built at run time rather than written out,
#: for the reason ``test_decisions_gate`` gives: a contiguous key-shaped literal is
#: refused by the repo's own secret scanners, correctly, since neither they nor
#: Semgrep can tell a test vector from a leak. AWS key IDs are kept visible as
#: identifiers, so the redaction cases here use a secret the plan removes.
_SECRET = github_classic(seed=27)


@pytest.fixture
def answer(monkeypatch):
    """Install one ``decide`` answer and record what was asked. Returns a setter."""
    asked: list[dict] = []

    def _install(value, *, p=0.83):
        async def _decide(point, state, questions, **kwargs):
            asked.append({"point": point, "state": state, "questions": questions, "kwargs": kwargs})
            if value is None:
                return None
            return {ms.QUESTION_ID: Answer(id=ms.QUESTION_ID, value=value, p=p)}

        monkeypatch.setattr("kiro_crew.decisions.decide", _decide)
        return asked

    return _install


@pytest.fixture(autouse=True)
def no_turn_budget(monkeypatch):
    """The shipped ceiling: 0, so a test that wants turn text raises it itself."""
    monkeypatch.setattr("kiro_crew.decisions.history_budget_chars", lambda: 0)


@pytest.fixture
def written_rows(monkeypatch):
    """Capture every row ``record_outcome`` hands the writer; report it as written."""
    rows: list[dict] = []

    def _append(row):
        rows.append(row)
        return True

    monkeypatch.setattr(log_mod, "append", _append)
    return rows


def _rows(*pairs):
    """Transcript rows in the shape ``slot.messages`` holds them."""
    return [{"role": role, "content": content} for role, content in pairs]


class TestTheAnswerIsTheDecision:
    @pytest.mark.asyncio
    async def test_queue_comes_back_as_the_queue_choice(self, answer):
        asked = answer(ms.CHOICE_QUEUE)
        decided = await ms.steer_or_queue("and afterwards, bump the version")
        assert decided is not None
        assert decided["choice"] == ms.CHOICE_QUEUE
        assert decided["baseline"] == ms.CHOICE_STEER, "the arm the product would have taken"
        assert decided["p"] == pytest.approx(0.83)
        assert isinstance(decided["turn_id"], str) and decided["turn_id"]
        assert decided["latency_ms"] >= 0
        assert asked[0]["point"] == ms.POINT

    @pytest.mark.asyncio
    async def test_steer_comes_back_as_the_steer_choice(self, answer):
        answer(ms.CHOICE_STEER)
        decided = await ms.steer_or_queue("stop, wrong file")
        assert decided is not None and decided["choice"] == ms.CHOICE_STEER

    @pytest.mark.asyncio
    async def test_one_question_over_the_two_shipped_paths(self, answer):
        asked = answer(ms.CHOICE_STEER)
        await ms.steer_or_queue("hello")
        questions = asked[0]["questions"]
        assert len(questions) == 1, "the answer is consumed; a second question has nothing to do"
        assert questions[0].id == ms.QUESTION_ID
        assert questions[0].options == [ms.CHOICE_STEER, ms.CHOICE_QUEUE]

    @pytest.mark.asyncio
    async def test_the_turn_id_is_carried_on_the_call_row(self, answer):
        asked = answer(ms.CHOICE_QUEUE)
        decided = await ms.steer_or_queue("hello")
        assert (
            asked[0]["kwargs"]["extra"]["turn_id"] == decided["turn_id"]
        ), "the call row and the outcome row have to name the same turn"


class TestASentRequestWithNoAnswerQueues:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "error",
        [
            gate_mod.ERROR_TIMEOUT,
            gate_mod.ERROR_PROVIDER,
            f"{gate_mod.ERROR_PROVIDER_PREFIX}busy",
            gate_mod.ERROR_INVALID_RESULT,
        ],
    )
    async def test_a_sent_request_with_no_answer_queues(self, monkeypatch, error):
        async def _decide(point, state, questions, *, receipt, **kwargs):
            receipt.update(error=error, sent=True)
            return None

        monkeypatch.setattr("kiro_crew.decisions.decide", _decide)
        decided = await ms.steer_or_queue("hello")
        assert decided == {"choice": ms.CHOICE_QUEUE, "error": error}


class TestEveryRefusalKeepsTheShippedPath:
    @pytest.mark.asyncio
    async def test_a_refused_decision_is_none_not_a_choice_of_steer(self, answer):
        answer(None)
        assert (
            await ms.steer_or_queue("hello") is None
        ), "None and a steer answer are different facts: one has a receipt"

    @pytest.mark.asyncio
    async def test_a_provider_error_before_the_call_keeps_the_steer_path(self, monkeypatch):
        async def _decide(point, state, questions, *, receipt, **kwargs):
            receipt.update(error=gate_mod.ERROR_PROVIDER, sent=False)
            return None

        monkeypatch.setattr("kiro_crew.decisions.decide", _decide)
        assert await ms.steer_or_queue("hello") is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "error",
        [
            None,
            gate_mod.ERROR_REFUSED_PREFIX + "policy",
            gate_mod.ERROR_SCRUBBED_CREDENTIAL,
            f"{gate_mod.ERROR_PROVIDER_PREFIX}busy",
        ],
    )
    async def test_a_request_that_was_never_sent_keeps_the_steer_path(self, monkeypatch, error):
        async def _decide(point, state, questions, *, receipt, **kwargs):
            receipt.update(error=error, sent=False)
            return None

        monkeypatch.setattr("kiro_crew.decisions.decide", _decide)
        assert await ms.steer_or_queue("hello") is None

    @pytest.mark.asyncio
    async def test_a_provider_that_refused_after_the_call_keeps_the_steer_path(self, monkeypatch):
        async def _decide(point, state, questions, *, receipt, **kwargs):
            receipt.update(error=gate_mod.ERROR_REFUSED_PREFIX + "paused", sent=True)
            return None

        monkeypatch.setattr("kiro_crew.decisions.decide", _decide)
        assert await ms.steer_or_queue("hello") is None

    @pytest.mark.asyncio
    async def test_an_answer_outside_the_two_options_is_none(self, monkeypatch):
        async def _decide(point, state, questions, **kwargs):
            return {ms.QUESTION_ID: Answer(id=ms.QUESTION_ID, value="interrupt", p=0.9)}

        monkeypatch.setattr("kiro_crew.decisions.decide", _decide)
        assert await ms.steer_or_queue("hello") is None

    @pytest.mark.asyncio
    async def test_a_decide_that_raises_is_none(self, monkeypatch):
        async def _decide(point, state, questions, **kwargs):
            raise RuntimeError("transport")

        monkeypatch.setattr("kiro_crew.decisions.decide", _decide)
        assert await ms.steer_or_queue("hello") is None

    @pytest.mark.asyncio
    async def test_cancellation_propagates(self, monkeypatch):
        async def _decide(point, state, questions, **kwargs):
            raise asyncio.CancelledError

        monkeypatch.setattr("kiro_crew.decisions.decide", _decide)
        with pytest.raises(asyncio.CancelledError):
            await ms.steer_or_queue("hello")

    @pytest.mark.asyncio
    async def test_an_unreadable_ceiling_still_asks_about_the_message(self, answer, monkeypatch):
        def _raise():
            raise OSError("keystone")

        monkeypatch.setattr("kiro_crew.decisions.history_budget_chars", _raise)
        asked = answer(ms.CHOICE_QUEUE)
        decided = await ms.steer_or_queue("stop")
        assert decided is not None and decided["choice"] == ms.CHOICE_QUEUE
        assert "running_turn" not in asked[0]["state"], "no turn text without a readable ceiling"


class TestTheRunningTurnIsSpentOutOfTheConsentedCeiling:
    @pytest.mark.asyncio
    async def test_at_the_shipped_ceiling_the_question_is_the_message_alone(self, answer):
        asked = answer(ms.CHOICE_STEER)
        await ms.steer_or_queue(
            "stop",
            rows=_rows(("user", "write the parser"), ("assistant", "editing parser.py")),
        )
        assert asked[0]["state"] == {
            "message": "stop"
        }, "the running turn is conversation, so 0 sends none of it"

    @pytest.mark.asyncio
    async def test_a_raised_ceiling_buys_the_request_and_the_activity(self, answer, monkeypatch):
        monkeypatch.setattr("kiro_crew.decisions.history_budget_chars", lambda: 2000)
        asked = answer(ms.CHOICE_QUEUE)
        await ms.steer_or_queue(
            "and bump the version",
            rows=_rows(
                ("user", "an older request"),
                ("assistant", "an older reply"),
                ("user", "write the parser"),
                ("assistant", "editing parser.py"),
                ("tool", "fs_write parser.py"),
            ),
        )
        state = asked[0]["state"]
        assert state["running_turn"]["message"] == "write the parser"
        assert state["running_turn"]["activity"] == "editing parser.py\nfs_write parser.py"
        assert "an older" not in str(state), "the walk stops at the running turn's own request"

    @pytest.mark.asyncio
    async def test_a_tool_rows_output_never_reaches_the_question(self, answer, monkeypatch):
        """The history field's promise: a tool call's title goes, its output never does.

        The running turn reads each row's ``content`` (the title line); the earlier
        messages ``build_history`` admits are user and assistant rows only.
        """
        from kiro_crew.decisions.points import build_history

        monkeypatch.setattr("kiro_crew.decisions.history_budget_chars", lambda: 2000)
        asked = answer(ms.CHOICE_QUEUE)
        tool = {"role": "tool", "content": "fs_write parser.py", "meta": {"output": "TOOL-OUTPUT"}}
        rows = [*_rows(("user", "write the parser")), tool, *_rows(("assistant", "done"))]
        await ms.steer_or_queue("and bump the version", rows=rows)
        assert asked[0]["state"]["running_turn"]["activity"] == "fs_write parser.py\ndone"
        assert "TOOL-OUTPUT" not in repr(asked[0])
        earlier = build_history(rows, "now", history_budget_chars=2000)
        assert [row["role"] for row in earlier] == ["assistant", "user"]
        assert "TOOL-OUTPUT" not in repr(earlier) and "fs_write" not in repr(earlier)

    def test_the_walk_stops_at_the_running_turns_request(self):
        request, activity = ms.running_turn_excerpts(
            _rows(
                ("assistant", "from a turn that ended"),
                ("user", "the running request"),
                ("chunk", "half a sentence"),
            ),
            budget=2000,
        )
        assert request == "the running request"
        assert activity == "half a sentence"

    def test_private_reasoning_is_not_activity(self):
        _request, activity = ms.running_turn_excerpts(
            _rows(("user", "go"), ("thinking", "maybe the user meant"), ("chunk", "doing it")),
            budget=2000,
        )
        assert activity == "doing it"

    def test_a_zero_budget_yields_neither_half(self):
        assert ms.running_turn_excerpts(_rows(("user", "go"), ("assistant", "done")), budget=0) == (
            "",
            "",
        )

    def test_the_request_is_served_before_the_activity(self):
        # Words, since a tail never starts inside a run of key characters.
        request, activity = ms.running_turn_excerpts(
            _rows(("user", "R" * 40), ("assistant", "A " * 20)), budget=50
        )
        assert request == "R" * 40, "the shorter half, and the one the activity answers"
        assert len(activity) == 10, "the activity gets what is left of the shared budget"

    def test_the_activity_budget_spends_newest_first(self):
        _request, activity = ms.running_turn_excerpts(
            _rows(("user", ""), ("assistant", "old" * 10), ("chunk", "NEW")),
            budget=6,
        )
        assert activity.endswith("NEW"), (
            "the newest activity is what a sender is reacting to, so it is never the"
            " part a small budget drops"
        )
        assert "oldoldold" not in activity, "the oldest activity is what the budget drops"
        assert len(activity) <= 6

    def test_the_read_itself_is_bounded(self):
        many = _rows(*[("chunk", str(n)) for n in range(ms.MAX_ACTIVITY_ROWS + 20)])
        _request, activity = ms.running_turn_excerpts(many, budget=10_000)
        assert str(0) not in activity.split(
            "\n"
        ), "a long-running turn cannot turn one send into a whole-list scan"

    def test_an_unreadable_row_is_skipped_not_raised(self):
        request, activity = ms.running_turn_excerpts(
            [None, {"role": "chunk", "content": "kept"}, {"role": "chunk", "content": 7}],  # type: ignore[list-item]
            budget=100,
        )
        assert request == ""
        assert activity == "kept"

    def test_the_message_excerpt_is_capped(self, answer):
        asked = answer(ms.CHOICE_STEER)
        asyncio.run(ms.steer_or_queue("x " * (ms.MAX_MESSAGE_CHARS // 2 + 250)))
        assert len(asked[0]["state"]["message"]) == ms.MAX_MESSAGE_CHARS


class TestTheTurnTextIsRedacted:
    def test_a_credential_in_the_activity_does_not_reach_the_state(self):
        _request, activity = ms.running_turn_excerpts(
            _rows(("user", "go"), ("chunk", f"AWS_ACCESS_KEY_ID={_SECRET}")), budget=2000
        )
        assert _SECRET not in activity
        assert activity, "cleaned, not refused: a reply that quoted an env file still decides"

    def test_a_credential_in_the_running_request_does_not_reach_the_state(self):
        request, _activity = ms.running_turn_excerpts(
            _rows(("user", f"deploy with {_SECRET}")), budget=2000
        )
        assert _SECRET not in request

    def test_a_credential_across_the_clip_boundary_leaves_no_fragment(self):
        """Every clip is taken AFTER redaction, so no cut can halve a secret.

        A budget that falls inside the key is the case that matters: a clip taken
        first hands the redactor a fragment, the fragment matches no pattern, and
        the fragment is what goes on the wire. BOTH halves are covered because
        their clips run in opposite directions and so leak opposite ends of the
        key -- the request half keeps a tail, the activity rows kept a head. Driven
        through ``running_turn_excerpts`` rather than ``redacted`` alone, because
        the boundary is chosen by the caller's budget arithmetic.
        """
        # 7 + 40 + 4 characters, and a budget of 12 puts the cut eight characters
        # from the end of the key.
        budget = 12
        request, _activity = ms.running_turn_excerpts(
            _rows(("user", f"deploy {_SECRET} now")), budget=budget
        )
        assert _SECRET not in request
        tail_fragment = _SECRET[-8:]
        assert tail_fragment not in request, (
            f"a {len(tail_fragment)}-character tail of the key survived the request "
            "clip: the cut ran before the redactor and left a fragment no pattern "
            "matches"
        )
        assert request, "cleaned, not refused: the decision stays available"
        assert len(request) <= budget

        # The same boundary on the ACTIVITY half, whose rows were clipped per row
        # before being joined: 4 + 40 + 4 characters against the same budget puts
        # the cut eight characters INTO the key.
        _empty, activity = ms.running_turn_excerpts(
            _rows(("user", ""), ("chunk", f"log {_SECRET} end")), budget=budget
        )
        assert _SECRET not in activity
        head_fragment = _SECRET[:8]
        assert head_fragment not in activity, (
            f"a {len(head_fragment)}-character head of the key survived the activity "
            "clip: the row was cut before the redactor saw it"
        )
        assert activity, "cleaned, not refused, on this half too"
        assert len(activity) <= budget

    def test_a_redactor_that_fails_yields_nothing(self, monkeypatch):
        def _raise(_text):
            raise RuntimeError("scanner")

        monkeypatch.setattr("kiro_crew.security.pass_compose.compose", _raise)
        assert (
            ms.redacted("anything at all", 100) == ""
        ), "no cleaned text is the only safe answer for text about to leave the machine"


class TestATailNeverStartsInsideAKey:
    """The redactors leave a bare ``sk-`` key and only the gate reads it, so each tail
    :func:`ms.redacted` takes starts after such a key, never inside it."""

    KEY = "sk-" + "a1B2c3D4e5" * 3

    @pytest.mark.parametrize("into", [1, 3, 10, len(KEY) - 1])
    def test_a_tail_cut_inside_a_bare_key_keeps_no_part_of_it(self, into):
        text = "head words " + self.KEY + " tail words"
        assert self.KEY in ms.redacted(text, len(text)), "the redactors leave this key"
        limit = len(text) - text.index(self.KEY) - into
        assert ms.redacted(text, limit) == " tail words"

    def test_a_tail_cut_at_a_space_is_unchanged(self):
        assert ms.redacted("one two three", 5) == "three"
        assert ms.redacted("one two three", 6) == " three"

    def test_neither_half_sends_part_of_a_bare_key_across_its_cut(self):
        request, _activity = ms.running_turn_excerpts(
            _rows(("user", "deploy " + self.KEY + " now")), budget=20
        )
        assert request == " now"
        _empty, activity = ms.running_turn_excerpts(
            _rows(("user", ""), ("chunk", "log " + self.KEY + " end")), budget=12
        )
        assert activity == " end"


class TestNoSingleRowDecidesHowMuchTextIsScanned:
    """The crossing row keeps the TAIL of its own share (``credential_cut.cut_tail``).

    ``MAX_ACTIVITY_ROWS`` bounds how many rows are read and the consented budget
    bounds what is sent. Neither bounds how much text one row adds: that is the
    crossing row's job, and taking it whole lets one row decide.
    """

    #: A vendor token the canonical redactor does NOT carry and the gate DOES, so
    #: it is the shape that proves the cut itself leaves a straddling credential out.
    CRED = "sk-" + "a" * 32

    def test_a_credential_straddling_the_budgets_cut_is_left_out_whole(self):
        room = ms.MAX_ACTIVITY_CHARS
        # The key ends 1481 characters from the row's end, so the budget's own cut
        # at ``room`` lands eighteen characters into it.
        tail = " " + ("T " * room)[: room - 20]
        row = "F" * 5000 + " " + self.CRED + tail
        _request, activity = ms.running_turn_excerpts(
            _rows(("user", ""), ("chunk", row)), budget=200_000
        )
        assert activity == tail

    def test_the_cut_halves_no_word(self):
        filler = "word " * 400 + "wo"
        _request, activity = ms.running_turn_excerpts(
            _rows(("user", ""), ("chunk", "F" * 3000 + " " + filler)), budget=200_000
        )
        assert ms.MAX_ACTIVITY_CHARS - 5 < len(activity) <= ms.MAX_ACTIVITY_CHARS
        assert activity.lstrip().startswith("word ")

    def test_a_pem_key_straddling_the_cut_leaves_no_body_line(self):
        """A credential branch that SPANS whitespace: no cut inside one is safe.

        ``redaction_patterns.py``'s PEM branch anchors on the ``-----BEGIN … PRIVATE
        KEY-----`` header and runs across the newline-broken body, so a whitespace
        cut inside that body strips the only anchor and the surviving base64 lines
        match no branch at all. :func:`ms.redacted` cleans such a row instead.
        """
        # Assembled from pieces, not written out, for the reason `_SECRET` above
        # is: a contiguous key-shaped literal is refused by the repo's own secret
        # scanners, correctly, since they cannot tell a test vector from a leak.
        fence = "-" * 5
        header = f"{fence}BEGIN RSA PRIVATE" + f" KEY{fence}"
        footer = f"{fence}END RSA PRIVATE" + f" KEY{fence}"
        body_line = "Zm9vYmFy" * 8
        pem = header + "\n" + "\n".join([body_line] * 40) + "\n" + footer
        room = ms.MAX_ACTIVITY_CHARS
        # The body straddles the cut the budget makes.
        _request, activity = ms.running_turn_excerpts(
            _rows(("user", ""), ("chunk", "F" * 3000 + " " + pem + " " + "T" * (room - 20))),
            budget=200_000,
        )
        assert body_line not in activity, (
            "a base64 body line reached the excerpt with its BEGIN header cut away:"
            " nothing downstream anchors it, so it goes to the provider verbatim"
        )
        assert activity.endswith("T" * 20), "cleaned, not dropped: the row is still excerpted"

    @pytest.mark.parametrize(
        "row, secret",
        [
            ("Authorization: Bearer " + "8Fq2mKpRzXvN4tLwYbCdEeGhJk", "8Fq2mKpRzXvN4tLwYbCdEeGhJk"),
            ("aws_secret_access_key = " + "b" * 40, "b" * 40),
            # A session token is a long base64 run; a short one is not that shape.
            ("SessionToken: " + session_token(length=120), session_token(length=120)),
        ],
        ids=["bearer", "aws-secret", "session-token"],
    )
    def test_a_credentials_label_is_never_cut_away_from_its_value(self, row, secret):
        """The other whitespace-spanning shape: a label and a value, not one token.

        These branches match only BECAUSE they span the whitespace inside the
        credential expression, so a cut between label and value leaves a value no
        branch anchors -- and an opaque 26-character token is under the bare-secret
        floor and outside the gate's table, so nothing downstream catches it. The
        row is redacted before it is cut, which is what keeps the pair together.

        Driven with a small ``room_left`` on purpose: the cut falls inside the value.
        """
        _request, activity = ms.running_turn_excerpts(
            _rows(
                ("user", ""),
                ("chunk", row),
                ("chunk", "x" * (ms.MAX_ACTIVITY_CHARS - 5)),
            ),
            budget=200_000,
        )
        assert secret not in activity

    def test_a_crossing_row_that_is_one_unbroken_run_is_dropped(self):
        """Every cut inside one token can halve a secret, so nothing of the row is kept."""
        unbroken = "J" * (ms.MAX_ACTIVITY_CHARS + 500)
        _request, activity = ms.running_turn_excerpts(
            _rows(("user", ""), ("chunk", unbroken), ("chunk", "readable")), budget=200_000
        )
        assert activity == "readable", "the rows that can be cut are still kept"

    def test_a_row_inside_the_room_is_byte_identical(self):
        """Nothing changes for a row that fits: the bound is the crossing row only."""
        request, activity = ms.running_turn_excerpts(
            _rows(("user", "go"), ("assistant", "A" * 200), ("chunk", "B" * 200)),
            budget=2000,
        )
        assert request == "go"
        assert activity == "A" * 200 + "\n" + "B" * 200


class TestAnOverLongRequestIsDroppedNotCut:
    """A request longer than one bounded scan is left out, never cut and never read."""

    def test_a_huge_request_is_never_read_by_the_redactors(self, monkeypatch):
        from kiro_crew import security

        scanned: list[int] = []
        real = security.redact_with_findings

        def _spy(text):
            scanned.append(len(text))
            return real(text)

        monkeypatch.setattr(security, "redact_with_findings", _spy)
        request, _activity = ms.running_turn_excerpts(
            _rows(("user", ("word " * 20 + "\n") * 10_000)), budget=200_000
        )
        assert request == "", "an over-long request is dropped, not cut"
        assert all(
            n <= ms.MAX_REQUEST_SCAN_CHARS for n in scanned
        ), "one request row decided how much text the redactors read"

    def test_a_label_far_from_its_token_cannot_be_cut_away(self):
        """The Bearer pattern spans any whitespace; no cut may separate label and token."""
        token = "8Fq2mKpRzXvN4tLwYbCdEeGhJk"
        request, _activity = ms.running_turn_excerpts(
            _rows(("user", "deploy\nAuthorization: Bearer" + "\n" * 6000 + token + "\nthanks")),
            budget=2000,
        )
        assert token not in request
        assert request == ""

    @pytest.mark.parametrize(
        "extra, kept", [(0, True), (1, False)], ids=["at-the-limit", "one-over"]
    )
    def test_the_limit_is_exact(self, extra, kept):
        # Words, since a tail never starts inside a run of key characters.
        row = ("w " * ms.MAX_REQUEST_SCAN_CHARS)[: ms.MAX_REQUEST_SCAN_CHARS - 5 + extra] + " tail"
        request, _activity = ms.running_turn_excerpts(_rows(("user", row)), budget=200_000)
        if kept:
            assert request.endswith(" tail") and len(request) == ms.MAX_RUNNING_MESSAGE_CHARS
        else:
            assert request == ""


class TestAnOverLongCrossingRowIsSkippedNotScanned:
    """A crossing activity row longer than one bounded scan never reaches the redactors."""

    def test_a_huge_crossing_row_is_never_read_and_adds_nothing(self, monkeypatch):
        from kiro_crew import security

        scanned: list[int] = []
        real = security.redact_with_findings

        def _spy(text):
            scanned.append(len(text))
            return real(text)

        monkeypatch.setattr(security, "redact_with_findings", _spy)
        huge = ("word " * 20 + "\n") * 10_000
        _request, activity = ms.running_turn_excerpts(
            _rows(("user", ""), ("chunk", "readable"), ("chunk", huge)), budget=200_000
        )
        assert activity == "readable", "the huge row is skipped and the older row is kept"
        assert all(
            n <= ms.MAX_ROW_SCAN_CHARS for n in scanned
        ), "one activity row decided how much text the redactors read"

    @pytest.mark.parametrize(
        "extra, kept", [(0, True), (1, False)], ids=["at-the-limit", "one-over"]
    )
    def test_the_limit_is_exact(self, extra, kept):
        # A 40-character value of the AWS secret alphabet, the shape the plan redacts.
        value = aws_secret(seed=28)
        secret = "aws_secret_access_key = " + value
        filler = ("w " * ms.MAX_ROW_SCAN_CHARS)[: ms.MAX_ROW_SCAN_CHARS - len(secret) - 6 + extra]
        row = filler + " " + secret + " tail"
        assert len(row) == ms.MAX_ROW_SCAN_CHARS + extra
        _request, activity = ms.running_turn_excerpts(
            _rows(("user", ""), ("chunk", row)), budget=200_000
        )
        if kept:
            assert activity.endswith(" tail"), "a row within the limit is still excerpted"
            assert value not in activity, "and still redacted before the clip"
            assert len(activity) <= ms.MAX_ACTIVITY_CHARS
        else:
            assert activity == ""


class TestTheOutcomeRow:
    def test_the_row_carries_the_choice_and_the_arm_it_replaced(self, written_rows):
        row = ms.record_outcome(
            "dashboard:chat-1",
            {"turn_id": "t1", "choice": ms.CHOICE_QUEUE, "p": 0.77, "latency_ms": 190},
        )
        assert row is not None
        assert written_rows == [row], "the row returned is the row written"
        assert row["point"] == ms.POINT
        assert row["turn_id"] == "t1"
        assert row["choice"] == ms.CHOICE_QUEUE
        assert row["baseline"] == ms.CHOICE_STEER
        assert row["p"] == pytest.approx(0.77)
        assert row["latency_ms"] == 190, "a core field, so it rides at the top level"
        assert "kind" not in row, "a decision row is told from a verdict by an absent kind"

    def test_a_refused_append_stamps_nothing(self, monkeypatch):
        monkeypatch.setattr(log_mod, "append", lambda row: False)
        assert (
            ms.record_outcome("s", {"turn_id": "t", "choice": ms.CHOICE_QUEUE, "latency_ms": 1})
            is None
        ), "the thumbs POST this turn id, so a receipt needs a row a verdict can join"

    def test_a_writer_that_raises_is_not_a_failed_send(self, monkeypatch):
        def _raise(row):
            raise OSError("full")

        monkeypatch.setattr(log_mod, "append", _raise)
        assert ms.record_outcome("s", {"turn_id": "t", "choice": "queue", "latency_ms": 1}) is None

    def test_the_point_is_one_this_build_ships(self):
        from kiro_crew.decisions.gate import DECISION_POINT_NAMES

        assert ms.POINT in DECISION_POINT_NAMES, "an absent name is refused by the gate"


class TestTheStateShape:
    def test_neither_half_known_omits_the_running_turn_key(self):
        assert ms.build_state("hello") == {"message": "hello"}

    def test_each_half_is_omitted_when_empty(self):
        assert ms.build_state("hello", activity="doing it") == {
            "message": "hello",
            "running_turn": {"activity": "doing it"},
        }

    def test_nothing_but_the_message_and_the_turn_is_sent(self):
        state = ms.build_state("hello", running_message="r", activity="a")
        assert set(state) == {"message", "running_turn"}
        assert set(state["running_turn"]) == {"message", "activity"}

    @pytest.mark.asyncio
    async def test_the_config_is_passed_through_to_the_gate(self, answer):
        asked = answer(ms.CHOICE_STEER)
        config = SimpleNamespace(decisions=None)
        await ms.steer_or_queue("hello", config=config)
        assert asked[0]["kwargs"]["config"] is config
