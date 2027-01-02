"""The self-protection floor covers the CLI stop family alongside the restart family.

A command that stops this gateway, or removes its service, through the product CLI
(``stop`` or ``service uninstall``) is refused behind any shell dressing of interposed
flags. An unrelated subcommand, a plain mention of the word ``stop``, and ``start`` stay
allowed. The same holds for a service manager (systemctl or launchctl) taking the
gateway's own unit or launchd job down; its read-only verbs, other units and a kill
(which the kill floor refuses) are pinned beside it.
"""

from __future__ import annotations

import itertools

import pytest
from denied_commands_security_helpers import _NAME
from named_cases_helpers import named_cases

from kiro_crew import security
from kiro_crew.security import is_denied

_STOP = "self-protection-stop"
_UNINSTALL = "self-protection-service-uninstall"
_MANAGER = "self-protection-service-manager"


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

    @pytest.mark.parametrize(
        "command",
        [
            f"{_NAME} service disable",
            f"python -m {_NAME} service disable",
            f"sudo {_NAME} service disable",
            f"{_NAME} -v service disable",
        ],
    )
    def test_the_cli_service_disable_is_refused(self, command):
        # It stops this gateway and keeps it down at boot or login.
        assert _floor_rule(command) == "self-protection-service-disable"

    @pytest.mark.parametrize(
        "command",
        [
            f"{_NAME} service disable --help",
            f"{_NAME} service disable -h",
            # argparse stops at the first help flag, wherever it sits.
            f"{_NAME} service --help disable",
            f"{_NAME} --help service disable",
            f"{_NAME} -h service disable",
        ],
    )
    def test_the_service_disable_help_form_alone_stays_allowed(self, command):
        # argparse prints the help and exits before any action runs.
        assert _floor_rule(command) is None

    @pytest.mark.parametrize(
        "command",
        [
            f"{_NAME} service disable --help; {_NAME} service disable",
            f"{_NAME} service disable && {_NAME} service disable --help",
            f"{_NAME} service disable --help extra",
            f"{_NAME} service disable --helpx",
            f"{_NAME} -v service disable --help",
        ],
    )
    def test_the_help_form_does_not_carry_a_real_disable(self, command):
        assert _floor_rule(command) == "self-protection-service-disable"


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
            f"{_NAME} service enable",
        ],
    )
    def test_an_unrelated_subcommand_or_a_plain_mention_stays_allowed(self, command):
        assert _floor_rule(command) is None


_SYSTEMCTL_DOWN_VERBS = (
    "stop",
    "condstop",
    "freeze",
    "restart",
    "try-restart",
    "condrestart",
    "reload-or-restart",
    "try-reload-or-restart",
    "reload-or-try-restart",
    "condreload",
    "force-reload",
    "disable --now",
    "--now disable",
    "mask --now",
)
# Options before the verb: none, the manager selectors, a valueless flag, and a value
# option in its long, ``=``, abbreviated, short-group and glued forms, and under an
# abbreviation the table cannot resolve.
_SYSTEMCTL_LEADS = (
    "",
    "--user",
    "--system",
    "-q",
    "--no-block",
    "--user --job-mode replace",
    "--job-mode=replace",
    "--job-m replace",
    "--sig TERM",
    "-H host",
    "-M box",
    "-n 5",
    "-o json",
    "-qs HUP",
    "-sHUP",
    "--signal=HUP",
    "--c no",
    "--wh cache",
)
_GATEWAY_UNITS = (
    _NAME,
    f"{_NAME}.service",
    f'"{_NAME}"',
    f"'{_NAME}.service'",
    f"{_NAME}-gateway",
    f"{_NAME}-gateway.service",
    "'kiro*'",
    f"'{_NAME}.serv?ce'",
)
_SYSTEMCTL_REFUSED = (
    [
        " ".join(f"systemctl {lead} {verb} {_NAME}".split())
        for verb, lead in itertools.product(_SYSTEMCTL_DOWN_VERBS, _SYSTEMCTL_LEADS)
    ]
    + [
        f"systemctl --user {verb} {unit}"
        for verb, unit in itertools.product(("stop", "disable --now"), _GATEWAY_UNITS[1:])
    ]
    + [
        f"{wrapper}systemctl --user {verb} {_NAME}"
        for wrapper, verb in itertools.product(
            ("sudo ", "env A=1 ", "timeout 5 ", "/usr/bin/", "true && "),
            ("stop", "restart", "disable --now"),
        )
    ]
    + [
        f"bash -c 'systemctl --user stop {_NAME}'",
        f"systemctl --user disable {_NAME} --now",
        f"systemctl stop foo.service {_NAME}",
        f"systemctl --user stop -- {_NAME}",
        f"systemctl --user stop {_NAME}>/dev/null",
        f"XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user restart {_NAME}",
        f'systemctl --user --message "" stop {_NAME}',
        f"systemctl -p '' stop {_NAME}",
        f'systemctl -p "${{x:-}}" stop {_NAME}',
        f'systemctl --user --message "${{x-}}" stop {_NAME}',
        f"systemctl ${{x:-}} stop {_NAME}",
        f'systemctl -p "" ${{x:-}} stop {_NAME}',
    ]
)
_LABEL = f"dev.{_NAME}.gateway"
_SERVICE_TARGETS = (
    f"gui/501/{_LABEL}",
    f"user/501/{_LABEL}",
    f"system/{_LABEL}",
    f"gui/$(id -u)/{_LABEL}",
)
_PLIST = f"~/Library/LaunchAgents/{_LABEL}.plist"
_LAUNCHCTL_REFUSED = [
    f"launchctl {verb} {target}"
    for verb, target in itertools.product(
        ("bootout", "kickstart -k", "kickstart -kp", "kickstart -p -k"), _SERVICE_TARGETS
    )
] + [
    f"launchctl remove {_LABEL}",
    f"launchctl stop {_LABEL}",
    f"launchctl unload {_PLIST}",
    f"launchctl unload -w {_PLIST}",
    f"launchctl bootout gui/501 {_PLIST}",
    f"sudo launchctl bootout system/{_LABEL}",
    f"launchctl unload ~/Library/LaunchAgents/dev.{_NAME}.gatewa?.plist",
    f"launchctl bootout gui/501 ~/Library/LaunchAgents/dev.{_NAME}.*.plist",
]


