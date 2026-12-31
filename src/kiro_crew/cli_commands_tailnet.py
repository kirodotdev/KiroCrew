"""``kirocrew tailnet``: publish, withdraw or inspect tailnet access to the dashboard.

``_tailnet`` publishes and withdraws through :mod:`kiro_crew.dashboard.tailnet_serve` and
reads the trust setting from the config. Before anything loads the config,
``_assert_config_sections_are_objects`` refuses a file whose sections have the wrong
shape, because loading it would rewrite it.

An owner of the mirror facade ``kiro_crew.cli_commands``: callers and tests reach every
name here as ``kiro_crew.cli_commands.<name>``, and a patch through the facade reaches
this module. This module never imports the facade.
"""

from __future__ import annotations

import argparse
import dataclasses
import os
import sys
from pathlib import Path

from kiro_crew.config.loader import (
    ConfigReadError,
    KiroCrewConfig,
    config_local_path,
    config_path,
    read_config_for_update,
)
from kiro_crew.dashboard import tailnet, tailnet_serve
from kiro_crew.port_resolution import _marker_port, resolve_client_port


def _container_valued_sections() -> dict[str, type]:
    """Top-level config keys the model expects to be a JSON object or array.

    Read off ``KiroCrewConfig``'s own fields rather than hardcoded, so most
    sections added later are covered without an edit here. Which branch does that
    reading is worth knowing, because it bounds the "most": ``config/loader_config.py``
    carries ``from __future__ import annotations``, so every ``field.type``
    arrives as a STRING and the string branch is the one that runs. It matches on
    the annotation's TEXT — a ``list`` prefix, a ``dict`` prefix, a ``Config``
    suffix for a nested config — so a section spelled another way
    (``Optional[list[...]]``, ``Mapping[str, str]``, a nested dataclass not named
    ``*Config``) is not recognised and gets no guard. A new section in one of
    those spellings needs a look here. So does dropping that future import from
    ``config/loader_config.py``: ``field.type`` would then arrive as a resolved object,
    the ``isinstance`` guard would skip every field, and this map would come back
    empty — which stops the model-derived half of the guard below, though not the
    hardcoded ``dashboard.tailscale`` check after it. That is not a silent loss:
    ``test_tailnet_cli.py``'s section-guard tests go red on an empty map.

    Both shapes matter: a nested-config or mapping field must be an object, and a
    ``list[...]`` field must be an array — the loader *iterates* the latter, so a
    scalar there is an uncaught ``TypeError`` rather than a merge that loses data.
    """
    out: dict[str, type] = {}
    for field in dataclasses.fields(KiroCrewConfig):
        ann = field.type
        if not isinstance(ann, str):
            continue
        if ann.startswith("list"):
            out[field.name] = list
        elif ann.endswith("Config") or ann.startswith("dict"):
            out[field.name] = dict
    return out


def _assert_config_sections_are_objects(raw: dict) -> None:
    """Refuse a config whose section values have the wrong shape, before anything loads it.

    Not just the sections this command writes: this runs ahead of
    ``KiroCrewConfig.load()``, and ``load()`` is itself destructive on a file it
    cannot parse — its migration write-back **rewrites the file**, so a section it
    chokes on is replaced by defaults merely because a read-only command like
    ``tailnet status`` was run. ``{"slack": 5}`` was enough to destroy the operator's
    Slack settings that way, and ``{"registries": 5}`` is worse: the loader iterates
    that field, so a scalar ends the command in an uncaught ``TypeError``.

    Coercing a wrong type would discard whatever the operator had there and still
    report success, so a wrong shape is a refusal, never something to normalise.
    """
    for name, expected in sorted(_container_valued_sections().items()):
        value = raw.get(name)
        if value is None or isinstance(value, expected):
            continue
        want = "an object" if expected is dict else "an array"
        raise ConfigReadError(
            f'"{name}" is {type(value).__name__}, not {want}; refusing to run '
            "because loading this file would replace it with defaults"
        )
    tailscale = (raw.get("dashboard") or {}).get("tailscale")
    if tailscale is not None and not isinstance(tailscale, dict):
        raise ConfigReadError(
            f'"dashboard.tailscale" is {type(tailscale).__name__}, not an object; '
            "refusing to replace it"
        )


