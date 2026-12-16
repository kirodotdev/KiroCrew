"""The Kiro Crew values the app repository keeps copies of, bound to Kiro Crew's own.

Dev Fleet's repository copies each of these from Kiro Crew into its own ``_vendored``
module, so a release that moves one cannot break the app. The bundled copy ships in the
same wheel as their owners, so it binds each name to its owner instead and keeps the
app's spelling: every module stays the app's line for line, and nothing here repeats
Kiro Crew code.
"""

from __future__ import annotations

from kiro_crew.agent_scratch import scratch_root
from kiro_crew.apps.host_exec_grants import GRANTS_LEAF
from kiro_crew.apps.pods_sdk import HOLD_BUDGET_SECS as POD_HOLD_BUDGET_SECS
from kiro_crew.apps.version import parse_version
from kiro_crew.config.paths import config_dir as _data_home  # noqa: F401 - _host reads it
from kiro_crew.platform_compat import IS_WINDOWS, env_key_allowed
from kiro_crew.pod.config import SYSTEMCTL_STOP_WAIT_SECS
from kiro_crew.pod.config import PodConfig as PodEnvFiles
from kiro_crew.pod.env_overrides import ALLOWED_KEYS as ENV_OVERRIDE_KEYS
from kiro_crew.pod.env_overrides import KIRO_BIN_KEY
from kiro_crew.pod.env_overrides import MAX_VALUE_LEN as ENV_OVERRIDE_MAX_LEN
from kiro_crew.pod.env_overrides import EnvOverrideError
from kiro_crew.pod.env_overrides import parse_assignments as parse_env_overrides
from kiro_crew.pod.runtime import _NAME_RE as POD_NAME_RE

__all__ = [
    "ENV_OVERRIDE_KEYS",
    "ENV_OVERRIDE_MAX_LEN",
    "GRANTS_LEAF",
    "IS_WINDOWS",
    "KIRO_BIN_KEY",
    "POD_HOLD_BUDGET_SECS",
    "POD_NAME_RE",
    "SYSTEMCTL_STOP_WAIT_SECS",
    "EnvOverrideError",
    "PodEnvFiles",
    "env_key_allowed",
    "parse_env_overrides",
    "parse_version",
    "pod_env_files",
    "scratch_root",
]


def pod_env_files() -> PodEnvFiles:
    """The pod CLI's own config, whose ``env_file(name)`` holds a pod's pinned checkout."""
    return PodEnvFiles.load()
