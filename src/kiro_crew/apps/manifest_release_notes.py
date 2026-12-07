"""The manifest ``contributes.releaseNotes`` block: an app's changelog for the host's dialog.

An app names one markdown file in its own tree. The host reads it, keys each ``## ``
section by its heading (``release_notes_parse``) and shows the sections the owner has
not seen in a dialog the host draws (``release_notes_routes``). No app code runs, no
frame is created and nothing is granted, so the block needs no approval step.

What a declaration can and cannot do is decided here, before anything reads it:

- the block is an object whose only key is ``file``;
- ``file`` is a non-empty string ending in ``.md``, at most
  :data:`MAX_RELEASE_NOTES_PATH` characters;
- that ``file`` stays inside the app root is checked by ``AppManifest.validate``,
  which knows the root, with the same ``_app_path_refusal`` every other app path
  gets.

A field with the wrong JSON type is refused, never coerced, and an unknown key is
refused so a later version can add fields no older app is already using by
accident. A malformed block is kept with its errors: ``AppManifest.validate`` refuses
the install.

The block is deliberately absent from ``Contributes.to_dict``, and so from
``AppManifest.signing_payload``: an older host drops a ``contributes`` key it does not
know, so signing it would make an app signed by a newer host fail verification on an
older one, and the field only names a file inside the app's own tree, which may sit
in the unsigned, runtime-written ``data/``. The dashboard learns that an app declares
it from the host's ``releaseNotes`` row field, never from the manifest dict.
"""

from __future__ import annotations

from dataclasses import dataclass, field

#: A path is a handful of segments; the bound only keeps a hostile manifest small.
MAX_RELEASE_NOTES_PATH = 512
_RELEASE_NOTES_KEYS = frozenset({"file"})
_WHERE = "contributes.releaseNotes"


@dataclass
class ReleaseNotesConfig:
    #: The app-root-relative markdown file, or ``""`` when the block is absent or refused.
    file: str = ""
    #: Problems found while reading; any one refuses the install. Not serialized.
    errors: list[str] = field(default_factory=list)

    @property
    def declared(self) -> bool:
        """Whether the app declares a well-formed block (path containment aside)."""
        return bool(self.file) and not self.errors

    @classmethod
    def from_value(cls, value: object) -> ReleaseNotesConfig:
        if value is None:
            return cls()
        if not isinstance(value, dict):
            return cls(errors=[f"{_WHERE} must be an object"])
        errors: list[str] = []
        unknown = sorted(str(k) for k in set(value) - _RELEASE_NOTES_KEYS)
        if unknown:
            errors.append(f"{_WHERE} has unknown keys: {', '.join(unknown)}")
        file = value.get("file")
        if not isinstance(file, str) or not file:
            errors.append(f"{_WHERE}.file is required and must be a string")
            return cls(errors=errors)
        if len(file) > MAX_RELEASE_NOTES_PATH:
            errors.append(f"{_WHERE}.file exceeds {MAX_RELEASE_NOTES_PATH} characters")
            return cls(errors=errors)
        if not file.endswith(".md"):
            errors.append(f"{_WHERE}.file must name a .md file, got {file!r}")
            return cls(errors=errors)
        if errors:
            return cls(errors=errors)
        return cls(file=file)
