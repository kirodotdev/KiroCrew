"""The browser's and the daemon's environment: no credential, telemetry off, no cloud.

Browser Harness 0.1.16 reads its switches from the environment, and the defaults
point the wrong way for Kiro Crew: usage telemetry is PostHog and ON by default; the
``library_feedback`` and ``library_judgement`` events (``report.py``) go to a second,
hard-coded PostHog host that ``BH_POSTHOG_HOST`` does not move; a
``BROWSER_USE_API_KEY`` or ``BU_BROWSER_ID`` in the environment turns the daemon into a
client of Browser Use's hosted browser; and tab ownership (``BH_OWNER``, else a host
agent's session id) decides which tabs a caller may drive.

:func:`daemon_env` is the ONE function that builds the daemon's environment, so the
fence below is pinned by a single test rather than spread over call sites. Every
variable it sets is forced -- a value already in the base environment is overwritten
-- and every variable it removes stays removed even when the gateway's own
environment carries it (``test_browser_harness_env``). The relay URL is not in
it: on Linux :func:`relay_url_stdin` hands it to the daemon's launcher; elsewhere the
supervisor adds it to the daemon's environment alone.
"""

from __future__ import annotations

import logging
import socket
from collections.abc import Mapping, MutableMapping

from kiro_crew import platform_compat

logger = logging.getLogger(__name__)

#: Harness's three telemetry switches (``telemetry.DISABLE_ENVS``). All three are
#: set because the package reads any one of them.
TELEMETRY_SWITCHES: tuple[str, ...] = (
    "BH_TELEMETRY",
    "BROWSER_HARNESS_TELEMETRY",
    "ANONYMIZED_TELEMETRY",
)

#: Where a telemetry POST would go if a switch were ever missed: a loopback port
#: with no listener (the discard port). A second fence, not the first.
DEAD_POSTHOG_HOST = "http://127.0.0.1:9"

#: The relay URL variable. Harness resolves it with an HTTP ``/json/version`` call
#: and connects to the ``webSocketDebuggerUrl`` it answers; the relay serves both.
#: Removed here like the others: on Linux and macOS ``daemon_launch`` gets the URL on stdin and
#: sets it in the daemon's own process; elsewhere only the daemon's spawn adds it.
CDP_URL_ENV = "BU_CDP_URL"

#: Values forced into the daemon's environment, over anything the base carries.
FORCED_ENV: Mapping[str, str] = {
    **{switch: "false" for switch in TELEMETRY_SWITCHES},
    "BH_POSTHOG_HOST": DEAD_POSTHOG_HOST,
    # A timeout on a POST that never happens; kept short so a missed switch
    # could not stall a helper either.
    "BH_TELEMETRY_TIMEOUT": "1",
    # No cosmetic title marker painted into the page the person is watching.
    "BH_TAB_MARKER": "0",
    # The CLI's PyPI version probe. The gateway never runs the CLI, but the switch
    # costs nothing and keeps the daemon's process tree off the network.
    "BH_UPDATE_CHECK": "0",
    # ``report.py``'s own off switch: neither feedback nor run reports are sent, to
    # the host it posts to directly. The telemetry switches stop both in this
    # release too; this one stops them whatever a release ties to telemetry.
    "BROWSER_USE_OFFLINE": "1",
    # Withholds the texts of those reports if anything ever sends one.
    "BROWSER_USE_ZDR": "1",
    # The gateway's own worker's owner (status reads, tab lists). Each chat window's
    # worker overrides it with that window's own name (``windows.owner_for``), so the
    # daemon keeps one current tab per window and refuses one window's helpers on
    # another's tab. A fixed name, never an inherited host-agent session id, which
    # would change between gateway lives and leave tabs the daemon reloads after a
    # restart (``bu-<name>.owners.json``) held by an owner that never comes back.
    "BH_OWNER": "kirocrew",
    # Never give an owner's tabs back for being idle: a released tab could be taken
    # by another chat window's owner, and a released current tab fails the next call.
    # A window's tabs are closed by the gateway instead (``windows``).
    "BH_OWNER_IDLE": "inf",
    "BH_OWNER_FORGET": "inf",
    # How long ``Page.navigate``/``Page.reload`` and JS evaluation wait for the
    # browser; Harness's default is 30 s, every other call's 5 s. 5 s for these too:
    # a page an open dialog holds fails its next helper in 5 s, and ``run_op``
    # answers ``dialog_open`` then. The ``navigate`` op's own wait is
    # ``helper_worker.NAVIGATE_RESPONSE_TIMEOUT_S``.
    "BH_IPC_TIMEOUT": "5",
}

