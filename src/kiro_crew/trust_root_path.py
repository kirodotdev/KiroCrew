"""Where the SEL trust-root key file sits, readable without importing the log.

``sel_trust_root`` creates the key at ``<SEL directory>/trust/sel_hmac.key``
from the names defined here, and ``sel.sel_hmac_key_path`` names it for every
dependent protocol. In a process that never imported ``kiro_crew.sel`` there is
no live log, and that accessor's answer is its default. A bridging MCP stub is
such a process: it only VERIFIES signed identity mappings, so
``session_pid_sig`` joins the same default from these names there, instead of
loading the log's writer, reader and rotation code into every stub.

Imports nothing, so any module can read it.
"""

from __future__ import annotations

_HMAC_KEY_FILE = "sel_hmac.key"


# Dedicated trust-root subdirectory (owner-only, 0o700) holding the HMAC key.
# The key must not live NEXT TO the log it signs: an actor with write access to
# the log directory could otherwise read the key, rewrite security_events.jsonl,
# and re-sign a clean-looking chain that verify_integrity() accepts. A legacy
# key at ``<config_dir>/sel_hmac.key`` is migrated in atomically (same bytes, so
# every existing chain still verifies) — see
# ``sel_trust_root._load_or_create_hmac_key``.
_TRUST_SUBDIR = "trust"
