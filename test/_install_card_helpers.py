"""Install an app as the owner's install card approves it: the card's ``crewApi`` list sent."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from kiro_crew.apps import crew_api_grant


def card_crew_api_of(manifest: dict[str, Any]) -> list[str]:
    """The ``crewApi`` entries an install card lists for *manifest*."""
    return crew_api_grant.crew_api_grant_entries(manifest.get("permissions") or {})[
        crew_api_grant.GRANT_FAMILY
    ]


def card_crew_api(source: Any) -> list[str]:
    """The ``crewApi`` entries an install card lists for the app at *source*."""
    return card_crew_api_of(json.loads((Path(source) / "app.json").read_text(encoding="utf-8")))


def card_install(install: Callable[..., Any], source: Any, **kwargs: Any) -> Any:
    """``install(source)`` with the ``crewApi`` list the owner's install card sends."""
    return install(source, crew_api_consent=card_crew_api(source), **kwargs)
