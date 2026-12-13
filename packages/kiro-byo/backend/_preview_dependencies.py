"""Minimal read-only dependencies needed for the first BYO status preview.

The complete route export contract is imported on demand for other pages.  A
preview must not pay the import cost of telemetry, accounts or routing analysis
before it can show already-configured providers and forms.
"""
from __future__ import annotations

from ..src.kiro_byo.config import ConfigError, load_config
from ..src.kiro_byo.credential_store import CredentialStoreError, default_credential_store
from ..src.kiro_byo.models.discovery import DiscoveryError
from ..src.kiro_byo.host.integration_manager import IntegrationError, running_crew, migrate_legacy_data
from ..src.kiro_byo.models.model_intelligence import model_capability_vocabulary
from ..src.kiro_byo.paths import use_app_home
from ..src.kiro_byo.models.provider_admin import (
    list_providers, read_status_catalog, migrate_plaintext_credentials, mode_settings,
    reasoning_language_settings, response_language_settings,
    ui_language_settings,
)

PREVIEW_EXPORTS = (
    "ConfigError", "CredentialStoreError", "DiscoveryError", "IntegrationError",
    "default_credential_store", "load_config", "list_providers", "read_status_catalog",
    "migrate_legacy_data", "migrate_plaintext_credentials", "mode_settings",
    "model_capability_vocabulary", "reasoning_language_settings",
    "response_language_settings", "running_crew", "ui_language_settings",
    "use_app_home",
)
