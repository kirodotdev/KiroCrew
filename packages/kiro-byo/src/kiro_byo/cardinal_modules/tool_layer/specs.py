"""Nine model-backed tool entry points; shared ACP types remain in Core."""
from ...runtime.native_tool_contract import NativeToolSpec
from ...cardinal.cardinal_capability import TEXT_CONSULT_TASKS
from ...specialist_contracts import MEDIA_TASKS

SEMANTIC_SEARCH_SPEC = NativeToolSpec(
    name="semantic_search",
    description=(
        "Rank up to 20 user-supplied text snippets with a configured Embedding and/or Rerank model. "
        "Sends query and snippets to the selected provider endpoint (remote or local), potentially "
        "incurring API charges; requires Crew tool approval. Only pass text "
        "you are authorized to share. No filesystem scanning, "
        "persistent index or background requests are added. "
        "Only available when a compatible specialized model is configured."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "query": {"type": "string", "maxLength": 1000},
            "documents": {"type": "array", "minItems": 1, "maxItems": 20,
                          "items": {"type": "string", "maxLength": 4000}},
            "mode": {"type": "string", "enum": ["auto", "embedding", "rerank", "hybrid"], "default": "auto"},
            "top_n": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
            "embedding_model": {"type": "string", "description": "Optional provider/model ID; otherwise use first eligible configured embedding model."},
            "rerank_model": {"type": "string", "description": "Optional provider/model ID; otherwise use first eligible configured rerank model."},
        },
        "required": ["query", "documents"],
        "additionalProperties": False,
    },
    acp_kind="search",
    capability="web_search",
)


IMAGE_GENERATE_SPEC = NativeToolSpec(
    name="generate_image",
    description=(
        "Generate one PNG/JPEG/WebP image via an explicitly configured OpenAI-compatible "
        "image model, save it under the current workspace's byo-media/ directory, "
        "and return path plus SHA-256 content digest. May incur charges, requires Crew approval, and does "
        "not support image editing, URL-only responses, video or realtime audio."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "prompt": {"type": "string", "minLength": 1, "maxLength": 4000},
            "model": {"type": "string", "description": "Optional provider/model ID of an eligible image model."},
            "size": {"type": "string", "enum": ["auto", "512x512", "1024x1024", "1024x1536", "1536x1024"]},
        },
        "required": ["prompt"],
        "additionalProperties": False,
    },
    acp_kind="other",
    capability="fs_write",
)


MEDIA_SPECIALIST_SPEC = NativeToolSpec(
    name="media_specialist",
    description=("Create music or sound, edit an existing image or video, or generate a static GLB world scene "
                 "using a configured compatible media protocol. Only listed tasks are available. "
                 "Edits upload one workspace file; generation must not include a file. May charge money. "
                 "Crew approval is required. Saves a bounded artifact with SHA-256; no URL fetching, "
                 "retries, live simulation or remote control."),
    input_schema={"type": "object", "properties": {
        "task": {"type": "string", "enum": list(MEDIA_TASKS)},
        "prompt": {"type": "string", "minLength": 1, "maxLength": 4000},
        "model": {"type": "string", "maxLength": 200, "description": "Optional eligible provider/model ID."},
        "file_path": {"type": "string", "maxLength": 2048, "description": "Required for image/video editing; workspace only."},
        "expected_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$", "description": "Optional input file digest for editing."},
    }, "required": ["task", "prompt"], "additionalProperties": False},
    acp_kind="other", capability="fs_write",
)


TRANSCRIBE_AUDIO_SPEC = NativeToolSpec(
    name="transcribe_audio",
    description=(
        "Transcribe an existing audio file inside the current workspace with a configured "
        "OpenAI-compatible /audio/transcriptions model. Uploads audio to the selected endpoint "
        "(remote or local); may incur charges and requires explicit Crew approval. "
        "Optional expected_sha256 pins the exact bytes from a previous speech tool result, "
        "and prevents an unexpected upload if the file changed. No realtime conversation."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "file_path": {"type": "string", "description": "Existing workspace audio file (up to 12 MiB)."},
            "expected_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$",
                                "description": "Optional content digest from synthesize_speech; reject changed audio before uploading."},
            "model": {"type": "string", "description": "Optional eligible provider/model ID."},
            "language": {"type": "string", "description": "Optional 2-3 letter language code."},
        },
        "required": ["file_path"],
        "additionalProperties": False,
    },
    acp_kind="read",
    capability="fs_read",
)


SYNTHESIZE_SPEECH_SPEC = NativeToolSpec(
    name="synthesize_speech",
    description=("Generate speech using a configured /audio/speech or explicitly bound "
                 "Chat assistant-audio TTS protocol. Saves MP3/WAV in the workspace. This "
                 "paid network operation requires Crew approval; returns an output SHA-256 digest; no video or retries."),
    input_schema={"type": "object", "properties": {
        "text": {"type": "string", "minLength": 1, "maxLength": 2000},
        "model": {"type": "string", "description": "Optional eligible provider/model ID."},
        "voice": {"type": "string", "description": "Voice ID supported by the deployment. Omit only when its explicitly bound protocol permits a server default; BYO does not guess voices."},
        "format": {"type": "string", "enum": ["mp3", "wav"]},
    }, "required": ["text"], "additionalProperties": False},
    acp_kind="other", capability="fs_write",
)


