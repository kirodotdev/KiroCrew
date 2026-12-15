"""A refusal hop's text taken off the reply a Slack turn holds, for ``SlackRenderer``.

The reply is held whole until ``on_done`` (``SlackRenderer.on_text_chunk``), so the
refused model's text the driver hands over on a refusal hop (``Renderer.on_refusal_hop``)
was never shown. Composed into ``SlackRenderer`` (``kiro_crew.slack.renderer``), which
owns ``_accumulated`` and ``_turn_raw``.
"""

from __future__ import annotations


class RefusalTakeBack:
    """Cuts a refusal hop's text off one renderer's held reply."""

    _accumulated: str
    _turn_raw: str

    async def on_refusal_hop(self, text: str) -> bool:
        if not text or not self._accumulated.endswith(text):
            return False
        self._accumulated = self._accumulated[: len(self._accumulated) - len(text)]
        if self._turn_raw.endswith(text):
            self._turn_raw = self._turn_raw[: len(self._turn_raw) - len(text)]
        return True
