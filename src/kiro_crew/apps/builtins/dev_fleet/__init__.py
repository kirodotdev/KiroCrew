# Dev Fleet builtin app.
#
# Two halves. The fleet backend (``server.py``) is a SPAWNED, sandboxed process the
# gateway reverse-proxies at ``/apps/dev-fleet/api/``. The route families that run in
# the GATEWAY process instead are served through ``backend.hooks.routes``
# (``gateway_hooks.register_routes``), the same hook the app's own repository wires, so
# a host on this copy and a host that adopted the app serve one table:
#
# * ``agent_pod_api.py`` -- the AGENT-facing pod lifecycle routes.
# * ``gateway_routes.py`` -- a pod's dashboard token, the release worktree, the page's
#   pod buttons and the backend's pod relay, which need the gateway's own namespaces
#   and so cannot run in the backend (see that module for why). The live-target
#   cutover, its pointer state, the removal leases and the restart are core's routes,
#   which the page and the backend call.
# * ``agent_tools.py`` -- the one route the manifest's ``agentTools`` are served on.
#
# ``gateway_hooks.on_startup`` builds the gateway's thread pool for the app's blocking
# calls and makes sure the pod trust record exists; ``on_shutdown`` stops the pool.
#
# What the app asks of the host (the BUILD rlimit, the env it needs
# forwarded, its config section, its strict-internal and relay-refused paths) is the
# data in ``host_grants.py``, read by the core's ``apps.builtin_host_grants`` seam.
# That seam imports this package from the MCP servers and the config loader too, so
# this ``__init__`` imports nothing.