VIDEO_TASK_SPEC = NativeToolSpec(
    name="video_task",
    description=(
        "Submit, poll, download or cancel a video using an explicitly bound async video protocol. "
        "SUBMIT MAY CHARGE MONEY: it first persists a local submission intent and never retries "
        "an unknown outcome. Status and download require a real saved remote job ID. "
        "All actions require Crew approval. Reconcile needs a user-confirmed remote ID. "
        "CMR image-to-video alone accepts an optional BYO-generated workspace reference_image_path. "
        "Pass the previous image result SHA-256 as expected_sha256 to pin its exact bytes. "
        "Other video protocols reject reference images. The BYO management UI is read-only."
    ),
    input_schema={"type": "object", "properties": {
        "action": {"type": "string", "enum": ["submit", "status", "download", "reconcile", "cancel"]},
        "prompt": {"type": "string", "maxLength": 4000},
        "model": {"type": "string", "description": "Optional eligible provider/model ID; otherwise use active Type."},
        "size": {"type": "string", "enum": ["1280x720", "720x1280"]},
        "seconds": {"type": "integer", "enum": [4, 8, 12]},
        "reference_image_path": {"type": "string", "maxLength": 2048,
                                 "description": "Optional path returned by generate_image or image editing; CMR image-to-video only."},
        "expected_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$",
                            "description": "Optional SHA-256 from the source image receipt; rejects changed bytes before submit."},
        "request_key": {"type": "string", "maxLength": 120,
                        "description": "Optional explicit regeneration nonce; leave empty for duplicate suppression."},
        "job_id": {"type": "string", "description": "Local BYO job ID returned by submit."},
        "remote_id": {"type": "string", "description": "For reconcile only: verified server Job ID from the Provider dashboard."},
    }, "required": ["action"], "additionalProperties": False},
    acp_kind="other", capability="fs_write",
)


STRUCTURED_EXTRACT_SPEC = NativeToolSpec(
    name="extract_structured",
    description=(
        "Extract a strict JSON object from supplied text via a separately configured "
        "Chat model with native JSON Schema encoding. This is a potentially paid "
        "network call requiring fresh KiroCrew approval. Result passes local schema "
        "validation only; it is not fact-checked. No implicit file read or write."
    ),
    input_schema={"type": "object", "properties": {
        "text": {"type": "string", "minLength": 1, "maxLength": 12000},
        "schema": {"type": "object", "description": "Strict bounded JSON Schema for an object result."},
        "name": {"type": "string", "description": "Optional result schema name."},
        "model": {"type": "string", "description": "Optional eligible provider/model ID."},
    }, "required": ["text", "schema"], "additionalProperties": False},
    acp_kind="other", capability="fs_read",
)


TEXT_CONSULT_SPEC = NativeToolSpec(
    name="consult_text",
    description=("Ask an eligible non-Agent text specialist for a second opinion, analysis, "
                 "translation, summary or code reasoning using only the supplied prompt. "
                 "Use only when additional expertise is useful. Sends text to a separately "
                 "configured model and may incur charges; requires Crew approval. "
                 "No file access, tools, Agent creation or verified-quality guarantee."),
    input_schema={"type": "object", "properties": {
        "prompt": {"type": "string", "minLength": 1, "maxLength": 12000},
        "task": {"type": "string", "enum": list(TEXT_CONSULT_TASKS)},
        "model": {"type": "string", "description": "Optional eligible specialist model ID."},
    }, "required": ["prompt"], "additionalProperties": False},
    acp_kind="other", capability="specialist",
)


VISION_ANALYZE_SPEC = NativeToolSpec(
    name="analyze_image",
    description=("Analyze a PNG, JPEG or WebP image inside the current workspace using a "
                 "separately configured vision-capable Chat model. OCR or general image understanding; "
                 "the result is not guaranteed accurate. Uploads the image to a remote or local "
                 "provider and may incur charges; requires fresh Crew approval. Pin a previous image result with expected_sha256. No realtime/video runtime."),
    input_schema={"type": "object", "properties": {
        "file_path": {"type": "string", "description": "Existing image file in current workspace."},
        "prompt": {"type": "string", "minLength": 1, "maxLength": 4000},
        "mode": {"type": "string", "enum": ["describe", "ocr"]},
        "model": {"type": "string", "description": "Optional eligible vision-chat model ID."},
        "expected_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$",
                            "description": "Optional source image digest; rejects changed bytes before analysis."},
    }, "required": ["file_path", "prompt"], "additionalProperties": False},
    acp_kind="read", capability="fs_read",
)


SPECS = (SEMANTIC_SEARCH_SPEC, IMAGE_GENERATE_SPEC, MEDIA_SPECIALIST_SPEC, TRANSCRIBE_AUDIO_SPEC, SYNTHESIZE_SPEECH_SPEC, VIDEO_TASK_SPEC, STRUCTURED_EXTRACT_SPEC, TEXT_CONSULT_SPEC, VISION_ANALYZE_SPEC,)