def _tailnet(args: argparse.Namespace) -> None:
    """Publish, withdraw, or inspect tailnet dashboard access (``kirocrew tailnet``).

    The command that was missing. Reaching the dashboard from another device on
    your tailnet has always taken **two** independent steps — publish it with
    ``tailscale serve``, and tell the gateway to trust the resulting origin — and
    Kiro Crew only ever did the second. Doing one without the other is the failure
    this exists to remove: publish without trusting and every request is refused
    by the Origin check with a bare 403; trust without publishing and there is
    nothing on the tailnet to open.

    So ``up`` does both, in the order that cannot leave a half-state visible: it
    publishes first and only records the config once publishing succeeded. A
    config write followed by a failed publish would leave a host claiming tailnet
    access is on with nothing serving it.
    """
    action = getattr(args, "tailnet_action", None) or "status"
    # Validate the raw file BEFORE anything calls ``KiroCrewConfig.load()``, for
    # EVERY action. ``load()`` performs a migration write-back, so a config that is
    # valid JSON but wrongly typed (``{"dashboard": 5}``) gets normalised — and
    # therefore silently rewritten — by the mere act of reading it. That makes even
    # ``status`` a write, which is indefensible for a command that reports state.
    #
    # Guarding only ``up``, on the theory that refusing to *report* or to *withdraw*
    # over a malformed config would be the worse failure, does not work: both paths
    # need the dashboard port, which resolves through
    # ``resolve_client_port`` → ``KiroCrewConfig.load()``, so there is no version of
    # them that reads the file without rewriting it. Given the choice between
    # rewriting the operator's config and declining, declining wins — and withdrawal
    # stays ACHIEVABLE because the refusal prints the exact daemon command.
    #
    # BOTH files, not just the base one. ``load()`` merges ``config.local.json`` over
    # ``config.json``, so a wrongly-typed section in the overlay reaches the loader
    # just as surely -- `config set --local registries 5` is enough -- and a scalar
    # where a list is expected is iterated, ending the command in a traceback rather
    # than a refusal. Guarding only the base file left the overlay as an open door to
    # the very failure the guard exists to prevent.
    bad_path: Path | None = None
    try:
        for candidate in (config_path(), config_local_path()):
            bad_path = candidate
            # No exists() check: a deleted file reads as its endorsed copy, else {}.
            _assert_config_sections_are_objects(read_config_for_update(candidate))
        bad_path = None
    except ConfigReadError as exc:
        print(
            f"❌ {bad_path} is not usable ({exc}); refusing to continue, because "
            "even reading it would rewrite it. Fix that file, then retry.",
            file=sys.stderr,
        )
        if action == "down":
            print(
                "   To withdraw right now without touching the config, run: "
                "`tailscale serve --https <port> "
                f"--set-path={tailnet_serve.SERVE_MOUNT} off`, where <port> is "
                "dashboard.tailscale.https_port (443 unless set)",
                file=sys.stderr,
            )
        sys.exit(1)
    cfg = KiroCrewConfig.load()
    # Evidence before intent. ``resolve_client_port`` ranks the configured
    # ``dashboard.url`` ABOVE the run marker, which is right for a client that wants
    # to talk to the dashboard the operator configured — and wrong here. If the
    # configured port was occupied and the gateway moved (``--port``), publishing in
    # front of the configured port aims `tailscale serve` at whatever unrelated
    # loopback service now holds it, exposing it on the tailnet. So the verified run
    # marker wins: it only reports a port where a Kiro Crew gateway process is actually
    # listening (`_gateway_owns_port`, and it refuses when several are up), which is
    # evidence, whereas ``dashboard.url`` is a statement of intent.
    #
    # An explicit ``--port``/``KIROCREW_PORT`` still wins over both, because that is
    # the operator naming the target directly — hence the marker is consulted only
    # when neither is set.
    # An explicit --port outranks everything: it is the operator naming the target,
    # which no discovery heuristic should override.
    port = int(getattr(args, "port", None) or 0)
    port_source = "the --port you gave" if port else ""
    if not port and os.environ.get("KIROCREW_PORT") is not None:
        port_source = "KIROCREW_PORT"
    if not port and not port_source:
        try:
            port = _marker_port() or 0
        except Exception:  # pragma: no cover - discovery must never break the command
            port = 0
        if port:
            port_source = "the running gateway's run marker"
    if not port:
        # ``resolve_client_port`` also carries the guard for a non-string
        # ``dashboard.url`` (user-editable JSON can hold ``"url": 123``, and urlparse
        # raises TypeError on it), so it stays the fallback rather than a hand-rolled
        # parse that would have to repeat that guard.
        port = resolve_client_port(None)
    enabled = bool(cfg.dashboard.tailscale.enabled)
    https_port = cfg.dashboard.tailscale.https_port

    if action == "up":
        # Asked first, so an LTS build whose policy does not turn tailnet on
        # says so before any port or config advice. A pure read here; the refusal is
        # audited once, and a permit is audited by ``publish`` itself.
        refused = (
            tailnet_serve.policy_refusal(audit_tool="tailnet_cli_up")
            if tailnet.policy_off()
            else None
        )
        if refused is not None:
            print(f"❌ {refused.detail}", file=sys.stderr)
            sys.exit(1)

    if action == "up" and not port_source:
        # Publishing needs EVIDENCE about the port, not a default. Every source above
        # is evidence -- an explicit flag/env is the operator naming the target, and
        # the run marker only reports a port a Kiro Crew gateway is actually listening
        # on. `resolve_client_port` is not: it falls back to the configured
        # `dashboard.url` (or the built-in default) whether or not anything answers
        # there. `tailscale serve` does not care what is behind the port -- so if the
        # gateway is down, or moved after its configured port was taken, publishing
        # that number puts WHATEVER now holds it on the tailnet, for every device on
        # it. A private service exposed tailnet-wide is not a recoverable mistake, so
        # this refuses rather than guesses. `status` and `down` still accept the
        # fallback: one only reports, and the other checks mount ownership before
        # removing anything.
        print(
            f"❌ Cannot tell which port the dashboard is on, so refusing to publish "
            f"{port} — nothing is verified to be listening there, and `tailscale "
            f"serve` would expose whatever is. Start the gateway that serves the "
            f"dashboard (`kirocrew gateway`, or `kirocrew service install` to keep "
            f"it running) and re-run, or name the port yourself with "
            f"`kirocrew tailnet up --port <port>`.",
            file=sys.stderr,
        )
        sys.exit(1)

    if action == "status":
        if tailnet.policy_off():
            # The enterprise policy does not turn tailnet on; no daemon is read.
            print("👻 Tailnet dashboard access")
            print(f"   Policy:     {tailnet.POLICY_OFF_DETAIL}")
            print(
                f"   Trust:      {'enabled' if enabled else 'disabled'} "
                f"(dashboard.tailscale.enabled)"
            )
            return
        pinned = tailnet.is_governance_pinned_off()
        # A LIVE read is correct here and would be wrong in the dashboard's status
        # endpoint. This command reports what the machine can do next; the
        # endpoint reports what the running server already trusts, which is the
        # startup value. Conflating them is how "resolvable" gets rendered as
        # "in the allowlist".
        name = tailnet.self_dns_name()
        state = tailnet_serve.serve_state(port, https_port=https_port)
        print("👻 Tailnet dashboard access")
        if pinned:
            print(
                "   Policy:     PINNED OFF by your administrator " "(capabilities.tailnet_origin)"
            )
        print(
            f"   Trust:      {'enabled' if enabled else 'disabled'} "
            f"(dashboard.tailscale.enabled)"
        )
        print(f"   Name:       {name or '— (no tailnet name resolvable right now)'}")
        print(f"   Port:       {https_port} (dashboard.tailscale.https_port)")
        published = state.published
        label = {True: "yes", False: "no", None: "unknown"}[published]
        print(f"   Published:  {label} — {state.detail}")
        if name and published is True:
            print(f"   URL:        {tailnet.tailnet_https_origin(name, https_port)}")
        if name and enabled and published is not True:
            print("   Next:       kirocrew tailnet up")
        return

    if action not in ("up", "down"):
        print(f"❌ Unknown tailnet action: {action}", file=sys.stderr)
        sys.exit(1)

    if action == "down":
        result = tailnet_serve.unpublish(port, https_port=https_port)
        print(("✅ " if result.ok else "❌ ") + result.detail)
        if result.ok:
            # The trust setting is deliberately left ON. It contributes one origin
            # that nothing can reach while serve is off, so clearing it would be
            # an unrequested second change — and would force a gateway restart to
            # undo a withdrawal that took effect immediately.
            print(
                "   dashboard.tailscale.enabled is unchanged; the trusted origin "
                "is unreachable while serve is off."
            )
        sys.exit(0 if result.ok else 1)

    if not enabled:
        # Checked BEFORE publishing, and never written. Three reasons this is a
        # check rather than a config write:
        #
        # 1. A read-modify-write of the shared config cannot be made atomic from a
        #    second process. Every construction tried here -- a caller-side
        #    fingerprint, a lock plus compare-and-swap inside the shared writer, a
        #    lock plus digest local to this command -- leaves some window where a
        #    dashboard save landing mid-flight is replaced by our older snapshot, or
        #    (when the lock went into the shared writer) blocks the gateway's event
        #    loop. Closing it needs one primitive that ALL ~29 writers take, which is
        #    its own change, not this feature.
        # 2. Failing here beats the alternative ordering. Writing after publishing
        #    leaves a published-but-untrusted dashboard whenever the write fails --
        #    reachable on the tailnet and answering 403, which is the confusing state
        #    this command exists to eliminate.
        # 3. The cost is paid once per machine, not per invocation. After the operator
        #    enables the setting, `kirocrew tailnet up` is a single command forever;
        #    the one-time step is the same `config set` they would run anyway.
        #
        # `cfg` is the EFFECTIVE value, so an overlay in config.local.json that
        # disables this is caught here too -- printing "published" while the gateway
        # will still refuse the origin is the exact false promise to avoid.
        print(
            "❌ dashboard.tailscale.enabled is false, so the gateway would refuse "
            "your tailnet origin even once published — refusing to publish a "
            "dashboard that would answer 403.\n"
            "   Enable it once, then re-run this command:\n"
            "     kirocrew config set dashboard.tailscale.enabled true\n"
            "   (If config.local.json disables it, set it there instead: "
            "`kirocrew config set --local dashboard.tailscale.enabled true`.)",
            file=sys.stderr,
        )
        sys.exit(1)

    result = tailnet_serve.publish(port, https_port=https_port, audit_tool="tailnet_cli_up")
    if not result.ok:
        print(f"❌ {result.detail}", file=sys.stderr)
        sys.exit(1)
    print(f"✅ {result.detail}")

    name = tailnet.self_dns_name()
    if name:
        print(f"👻 URL:        {tailnet.tailnet_https_origin(name, https_port)}")
    else:
        print(
            "⚠️  No tailnet name is resolvable right now, so the gateway will not "
            "trust anything on restart. Check `tailscale status`."
        )
    # Said unconditionally, including when the switch was already on: the origin
    # is resolved once at startup, so a gateway that booted before this command
    # has an allowlist that does not contain the name yet.
    print("👻 Restart the gateway for the tailnet origin to be trusted.")
