"""Validation errors of the list-valued grants a manifest's ``permissions`` declares.

``browserSites``, ``kiroOperations``, ``connectionCalls`` and ``browserRecipes`` each have a validator in
their own module. ``manifest_sections.Permissions.list_errors`` imports this module only
when a manifest is validated, so neither it nor the three validators are on the path an
MCP server walks before it lists its tools (``test_mcp_listing_import_budget``).
"""

from __future__ import annotations

from typing import Any

from kiro_crew.apps.aws_cli_operations import aws_cli_errors
from kiro_crew.apps.browser_recipes import recipe_errors
from kiro_crew.apps.browser_sites import browser_site_errors
from kiro_crew.apps.connection_call_grants import connection_call_errors
from kiro_crew.apps.harness_requirements import harness_requirements_errors
from kiro_crew.apps.host_data_grants import host_data_errors
from kiro_crew.apps.kas_session_grant import kas_session_errors
from kiro_crew.apps.kiro_operations import kiro_operation_errors


def list_grant_errors(permissions: Any) -> list[str]:
    """The errors of *permissions*' (a parsed ``Permissions``) list-valued grants."""
    bad = "permissions.{} must be an array of strings"
    return [
        *(
            [bad.format("browserSites")]
            if permissions.bad_browser_sites
            else browser_site_errors(permissions.browserSites)
        ),
        *(
            [bad.format("kiroOperations")]
            if permissions.bad_kiro_operations
            else kiro_operation_errors(permissions.kiroOperations)
        ),
        *(
            ["permissions.connectionCalls must be an object of Connection to tool names"]
            if permissions.bad_connection_calls
            else connection_call_errors(permissions.connectionCalls)
        ),
        *(
            [bad.format("awsCli")]
            if permissions.bad_aws_cli
            else aws_cli_errors(permissions.awsCli)
        ),
        *(
            [bad.format("hostData")]
            if permissions.bad_host_data
            else host_data_errors(permissions.hostData)
        ),
        *(
            [bad.format("harnessRequirements")]
            if permissions.bad_harness_requirements
            else harness_requirements_errors(permissions.harnessRequirements)
        ),
        *(
            ["permissions.kasSession must be an object of modes and settings"]
            if permissions.bad_kas_session
            else kas_session_errors(permissions.kasSession or None)
        ),
        *(
            ["permissions.browserRecipes must be an array of recipes"]
            if permissions.bad_browser_recipes
            else recipe_errors(permissions.browserRecipes)
        ),
    ]
