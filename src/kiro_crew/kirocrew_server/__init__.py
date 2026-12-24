"""Kiro Crew Server: the server an organization runs for its desktop clients.

People sign in with the organization's identity provider (OpenID Connect, SAML or
local accounts), and their Kiro Crew desktop clients connect to it to share the
organization's runner pools: a client leases a runner, works on it and hands it
back. The server hosts no Kiro itself. Contract:
``docs/system-specs/modules/kirocrew-server.md``.

Modules:

* :mod:`~kiro_crew.kirocrew_server.ids` -- identifiers and their grammars.
* :mod:`~kiro_crew.kirocrew_server.config` -- the server's own config file.
* :mod:`~kiro_crew.kirocrew_server.store` -- members, tokens, runners, pools, audit.
* :mod:`~kiro_crew.kirocrew_server.oidc` and :mod:`~kiro_crew.kirocrew_server.web_auth` --
  sign-in, sessions, API tokens.
* :mod:`~kiro_crew.kirocrew_server.connect` -- a desktop client's connect code exchange.
* :mod:`~kiro_crew.kirocrew_server.sandboxes` -- the runner protocol.
* :mod:`~kiro_crew.kirocrew_server.pools` -- runner pools and their leases.
* :mod:`~kiro_crew.kirocrew_server.api` -- the ``/api/v1`` JSON API.
* :mod:`~kiro_crew.kirocrew_server.server` -- the web app and its lifecycle.

Nothing in the Crew gateway imports this package.
"""
