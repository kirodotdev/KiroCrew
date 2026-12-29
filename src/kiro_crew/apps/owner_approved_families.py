"""The grant families only the owner approves, on the app's page.

Kept apart from :mod:`kiro_crew.apps.manager_records`, which reads it as
``_OWNER_APPROVED_FAMILIES``.
"""

from __future__ import annotations

from kiro_crew.apps.manifest_sections import BOT_GRANT_FAMILY

#: Families an install or a first registration never approves on its own: the install
#: prompt does not show them, so they wait for the owner on the app's page like an
#: update's new entries. ``bots``: the owner decides which Bots an app reaches.
#: ``browserSites``: the pages the app's own agent drives the browser on unasked.
#: ``browser``: the verbs ``ctx.browser`` and ``BrowserView`` use on its own slots' tabs.
#: ``browserRecipes``: the fixed clicks Crew runs on the app's own agent's tab.
#: ``browserRecipeWatch``: the separate yes for a watch recipe to run by itself.
#: ``connectionCalls``: the Connection tools Crew calls for the app with the owner's sign-in.
#: ``agentTools``: a third-party app's agent tools. An install approves only the
#: entries its trust card listed (``install_app(agent_tools_consent=...)``).
#: ``harnessRequirements``: the guarantees an app's runs may require, which may move
#: such a run off the owner's default harness.
#: ``hosts``: machines the app launches in the owner's cloud account, which bill them. An
#: install approves it only where its card showed it (``hosts_grant.approved_on_install``).
#: ``ownerActions``: what an app's tools may ask the owner to do. An install approves only
#: the kinds its card listed (``owner_actions_manifest.approved_kinds_on_install``).
OWNER_APPROVED_FAMILIES = (
    BOT_GRANT_FAMILY,
    "browserSites",
    "browser",
    "kiroOperations",
    "connectionCalls",
    "browserRecipes",
    "browserRecipeWatch",
    "agentTools",
    "harnessRequirements",
    "hosts",
    "ownerActions",
)
