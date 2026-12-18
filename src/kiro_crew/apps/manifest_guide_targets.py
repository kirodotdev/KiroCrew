"""The manifest ``contributes.guideTargets`` block: controls a guide may point at.

An app names the controls on its own page that a guide may point at. A guide
step for an app (the ``app.show`` action of :mod:`kiro_crew.guide_app_show`)
names one of these ids and nothing else: no selector, no route, no markup. The
app's page finds the control by that id, whether the app draws it in the
dashboard's document or inside its own frame, so the id is the only thing that
crosses between the guide and the page.

What a declaration can and cannot do is decided here, before anything reads it:

- ``id`` starts with a lowercase letter, then lowercase letters, digits, ``.``,
  ``_`` or ``-``, at most :data:`MAX_GUIDE_TARGET_ID` characters, unique in the app;
- ``label`` is the control's on-screen name, 1 to :data:`MAX_GUIDE_TARGET_LABEL`
  characters, with no control characters and no ``<`` or ``>``;
- ``page`` is optional: the path inside the app's own page that shows the
  control, starting with ``/``, at most :data:`MAX_GUIDE_TARGET_PAGE` characters.
  It is percent-decoded once and must then be a plain normalised path: no
  ``%`` left (a double-encoded ``%252e`` stays refused), no ``\\``, ``?``,
  ``#``, ``//``, ``.`` or ``..`` segment and no control character, so it can
  never name a place outside the app's own page (:func:`normalize_page`). The
  decoded path is what is stored;
- an app declares at most :data:`MAX_GUIDE_TARGETS_PER_APP` targets.

Whether a label names a control that widens what the agent may do (approve,
grant, trust, allow) is the guide's own check, made when a guide names the
target (``guide_app_show``), so it holds for an app that was installed before
the rule changed too.

A malformed block is kept with its errors: ``AppManifest.validate`` refuses the
install.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote

#: A page has at most a few dozen controls worth pointing at.
MAX_GUIDE_TARGETS_PER_APP = 50
#: The location id length the dashboard's own ``ui.find`` accepts.
MAX_GUIDE_TARGET_ID = 64
#: The label length the dashboard's own ``ui.find`` accepts.
MAX_GUIDE_TARGET_LABEL = 80
#: The route length the dashboard's own ``ui.find`` accepts.
MAX_GUIDE_TARGET_PAGE = 200
GUIDE_TARGET_ID_RE = re.compile(r"^[a-z][a-z0-9_.-]*\Z")
_GUIDE_TARGET_KEYS = frozenset({"id", "label", "page"})
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


@dataclass(frozen=True)
class GuideTarget:
    id: str
    label: str
    page: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"id": self.id, "label": self.label}
        if self.page:
            out["page"] = self.page
        return out


def normalize_page(page: str) -> str | None:
    """*page* decoded once into a plain path inside the app's page, or ``None``.

    The dashboard appends the result to the app's own page; refusing every
    spelling that could reach past it here means no reader has to decode it
    again. Anything still percent-encoded after one decode is refused rather
    than decoded twice.
    """
    if not page.startswith("/") or len(page) > MAX_GUIDE_TARGET_PAGE:
        return None
    try:
        decoded = unquote(page, errors="strict")
    except UnicodeDecodeError:
        return None
    if (
        "%" in decoded
        or _CONTROL_RE.search(decoded)
        or any(c in decoded for c in "\\?#")
        or "//" in decoded
        or any(seg in (".", "..") for seg in decoded.split(posixpath.sep))
        or posixpath.normpath(decoded) != (decoded.rstrip("/") or "/")
    ):
        return None
    return decoded


@dataclass
class GuideTargetsConfig:
    items: list[GuideTarget] = field(default_factory=list)
    #: Problems found while reading; any one refuses the install. Not serialized.
    errors: list[str] = field(default_factory=list)

    @classmethod
    def from_value(cls, value: object) -> GuideTargetsConfig:
        if value is None:
            return cls()
        if not isinstance(value, list):
            return cls(errors=["contributes.guideTargets must be an array"])
        if len(value) > MAX_GUIDE_TARGETS_PER_APP:
            return cls(
                errors=[
                    f"contributes.guideTargets: {len(value)} targets exceeds the limit "
                    f"of {MAX_GUIDE_TARGETS_PER_APP}"
                ]
            )
        errors: list[str] = []
        items: list[GuideTarget] = []
        seen: set[str] = set()
        for index, entry in enumerate(value):
            where = f"contributes.guideTargets[{index}]"
            if not isinstance(entry, dict):
                errors.append(f"{where} must be an object")
                continue
            unknown = sorted(set(entry) - _GUIDE_TARGET_KEYS)
            if unknown:
                errors.append(f"{where} has unknown keys: {', '.join(unknown)}")
            target_id, label, page = entry.get("id"), entry.get("label"), entry.get("page", "")
            if (
                not isinstance(target_id, str)
                or len(target_id) > MAX_GUIDE_TARGET_ID
                or not GUIDE_TARGET_ID_RE.match(target_id)
            ):
                errors.append(
                    f"{where}.id must start with a lowercase letter and use only "
                    f"a-z 0-9 . _ -, at most {MAX_GUIDE_TARGET_ID} characters"
                )
                continue
            if target_id in seen:
                errors.append(f"{where}.id {target_id!r} is declared twice")
                continue
            seen.add(target_id)
            if (
                not isinstance(label, str)
                or not label.strip()
                or len(label) > MAX_GUIDE_TARGET_LABEL
                or _CONTROL_RE.search(label)
                or "<" in label
                or ">" in label
            ):
                errors.append(
                    f"{where}.label must be 1 to {MAX_GUIDE_TARGET_LABEL} characters of "
                    "plain text, with no control characters and no < or >"
                )
                continue
            clean_page = normalize_page(page) if isinstance(page, str) and page else ""
            if clean_page is None or not isinstance(page, str):
                errors.append(
                    f"{where}.page must be a path starting with / inside the app's page, "
                    f"at most {MAX_GUIDE_TARGET_PAGE} characters, with no encoded or "
                    "relative segment"
                )
                continue
            items.append(GuideTarget(id=target_id, label=label.strip(), page=clean_page))
        return cls(items=items, errors=errors)

    def to_list(self) -> list[dict[str, Any]]:
        return [t.to_dict() for t in self.items]

    def by_id(self) -> dict[str, GuideTarget]:
        return {t.id: t for t in self.items}
