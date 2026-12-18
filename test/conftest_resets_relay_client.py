"""Per-test resets of process-global Kiro relay state (``relay_client``, Slack clicks).

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _reset_unsaved_relay_instance_ids():
    """No unsaved crew instance ID kept yet: when ``lease.crew_instance_id`` cannot save
    the ID it makes, it keeps it in ``_UNSAVED_INSTANCE_IDS`` by file path and answers
    with it for the rest of the process. A later test on the same worker that uses the
    same data-home path would get that ID instead of reading or making its own. Cleared
    in place, only when the module is already imported."""

    def clear():
        module = sys.modules.get("kiro_crew.relay_client.lease")
        if module is not None:
            module._UNSAVED_INSTANCE_IDS.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _no_relay_service_handlers():
    """No relay service handler registered: ``relay_client.services`` keeps one per
    source for the life of the gateway, so a door a test registered would answer a
    later test's service frame. Cleared in place, only when the module is imported."""

    def clear():
        module = sys.modules.get("kiro_crew.relay_client.services")
        if module is not None:
            module._handlers.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _no_seen_slack_clicks(_floor_monkeypatch):
    """No Slack button click remembered: ``slack.repeat_clicks`` drops a click it saw,
    so a later test that sends the same click fields would see it dropped."""
    module = sys.modules.get("kiro_crew.slack.repeat_clicks")
    if module is not None:
        _floor_monkeypatch.setattr(module, "_SEEN_CLICKS", module.SeenCache())


@per_test_guard
def _no_relay_host_credential_or_slack_route(_floor_monkeypatch):
    """Socket mode and no relay host credential: ``relay_client.services`` keeps the
    serving connection's credential and ``slack.web_api`` the relay route for the life
    of the gateway, so a later test would build its Slack clients on the relay."""
    services = sys.modules.get("kiro_crew.relay_client.services")
    if services is not None:
        _floor_monkeypatch.setattr(services, "_host_credential", None)
    web_api = sys.modules.get("kiro_crew.slack.web_api")
    if web_api is not None:
        _floor_monkeypatch.setattr(web_api, "_route", None)