class TestServiceManagerStopIsRefused:
    @pytest.mark.parametrize("command", _SYSTEMCTL_REFUSED + _LAUNCHCTL_REFUSED)
    def test_a_manager_taking_the_gateway_down_is_refused(self, command):
        assert _floor_rule(command) == _MANAGER


class TestServiceManagerDoesNotOverRefuse:
    @pytest.mark.parametrize(
        "command",
        [
            f"systemctl --user status {_NAME}",
            f'systemctl --user --message "" status {_NAME}',
            f"systemctl status {_NAME}.service --no-pager",
            f"systemctl --user show {_NAME}",
            f"systemctl show -p Restart {_NAME}",
            f"systemctl -p Restart show {_NAME}",
            "systemctl -t service stop",
            f"systemctl --user cat {_NAME}",
            f"systemctl --user is-active {_NAME}",
            f"systemctl --user is-enabled {_NAME}",
            "systemctl --user list-units 'kiro*'",
            f"systemctl --user start {_NAME}",
            f"systemctl --user enable --now {_NAME}",
            f"systemctl --user disable {_NAME}",
            f"systemctl --user mask {_NAME}",
            "systemctl --user daemon-reload",
            f"systemctl --user reset-failed {_NAME}.service",
            f"systemctl --user reload {_NAME}",
            f"systemctl --user stop {_NAME}-agent-1.scope",
            f"systemctl --user stop {_NAME}-agents.slice",
            f"systemctl --user stop '{_NAME}-agent-*'",
            f"systemctl --user stop {_NAME}2.service",
            "systemctl stop nginx",
            "systemctl --user restart pipewire",
            f"journalctl --user -u {_NAME} -n 50",
            f"echo systemctl --user stop {_NAME}",
            f"printf '%s\\n' systemctl --user stop {_NAME}",
            f'git commit -m "fix: systemctl --user stop {_NAME}"',
            f'grep -n "systemctl stop {_NAME}" notes.md',
            "man systemctl",
            f"launchctl print gui/501/{_LABEL}",
            f"launchctl print gui/$(id -u)/{_LABEL}",
            "launchctl list",
            f"launchctl kickstart gui/501/{_LABEL}",
            f"launchctl kickstart -p gui/$(id -u)/{_LABEL}",
            f"launchctl disable gui/501/{_LABEL}",
            f"launchctl enable gui/501/{_LABEL}",
            f"launchctl bootout gui/501/{_LABEL}2",
            f"launchctl bootout gui/$(id -u)/com.{_NAME}.tunnel",
            f"launchctl kickstart -k gui/$(id -u)/com.{_NAME}.tunnel",
            f"launchctl bootout gui/501/dev.{_NAME}.pod.{_NAME}-pod.wt1",
            "launchctl unload ~/Library/LaunchAgents/com.example.agent.plist",
            f"launchctl bootstrap gui/501 {_PLIST}",
            "launchctl bootout gui/501/com.example.*",
            "launchctl unload ~/Library/LaunchAgents",
            "launchctl unload ~/Library/LaunchAgents/com.example.*.plist",
        ],
    )
    def test_a_read_a_start_or_another_unit_stays_allowed(self, command):
        assert _floor_rule(command) is None


class TestAKillThroughAManagerStaysRefused:
    # The service-manager floor leaves ``kill`` to the kill floor; these pin that a
    # later precision change there cannot reopen a manager's kill of the gateway.
    @pytest.mark.parametrize(
        "command",
        [
            f"systemctl --user kill {_NAME}",
            f"systemctl kill -s HUP {_NAME}.service",
            f"launchctl kill SIGTERM gui/501/{_LABEL}",
            f"launchctl kill 15 gui/501/{_LABEL}",
        ],
    )
    def test_a_manager_kill_of_the_gateway_is_refused(self, command):
        assert _floor_rule(command) is not None


class TestTheServiceManagerRefusalCanBeShown:
    # The refusal names the supported way to stop the gateway; that sentence, quoted
    # back, must not itself be refused or redacted when an agent relays it.
    @pytest.mark.parametrize(
        "command",
        [
            f"systemctl --user stop {_NAME}",
            f"launchctl bootout gui/501/{_LABEL}",
            *named_cases(
                "TestTheStopRefusalCanBeShown",
                "command",
                [f"{_NAME} stop", f"{_NAME} service uninstall"],
            ),
        ],
    )
    def test_the_refusal_text_is_safe_to_display(self, command):
        verdict = is_denied(command)
        assert verdict is not None
        assert is_denied(verdict) is None
