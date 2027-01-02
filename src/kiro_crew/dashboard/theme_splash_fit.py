"""How a theme pack's boot splash art is drawn: ``branding.splashFit``.

``contain`` (the default) keeps the art in the splash's centre box; ``cover`` fills
the whole window. :mod:`kiro_crew.dashboard.theme_validate` asks this module when it
checks a pack at install and when it describes an installed pack's assets.
"""

from __future__ import annotations

from typing import Any

#: How the desktop boot splash draws `branding/splash.*`: in its centre box
#: (contain, the default) or over the whole window (cover).
SPLASH_FITS = frozenset({"contain", "cover"})


def check(manifest: dict[str, Any], problems: list[str]) -> None:
    """Add the install problem for a bad ``branding.splashFit`` to *problems*.

    Refused at install only, like the font role, so a pack installed before the key
    existed keeps loading; the read path drops an unknown value and the splash keeps
    its centre box.
    """
    branding = manifest.get("branding")
    if isinstance(branding, dict) and "splashFit" in branding:
        fit = branding["splashFit"]
        if not isinstance(fit, str) or fit not in SPLASH_FITS:
            problems.append(
                f"theme.json 'branding.splashFit' is {fit!r}; "
                "valid values are 'contain' and 'cover'"
            )


def describe(branding: dict[str, Any], described: dict[str, str]) -> None:
    """Name the pack's splash fit in its asset *described* branding, when it ships a splash."""
    fit = branding.get("splashFit")
    if "splash" in described and isinstance(fit, str) and fit in SPLASH_FITS:
        described["splashFit"] = fit
