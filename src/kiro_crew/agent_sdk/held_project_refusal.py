"""The refusals of a Claude chat an old adapter cannot start only because of a hold.

One for held project MCP servers, one for the folder's own held ``.claude`` settings
files (``agent_sdk.claude_project_settings_gate``).

Raised by ``acp.client_claude_session`` below ``CLAUDE_ACP_SETTING_SOURCES_MIN_VERSION``
and read by ``dashboard.project_mcp_cards``, which raises the held servers' cards. It
lives beside ``project_mcp_holds``, which decides what is held, so the dashboard
reads it through ``agent_sdk`` and never imports the ACP layer.
"""

from __future__ import annotations

from kiro_crew.acp.transport_errors import AcpToolGateUnroutable


class ClaudeHeldProjectServersUnroutable(AcpToolGateUnroutable):
    """A chat refused below the floor only because it holds project MCP servers.

    Approving those servers on their cards removes the one need the old adapter
    cannot meet, so the chat offers the cards for *folder* on *backend*. *lead* says
    what happened and *upgrade* is the install command. The message is the one a
    surface with no cards shows; :meth:`with_cards_shown` words it for a dashboard
    chat that shows the servers' cards or notices.
    """

    def __init__(
        self,
        message: str,
        *,
        backend: str,
        agent: str,
        folder: str,
        lead: str,
        upgrade: str,
    ) -> None:
        super().__init__(message, transient=False, user_worded=True)
        self.backend = backend
        self.agent = agent
        self.folder = folder
        self.lead = lead
        self.upgrade = upgrade

    @classmethod
    def for_surface_without_cards(
        cls, *, backend: str, agent: str, folder: str, lead: str, upgrade: str
    ) -> ClaudeHeldProjectServersUnroutable:
        """The refusal Slack and the other channels show: they raise no card."""
        # Only a dashboard Claude Code chat raises these cards (another harness
        # reads another MCP file), so the person is sent to one.
        message = (
            f"{lead} Allow them in a dashboard Claude Code chat on the same folder, or "
            f"upgrade: {upgrade}"
        )
        return cls(message, backend=backend, agent=agent, folder=folder, lead=lead, upgrade=upgrade)

    def with_cards_shown(self, *, every_server: bool) -> ClaudeHeldProjectServersUnroutable:
        """The same refusal, worded for a chat that shows the held servers.

        *every_server* says each held server has a card. Otherwise some have only
        a notice saying what to change, so the text points at both.
        """
        forward = (
            "Allow them on the cards above"
            if every_server
            else "Allow or fix the servers named above"
        )
        return ClaudeHeldProjectServersUnroutable(
            f"{self.lead} {forward}, then send your message again. Or upgrade: {self.upgrade}",
            backend=self.backend,
            agent=self.agent,
            folder=self.folder,
            lead=self.lead,
            upgrade=self.upgrade,
        )


class ClaudeHeldProjectSettingsUnroutable(AcpToolGateUnroutable):
    """A chat refused below the floor only because the folder's own settings files are held.

    The old adapter cannot leave those files' tiers out, so the chat cannot start
    without loading them unasked. Turning them on for *folder* removes the one need,
    after which the chat starts as it did before; upgrading the adapter does too.
    The message is the one a surface with no prompt shows; :meth:`with_prompt_shown`
    words it for a dashboard chat that shows the folder's Turn on row.
    """

    def __init__(self, message: str, *, folder: str, lead: str, upgrade: str) -> None:
        super().__init__(message, transient=False, user_worded=True)
        self.folder = folder
        self.lead = lead
        self.upgrade = upgrade

    @classmethod
    def for_surface_without_prompt(
        cls, *, folder: str, lead: str, upgrade: str
    ) -> ClaudeHeldProjectSettingsUnroutable:
        """The refusal Slack and the other channels show: they show no Turn on row."""
        message = (
            f"{_update_step(upgrade)} Or, if you trust this folder's settings, turn them "
            f"on in a dashboard Claude Code chat on this folder. {lead}"
        )
        return cls(message, folder=folder, lead=lead, upgrade=upgrade)

    def with_prompt_shown(self) -> ClaudeHeldProjectSettingsUnroutable:
        """The same refusal, worded for a chat that shows the folder's Turn on row."""
        return ClaudeHeldProjectSettingsUnroutable(
            f"{_update_step(self.upgrade)} Or, if you trust this folder's settings, Turn on "
            f"in the row above. {self.lead}",
            folder=self.folder,
            lead=self.lead,
            upgrade=self.upgrade,
        )

    def with_row_without_turn_on(self) -> ClaudeHeldProjectSettingsUnroutable:
        """The same refusal for a chat whose row offers no Turn on (it cannot show a
        file, or lists too many rows). That row names the step that works for its own
        folder, which may be the repository root's rather than this one."""
        return ClaudeHeldProjectSettingsUnroutable(
            f"{_update_step(self.upgrade)} Or, if you trust this folder's settings, do what "
            f"the row above says they need. {self.lead}",
            folder=self.folder,
            lead=self.lead,
            upgrade=self.upgrade,
        )


def _update_step(upgrade: str) -> str:
    """The safe fix every wording opens with: update the adapter, which needs no yes.

    The command is set off in backticks, so no word or full stop of the sentence reads
    as part of it.
    """
    return (
        f"Update Claude Code support to chat here: run `{upgrade}` in a terminal, then "
        "send your message again."
    )
