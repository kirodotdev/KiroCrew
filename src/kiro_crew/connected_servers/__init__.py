"""Kiro Crew Servers, from the client side: connect, list, open, disconnect.

A person connects this gateway to their organization's self-hosted Kiro
Crew Server (:mod:`kiro_crew.kirocrew_server`) from Settings > Remote
Crew. :mod:`.client` makes the calls to the server, :mod:`.flows` holds a
connect in progress (the PKCE verifier), and :mod:`.store` keeps each server's
row in config and its member token in the secrets vault. The
``/api/connected-servers`` routes (:mod:`kiro_crew.dashboard.handlers.connected_servers`)
put them together.
"""
