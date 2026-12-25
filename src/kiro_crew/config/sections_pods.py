"""The ``pods`` section: how a pod that ``kirocrew pod up`` starts signs in.

``pods.sign_in`` is the saved choice. ``host`` (the default) keeps what a pod has
always done. ``api_key`` signs each new pod in with the Kiro API key saved for pods
(``POD_KIRO_API_KEY`` in the data home's ``.env``, see :mod:`kiro_crew.pod.sign_in`).
``host_login`` lets each new pod borrow this computer's Kiro Crew sign-in
(:mod:`kiro_crew.pod_host_sign_in`). ``pods.host_login_allowed`` records that the
machine owner chose ``host_login`` themselves: only then may an app choose it, and only
then does the lend answer without the ``pod_host_sign_in`` Feature Preview. The key
itself is never a config value. The pod's boot reads this field from the
host's config file; no running gateway reads it, so it needs no restart mark.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from kiro_crew.config.fields import _meta

#: A pod signs in as it always has: the host's sign-in when the
#: ``pod_host_sign_in`` preview lends it, else its own.
POD_SIGN_IN_HOST = "host"
#: A pod signs in with the Kiro API key saved for pods.
POD_SIGN_IN_API_KEY = "api_key"
#: A pod borrows this computer's Kiro Crew sign-in (access tokens only).
POD_SIGN_IN_HOST_LOGIN = "host_login"
#: The values ``pods.sign_in`` accepts.
POD_SIGN_IN_MODES = (POD_SIGN_IN_HOST, POD_SIGN_IN_API_KEY, POD_SIGN_IN_HOST_LOGIN)


def coerce_pod_sign_in(value: object) -> str:
    """The ``pods.sign_in`` mode *value* names; anything else reads as ``host``."""
    if isinstance(value, str) and value.strip() in POD_SIGN_IN_MODES:
        return value.strip()
    return POD_SIGN_IN_HOST


@dataclass
class PodsConfig:
    """``pods``: settings for the pods ``kirocrew pod up`` starts on this computer."""

    sign_in: str = field(
        default=POD_SIGN_IN_HOST,
        metadata=_meta(
            "Pod sign-in",
            "How a pod started with 'kirocrew pod up' signs in to Kiro. 'host' (the "
            "default) changes nothing: the pod signs in as before. 'api_key' starts "
            "each new pod signed in with the Kiro API key saved for pods, with no "
            "per-pod setup. The key is saved by the machine owner through "
            "POST /api/pods/sign-in and is never stored here. 'host_login' lets each "
            "new pod borrow this computer's Kiro Crew sign-in (access tokens only); the "
            "machine owner turns it on first. 'kirocrew pod up --sign-in' overrides "
            "this for one pod. Read when a pod boots.",
            enum=list(POD_SIGN_IN_MODES),
        ),
    )
    host_login_allowed: bool = field(
        default=False,
        metadata=_meta(
            "Pods may borrow this computer's sign-in",
            "True once the machine owner chose 'host_login' for pods from their own "
            "dashboard request. While true, a pod whose sign-in is 'host_login' borrows "
            "this computer's Kiro Crew sign-in without the pod_host_sign_in Feature "
            "Preview, and an app may choose 'host_login'. POST /api/pods/sign-in with "
            "host_login_allowed false, from the owner, turns it off. Off in an LTS build.",
        ),
    )

    @classmethod
    def from_raw(cls, section: object) -> "PodsConfig":
        """Build from a raw ``pods`` dict; a non-dict builds the defaults."""
        if not isinstance(section, dict):
            return cls()
        return cls(
            sign_in=coerce_pod_sign_in(section.get("sign_in")),
            # Only a real true turns the lend on.
            host_login_allowed=section.get("host_login_allowed") is True,
        )
