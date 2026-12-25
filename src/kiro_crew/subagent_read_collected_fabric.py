"""A full ``spawn_status`` read from a shared ``kirocrew-core``, with the runtime fabric on.

Main settles a finished run's completion once the parent's own ``spawn_status`` returned
the whole result, but only when the reply was written to the parent's own pipe. With the
fabric on, ``kirocrew-core`` is a shared stub for every chat, so that reply is a relayed
one and the run's completion woke the parent with a result it already had. Here the read
sends the relayed mark ``spawn_sub_agents`` sends, and the harness's report of the same
reply confirms it (``kiro_crew.spawn_receipts_fabric``).

Imported only with the fabric on.
"""

from __future__ import annotations

from kiro_crew.spawn_receipts_fabric import run_tag
from kiro_crew.subagent_read_collected import StatusReadAnswer, post_mark_collected
from kiro_crew.validation import MAX_RESPONSE_LEN, sanitize_string


class RelayedStatusRead(StatusReadAnswer):
    """A status read that names its run, so its text is no other run's reply."""

    def __init__(self, text: str, agent_id: str, parent_session: str) -> None:
        tagged = text + run_tag(agent_id)
        # A tag past the response cut would leave a reply that names no run.
        self._names_run = len(sanitize_string(tagged)) <= MAX_RESPONSE_LEN
        super().__init__(tagged if self._names_run else text, agent_id, parent_session)

    def on_relayed(self, text: str) -> None:
        if not self._settled or not self._names_run or not self.parent_session:
            return
        self._settled = False
        post_mark_collected([self.agent_id], self.parent_session, tool="spawn_status", relayed=text)
