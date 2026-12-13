"""Stable capability-edit revision digest for manual BYO changes.

Kept to validate optimistic concurrency against existing model edit revisions.
The former AI proposal importer and its write endpoints were removed.
"""
from __future__ import annotations
import json
from typing import Any

def _review_revision(raw_model: dict[str, Any], provider: dict[str, Any], *, credential_record: str | None = None) -> str:
    """Optimistic concurrency token: do not overwrite later user changes."""
    import hashlib
    state = {"manual":raw_model.get("manual_capabilities"),"profile":raw_model.get("profile_notes"),
             "display_name":raw_model.get("display_name"),
             "hidden":str(raw_model.get("id") or "") in {mid for mid in (provider.get("hidden_model_ids") if isinstance(provider.get("hidden_model_ids"), list) else []) if isinstance(mid, str)},
             "revision":provider.get("connection_revision"),"credential":provider.get("credential_ref"),
             "endpoint":provider.get("base_url"),"model":raw_model.get("invocation_target") or raw_model.get("id"),
             "connection_settings":{key: provider.get(key) for key in ("headers", "extra_body", "chat_completions_path", "type")},
             "credential_digest":hashlib.sha256((credential_record or "").encode()).hexdigest() if credential_record is not None else None}
    return hashlib.sha256(json.dumps(state,sort_keys=True,ensure_ascii=False,default=str).encode()).hexdigest()

