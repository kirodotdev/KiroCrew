"""Multi-provider MCP server discovery and installation.

This package provides a pluggable interface for searching and installing
MCP servers from external registries. Each provider (the official and GitHub
registries, Docker's catalog, a registry the owner added, an edition capability
backend) implements the ``McpProvider`` protocol, and the dashboard's MCP discover
handler registers it in a ``ProviderRegistry`` — the same shape as
``kiro_crew.skill_providers``.
"""

from kiro_crew.mcp_providers.base import (
    McpInstallPlan,
    McpProvider,
    McpSearchResult,
    McpServerDetail,
    ProviderRegistry,
    ProviderUnavailableError,
)
from kiro_crew.mcp_providers.capability import CapabilityProvider
from kiro_crew.mcp_providers.official import OfficialRegistryProvider

__all__ = [
    "CapabilityProvider",
    "McpInstallPlan",
    "McpProvider",
    "McpSearchResult",
    "McpServerDetail",
    "OfficialRegistryProvider",
    "ProviderRegistry",
    "ProviderUnavailableError",
]
