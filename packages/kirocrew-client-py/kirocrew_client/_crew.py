"""The two Crew API connection classes the package exports."""

from __future__ import annotations

from typing import Any

from ._transport import AsyncTransport, Transport


class Crew(Transport):
    """A connection to one Kiro Crew. Pass it as the first argument of every ``api`` function."""

    def openai_options(self) -> dict[str, Any]:
        """Keyword arguments for the stock ``openai`` client: only the address and the key differ.

        ``OpenAI(**crew.openai_options()).responses.create(...)`` talks to this
        Kiro Crew. The key is read once, here; a token that expires needs a new
        ``OpenAI`` client, or use ``api`` and ``stream_response`` instead.
        """
        return {"base_url": f"{self.base_url}/v1", "api_key": self.bearer() or ""}


class AsyncCrew(AsyncTransport):
    """The asyncio form of ``Crew``. Pass it as the first argument of every ``aio`` function."""

    async def openai_options(self) -> dict[str, Any]:
        """Keyword arguments for the stock ``openai.AsyncOpenAI`` client."""
        return {"base_url": f"{self.base_url}/v1", "api_key": await self.bearer() or ""}
