"""The live gateway's cutover: point the gateway at another checkout and restart it.

The live-target pointer (:mod:`kiro_crew.service.live_target`, its only writer) names
the checkout the gateway runs at its next start. A cutover writes it, restages the
service definition when the gateway runs under one this process can drive, and
restarts the gateway into the new checkout. Everything here runs in the gateway
process: the pointer is hidden from every sandboxed process, and the owner's own
request on ``POST /api/gateway/live-target/cutover`` is what authorises a cutover
(``dashboard/handlers/gateway_cutover.py``).

The modules, lowest layer first:

``host_tools``
    The one spawn path every service-manager probe and restart takes.
``leases``
    The gateway-held removal leases and checkout start reservations a cutover and a
    restart wait behind.
``service``
    Which checkout the running gateway runs from, which unit or agent it runs as,
    the restart backend for this host, and the systemd drop-in a cutover writes.
``plan``
    What a cutover tells the operator: its dry-run plan, the remedy when the
    service cannot be driven, and the one-level undo binding.
``target``
    The cutover's target check: a worktree root of its own repository, a real
    directory the operator owns, holding the package.
``cutover``
    The single-flight cutover and its restart, the committed latch, staged cancel,
    undo, and the live and staged pointer state.

``installer_launcher``
    The record of the installer's launchd launcher a first cutover keeps.
``restore_installed``
    The way back: clears the pointer and the staged service definition and restarts
    into the installed build, under the cutover's own guards.

The service managers a cutover drives (systemd on Linux, launchd on macOS, and a
detached ``kirocrew restart`` for a gateway no manager owns) are
:mod:`kiro_crew.service.gateway_backends`, beside the installer that writes their units.
"""
