"""A decision card's own look: its colours, corners, title type and backdrop.

A Bot sends it as ``look``. A card without one takes the colours of the Bot's own Dashboard
page (:func:`panel_look`) when that page names them, else the dashboard's.

The host still draws who asks, the title, the answers and the reply in these colours, so they
have to read: every pair is measured as the card opens (:func:`contrast`) and one that fails
refuses the open with its number. The dashboard draws what is stored
(``website/src/decisionCards/cardLook.ts``).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from kiro_crew.dashboard.decision_card_page import (
    ART_ELEMENTS,
    ART_MAX_BYTES,
    PageFault,
    Redact,
    check_svg,
)

COLOURS = ("surface", "ink", "muted", "accent")
TITLES = ("sans", "serif")
RADIUS_MIN, RADIUS_MAX = 2, 20
#: The least contrast with ``surface``: text to read, small text, a button's ground (WCAG's
#: AAA and AA for text, AA for a control).
LEAST = {"ink": 7.0, "muted": 4.5, "accent": 3.0}
#: The variables a Dashboard page's theme names its main colours with (the frame's own).
_PANEL = {"surface": "--bg", "ink": "--text", "muted": "--muted", "accent": "--accent"}

_HEX = re.compile(r"#(?:[0-9a-f]{3}|[0-9a-f]{6})", re.I)
_VAR = re.compile(r"var\(\s*--(surface|ink|muted|accent)\s*(?:,[^()]*)?\)")


def _hex(value: object) -> str | None:
    """*value* as ``#rrggbb``, or None when it is no such colour."""
    if not isinstance(value, str) or not _HEX.fullmatch(value.strip()):
        return None
    digits = value.strip()[1:].lower()
    return "#" + (digits if len(digits) == 6 else "".join(ch * 2 for ch in digits))


def _luminance(colour: str) -> float:
    total = 0.0
    for at, weight in ((1, 0.2126), (3, 0.7152), (5, 0.0722)):
        part = int(colour[at : at + 2], 16) / 255
        total += weight * (part / 12.92 if part <= 0.03928 else ((part + 0.055) / 1.055) ** 2.4)
    return total


def contrast(a: str, b: str) -> float:
    """WCAG contrast of two ``#rrggbb`` colours, 1 to 21."""
    dark, light = sorted((_luminance(a), _luminance(b)))
    return (light + 0.05) / (dark + 0.05)


#: The most any point of ``art`` shows behind the card's words (``CardArt`` in
#: ``website/src/decisionCards/CardFrame.tsx``), and the least contrast left there whatever it
#: draws: a picture's own colours are not read, so black and white stand in for the worst.
ART_SHOWS = 0.2
_LEAST_OVER_ART = {"ink": 4.5, "muted": 3.0}


def _mixed(under: str, over: str, share: float) -> str:
    pairs = ((int(under[at : at + 2], 16), int(over[at : at + 2], 16)) for at in (1, 3, 5))
    return "#" + "".join(f"{round(a + (b - a) * share):02x}" for a, b in pairs)


def _lost_over_art(look: Mapping[str, Any]) -> list[str]:
    grounds = [_mixed(look["surface"], over, ART_SHOWS) for over in ("#000000", "#ffffff")]
    out = []
    for name, least in _LEAST_OVER_ART.items():
        ratio = min(contrast(look[name], ground) for ground in grounds)
        if ratio < least:
            out.append(
                f"look.{name} {look[name]} can fall to {ratio:.1f}:1 over look.art, which shows "
                f"at up to one fifth behind the words; it needs {least:g}:1. Move it further from "
                "look.surface, or leave the art out"
            )
    return out


def _too_close(look: Mapping[str, Any]) -> list[str]:
    out = []
    for name, least in LEAST.items():
        ratio = contrast(look[name], look["surface"])
        if ratio < least:
            out.append(
                f"look.{name} {look[name]} on look.surface {look['surface']} has contrast "
                f"{ratio:.1f}:1; it needs {least:g}:1. Make it darker or lighter"
            )
    return out


def validate_look(raw: object, redact: Redact) -> tuple[dict[str, Any], str]:
    """``(look, art)``, checked and normalized; every fault at once in one ``PageFault``."""
    if not isinstance(raw, dict):
        raise PageFault("look must be an object with surface, ink, muted and accent")
    known = (*COLOURS, "radius", "title", "art")
    wrong = [f"look.{k} is not a field; use only {', '.join(known)}" for k in raw if k not in known]
    look: dict[str, Any] = {}
    for name in COLOURS:
        colour = _hex(raw.get(name))
        if colour is None:
            wrong.append(f"look.{name} must be a colour written #rrggbb")
        else:
            look[name] = colour
    if not wrong:
        wrong += _too_close(look)
    radius = raw.get("radius")
    if radius is not None:
        if isinstance(radius, bool) or not isinstance(radius, (int, float)):
            wrong.append(f"look.radius must be a number from {RADIUS_MIN} to {RADIUS_MAX}")
        elif not RADIUS_MIN <= radius <= RADIUS_MAX:
            wrong.append(f"look.radius is {radius:g}; use {RADIUS_MIN} to {RADIUS_MAX}")
        else:
            look["radius"] = radius
    title = raw.get("title")
    if title is not None:
        if title not in TITLES:
            wrong.append('look.title must be "sans" or "serif"')
        else:
            look["title"] = title
    art = raw.get("art") or ""
    if art and not wrong:
        wrong += _lost_over_art(look)
        try:
            if not isinstance(art, str):
                raise PageFault("must be an <svg> as text")
            if len(art) > ART_MAX_BYTES:
                raise PageFault(f"is over {ART_MAX_BYTES} bytes; draw it with less")
            # Drawn as an image, which knows no variable of the card's.
            art = check_svg(_VAR.sub(lambda found: look[found[1]], art), redact, ART_ELEMENTS)
            if len(art.encode("utf-8")) > ART_MAX_BYTES:
                raise PageFault(f"is over {ART_MAX_BYTES} bytes; draw it with less")
        except PageFault as exc:
            wrong.append(f"look.art {exc}")
    if wrong:
        raise PageFault(". Also, ".join(wrong))
    return look, art


def panel_look(package: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The colours of a Bot's Dashboard page *package*, or None: never a guess.

    Only from the four variables its theme sets itself, each a plain hex colour, and only
    when they read together. A page that sets none, or paints itself in its own CSS, leaves
    the card in the dashboard's colours.
    """
    theme = package.get("theme") if isinstance(package, Mapping) else None
    tokens = theme.get("tokens") if isinstance(theme, Mapping) else None
    if not isinstance(tokens, Mapping):
        return None
    look: dict[str, Any] = {}
    for name, token in _PANEL.items():
        colour = _hex(tokens.get(token))
        if colour is None:
            if name == "muted" and token not in tokens:
                continue
            return None
        look[name] = colour
    look.setdefault("muted", look["ink"])
    return None if _too_close(look) else look
