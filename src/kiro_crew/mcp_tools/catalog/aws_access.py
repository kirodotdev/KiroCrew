"""Tool declaration of the ``aws_access`` domain of ``kirocrew-core``.

The handler is in :mod:`kiro_crew.mcp_tools.aws_access`, which reads the name here
as its own. This module imports none of it (see the package docstring).
"""

from __future__ import annotations

from typing import Any


def schemas() -> list[dict[str, Any]]:
    """Descriptor for the AWS access tool."""
    return [
        {
            "name": "aws_access",
            "description": (
                "Ask for AWS access in this chat when `aws` finds no credentials "
                "here. A person confirms the account and role the owner's host "
                "setup resolves to: this call always waits for a person, whatever "
                "approval mode is on. After a yes, the reply gives a prefix to put "
                "in front of each `aws` command or SDK script; credentials are "
                "handed out per command and never shown to you. Call it once per "
                "profile. Refused where no person can be asked."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "profile": {
                        "type": "string",
                        "maxLength": 128,
                        "description": (
                            "A profile name the owner gave. Leave out for the default setup."
                        ),
                    },
                    "task": {
                        "type": "string",
                        "maxLength": 300,
                        "description": "One line on what you need AWS for; the person reads it.",
                    },
                },
            },
        },
    ]
