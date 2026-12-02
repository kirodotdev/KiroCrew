"""Ownership a test cannot create with ``chown``, shown to the provider path policy.

The policy (``github_runner.check_provider_path_component``) asks each
component's owner through ``Path.stat``. A suite that does not run as root
cannot give a file to another account, so these report one instead, for one
tree and nothing else: the real policy then decides on what it reads.
"""

from __future__ import annotations

import os
from pathlib import Path

from kiro_crew import github_runner

#: The uid AWS's macOS plugin package carries in its payload.
PACKAGER_UID = 1501

#: The gateway's uid when the suite runs as root, whose own uid the policy
#: refuses as a root gateway.
_STAND_IN_GATEWAY_UID = 1000


def owned_by_another_account(monkeypatch, tree: Path, uid: int = PACKAGER_UID) -> int:
    """Report *tree* and everything below it as owned by another account; return its uid.

    The gateway's uid is the account that owns *tree*'s parent, so the folders
    above the tree are the gateway's own (or root's) and pass. The uid returned is
    *uid*, moved off root's and the gateway's when it would be one of them (the
    first account on a Mac is 501, and a suite can run as any uid), so the tree
    is another account's on every host. A link into the tree from outside keeps
    its own owner; what it points at is in the tree.

    The relaxed policy is pinned too. It is the one that asks who owns a
    component, and a host that sets ``KIROCREW_PROVIDER_BIN_STRICT`` would
    otherwise answer every such test with the strict policy's refusal.
    """
    monkeypatch.setattr(github_runner, "strict_provider_bins", lambda: False)
    root = os.path.realpath(tree)
    real_stat = Path.stat
    gateway_uid = os.stat(os.path.dirname(root)).st_uid or _STAND_IN_GATEWAY_UID
    while uid in (0, gateway_uid):
        uid += 1000

    def _stat(self: Path, *, follow_symlinks: bool = True) -> os.stat_result:
        result = real_stat(self, follow_symlinks=follow_symlinks)
        where = os.path.abspath(self)
        if follow_symlinks:
            where = os.path.realpath(where)
        else:
            where = os.path.join(os.path.realpath(os.path.dirname(where)), os.path.basename(where))
        if os.path.commonpath([root, where]) != root:
            return result
        fields = list(result)
        fields[4] = uid  # st_uid
        return os.stat_result(fields)

    monkeypatch.setattr(Path, "stat", _stat)
    monkeypatch.setattr(os, "geteuid", lambda: gateway_uid)
    return uid
