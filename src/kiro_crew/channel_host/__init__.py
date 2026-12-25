"""The generic channel host: chat apps served as channel MCP servers.

Core names no chat app here. A channel server is an operator-configured process
(``channel_servers.servers.<name>``) that ships outside core and speaks MCP over
Streamable HTTP on loopback. This package:

* starts each server with its credentials in that process's environment only
  (:mod:`.host`);
* hands each configured bot its own action key, which the bot's stdio facade
  reads (:mod:`.connect`); a bot gets a channel's tools only when its agent spec
  lists that facade, and the server lists a bot only its model tools;
* polls each server's ``events_poll`` tool (the SEP-3415 ``events/poll`` shape)
  with the bot's events key, and starts a turn in the bot's session for each new
  message once the session is idle (:mod:`.shim`, :mod:`.deliver`). When harnesses speak MCP
  Events, the shim's poll is the one piece to replace.

Off unless the ``slack_v2`` Feature Preview (and ``mcp_events``, which it
requires) is on. Spec:
``docs/system-specs/modules/channel-host.md``.
"""
