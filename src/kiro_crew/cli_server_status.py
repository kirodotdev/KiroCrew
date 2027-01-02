"""``kirocrew status``: one ``/api/status`` read of the running gateway, printed.

``_status`` reads the stats, falls back to an owner read (``_owner_status``) when the route
asks for a token, and prints the lines ``_format_count``, ``_format_memory_line`` and
``_format_version_line`` build. ``kiro_crew.doctor_checks`` reuses ``_owner_status`` and
``_format_version_line``, and the diagnostics bundle reuses ``_format_version_line``.

Split out of ``kiro_crew.cli_server``, which stays the import path and the patch target: every
name here is reached as ``kiro_crew.cli_server.<name>``, and a patch through that facade
reaches this module (``kiro_crew._facade_mirror``). Nothing here imports the facade, so
``kirocrew status`` reads it without the session, context, task-runner and vector-memory
modules the facade's ``gateway`` and ``run`` commands import.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from kiro_crew.config.loader import read_local_secret
from kiro_crew.loopback_http import loopback_url_host, loopback_urlopen
from kiro_crew.port_resolution import resolve_client_port


def _status(args: argparse.Namespace) -> None:
    """Query the running gateway for stats, or print offline message.

    Exits 1 when nothing answers the resolved port (a refused connection), so a
    script can gate on the exit code instead of parsing stdout. Every state in
    which a gateway answers -- stats, token auth, an HTTP error, a busy timeout,
    a connection it accepted and then dropped, or an unexpected body -- exits 0.
    """
    port = resolve_client_port(getattr(args, "port", None))
    url = f"http://{loopback_url_host(port)}:{port}/api/status"
    try:
        with loopback_urlopen(url, timeout=3) as resp:
            data = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        if e.code not in (401, 403):
            print(f"Kiro Crew gateway is running but returned HTTP {e.code}.")
            return
        data = _owner_status(port)
        if data is None:
            print("Kiro Crew gateway is running (token auth enabled).")
            print("  For detailed stats, see the Overview page in the dashboard.")
            from kiro_crew.doctor_checks.services import _running_gateway_version
            from kiro_crew.service import live_target

            version = _format_version_line(
                {"version": _running_gateway_version(port)}, live_target.selected_version()[0], None
            )
            print(f"  Version:     {version}")
            return
    except (urllib.error.URLError, OSError) as e:
        # A timeout means something took the request, so a gateway IS listening
        # -- it is up but busy (a loop thread starved of the GIL), not gone.
        # Saying "not running" here would send the operator to restart a
        # healthy gateway. Imported in-function: a module-scope import would
        # surface on this split module's star-import facade.
        from kiro_crew.loopback_http import deadline_expired

        reason = e.reason if isinstance(e, urllib.error.URLError) else e
        if deadline_expired(e):
            print(f"Kiro Crew gateway is running on port {port} but is busy (did not answer).")
            print("  It may be under load; try again in a moment.")
        elif isinstance(reason, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            # The connection was accepted and then dropped, so something is
            # listening -- often a gateway draining after `kirocrew stop`.
            print(
                f"Kiro Crew gateway is running on port {port} but closed the "
                "connection without answering."
            )
            print("  It may be stopping or restarting; try again in a moment.")
        else:
            print("Kiro Crew gateway is not running.")
            # A Windows desktop update's helper starts the gateway again only if
            # it gets to its end; one that ended before that is named here.
            from kiro_crew import update_next_start
            from kiro_crew.platform.desktop_installer_update import ended_helper_error

            armed = update_next_start.read()
            ended = ended_helper_error(armed.armed_version) if armed.armed else None
            if ended:
                print(f"  {ended}")
            # A start that waited for the installer in vain left a line too.
            from kiro_crew.platform.desktop_start_after_install import left_stopped_notice

            left = left_stopped_notice()
            if left:
                print(f"  {left}")
            print("  Start it with: kirocrew gateway")
            sys.exit(1)
        return
    except Exception:
        print("Kiro Crew gateway is running but returned an unexpected response.")
        return
    if not isinstance(data, dict):
        # Valid JSON that is not an object (``[]``, ``null``, a string) parses
        # without raising, so the handler above never sees it; the reads below
        # would then raise on it. The owner fallback can return one too.
        print("Kiro Crew gateway is running but returned an unexpected response.")
        return

    # Read from the package at call time, as ``cli_server_update`` does: the mirror routes
    # no dunder, so a module-scope copy here would be a ``__version__`` no facade patch reaches.
    from kiro_crew import __version__ as cli_version

    print(f"Kiro Crew v{cli_version} 👻\n")
    print(f"  Uptime:      {data.get('uptime', '—')}")
    print(f"  Sessions:    {data.get('sessions', 0)}")
    if data.get("session_map_writes_refused"):
        print(f"  Session map: {data.get('session_map_remedy', '')}")
    if data.get("entry_port_closed"):
        print("  Entry port:  closed; restart the gateway to open it again")
    print(f"  Messages:    {data.get('messages', 0)}")
    print(f"  Tool calls:  {data.get('tool_calls', 0)}")
    print(f"  Subagents:   {data.get('subagents', 0)}")
    print(f"  Cron jobs:   {_format_count(data, 'cron_jobs')}")
    print(f"  Lessons:     {_format_count(data, 'lessons')}")
    print(f"  Memory:      {_format_memory_line(data)}")
    # Imported in-function, like ``deadline_expired`` above: a module-scope import
    # would surface on this split module's star-import facade.
    from kiro_crew.service import live_target

    print(f"  Version:     {_format_version_line(data, *live_target.selected_version())}")


def _owner_status(port: int) -> dict | None:
    """The ``/api/status`` payload read as the owner, or None when that fails."""
    return _owner_get(port, "status", operation="gateway_status")


def _owner_get(port: int, route: str, *, operation: str) -> dict | None:
    """The JSON payload of GET ``/api/<route>`` read as the owner, or None when that fails.

    The dashboard routes take only a dashboard token, so this mints a one-minute one
    the way ``kirocrew token`` does and presents it. Both requests carry an owner
    credential, so both go through the peer-proven transport; *operation* names the
    read in its audit events. The ``/api/`` prefix stays in the URL literal so the
    source scans that check gateway URLs read this one as a token read.
    """
    from kiro_crew import cli_server_peer as peer  # in-function: see ``deadline_expired`` above

    base = f"http://{peer.loopback_url_host(port)}:{port}"
    try:
        secret = read_local_secret(port, dial_host=peer.loopback_dial_host(port))
        if not secret:
            return None
        mint = urllib.request.Request(
            f"{base}/api/token/local?ttl=1m", headers={"X-Local-Secret": secret}
        )
        with peer._owner_verified_secret_urlopen(mint, port, 3, operation="gateway_token") as resp:
            token = urllib.parse.quote(json.loads(resp.read())["token"], safe="")
        read = urllib.request.Request(f"{base}/api/{route}?token={token}")
        with peer._owner_verified_secret_urlopen(read, port, 3, operation=operation) as resp:
            data = json.loads(resp.read())
        return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001 -- any failure keeps the caller's fallback
        return None


def _format_version_line(data: dict, selected: str | None, changed_at: float | None) -> str:
    """The gateway's reported ``version`` against the selected one, aged when they differ.

    See :func:`live_target.selected_version` for what is selected and why the age
    runs from the later of the gateway's start and *changed_at*.
    """
    running = data.get("version")
    if not running:
        return "unknown (the gateway did not report its version; try `kirocrew doctor`)"
    if selected is None:
        return "unknown (could not read the selected package's version; check the install)"
    # In-function, like the imports in ``_status``: off this module's star-import facade.
    from kiro_crew.apps.version import same_release

    # The desktop app and the CLI wheel spell one pre-release differently.
    if same_release(running, selected):
        return f"aligned ({running})"
    # In-function, and only on a skew: ``dashboard.state`` pulls aiohttp and the
    # dashboard state (about 840 modules), which an aligned ``kirocrew status`` never needs.
    from kiro_crew.dashboard.state import _fmt_duration

    starts = [t for t in (changed_at, data.get("start_time")) if t]
    age = f" for at least {_fmt_duration(int(max(0, time.time() - max(starts))))}" if starts else ""
    return (
        f"version_skew{age}: the gateway runs {running}, {selected} is selected;"
        " restart the gateway to run it"
    )


def _format_count(data: dict, key: str) -> str:
    """One of the two cached counts from a status payload, or a dash for unknown.

    ``/api/status`` serves ``cron_jobs`` and ``lessons`` from the gateway-wide
    count cache (``dashboard/status_counts.py``) and publishes ``null`` while
    that cache has not refreshed yet or the store is failing — the same
    unknown the dashboard renders as a loading skeleton. A dash keeps the CLI
    from printing ``None`` or fabricating a zero for a count nobody measured;
    an older gateway that omits the key prints the same dash.
    """
    value = data.get(key)
    return "—" if value is None else str(value)


def _format_memory_line(data: dict) -> str:
    """``<gateway rss> MiB rss, session ceiling <n> MiB`` from a status payload.

    Reads the two fields ``/api/status`` publishes for exactly this line
    (``gateway_rss_mb`` / ``watchdog_rss_max_mb``). An older gateway that does
    not publish them prints a dash rather than a fabricated zero, and a ceiling
    of ``0`` is spelled out as disabled so "0 MiB" cannot read as a bound.
    """
    rss = data.get("gateway_rss_mb")
    ceiling = data.get("watchdog_rss_max_mb")
    rss_text = f"{rss} MiB rss" if isinstance(rss, (int, float)) and rss > 0 else "— rss"
    if not isinstance(ceiling, (int, float)):
        ceiling_text = "session ceiling —"
    elif ceiling > 0:
        ceiling_text = f"session ceiling {int(ceiling)} MiB"
    else:
        ceiling_text = "session ceiling disabled (session.watchdog_rss_max_mb = 0)"
    return f"{rss_text}, {ceiling_text}"
