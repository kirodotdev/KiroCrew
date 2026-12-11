"""A text-only model's refusal of ANY image: detection and its user-facing message.

A model that reads no images answers a request holding one with "The model
'<id>' does not support image input." The image is usually one a tool added
mid-turn (a screenshot, a read of an image file), so it sits in the native
history and every replay of that history is refused the same way. The remedy is
the image-format sibling's -- drop the binary image history -- so
``transport_errors`` raises the same ``image_format_unsupported`` tag for both,
but this refusal gets its own words: re-encoding the picture cannot help a model
that reads no pictures at all.

This module holds the parts specific to that refusal so ``transport_errors``
keeps the shared classifier scaffolding, the same split as
``image_dimension_wedge``.
"""

from __future__ import annotations

import re

# Matched against the raw provider ``data`` field only, like its image siblings,
# so a phrase echo in the JSON-RPC ``message`` cannot stamp an unrelated error.
_RE_MODEL_IMAGE_INPUT_UNSUPPORTED = re.compile(r"does not support image input", re.IGNORECASE)
_RE_MODEL_IMAGE_INPUT_MODEL = re.compile(
    r"model ['‘’]([^'‘’]+)['‘’] does not support image input",
    re.IGNORECASE,
)


def is_model_image_input_unsupported(data: str) -> bool:
    """True when ``data`` is a text-only model's refusal of an image."""
    return bool(_RE_MODEL_IMAGE_INPUT_UNSUPPORTED.search(data))


def format_model_image_input_message(data: str, req_id_suffix: str) -> str:
    """The user-facing text for a text-only model's image refusal.

    Surface-blind like its image siblings: it names no dashboard control and no
    command, only the remedy. Names the model when the provider did.
    """
    named = _RE_MODEL_IMAGE_INPUT_MODEL.search(data)
    which = f"The model '{named.group(1)}'" if named else "This model"
    return (
        f"{which} cannot read images, and this conversation holds one "
        "(often added by a tool, such as a screenshot or an image file "
        "read). Retrying the unchanged conversation will fail again. "
        "Switch to a model that accepts images, or start a new "
        "conversation so the image is not replayed."
        f"{req_id_suffix}"
    )