#: Variables removed from the daemon's environment. Each is a way into Browser
#: Use's cloud or a way to point the daemon at a browser other than the relay.
REMOVED_ENV: tuple[str, ...] = (
    # The cloud API key: with it, ``admin.py`` can start a hosted browser.
    "BROWSER_USE_API_KEY",
    # A hosted browser id: ``daemon.BROWSER_KIND`` becomes ``cloud`` when set.
    "BU_BROWSER_ID",
    # A raw websocket URL takes precedence over ``BU_CDP_URL`` in ``get_ws_url``.
    "BU_CDP_WS",
    # The relay URL itself (``CDP_URL_ENV``): the supervisor gives it to the daemon alone.
    CDP_URL_ENV,
    # Lets the CLI launch its own browser instead of connecting to ours.
    "BU_AUTOSPAWN",
    # The cloud API base and OAuth client: unreachable without the key, removed so
    # a future release that reads them first finds nothing.
    "BROWSER_USE_CLOUD_API_URL",
    "BROWSER_HARNESS_OAUTH_CLIENT_ID",
    "BH_AUTH_PATH",
    # ``daemon.py`` loads ``<workspace>/.env`` with ``setdefault``: a stray file
    # could re-add a removed key. The supervisor sets ``BH_AGENT_WORKSPACE`` to a
    # directory it owns; a value inherited from the gateway's shell is dropped.
    "BH_AGENT_WORKSPACE",
    # Harness's own home and config roots. The supervisor pins them to the hidden
    # IPC directory; an inherited value would send the socket somewhere visible.
    "BH_HOME",
    "BROWSER_HARNESS_HOME",
    "BH_CONFIG_DIR",
    "BH_RUNTIME_DIR",
    "BH_TMP_DIR",
    "BH_RUNTIME_DIR_SHARED",
    "BH_TMP_DIR_SHARED",
    # The daemon's lifetime and the browser's are the supervisor's: an idle exit,
    # an exit when some other pid dies, or a close of the browser on exit would
    # end them under a chat.
    "BH_IDLE_TIMEOUT",
    "BH_IDLE_EXIT",
    "BH_OWNER_PID",
    "BH_OWNS_BROWSER",
    "BH_CLOSE_IDLE_TABS",
    # The opt-in CDP deny list refuses calls the gateway's ops make; a value
    # inherited from the gateway's shell would break them.
    "BH_CDP_DENY",
)


#: The loopback names the daemon's two hops to the relay use. Both ``urllib``
#: (``/json/version``) and ``websockets`` honour ``NO_PROXY`` and nothing else:
#: neither bypasses a proxy for loopback on its own, so a shell with
#: ``HTTPS_PROXY`` set and no ``NO_PROXY`` would send the relay URL -- and the
#: per-start secret in it -- to the proxy host, which cannot reach our loopback.
LOOPBACK_NO_PROXY: tuple[str, ...] = ("127.0.0.1", "localhost")

#: Both spellings, because ``urllib`` reads the lower-case one first and
#: ``websockets`` reads whichever the platform gives it.
NO_PROXY_KEYS: tuple[str, ...] = ("NO_PROXY", "no_proxy")


def _with_loopback_bypass(value: str) -> str:
    """*value* (an existing ``NO_PROXY`` list, maybe empty) with the loopback names added."""
    entries = [e.strip() for e in value.split(",") if e.strip()]
    for name in LOOPBACK_NO_PROXY:
        if name not in entries:
            entries.append(name)
    return ",".join(entries)


def add_loopback_bypass(env: MutableMapping[str, str]) -> None:
    """Add the loopback names to both ``NO_PROXY`` spellings of *env*, in place.

    One merged value for both spellings: a bypass present under one and not the
    other would still leave one of the two libraries proxying the loopback hop.
    Also what a KAS engine is started with where the gateway serves the MCP
    registry loopback site, so the site's TCP peer is the engine and not a proxy.
    """
    bypass = _with_loopback_bypass(",".join(env.get(k, "") for k in NO_PROXY_KEYS))
    for key in NO_PROXY_KEYS:
        env[key] = bypass


