"""The gateway's write-only tier, for an app that hides it from a child (seam level 89).

The write-only tier is the list of ``$HOME``-relative rows the agent's file-edit gate
refuses to write and leaves readable (``security.is_sensitive_write_path``): the data
home's runtime config files, each harness's own permission files, kiro-cli's
permission-rule leaves while ``mcp.protect_kiro_permission_rules`` is on, and the rows
the installed apps' ``agentReadOnlyDirs`` and ``credentialMasks`` declarations add. An
app that runs code it does not trust in a sandboxed child (a repository's own tests)
hides the folders of those rows from the child with ``extra_hidden_dirs``, so the child
cannot rewrite what the gate refuses to an agent.

:func:`write_tier_home_paths` is ``security.write_protected_home_paths``, and
:func:`harness_permission_leaves` is the union of ``native_allow_stores.home_leaves``
and ``security.paths_lists._KIRO_PERMISSION_RULE_LEAVES``, each looked up at call time,
so a row the gateway adds reaches the app with the wheel. The second list names the rows
of the first that such a mask leaves out: their folders are whole harness config
directories (``~/.claude``, ``~/.kiro``), and hiding one would hide the child's reads of
it too. It is the same whether or not the rule-leaf fence is on.

Each call answers a tuple of ``str``, ``/``-separated. A row under the data home is
spelled at both default prefixes (``.kiro/crew`` and ``.kirocrew``) even when
``KIROCREW_HOME`` moves it, as the gate holds it; the gate re-anchors it at check time.
:func:`write_tier_home_paths` reads what the write gate reads for the same answer (the
owner's config for the fence switch, and each installed manifest and retained record
through the shared declaration cache), so it blocks: call it off the event loop. Neither
name writes or starts anything, and this module keeps no state.

Neither adds reach. Every row is a path the write gate already refuses, every row under
the data home is a file the app's backend can already read there, and the only SDK input
a path list can feed is ``extra_hidden_dirs``, which only hides more.
"""

from __future__ import annotations

from kiro_crew import security
from kiro_crew.agent_sdk import native_allow_stores
from kiro_crew.security import paths_lists

__all__ = ["harness_permission_leaves", "write_tier_home_paths"]


def write_tier_home_paths() -> tuple[str, ...]:
    """The gateway's write-only tier as ``$HOME``-relative rows.

    The rows of ``security.write_protected_home_paths``, in its order and with its
    repeats: core's own rows, kiro-cli's permission-rule leaves while their fence is on,
    then the rows the installed apps' declarations add. Blocks on the reads the write
    gate makes for the same answer.
    """
    return tuple(security.write_protected_home_paths())


def harness_permission_leaves() -> tuple[str, ...]:
    """The harness permission files on the write-only tier, as ``$HOME``-relative rows.

    Each harness's ``$HOME`` permission files (``native_allow_stores.home_leaves``), then
    kiro-cli's permission-rule leaves, each row once in that order, listed whether or not
    the rule-leaf fence is on. A mask built from :func:`write_tier_home_paths` leaves these
    out. It answers from those two static lists.
    """
    return tuple(
        dict.fromkeys(
            (*native_allow_stores.home_leaves(), *paths_lists._KIRO_PERMISSION_RULE_LEAVES)
        )
    )
