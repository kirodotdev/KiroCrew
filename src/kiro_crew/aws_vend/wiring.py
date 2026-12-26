"""Wiring one agent spawn for AWS hand-outs, at the launch tail.

Every local spawn on a host that is served (``resolve.host_is_served``) gets a
hand-out bearer in its environment and one small AWS config file in its own
scratch folder. Nothing else in the child's environment changes: no AWS variable
is set, so plain ``aws`` reads what it read before. The route is used only
through the prefix the access tool's reply gives, which names that config file.

Kiro Crew does not guess whether a chat can read the owner's AWS files: a guess
could be wrong, and a wrong "no" left a chat with no route at all.

The wiring hands out nothing by itself: the listener refuses every identity no
person confirmed. A spawn that is not wired has no bearer. Nothing here fails a
spawn.
"""

from __future__ import annotations

import logging
import os
import secrets
from typing import Any

from kiro_crew.aws_vend import BEARER_ENV, helper, resolve, state

logger = logging.getLogger(__name__)


def apply(host: Any, env: dict[str, str]) -> bool:
    """Wire *host*'s spawn; ``True`` when it was wired.

    Blocking (writes two small files); the launch tail runs it off the loop.
    Mutates *env* in place. A bearer an earlier spawn of *host* carried is
    forgotten first, wired again or not.
    """
    env.pop(BEARER_ENV, None)
    try:
        state.forget_host(host)
        if os.name != "posix":
            return False
        from kiro_crew.aws_vend import listener

        socket_path = listener.current_socket_path()
        scratch = getattr(host, "_scratch_dir", None)
        if not socket_path or scratch is None or not resolve.host_is_served():
            return False
        config_path = os.path.join(str(scratch), helper.CONFIG_DIR_NAME, helper.CONFIG_NAME)
        if not helper.write_config(config_path, helper.ensure_helper(), socket_path):
            return False
        bearer = secrets.token_hex(32)
        if not state.register_bearer(bearer, host, config_path):
            return False
    except Exception as exc:  # noqa: BLE001 -- a spawn never fails on this wiring
        logger.warning("aws hand-out: spawn not wired (%s)", type(exc).__name__)
        return False
    env[BEARER_ENV] = bearer
    return True
