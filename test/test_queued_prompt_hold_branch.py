"""The send handler's sub-agent hold branch starts a queued prompt's durable write."""

from __future__ import annotations


class TestTheHoldBranchStartsTheWrite:
    """A prompt held for running sub-agents is written, not merely acknowledged.

    That branch holds an IDLE slot, so no drain is coming to write the prompt's
    row and no turn-end flush is scheduled. The write has to start from the same
    place the entry is accepted; otherwise the only record is memory until the
    last sub-agent finishes, which is unbounded.
    """

    def test_the_hold_branch_imports_the_shared_persist_seam(self) -> None:
        from kiro_crew.dashboard import chat_delivery, chat_handlers

        assert chat_handlers.start_queue_persist is chat_delivery.start_queue_persist

    def test_the_hold_branch_starts_a_persist_for_its_queued_prompt(
        self, tmp_path, monkeypatch
    ) -> None:
        import inspect

        from kiro_crew.dashboard import chat_handlers

        # The branch is inside the send handler behind a sub-agent probe; pin the
        # call at the source so the receipt and the write cannot drift apart.
        src = inspect.getsource(chat_handlers._api_chat_send)
        hold = src.split("warn_if_not_durable(slot.durable_source(), qid, slot.key)", 1)[1]
        hold = hold.split("return web.json_response(", 1)[0]
        assert "start_queue_persist(state, slot)" in hold

    def test_both_accept_paths_use_one_persist_function(self) -> None:
        from kiro_crew.dashboard import chat_delivery

        assert callable(chat_delivery.start_queue_persist)
        # Public, because two modules now depend on it: a private name would
        # invite the second caller to re-implement the single-flight.
        assert not chat_delivery.start_queue_persist.__name__.startswith("_")
