"""A live auto-skill's saved version as an operator reviews it before it goes live again: the
diff its restore writes, and the restore, which writes only what that diff showed. Both sides
are redacted as in an update preview, which makes this module the redaction sink
``security_posture`` registers for them. The listing, the restore plan and its write are in
``kiro_crew.skill_runtime.versions``.

Each function here whose first parameter is ``self`` is a ``SkillsLoader`` method: the class
binds it by name.
"""

from __future__ import annotations

import hashlib
import os

from kiro_crew.hooks import FileTooLargeError
from kiro_crew.skill_runtime import versions as _versions
from kiro_crew.skills_review import _unified_diff


def read_auto_skill_version(self, name: str, version: int) -> dict | None:
    """Saved version *version* of the live auto-skill *name*, as the diff its restore writes.

    Returns ``{"diff", "base_hash", "restored_hash", "live", "has_scripts"}``, or
    ``None`` when there is no such saved version of a live auto-skill
    (``skill_runtime.versions._restore_plan``). Both sides of ``diff`` are redacted, as
    in a pending update's preview: the live text, and the text a restore writes, which
    is the saved text, redacted, under the live skill's identity. ``base_hash`` is the
    sha256 of the live bytes and ``restored_hash`` the sha256 of that text to write. A
    restore takes both, so it writes only what this diff showed. ``live`` is true when
    the live text is this saved text already, so a restore would change only the
    ``version`` line. ``has_scripts`` says the skill has a ``scripts/`` folder, which
    an approved update may have replaced and a restore leaves as it is. A saved or live
    file over the read limit raises ``FileTooLargeError``.
    """
    plan = _versions._restore_plan(self, name, version)
    if plan is None:
        return None
    live_safe = self._redact_text(plan.current)
    restored_safe = self._redact_text(plan.restored)
    diff = _unified_diff(
        live_safe,
        restored_safe,
        fromfile=f"{plan.key} (v{plan.current_version}, live)",
        tofile=f"{plan.key} (v{plan.saved_as + 1}, from v{version})",
    )
    return {
        "diff": diff,
        "base_hash": hashlib.sha256(plan.live_bytes).hexdigest(),
        "restored_hash": hashlib.sha256(restored_safe.encode("utf-8")).hexdigest(),
        # Against the live text as it is, not as shown: a live text that still holds
        # a credential differs from the redacted one a restore would write.
        "live": self._redact_text(plan.as_live) == plan.current,
        "has_scripts": os.path.isdir(os.path.join(plan.root, "scripts")),
    }


def restore_auto_skill_version(
    self, name: str, version: int, base_hash: str, restored_hash: str
) -> dict:
    """Put saved version *version* of the live auto-skill *name* back as its live text.

    *base_hash* and *restored_hash* are what ``read_auto_skill_version`` returned with
    the diff the user saw: nothing is written unless the live bytes and the redacted
    text to write still hash to them. The write is
    ``skill_runtime.versions._install_restored_version``: the live text is saved as a
    new version first, then that redacted text replaces it. The caller holds the skill
    write lock.

    Returns ``{"saved_as", "version"}``, or ``{"refused": <reason>}``: ``not_found``
    (no such saved version of a live auto-skill), ``content_changed``, ``too_large``,
    ``version_overflow`` or ``write_failed``.
    """
    try:
        plan = _versions._restore_plan(self, name, version)
    except FileTooLargeError:
        return {"refused": "too_large"}
    if plan is None:
        return {"refused": "not_found"}
    restored_safe = self._redact_text(plan.restored)
    if (
        hashlib.sha256(plan.live_bytes).hexdigest() != base_hash
        or hashlib.sha256(restored_safe.encode("utf-8")).hexdigest() != restored_hash
    ):
        return {"refused": "content_changed"}
    return _versions._install_restored_version(self, plan, restored_safe)
