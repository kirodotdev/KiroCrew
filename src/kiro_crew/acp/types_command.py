"""The command line a shell tool's params stand for, as the security gate reads it.

``kiro_crew.acp.types`` stays the import path for both names.
"""

from __future__ import annotations

import re as _re


def _normalize_to_kebab(name: str) -> str:
    """Convert PascalCase/camelCase to kebab-case for consistent deny matching.

    ``DeleteStack`` → ``delete-stack``, ``send-command`` → ``send-command``
    (already kebab, unchanged). This ensures the security deny globs (which are
    authored in kebab-case, e.g. ``*delete-stack*``) match regardless of whether
    kiro-cli or the LLM sends the AWS API PascalCase name or the CLI kebab name.

    The transform is injective within the space of valid AWS operation names
    (single-word PascalCase identifiers), so it cannot wrongly DENY a benign op
    by colliding with a destructive one: AWS operation names are globally unique
    per service, and the kebab form of each is equally unique.
    """
    # Insert hyphen before uppercase runs: "DeleteStack" → "Delete-Stack" → "delete-stack"
    s = _re.sub(r"([a-z0-9])([A-Z])", r"\1-\2", name)
    # Between two capitals when a lowercase letter follows: "HTTPSProxy" → "HTTPS-Proxy".
    # Zero-width on purpose: a pattern that consumes the run of capitals rescans it
    # from every offset when no lowercase letter follows, which is quadratic in a
    # name the agent supplies, and this runs on the event loop.
    s = _re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", "-", s)
    return s.lower()


def _command_from_tool_params(params: dict) -> str | None:
    """Recover the verifiable command string from a shell tool's params dict.

    Returns the raw command for the Bash-style ``{"command": ...}`` shape, a
    synthesized ``aws <service> <operation> …`` line for the structured
    kiro-cli ``use_aws`` shape, or None when neither shape is present (the
    caller then falls back to deny-by-default).

    The ``use_aws`` synthesis serializes ``parameters`` / ``positional_args``
    into the tail so the security gate scans the FULL payload — a shell
    command smuggled inside ``ssm send-command`` parameters (e.g.
    ``{"commands": ["cat ~/.aws/credentials"]}``) is visible to
    ``is_sensitive_bash_command`` / ``audit_bash_exfiltration``, and
    destructive operations (``delete-stack``) match the built-in deny globs.
    Both fields come from the structured tool call kiro-cli executes, not
    from any LLM-authored display text, so they are trustworthy inputs for
    the gate (unlike ``title``/``description``).

    Security hardening:
    - **Casing normalization**: ``operation_name`` is normalized from
      PascalCase/camelCase to kebab-case before synthesis, so the deny globs
      (authored in kebab) match regardless of the casing kiro-cli or the LLM
      sends. Without this, ``DeleteStack`` silently bypasses ``*delete-stack*``.
    - **Whitespace fail-closed**: ``service_name`` and ``operation_name``
      containing whitespace return None (deny-by-default) rather than
      synthesizing a multi-token string that could confuse downstream parsers.
    - **Best-effort caveat**: the serialized ``parameters`` tail uses
      ``json.dumps`` whose escaping (``\\"``, ``\\\\``) may render embedded
      payloads in a form the shell-text matchers were not authored for. This is
      acceptable for a single-user tool but is not a complete smuggling defense.
    """
    cmd = params.get("command")
    if isinstance(cmd, str) and cmd:
        return cmd
    service = params.get("service_name")
    operation = params.get("operation_name")
    if isinstance(service, str) and service and isinstance(operation, str) and operation:
        # Fail-closed: reject tokens containing whitespace — a multi-token
        # service_name or operation_name could confuse regex-based deny rules.
        if _re.search(r"\s", service) or _re.search(r"\s", operation):
            return None
        # Normalize operation_name to kebab-case so deny globs match regardless
        # of input casing (PascalCase API names like "DeleteStack" and CLI-style
        # "delete-stack" both produce "delete-stack"). service_name is left as-is
        # because AWS CLI services are already single lowercase tokens
        # ("cloudformation", "s3api", "dynamodb") and normalizing them would
        # incorrectly hyphenate ("cloud-formation") breaking deny regex matches.
        operation_norm = _normalize_to_kebab(operation)
        parts = ["aws", service, operation_norm]
        region = params.get("region")
        if isinstance(region, str) and region:
            parts.append(f"--region {region}")
        parameters = params.get("parameters")
        if isinstance(parameters, dict) and parameters:
            # The backend chooses this shape, so the encoder can be pushed past
            # its recursion ceiling, and ``RecursionError`` is a
            # ``RuntimeError``: unguarded it escapes into the hook gate and the
            # skill-read note, which read this property while the turn runs, and
            # kills the turn. The helper carries the unencodable-value arm
            # verbatim: a value whose repr still holds the real bytes stays
            # scannable. Imported here rather than at module scope because
            # ``_dispatch`` imports THIS module.
            from kiro_crew.acp._dispatch import UNSERIALISABLE_SIBLING_VALUE, _dumps_degraded

            rendered = _dumps_degraded(parameters, sort_keys=True)
            # A refusal leaves a placeholder where the payload was, and the
            # parameters tail is the only place a smuggled command
            # (``ssm send-command`` and its ``commands``) appears. Returning the
            # command without it would hand the security checks a string that
            # reads as complete, so fail closed instead: no command means the
            # caller's deny-by-default arm refuses the call.
            if rendered == UNSERIALISABLE_SIBLING_VALUE:
                return None
            parts.append(rendered)
        positional = params.get("positional_args")
        if isinstance(positional, list) and positional:
            parts.append(" ".join(str(p) for p in positional))
        return " ".join(parts)
    return None
