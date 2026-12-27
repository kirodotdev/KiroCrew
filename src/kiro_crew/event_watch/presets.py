"""Ready-made settings for the ``mcp_tool`` source, for servers many people run.

Data only. A server's tools can differ between its versions, so a preset fills in the
form and the owner tests it; it is never applied by itself. ``server`` is the name the
owner gave the server, so a preset leaves it out.
"""

from __future__ import annotations

from typing import TypedDict


class Preset(TypedDict):
    id: str
    label: str
    #: The server the settings were written for, as its project calls it.
    server_project: str
    params: dict[str, str]


PRESETS: tuple[Preset, ...] = (
    {
        "id": "jira",
        "label": "Jira issues",
        "server_project": "sooperset/mcp-atlassian",
        "params": {
            "tool": "jira_search",
            "arguments": '{"jql": "assignee = currentUser() ORDER BY updated DESC", "limit": 25}',
            "items": "issues",
            "id": "key",
            "version": "updated",
            "title": "summary",
            "url": "browse_url",
            "status": "status.name",
        },
    },
    {
        "id": "outlook",
        "label": "Outlook mail",
        "server_project": "softeria/ms-365-mcp-server",
        "params": {
            "tool": "list-mail-messages",
            "arguments": '{"top": 25}',
            "items": "value",
            "id": "id",
            "title": "subject",
            "url": "webLink",
            "on": "new",
        },
    },
    {
        "id": "pagerduty",
        "label": "PagerDuty incidents",
        "server_project": "PagerDuty/pagerduty-mcp-server",
        "params": {
            "tool": "list_incidents",
            "arguments": '{"statuses": ["triggered", "acknowledged"], "limit": 100}',
            "items": "response",
            "id": "id",
            # Not the status: an incident that is triggered again would look already seen.
            "version": "updated_at",
            "title": "title",
            "status": "status",
        },
    },
    {
        "id": "grafana_oncall",
        "label": "Grafana OnCall alerts",
        "server_project": "grafana/mcp-grafana",
        "params": {
            "tool": "list_alert_groups",
            "arguments": '{"state": "new"}',
            "id": "id",
            "version": "state",
            "title": "title",
            "url": "permalinks.web",
            "status": "state",
        },
    },
)
