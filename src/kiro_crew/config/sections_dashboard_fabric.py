"""The runtime fabric's help for the settings of ``config/sections_dashboard.py`` whose behaviour
it changes. Imported only with the fabric on; with it off each key shows main's help."""

from __future__ import annotations

#: Settings key -> its help with the runtime fabric on.
HELP: dict[str, str] = {
    "dashboard.feature_previews": (
        "Which unreleased dashboard features are turned on under Settings > "
        "Developer > Feature previews, by name, each true or false. Kept here so "
        "a switch stays as set on every browser, device and dashboard address of "
        "this gateway. A name that is absent reads as off, except "
        "installed_app_crew_api, which reads as on until it is set false. Takes "
        "effect on the next dashboard read; no restart, except runtime_fabric, "
        "which takes effect after a gateway restart."
    ),
    "dashboard.idle_slot_sweep_days": (
        "When 450 or more sessions are open, archive sessions idle for this many "
        "days to history, hourly, and post a notification. Pinned sessions, app "
        "sessions, the open session, sessions with a running turn, a pending "
        "approval or sub-agents, crew worker sessions and sessions an auto-nudge "
        "loop drives are kept. 0 = never. A change applies at the next hourly "
        "pass. With the runtime_fabric feature preview on, worker sessions bound "
        "to an open work item are not counted toward the 450."
    ),
}
