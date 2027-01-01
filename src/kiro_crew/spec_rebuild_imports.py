"""What an agent-spec rebuild imports lazily, loaded by importing this module.

The gateway start imports it on the event loop before it hands the rebuild to a worker
thread (``slack.gateway_runtime.spec_boot``). An import holds its module while it waits
for the ones that module needs, so two threads that enter the same packages at once can
each hold what the other waits for, and one of the imports then fails. The rebuild runs
beside imports the loop makes, so its thread never waits for a second module:

* The modules below are loaded first. Every start loads them, with or without this
  file, except the three small ones of ``apps.backend_sdk``, which name the variables of
  an app's own MCP server.
* A rebuild that loads whole packages does not run beside the loop: the first start of
  an install, which creates the first crewmate, and a home :func:`enters_packages` names.
* What may still be imported is one module of a loaded package whose own imports are all
  loaded, such as the OAuth client of a connected server (``connections.oauth_clients``).
  It holds one module and waits for none.

``test_gateway_spec_boot.py`` runs real rebuilds and fails on an import outside those
three. Add its module here, or the setting that causes it to :func:`enters_packages`.
Nothing else imports this module: a process that does not rebuild specs beside other
work needs none of it.
"""

import kiro_crew.apps.backend_sdk.audit  # noqa: F401
import kiro_crew.apps.crew_api_grant  # noqa: F401
import kiro_crew.apps.github_cli_commands  # noqa: F401
import kiro_crew.apps.unattended_grant  # noqa: F401
import kiro_crew.connections.alias_record  # noqa: F401
import kiro_crew.connections.crew_oauth_entry  # noqa: F401
import kiro_crew.connections.renewal_tasks  # noqa: F401
import kiro_crew.platform.policy_distribution  # noqa: F401
import kiro_crew.platform.server_pattern_reach  # noqa: F401
import kiro_crew.security._child_realpath  # noqa: F401
import kiro_crew.spec_rebuild_memo  # noqa: F401
from kiro_crew.agent_sdk.kas_bundle import installed_bundle  # noqa: F401  loads the installer


def enters_packages() -> bool:
    """Whether this home's settings make a rebuild load packages the list above does not.

    MAY BLOCK on a config read. Each of these does:

    * a ``hooks.auto_deny_tools`` pattern. It is judged against the real tools of every
      Kiro Crew server a spec grants, read from that server's own module
      (``platform.server_pattern_reach``), and which servers those are depends on the
      specs;
    * registry mode, whose markers ask whether the signed-in account can be governed
      (``auth``);
    * a ceiling from central distribution, whose children are named the profile pin
      ``platform.enterprise_policy_fetch`` defines.

    Also True when a setting cannot be read: the start then only loses the overlap.
    """
    from kiro_crew import agent
    from kiro_crew.platform import governance, policy_distribution

    try:
        return (
            bool(governance._auto_deny_tool_patterns())
            or agent._mcp_registry_mode()
            or policy_distribution.central_ceiling_installed()
        )
    except Exception:  # noqa: BLE001 -- the rebuild reports what it cannot read
        return True
