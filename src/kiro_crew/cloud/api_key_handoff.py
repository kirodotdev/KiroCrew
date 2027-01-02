"""Hand this computer's Kiro API key to a new host, sealed, over ``ssm send-command``.

The launcher's only channel into a fresh host before it is registered is
``ssm send-command`` (:func:`kiro_crew.cloud.ssm.run_command`). AWS keeps what that call
carries, its parameters and its output, in the account's command history, so the key is
never written there. An ``ssm start-session`` is no better: an account can turn on
session logging at any time, and AWS then stores what the session's terminal reads and
prints. Instead (``cloud/api_key_seal.py``):

1. ``kirocrew kas login --api-key-receive`` on the host prints a public key it just made;
2. the key is sealed to it here, in memory;
3. ``kirocrew kas login --api-key-sealed`` on the host reads the sealed key on its
   standard input, deletes its private key, opens the key and saves it the way the
   Settings form does.

AWS holds a public key, a payload it cannot open, and two fixed lines. Both commands are
fixed text plus the base64url payload, so no caller value reaches the remote shell
unquoted.

Never raises for a host that refused or could not be reached: :func:`hand_over` returns
a :class:`Handoff` whose ``detail`` is a fixed sentence, or the host's own refusal with
the key taken out of it.
"""

from __future__ import annotations

import logging
import shlex
from typing import NamedTuple

from kiro_crew.cloud import api_key_seal, aws, ssm
from kiro_crew.cloud.login_vault import KIROCREW_BIN_RESOLVE

logger = logging.getLogger(__name__)

#: Printed by the host once the key is saved (``cli_kas_api_key.SAVED_SENTINEL``); a
#: copy here so the gateway reads it without importing the host's CLI.
SAVED_SENTINEL = "__KIROCREW_API_KEY_SAVED__"
#: Printed by the host instead of :data:`SAVED_SENTINEL` when the key is saved but its
#: engine signs in another way (``cli_kas_api_key.SAVED_NOT_USED_SENTINEL``).
SAVED_NOT_USED_SENTINEL = "__KIROCREW_API_KEY_SAVED_NOT_USED__"
#: Printed by the host once a pod key that came along is saved too
#: (``cli_kas_api_key.POD_KEY_SAVED_SENTINEL``).
POD_KEY_SAVED_SENTINEL = "__KIROCREW_POD_KEY_SAVED__"
#: How long each of the two commands may take on the host.
_COMMAND_WAIT_SECS = 90
#: argparse's exit status for a flag the host's ``kirocrew`` does not know.
_UNKNOWN_FLAG_EXIT = 2
#: The most of the host's own refusal quoted on the step.
_MAX_REFUSAL_CHARS = 240

TOO_OLD = (
    "The Kiro Crew on this host is too old to take a saved Kiro API key. "
    "Sign it in from its card."
)
NO_RECEIVE = "The host did not start the key hand-over. Sign it in from its card."
REFUSED = "The host did not save the Kiro API key"
UNREACHABLE = "Could not reach the host over SSM to hand over the Kiro API key."
NOT_USED = (
    "The host saved the Kiro API key, but it still signs in another way, so it does not "
    "use this computer's key. Check its sign-in from its card."
)


class Handoff(NamedTuple):
    """The hand-over's outcome; ``detail`` is safe to show and holds no key."""

    ok: bool
    detail: str = ""
    #: The host saved the pods' key that went along and set ``pods.sign_in: api_key``;
    #: not that a pod is signed in (one built from older code can still boot signed out).
    pod_key: bool = False
    #: The host saved the key but its engine signs in another way, so it is not in use.
    not_used: bool = False


def receive_command() -> str:
    return f'{KIROCREW_BIN_RESOLVE}; "$KIROCREW" kas login --api-key-receive'


def sealed_command(payload: str) -> str:
    return (
        f"{KIROCREW_BIN_RESOLVE}; printf '%s\\n' {shlex.quote(payload)} "
        '| "$KIROCREW" kas login --api-key-sealed'
    )


def _refusal(text: str, *secrets: str) -> str:
    """The host's last stderr line, with the keys removed and the length bounded."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    tail = lines[-1] if lines else ""
    for secret in secrets:
        if secret:
            tail = tail.replace(secret, "<redacted>")
    return tail[:_MAX_REFUSAL_CHARS]


def hand_over(
    instance_id: str,
    profile: str,
    region: str,
    api_key: str,
    pod_key: str = "",
    pod_mode: str = "",
) -> Handoff:
    """Save *api_key* on the host *instance_id* as its ``KIRO_API_KEY``. Blocking.

    With *pod_key*, the same sealed payload carries it and *pod_mode*, and the host
    saves them as its pod sign-in (``cloud/pod_key_seam.py``). ``Handoff.pod_key``
    says whether it did; a host that could not save it still saves the engine key.

    Raises :class:`~kiro_crew.cloud.aws.CloudActionDenied` from an agent session: moving
    a credential into a machine is a person's action, as creating the stack is.
    """
    aws.assert_human_action("ssm:SendCommand (Kiro API key)")
    try:
        got = ssm.run_command(
            instance_id, receive_command(), profile, region, total_wait=_COMMAND_WAIT_SECS
        )
    except Exception as exc:  # noqa: BLE001 - any transport failure means the same thing
        logger.info("key hand-over: the receive step failed (%s)", type(exc).__name__)
        return Handoff(False, UNREACHABLE)
    public = api_key_seal.parse_receive_line(got.stdout)
    if not public:
        if got.exit_code == _UNKNOWN_FLAG_EXIT:
            return Handoff(False, TOO_OLD)
        return Handoff(False, NO_RECEIVE)
    payload = api_key_seal.seal(api_key_seal.bundle(api_key, pod_key, pod_mode), public)
    try:
        done = ssm.run_command(
            instance_id, sealed_command(payload), profile, region, total_wait=_COMMAND_WAIT_SECS
        )
    except Exception as exc:  # noqa: BLE001
        logger.info("key hand-over: the sealed step failed (%s)", type(exc).__name__)
        return Handoff(False, UNREACHABLE)
    out = done.stdout or ""
    pod_saved = bool(pod_key) and POD_KEY_SAVED_SENTINEL in out
    if done.ok and SAVED_NOT_USED_SENTINEL in out:
        return Handoff(True, NOT_USED, pod_saved, not_used=True)
    if done.ok and SAVED_SENTINEL in out:
        return Handoff(True, "", pod_saved)
    why = _refusal(done.stderr, api_key, pod_key)
    return Handoff(False, f"{REFUSED}: {why}" if why else f"{REFUSED}.")
