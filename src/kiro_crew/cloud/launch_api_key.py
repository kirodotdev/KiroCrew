"""A launch's sign-in step in ``api_key`` mode: the new host gets this computer's key.

``LaunchJob.signin_mode`` picks how the sign-in step runs: ``device_code`` (the device
flow the owner approves, the default) or ``api_key``. Skipping stays its own flag,
``LaunchJob.signin_skipped``. In ``api_key`` mode the launch worker reads the
``KIRO_API_KEY`` this computer saved in its data home's ``.env``, the engine hands it to
the host sealed (``cloud/api_key_handoff.py``), and no device code is started.

The key is read here, in the launch worker, and passed to the engine as one argument.
It is never put on the job, in a log line, in an exception text or in an answer.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

#: The device flow the owner approves on the card (the default).
SIGNIN_DEVICE_CODE = "device_code"
#: This computer's saved Kiro API key, handed to the host.
SIGNIN_API_KEY = "api_key"
#: Every mode a job may carry.
SIGNIN_MODES = (SIGNIN_DEVICE_CODE, SIGNIN_API_KEY)
#: How a launch that skips the sign-in reads (``sign_in`` in the host view).
SIGN_IN_SKIP = "skip"

#: Refused at launch: this computer has no usable saved key.
NO_SAVED_KEY = "no_saved_key"
NO_SAVED_KEY_TEXT = (
    "This computer has no Kiro API key saved. Save one in Settings > Kiro account, "
    "or launch with the device-code sign-in."
)
#: Refused at launch: the lane's engine cannot hand a key to its host.
UNSUPPORTED = "api_key_sign_in_unsupported"
UNSUPPORTED_TEXT = "This lane cannot sign its hosts in with a Kiro API key."

SIGNED_IN_DETAIL = "Signed in with this computer's Kiro API key."
#: The step's detail when a restart left the launch knowing its stack by name only.
BY_NAME_DETAIL = (
    "Kiro Crew restarted before it kept this host's stack id, so it does not send the "
    "Kiro API key to a stack found by name. Sign the host in from its card."
)
FAILED_DETAIL = "Could not hand over the Kiro API key. Sign the host in from its card."


def saved_key() -> str:
    """The ``KIRO_API_KEY`` in this computer's ``.env``, or ``""``. Blocking; never raises.

    Only the data home's ``.env``: the key the owner saved, not one the gateway's own
    launch happens to carry, nor a line a container launch wrote, this start or an
    earlier one (``config/launch_cred_keys.py``). A value the Settings form would refuse
    counts as none.
    """
    try:
        from kiro_crew.config import launch_cred_keys
        from kiro_crew.config.loader import CRED_KIRO_API_KEY, read_env_file_credential
        from kiro_crew.dashboard.handlers.kas_api_key import key_problem

        if launch_cred_keys.launch_set(CRED_KIRO_API_KEY):
            return ""
        key = read_env_file_credential(CRED_KIRO_API_KEY).strip()
        return "" if key_problem(key) else key
    except Exception:  # noqa: BLE001 - an unreadable key is no key
        logger.debug("could not read the saved Kiro API key", exc_info=True)
        return ""


def has_saved_key() -> bool:
    return bool(saved_key())


def sign_in_choice(value: object, skip_signin: bool) -> tuple[bool, str]:
    """``(skip, mode)``: ``sign_in="api_key"`` signs in with the key, ``None`` leaves
    *skip_signin* to choose between a skip and the device code.

    Raises :class:`ValueError` for anything but ``None`` or ``"api_key"``.
    """
    if value is None:
        return skip_signin, SIGNIN_DEVICE_CODE
    if value != SIGNIN_API_KEY:
        raise ValueError('sign_in must be "api_key"; skip_signin decides the rest')
    return False, SIGNIN_API_KEY


def _takes_keyword(method: Any, name: str) -> bool:
    import inspect

    try:
        return name in inspect.signature(method).parameters
    except (TypeError, ValueError):
        return False


def engine_takes_api_key(engine: Any) -> bool:
    """Whether *engine* can hand a key to its host (``sign_in_with_api_key``)."""
    return callable(getattr(engine, "sign_in_with_api_key", None))


class ApiKeySignin:
    """The sign-in handle of an ``api_key`` step: the hand-over runs in the constructor.

    It has no device code, so nothing waits, shows a prompt or needs stopping on a cancel.
    :meth:`record` writes the outcome on the step.
    """

    already_logged_in = False
    url = ""
    code = ""
    ports: list = []
    error = ""

    def __init__(self, engine: Any, job: Any, *, refuse: str = "") -> None:
        from kiro_crew.cloud import pod_key_seam

        self.signed_in = False
        self.pod_key_sent = False
        self.detail = refuse or FAILED_DETAIL
        if refuse:
            return
        key = saved_key()
        if not key:
            self.detail = NO_SAVED_KEY_TEXT
            return
        extra: dict[str, str] = {}
        pod_key = pod_key_seam.pod_key_to_send()
        if pod_key and _takes_keyword(engine.sign_in_with_api_key, "pod_key"):
            extra = {"pod_key": pod_key, "pod_mode": pod_key_seam.POD_MODE_API_KEY}
        try:
            result = engine.sign_in_with_api_key(
                instance_id=job.instance_id,
                profile=job.profile,
                region=job.region,
                api_key=key,
                **extra,
            )
        except Exception as exc:  # noqa: BLE001 - never the exception's text: see the module
            # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure - logs the job id and the error class only
            logger.info("Kiro API key hand-over for %s failed (%s)", job.id, type(exc).__name__)
            return
        saved = bool(getattr(result, "ok", False))
        # Saved but not used: the host's own sign-in still comes first, and that order
        # is the owner's to keep, so the step is not done.
        self.signed_in = saved and not getattr(result, "not_used", False)
        self.pod_key_sent = saved and bool(extra) and bool(getattr(result, "pod_key", False))
        detail = str(getattr(result, "detail", "") or "")
        self.detail = SIGNED_IN_DETAIL if self.signed_in else (detail or FAILED_DETAIL)

    def record(self, job: Any, step: Any) -> None:
        """Write the outcome on the job and its sign-in step."""
        from kiro_crew.cloud import launch_job as lj

        job.signin = None
        job.signin_detected = self.signed_in
        job.pod_key_sent = self.pod_key_sent
        step.state = lj.STEP_DONE if self.signed_in else lj.STEP_FAILED
        step.detail = self.detail

    def wait(self, cancel: Any) -> bool:
        return self.signed_in

    def close(self) -> None:
        return None

    def abort(self) -> bool:
        return True
