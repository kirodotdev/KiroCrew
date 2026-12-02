"""The self-protection floor covers the CLI stop family alongside the restart family.

A command that stops this gateway, or removes its service, through the product CLI
(``stop`` or ``service uninstall``) is refused behind any shell dressing of interposed
flags. An unrelated subcommand, a plain mention of the word ``stop``, and ``start`` stay
allowed.
"""

from __future__ import annotations

import pytest
from denied_commands_security_helpers import _NAME

from kiro_crew import security
from kiro_crew.security import is_denied

_STOP = "self-protection-stop"
_UNINSTALL = "self-protection-service-uninstall"


def _floor_rule(command: str) -> "str | None":
    """The floor rule id a refusal names on its first line, or None if allowed.

    The stop-family floors carry no catalog pattern, so the refusal's first line is
    the rule id itself (``DENY_REASON_PREFIX`` + id), the shape the restart floor's
    own suite reads.
    """
    verdict = is_denied(command)
    if verdict is None:
        return None
    head = verdict.splitlines()[0]
    prefix = security.DENY_REASON_PREFIX
    return head[len(prefix) :] if head.startswith(prefix) else head


class TestCliStopFamilyIsRefused:
    @pytest.mark.parametrize(
        "command",
        [
            f"{_NAME} stop",
            f"{_NAME} stop --port 8123",
            f"{_NAME} stop --expect-pid 42",
            f"python -m {_NAME} stop",
            f"/usr/local/bin/{_NAME} stop",
            f"env A=1 {_NAME} stop",
            f"sudo {_NAME} stop",
            f"bash -c '{_NAME} stop'",
            f"true; {_NAME} stop",
            f"{_NAME} -v stop",
        ],
    )
    def test_the_cli_stop_verb_is_refused(self, command):
        assert _floor_rule(command) == _STOP

    @pytest.mark.parametrize(
        "command",
        [
            f"{_NAME} service uninstall",
            f"python -m {_NAME} service uninstall",
            f"sudo {_NAME} service uninstall",
        ],
    )
    def test_the_cli_service_uninstall_is_refused(self, command):
        assert _floor_rule(command) == _UNINSTALL


class TestStopFamilyDoesNotOverRefuse:
    @pytest.mark.parametrize(
        "command",
        [
            f"grep stop {_NAME}.log",
            f"{_NAME} pod down mypod",
            "docker stop c1",
            "kill 4321",
            f"{_NAME} cron pause job1",
            f"{_NAME} start",
            f"{_NAME} service install",
        ],
    )
    def test_an_unrelated_subcommand_or_a_plain_mention_stays_allowed(self, command):
        assert _floor_rule(command) is None


class TestTheStopRefusalCanBeShown:
    # The refusal names the supported way to stop the gateway; that sentence, quoted
    # back, must not itself be refused or redacted when an agent relays it.
    @pytest.mark.parametrize("command", [f"{_NAME} stop", f"{_NAME} service uninstall"])
    def test_the_refusal_text_is_safe_to_display(self, command):
        verdict = is_denied(command)
        assert verdict is not None
        assert is_denied(verdict) is None
