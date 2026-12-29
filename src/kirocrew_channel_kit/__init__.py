"""What a Kiro Crew channel MCP server shares, whatever its chat app.

The durable queue and its cursor (``inbox``), the per-key tool filter and the
posting switch (``guard``), state-file and process ownership (``owner``), the
posture gate (``posture``) and the file checks and writes (``files``). Moved
unchanged from ``kirocrew_channel_slack``. Like a channel server, it imports
nothing from ``kiro_crew`` at import time; the contract is
docs/system-specs/modules/channel-host.md.
"""
