"""Per-test reset of the host pod job's runner choice and the tools it found.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import os
import sys

from conftest_guards import per_test_guard

#: ``cloud.host_pod_job_env.LOGIN_PATH_ENV``, spelled here so the floor imports nothing.
_LOGIN_PATH_ENV = "KCHP_LOGIN_PATH"
#: ``cloud.owner_login_path.LOGIN_PATH_ENV``: the gateway's read of the owner's login PATH.
_OWNER_LOGIN_PATH_ENV = "KIROCREW_OWNER_LOGIN_PATH"


@per_test_guard
def _forget_host_pod_runner_choice():
    """Start each test with no runner chosen and no login ``PATH`` read by the host pod job.

    ``cloud.host_pod_job.backend`` keeps, per process, whether lingering was on when it
    first looked (``_DECIDED``), and ``cloud.host_pod_job_env`` keeps the login ``PATH`` and
    the Node.js it found (``_READ``). A test that fakes either would leave its answer for
    the next test to read. A test, and every job it starts, also reads an empty login
    ``PATH`` unless it sets one, so no test runs this machine's own login shell. The same
    holds for the gateway's read of the owner's login ``PATH``
    (``cloud.owner_login_path``: its ``_READ`` and ``KIROCREW_OWNER_LOGIN_PATH``).
    """

    def clear():
        module = sys.modules.get("kiro_crew.cloud.host_pod_job")
        if module is not None:
            module._DECIDED.clear()
        found = sys.modules.get("kiro_crew.cloud.host_pod_job_env")
        if found is not None:
            found._READ.clear()
        owner = sys.modules.get("kiro_crew.cloud.owner_login_path")
        if owner is not None:
            owner._READ.clear()

    clear()
    preset = {name: name in os.environ for name in (_LOGIN_PATH_ENV, _OWNER_LOGIN_PATH_ENV)}
    for name, there in preset.items():
        if not there:
            os.environ[name] = ""  # flake-ok: set and removed by this per-test guard
    try:
        yield
    finally:
        clear()
        for name, there in preset.items():
            if not there:
                os.environ.pop(name, None)  # flake-ok: the guard's own key, put back
