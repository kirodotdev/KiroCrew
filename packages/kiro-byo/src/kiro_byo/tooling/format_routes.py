"""Tool-facing conditional routes, independent of raw format inspection.
Imported only when the optional Format Module is present.
"""
from ..cardinal_modules.format_module.coverage import CREW_PREVIEW, ZIP_SOURCE_PACKAGES, TEXT_SUFFIXES
from ..cardinal.media_contracts import INLINE_IMAGE_MIMES

def read_paths(ext: str, signature: str | None, original_mime: str | None = None) -> list[dict[str, str]]:
    """Report only conditional entry points, not availability guarantees."""
    paths = []
    if signature in INLINE_IMAGE_MIMES:
        paths.append({'mode': 'media', 'status': 'conditional', 'requires': 'existing approval, byte budget and compatible main model/wire; original image bytes'})
    if original_mime in {"application/pdf", "audio/wav", "audio/flac", "video/mp4"}:
        paths.append({'mode': 'media', 'status': 'conditional', 'requires': 'approval, size/context budget, matching signature and MIME, declared input modality and a supported native tool-result codec (currently qualified Gemini 3/4 paths); codec not validated'})
    if ext in CREW_PREVIEW:
        expected = 'PDF' if ext == '.pdf' else 'ZIP container'
        if signature == expected:
            paths.append({'mode': 'document', 'status': 'conditional', 'requires': 'installed Crew parser, document admission and preview budget; not full layout or original document input'})
    if ext in ZIP_SOURCE_PACKAGES and signature == "ZIP container":
        paths.append({"mode": "package", "status": "conditional", "requires": "installed Crew ZIP inventory guard; bounded member listing or explicit source-text member; no binary parsing or extraction"})
    if ext in TEXT_SUFFIXES and signature in (None, 'WebVTT text header'):
        paths.append({'mode': 'snapshot or stream', 'status': 'conditional', 'requires': 'valid text in selected encoding; source text only, not a semantic parser; binary variants may be refused'})
    return paths


def describe_for_read(info: dict) -> dict:
    paths = read_paths(info["format_key"], info["signature_hint"], info.get("original_mime_hint"))
    return {**info, "conditional_read_paths": paths,
            "next_step": "use a listed read path if its prerequisites hold" if paths else
                "no verified read path for this format here; use an authorized existing Crew/local capability or model-native input if available"}