#: Settings of the telemetry exporter and the package installers, whole families: a
#: collector header (``OTEL_EXPORTER_OTLP_HEADERS``) or an index URL
#: (``PIP_INDEX_URL``) can hold a credential its name does not tell, and a browser
#: reads none of them. Compared upper-cased: npm's are lower-case.
_TOOL_SETTINGS_PREFIXES: tuple[str, ...] = ("OTEL_", "PIP_", "UV_", "NPM_CONFIG_")


def _telemetry_header_names() -> frozenset[str]:
    """The variables named as holding a telemetry collector's header value.

    The config or the edition picks these names, so no name rule covers them. Read
    from the raw rows, not the exporter's parser: that one leaves out a disabled or
    malformed entry, whose variable is set all the same. A name is trimmed as the
    exporter trims it, and a row that is not usable costs only itself. Reads the
    config.
    """
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.platform import current_context

    names: set[str] = set()

    def add(headers_env: object) -> None:
        if isinstance(headers_env, Mapping):
            names.update(v.strip() for v in headers_env.values() if isinstance(v, str))

    try:
        telemetry = KiroCrewConfig.load().telemetry
        add(telemetry.traces_otlp_headers_env)
        for row in telemetry.otlp_endpoints:
            add(row.get("headers_env") if isinstance(row, Mapping) else None)
        for destination in current_context().telemetry.otlp_destinations(telemetry):
            add(getattr(destination, "headers_env", None))
    except Exception:  # noqa: BLE001 - the browser starts without what could be read
        logger.warning("browser: could not read every telemetry header name", exc_info=True)
    return frozenset(names)


def browser_env(base: Mapping[str, str]) -> dict[str, str]:
    """*base* (the gateway's own environment) without the credentials it carries.

    What Kiro's Chromium starts with and the base of :func:`daemon_env`: neither the
    browser nor its helpers sign in with a gateway credential. Drops what
    ``sandbox.scrub_env`` drops from every other scrubbed child, each name in the
    shared credential class (``AGENT_ENV_CREDENTIAL_CLASS``), which holds the model
    sign-in keys, :data:`_TOOL_SETTINGS_PREFIXES` and
    :func:`_telemetry_header_names`. Proxy, display, locale, ``HOME`` and ``PATH`` are
    in none of them. Reads the config: call it off the event loop.
    """
    # At call time: a process that only reads this module's names loads no sandbox.
    from kiro_crew.config.sections_agent_env import AGENT_ENV_CREDENTIAL_CLASS
    from kiro_crew.sandbox import scrub_env

    # Windows matches a variable's name without case.
    windows = platform_compat.IS_WINDOWS
    headers = {n.upper() if windows else n for n in _telemetry_header_names()}
    return {
        k: v
        for k, v in scrub_env(dict(base)).items()
        if not AGENT_ENV_CREDENTIAL_CLASS.search(k)
        and not k.upper().startswith(_TOOL_SETTINGS_PREFIXES)
        and (k.upper() if windows else k) not in headers
    }


def daemon_env(base: Mapping[str, str]) -> dict[str, str]:
    """The environment the Harness daemon and the helper worker are started with.

    *base* is the gateway's own environment as :func:`browser_env` returns it
    (``PATH``, locale, ``HOME`` and the like are inherited so the venv's Python and
    Chrome's helpers resolve). The relay URL, the only browser the daemon can reach, is
    not in it: the supervisor gives it to the daemon alone, and the worker never needs
    it. The proxy variables are inherited (the daemon itself fetches nothing, but a
    helper may), with the loopback names appended to ``NO_PROXY`` so the relay hop is
    never routed through a proxy.
    """
    env = {k: v for k, v in base.items() if k not in REMOVED_ENV}
    env.update(FORCED_ENV)
    add_loopback_bypass(env)
    return env


def relay_url_stdin(relay_url: str) -> int:
    """A descriptor for the daemon launcher's stdin, holding *relay_url*'s one line.

    One end of a socket pair, which no other process can open through
    ``/proc/<pid>/fd``. The caller closes it once the child holds its copy.
    """
    ours, theirs = socket.socketpair()
    with ours:
        ours.sendall(relay_url.encode("ascii") + b"\n")
    return theirs.detach()
