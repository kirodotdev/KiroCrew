"""Built-in security controls — deny list, sensitive path protection, and audit scanning."""

from __future__ import annotations

import asyncio
import base64
import bisect
import fnmatch
import hashlib as _hashlib
import importlib
import ipaddress
import json
import logging
import math
import os
import re
import shlex
import socket
import string
import sys
import threading
import time
import unicodedata
import uuid
from collections import Counter
from collections.abc import Sequence
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, NamedTuple
from urllib.parse import parse_qs, unquote, unquote_plus, urlparse

from kiro_crew.credential_patterns import AWS_KEY_ID, JWT_MULTI_SEGMENT
from kiro_crew.executors import (
    _MAX_PATH_RESOLVE_WORKERS,
    path_resolve_executor,
)
from kiro_crew.identity_stores import (
    AUTH_SQLITE_DB,
    AUTH_SQLITE_SIDECAR_SUFFIXES,
    fenced_home_dirs,
)
from kiro_crew.memory_stores import (
    DEFAULT_MEMORY_STORE,
    MEMORY_STORES_DIR_NAME,
)
from kiro_crew.memory_stores import declared_store_names as memory_stores_declared_names
from kiro_crew.memory_stores import (
    named_store_of_db,
    resolve_store_path,
)
from kiro_crew.sel import SecurityEvent
from kiro_crew.trust_patterns import ENV_ASSIGNMENT_RE

if TYPE_CHECKING:
    from typing import Any

    from . import (  # noqa: F401
        argv_floor,
        argv_rules,
        denied_rules,
        diagnostics,
        exfil,
        helpers,
        inline_payload,
        paths,
        redaction,
        rm_floor,
        s3_direction,
        shell_normalizer,
        stream_aws_anchor,
        vocabulary,
    )

#: Submodules this package once imported eagerly, served as attributes on first use.
#: Each helper server holds ``kiro_crew.security`` for its whole life, and most of them
#: never run a command gate, so loading every gate's graph at import cost ~1 MB per
#: server. ``security.paths`` still answers: ``__getattr__`` imports the submodule on
#: the first read, and the import system binds it here, so later reads never get there.
_ON_FIRST_USE: frozenset[str] = frozenset(
    {
        "argv_floor",
        "argv_rules",
        "denied_rules",
        "diagnostics",
        "exfil",
        "helpers",
        "inline_payload",
        "paths",
        "redaction",
        "rm_floor",
        "s3_direction",
        "shell_normalizer",
        "stream_aws_anchor",
        "vocabulary",
    }
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Facade machinery
# ---------------------------------------------------------------------------
# The security controls are split by responsibility across submodules of this
# package, and ``kiro_crew.security`` stays the only import path: every name a
# submodule owns is re-exported here, private helpers included, because callers
# and tests reach them as attributes of the package and patch them by dotted
# string. Two properties have to hold for that to keep being true after a name
# moves out of this file.
#
# 1. A read here answers with the object the owning submodule holds. Resolving it
#    through the owner on each access is what makes that true by construction
#    rather than by a copy that agrees at import and can drift afterwards. The
#    frozen list in ``_exports`` is what keeps the set of names checkable.
# 2. Setting the attribute HERE reaches the owning submodule. A caller inside
#    that submodule resolves the name through its own globals, so a patch
#    applied only here would leave it running the unpatched object -- the test
#    passes while testing nothing. ``_ReExportModule`` below is what closes that,
#    so every existing patch site stays as written.
#
# Both halves resolve the owner through ``_submodule``, which reads ``sys.modules`` first and
# calls ``importlib.import_module`` only on a miss.  That leaves one place a value lives (the
# owner's namespace) and one place a module lives (``sys.modules``), so neither half has a
# second copy to keep in step.
#
# The table below is grouped by owning submodule, groups in alphabetical order, and a name belongs
# to the submodule that DEFINES it, or, for the mirror facades ``argv_floor``, ``denied_rules``,
# ``exfil``, ``paths`` and ``redaction``, to the facade that serves it from its owner. Names
# imported for this module's own use from outside the package -- the standard library and other
# ``kiro_crew`` modules -- are not in the table: no submodule owns them, so there is no owner to
# resolve them through, and they stay ordinary attributes of this module. Two outside names are
# the exception: ``SecurityEventLog`` and ``maintenance_executor`` belong to ``deny_gate``, whose
# audit emitters are the only readers of the binding this module held, so a patch written here
# reaches the module those readers run in (``exfil_oauth`` imports its own ``SecurityEventLog``).

#: Re-exported name -> the submodule that DEFINES it, or the mirror facade that serves it from
#: its owner and keeps every binding of it one object. Read from here by ``__getattr__``, so
#: the facade binds none of these names in its own namespace.
_EXPORTS: dict[str, str] = {
    # argv_floor
    "_AMBIGUOUS_REFS": "argv_floor",
    "_AMBIGUOUS_REFSPEC_RE": "argv_floor",
    "_DEV_MODE_CONFIRM_FLAG": "argv_floor",
    "_EXPANSION_DEFAULT_RE": "argv_floor",
    "_GIT_ARG_FLAGS": "argv_floor",
    "_GIT_PUBLISH_DENY_LABEL": "argv_floor",
    "_GIT_PUBLISH_GLUE_RE": "argv_floor",
    "_GIT_PUBLISH_RE": "argv_floor",
    "_GIT_PUBLISH_SUBST_PROGRAM_RE": "argv_floor",
    "_HOSTNAME_SUBSTITUTION_HINTS": "argv_floor",
    "_HOSTNAME_VARIABLE_FORMS": "argv_floor",
    "_LOOPBACK_HOST_NAMES": "argv_floor",
    "_PROCESS_SUBSTITUTION_SAFE_CHARS": "argv_floor",
    "_PROTECTED_BRANCHES": "argv_floor",
    "_PUSH_ALL_BRANCHES_OPTS": "argv_floor",
    "_PUSH_NO_VALUE_OPTS": "argv_floor",
    "_PUSH_NO_VALUE_SHORTS": "argv_floor",
    "_PUSH_REPO_OPTS": "argv_floor",
    "_PUSH_VALUE_OPTS": "argv_floor",
    "_PUSH_VALUE_SHORTS": "argv_floor",
    "_QUOTED_SEP_SENTINELS": "argv_floor",
    "_RAW_ASSIGNMENT_RE": "argv_floor",
    "_RSYNC_RSH_ASSIGN_RE": "argv_floor",
    "_SELF_CLOUD_DESTRUCTIVE_VERBS": "argv_floor",
    "_SELF_FLOOR_MACHINERY_RE": "argv_floor",
    "_SELF_FLOOR_NAME_HINT_RE": "argv_floor",
    "_SELF_FLOOR_QUOTE_JUNK_RE": "argv_floor",
    "_SELF_GRANTS_OWNER_VERBS": "argv_floor",
    "_SELF_IMPORT_RE": "argv_floor",
    "_SELF_MODULE_SPELLINGS": "argv_floor",
    "_SHELL_RESERVED_WORDS": "argv_floor",
    "_SSH_COMMAND_OPTION_KEYS": "argv_floor",
    "_SSH_FAMILY_VERBS": "argv_floor",
    "_SSH_FORWARD_OPT_LETTERS": "argv_floor",
    "_SSH_ROUTING_OPTION_KEYS": "argv_floor",
    "_SelfModuleScan": "argv_floor",
    "_bare_kill_raw_bodies": "argv_floor",
    "_git_publish_floor_tags": "argv_floor",
    "_git_push_args": "argv_floor",
    "_host_is_self": "argv_floor",
    "_is_credential_mint": "argv_floor",
    "_is_dev_mode_out_of_root_confirm": "argv_floor",
    "_is_git_publish": "argv_floor",
    "_is_git_push_via_normalizer": "argv_floor",
    "_is_kill_by_name_program": "argv_floor",
    "_is_push_to_protected_branch": "argv_floor",
    "_is_self_cloud_destructive": "argv_floor",
    "_is_self_cron_remove": "argv_floor",
    "_is_self_grants_approve": "argv_floor",
    "_is_self_gateway_restart": "argv_floor",
    "_is_self_kill": "argv_floor",
    "_is_self_module_flag": "argv_floor",
    "_is_self_module_invocation": "argv_floor",
    "_is_self_restart": "argv_floor",
    "_is_self_service_disable": "argv_floor",
    "_is_self_service_uninstall": "argv_floor",
    "_is_self_skills_authority_retire": "argv_floor",
    "_is_self_stop": "argv_floor",
    "_is_self_update": "argv_floor",
    "_is_git_tar_to_self": "argv_floor",
    "_is_ssh_to_self": "argv_floor",
    "_kill_prefix_keeps_anchor": "argv_floor",
    "_mask_quoted_separators": "argv_floor",
    "_matches_self_subcommand": "argv_floor",
    "_normalize_ref": "argv_floor",
    "_operand_targets_self": "argv_floor",
    "_operands_lead_with": "argv_floor",
    "_own_host_names": "argv_floor",
    "_own_host_seed": "argv_floor",
    "_own_interface_addresses": "argv_floor",
    "_process_substitution_word_is_opaque": "argv_floor",
    "_proxyjump_value_targets_self": "argv_floor",
    "_push_segment_targets_protected": "argv_floor",
    "_resolve_own_host_names": "argv_floor",
    "_resolve_own_host_names_into_cache": "argv_floor",
    "_routing_option_key_value_targets_self": "argv_floor",
    "_routing_option_value_targets_self": "argv_floor",
    "_self_cli_operands": "argv_floor",
    "_self_floor_can_fire": "argv_floor",
    "_self_kill_span": "argv_floor",
    "_self_module_flag_scan": "argv_floor",
    "_self_module_name_index": "argv_floor",
    "_self_program_index": "argv_floor",
    "_self_token_frames": "argv_floor",
    "_shell_payload_sources": "argv_floor",
    "_ssh_family_verb": "argv_floor",
    "_static_substitution_output": "argv_floor",
    "_unmask_separators": "argv_floor",
    # denied_rules
    "BUILTIN_DENIED_RULES": "denied_rules",
    "BUILTIN_DENY_PATTERNS": "denied_rules",
    "DENY_REASON_MATCH_PREFIX": "denied_rules",
    "DENY_REASON_PREFIX": "denied_rules",
    "DeniedCommandRule": "denied_rules",
    "SUSPICIOUS_BASH_PATTERNS": "denied_rules",
    "_AWS_SECRET_VAR_NAMES": "denied_rules",
    "_AWS_SECRET_WORDS": "denied_rules",
    "_AWS_SECRET_WORD_PREFIXES": "denied_rules",
    "_AWS_VAR_SELECTOR": "denied_rules",
    "_DANGEROUS_AWS_FLAG_RUN": "denied_rules",
    "_DENY_EXCEPTIONS": "denied_rules",
    "_DENY_FALLBACK_SCAN_MAX_CHARS": "denied_rules",
    "_DENY_MATCHER_CACHE": "denied_rules",
    "_DenyMatcher": "denied_rules",
    "_ENV_CRED_DENIAL_REASON": "denied_rules",
    "_ENV_CRED_PATTERNS": "denied_rules",
    "_ENV_CRED_SHARED_RULES": "denied_rules",
    "_ENV_CRED_SHARED_RULE_IDS": "denied_rules",
    "_ENV_DUMP_GREP_AWS_PATTERN": "denied_rules",
    "_ENV_DUMP_VERBS": "denied_rules",
    "_FLOOR_ENFORCED_RULE_IDS": "denied_rules",
    "_GIT_PUBLISH_FLOOR_BY_ID": "denied_rules",
    "_GIT_PUBLISH_FLOOR_NOTES": "denied_rules",
    "_GIT_PUBLISH_RULES": "denied_rules",
    "_GIT_PUBLISH_RULE_CATEGORY": "denied_rules",
    "_GIT_PUBLISH_RULE_PATTERNS": "denied_rules",
    "_GIT_PUBLISH_UNGATED": "denied_rules",
    "_GIT_PUBLISH_UNGATED_RULE_IDS": "denied_rules",
    "_INERT_SEARCH_GLOBS": "denied_rules",
    "_INERT_SEARCH_VERBS": "denied_rules",
    "_INTERPRETER_RULE_IDS": "denied_rules",
    "_INTERPRETER_RULE_PATTERNS": "denied_rules",
    "_LEGACY_RULE_ID_BY_PATTERN": "denied_rules",
    "_LINEARIZED_AWS_FLAG_RUN": "denied_rules",
    "_LITERAL_CONCAT_RE": "denied_rules",
    "_PRINTENV_AWS_SECRET_PATTERN": "denied_rules",
    "_RULES_BY_ID": "denied_rules",
    "_RULE_ID_BY_PATTERN": "denied_rules",
    "_SELF_PROTECTION_FLOOR_BY_ID": "denied_rules",
    "_SELF_PROTECTION_FLOOR_NOTES": "denied_rules",
    "_SELF_PROTECTION_FLOOR_PATTERNS": "denied_rules",
    "_SELF_PROTECTION_FLOOR_RULE_IDS": "denied_rules",
    "_SELF_PROTECTION_UNGATED_FLOOR_IDS": "denied_rules",
    "_aws_secret_word_prefix_alternation": "denied_rules",
    "_check_env_credential_access": "denied_rules",
    "_deny_matcher": "denied_rules",
    "_deny_pattern_matches": "denied_rules",
    "_deny_reason": "denied_rules",
    "_exception_eligible": "denied_rules",
    "_frags_can_underconsume": "denied_rules",
    "_has_top_level_alternation": "denied_rules",
    "_linearize_deny_pattern": "denied_rules",
    "_matches_full_input": "denied_rules",
    "_polynomial_backtracking_prone": "denied_rules",
    "_redos_prone": "denied_rules",
    "_resolved_pin_ids": "denied_rules",
    "_rule_id_for_pattern": "denied_rules",
    "_split_deny_frags": "denied_rules",
    "builtin_denied_rules": "denied_rules",
    "catalog_effective_denied": "denied_rules",
    "compute_effective_denied": "denied_rules",
    "default_effective_denied": "denied_rules",
    "edition_denied_rules": "denied_rules",
    "enabled_rule_ids": "denied_rules",
    "floor_enforced_builtin_command_ids": "denied_rules",
    "is_safe_user_regex": "denied_rules",
    "owner_enabled_rule_ids": "denied_rules",
    "pinned_builtin_command_ids": "denied_rules",
    "pinned_builtin_command_ids_for_snapshot": "denied_rules",
    "unloadable_profile_pin_ids": "denied_rules",
    # deny_gate
    "SecurityEventLog": "deny_gate",
    "_FORMAT_SPEC_RE": "deny_gate",
    "_INTERP_BINDING_RE": "deny_gate",
    "_INTERP_IDENT_RE": "deny_gate",
    "_PERCENT_FORMAT_RE": "deny_gate",
    "_QUOTED_FRAGMENT_RE": "deny_gate",
    "_collapse_percent_format": "deny_gate",
    "_deny_pattern_passes": "deny_gate",
    "_deny_segment_views": "deny_gate",
    "_emit_deny_event": "deny_gate",
    "_emit_deny_exception_event": "deny_gate",
    "_emit_push_allow_event": "deny_gate",
    "_inline_interpreter_bindings": "deny_gate",
    "_schedule_push_allow_audit": "deny_gate",
    "_split_segments": "deny_gate",
    "audit_injection_dropped": "deny_gate",
    "is_denied": "deny_gate",
    "is_denied_synthesized_target": "deny_gate",
    "maintenance_executor": "deny_gate",
    "would_deny": "deny_gate",
    # diagnostics
    "REFUSAL_DIAGNOSTIC_PREFIX": "diagnostics",
    "RefusalDiagnostic": "diagnostics",
    "RefusalSpanShape": "diagnostics",
    "annotate_refusal": "diagnostics",
    "refusal_diagnostic": "diagnostics",
    "refusal_span_shape": "diagnostics",
    # display_safety
    "BINARY_MIME_ALLOWLIST": "display_safety",
    "_SANITIZED_OAUTH_HOST_MAX_LEN": "display_safety",
    "_SANITIZED_OAUTH_PATH_MAX_LEN": "display_safety",
    "_contains_format_characters": "display_safety",
    "_oauth_component_is_unsafe": "display_safety",
    "sanitized_oauth_endpoint": "display_safety",
    "sanitized_oauth_endpoint_display": "display_safety",
    # exfil
    "OAuthUrlCredentialDiagnostic": "exfil",
    "OAuthUrlShapeProfile": "exfil",
    "_BASH_EXFIL_PATTERNS": "exfil",
    "_BASH_EXFIL_RES": "exfil",
    "_BASH_EXFIL_ROW_DISCRIMINATORS": "exfil",
    "_BASH_EXFIL_RULE_BY_LABEL": "exfil",
    "_BASH_EXFIL_RULE_BY_PATTERN": "exfil",
    "_CREDENTIAL_RE": "exfil",
    "_ENDPOINT_EXTENSION_CAP": "exfil",
    "_ENDPOINT_EXTENSION_ENTRIES_KEY": "exfil",
    "_EXFIL_PATTERNS": "exfil",
    "_EXFIL_PERCENT_RE": "exfil",
    "_EXFIL_QUERY_MIN_LEN": "exfil",
    "_HARD_CREDENTIAL_RE": "exfil",
    "_IMDS_IP": "exfil",
    "_IMDS_IPV6": "exfil",
    "_IP_CANDIDATE_RE": "exfil",
    "_IP_COMPONENT": "exfil",
    "_MAX_URL_DECODE_PASSES": "exfil",
    "_OAUTH_AUTHORIZATION_ENDPOINTS": "exfil",
    "_OAUTH_DIAGNOSTIC_PARAMETER_RE": "exfil",
    "_OAUTH_ENTROPY_QUERY_PARAMS": "exfil",
    "_OAUTH_EXTENSION_AUDITED": "exfil",
    "_OAUTH_EXTENSION_HOST_RE": "exfil",
    "_OAUTH_EXTENSION_MEMO": "exfil",
    "_OAUTH_EXTENSION_PATH_BAD": "exfil",
    "_OAUTH_EXTENSION_PATH_MAX_LEN": "exfil",
    "_OAUTH_QUERY_PARAMS": "exfil",
    "_OAUTH_S256_CHALLENGE_RE": "exfil",
    "_OAUTH_URL_SYMBOLS": "exfil",
    "_S3_PRESIGNED_PARAMS": "exfil",
    "_S3_PRESIGNED_RE": "exfil",
    "_SIGNATURE_RE": "exfil",
    "_SLACK_APP_CREATE_PARAMS": "exfil",
    "_STRUCTURAL_VALIDATORS": "exfil",
    "_STS_TOKEN_RE": "exfil",
    "_URL_RE": "exfil",
    "_approved_oauth_authorization_endpoint": "exfil",
    "_check_imds_access": "exfil",
    "_emit_oauth_extension_used_event": "exfil",
    "_exempt_exact_hosts": "exfil",
    "_exfil_exempt_hosts": "exfil",
    "_exfil_rule_id_for_match": "exfil",
    "_exfil_url_warning": "exfil",
    "_is_safe_presigned": "exfil",
    "_kirocrew_slack_app_link_alias": "exfil",
    "_load_operator_oauth_endpoints": "exfil",
    "_oauth_char_class": "exfil",
    "_oauth_credential_scan_target": "exfil",
    "_oauth_diagnostic": "exfil",
    "_oauth_entropy_form_is_protocol_shaped": "exfil",
    "_oauth_entropy_value_is_protocol_shaped": "exfil",
    "_oauth_query_diagnostic": "exfil",
    "_oauth_shape_profile": "exfil",
    "_oauth_url_payload_diagnostic": "exfil",
    "_safe_oauth_parameter_name": "exfil",
    "_slack_manifest_payload_re": "exfil",
    "_slack_manifest_re_slot": "exfil",
    "_valid_oauth_extension_path": "exfil",
    "_validate_operator_oauth_entries": "exfil",
    "audit_bash_exfiltration": "exfil",
    "canonicalize_ip": "exfil",
    "diagnose_oauth_url_credential": "exfil",
    "exfil_query_min_len": "exfil",
    "oauth_rejection_is_endpoint_exemptible": "exfil",
    "oauth_url_contains_credential": "exfil",
    "record_discovered_oauth_endpoint": "exfil",
    "redact_exfiltration_urls": "exfil",
    "redact_exfiltration_urls_then_credentials": "exfil",
    "refuses": "exfil",
    "scan_exfiltration_urls": "exfil",
    # helpers
    "_RLIMIT_DEFAULTS": "helpers",
    "_bias_child_oom_score": "helpers",
    "_contains_injection": "helpers",
    "_resource": "helpers",
    "apply_resource_limits": "helpers",
    "contains_injection": "helpers",
    "resource_limit_spec": "helpers",
    # inline_payload
    "_INLINE_DYNAMIC_EXEC_RE": "inline_payload",
    "_has_self_importing_inline_program": "inline_payload",
    "_inline_payload_reaches_cli": "inline_payload",
    # memory_audit
    "LESSONS_UNAUDITABLE": "memory_audit",
    "LESSON_FINDING_TYPE": "memory_audit",
    "STORE_UNAUDITABLE": "memory_audit",
    "_MEMORY_AUDIT_EPISODIC_LIMIT": "memory_audit",
    "_MEMORY_AUDIT_VALUE_CHARS": "memory_audit",
    "_lessons_files_to_scan": "memory_audit",
    "_memory_audit_matches": "memory_audit",
    "_memory_stores_to_scan": "memory_audit",
    "_scan_lessons_tier": "memory_audit",
    "_scan_memory_record_history": "memory_audit",
    "_scan_memory_store": "memory_audit",
    "_scan_store_lessons": "memory_audit",
    "_unauditable_finding": "memory_audit",
    "_unauditable_lessons_finding": "memory_audit",
    "audit_bash_command": "memory_audit",
    "scan_history": "memory_audit",
    "scan_memory": "memory_audit",
    "should_record_observe_history": "memory_audit",
    # paths
    "DENIED_ROOT_PARTS": "paths",
    "MAX_SCANNABLE_COMMAND_CHARS": "paths",
    "MAX_SCANNABLE_SOURCE_BODY_CHARS": "paths",
    "PathResolutionStalled": "paths",
    "UNVERIFIABLE_PATH_PREFIX": "paths",
    "_BuiltTargets": "paths",
    "_CREW_HOME_PREFIXES": "paths",
    "_CREW_SECRET_LEAVES": "paths",
    "_HOME_TARGETS_TTL_COST_RATIO": "paths",
    "_HOME_TARGETS_TTL_MAX_SECS": "paths",
    "_HOME_TARGETS_TTL_SECS": "paths",
    "_KEYSTONE_ARTIFACT_PARENTS": "paths",
    "_KEYSTONE_ARTIFACT_SUFFIXES": "paths",
    "_KIRO_AGENTS_DIR": "paths",
    "_ON_WINDOWS": "paths",
    "_OVERRIDE_ANCHORED_LEAVES": "paths",
    "_OVERRIDE_ROOT_ENVS": "paths",
    "_PATH_RESOLVE_COOLDOWN_MAX_SECS": "paths",
    "_PATH_RESOLVE_COOLDOWN_SECS": "paths",
    "_PATH_RESOLVE_TIMEOUT_SECS": "paths",
    "_ResolvedRoots": "paths",
    "_SENSITIVE_HOME_DIRS": "paths",
    "_TTL_COST_RATIO_ENV": "paths",
    "_TTL_MAX_SECS_ENV": "paths",
    "_UNC_PREFIX_RE": "paths",
    "_WRITE_PROTECTED_HOME_PATHS": "paths",
    "_candidate_forms": "paths",
    "_env_float": "paths",
    "_expanded_env_root": "paths",
    "_home_dir_targets": "paths",
    "_home_dir_targets_uncached": "paths",
    "_home_targets_cache": "paths",
    "_home_targets_ttl": "paths",
    "_is_keystone_publish_artifact": "paths",
    "_is_unc_path": "paths",
    "_lexical_root": "paths",
    "_mark_stalled": "paths",
    "_oversize_refusal": "paths",
    "_path_in_home_dirs": "paths",
    "_path_resolve_clock": "paths",
    "_path_resolve_degraded": "paths",
    "_path_resolve_lock": "paths",
    "_realpath_or_none": "paths",
    "_rebuild_targets_bounded": "paths",
    "_resolve_root_anchors": "paths",
    "_resolved_env_root": "paths",
    "_resolved_forms_bounded": "paths",
    "_resolved_root_key": "paths",
    "_resolved_spellings": "paths",
    "_run_resolution_bounded": "paths",
    "_stall_prefix": "paths",
    "as_written_refusal": "paths",
    "caller_canonicalised": "paths",
    "canonical_path_refusal": "paths",
    "credential_rule_targets": "paths",
    "crew_home_prefixes": "paths",
    "gate_expands_spelling": "paths",
    "is_sensitive_bash_command": "paths",
    "is_sensitive_canonical_path": "paths",
    "is_sensitive_path": "paths",
    "is_sensitive_resolved_path": "paths",
    "is_sensitive_write_path": "paths",
    "is_unverifiable_path_refusal": "paths",
    "path_contains_sensitive": "paths",
    "read_gate_disk_targets": "disk_targets",
    "sandbox_credential_targets": "paths",
    "sensitive_home_dirs": "paths",
    "sensitive_path_refusal": "paths",
    "sensitive_write_path_refusal": "paths",
    "write_protected_home_paths": "paths",
    "write_protected_home_targets": "paths",
    # redaction
    "CREDENTIAL_REDACTION_TAGS": "redaction",
    "REDACTED_CREDENTIAL_TAG": "redaction",
    "_B64_CHUNK_RE": "redaction",
    "_BARE_SECRET_RUN_RE": "redaction",
    "_CREDENTIAL_PATTERNS": "redaction",
    "_CREDENTIAL_PREFILTER_AUTHORIZATION_RE": "redaction",
    "_CREDENTIAL_PREFILTER_DISCORD_RE": "redaction",
    "_CREDENTIAL_PREFILTER_GH_RE": "redaction",
    "_CREDENTIAL_PREFILTER_LITERALS": "redaction",
    "_CREDENTIAL_PREFILTER_TELEGRAM_RE": "redaction",
    "_CREDENTIAL_PREFILTER_URI_RE": "redaction",
    "_ENTROPY_TERMS_KEY_LEN": "redaction",
    "_HEX_ONLY_RE": "redaction",
    "_LOCAL_PATH_PLACEHOLDER": "redaction",
    "_LOCAL_PATH_RE": "redaction",
    "_PREFILTER_MIN_LEN": "redaction",
    "_PRINTABLE_BYTES": "redaction",
    "_REDACTED_CREDENTIAL_TAG": "redaction",
    "_REDACTED_ENCODED_CREDENTIAL_TAG": "redaction",
    "_SECRET_ENTROPY_MIN": "redaction",
    "_SECRET_KEY_LEN": "redaction",
    "_SECRET_MAX_LOWER_RUN": "redaction",
    "_SECRET_MAX_SLASHES": "redaction",
    "_SECRET_MAX_VOWEL_RATIO": "redaction",
    "_SECRET_PRINTABLE_DECODE_RATIO": "redaction",
    "_TOKEN_PARAM_PARTIAL_RE": "redaction",
    "_TOKEN_PARAM_RE": "redaction",
    "_TOKEN_PARAM_VALUE_CLASS": "redaction",
    "_VOWELS": "redaction",
    "_contains_bare_secret": "redaction",
    "_contains_fixed_credential": "redaction",
    "_decode_b64_chunk": "redaction",
    "_decode_b64_safe": "redaction",
    "_decodes_to_printable_text": "redaction",
    "_has_all_three_char_classes": "redaction",
    "_looks_like_secret_key": "redaction",
    "_lowercase_run_exceeds": "redaction",
    "_might_contain_credential": "redaction",
    "_shannon_entropy": "redaction",
    "_text_contains_bare_secret": "redaction",
    "_vowel_ratio": "redaction",
    "get_credential_patterns": "redaction",
    "iter_credential_matches": "redaction",
    "redact_credentials": "redaction",
    "redact_local_paths": "redaction",
    "redact_path_segments": "redaction",
    # shell_normalizer
    "_FUNC_DEF_RE": "shell_normalizer",
    "_SCRIPT_EXECUTES_RE": "shell_normalizer",
    "_argv_programs": "shell_normalizer",
    "_data_consumer_command_disqualified": "shell_normalizer",
    "_data_consumer_exempt": "shell_normalizer",
    "_decode_shell_quoted_literals": "shell_normalizer",
    "_is_mint_verb": "shell_normalizer",
    "_is_not_double_dash": "shell_normalizer",
    "_is_self_program": "shell_normalizer",
    "_is_shell_command_flag": "shell_normalizer",
    "_mint_verb_in_substitution": "shell_normalizer",
    "_nested_shell_payloads": "shell_normalizer",
    "_next_stop_indexes": "shell_normalizer",
    "_normalize_operand": "shell_normalizer",
    "_output_redirect_scan": "shell_normalizer",
    "_pipes_into_evaluator": "shell_normalizer",
    "_program_basename": "shell_normalizer",
    "_python_reads_stdin": "shell_normalizer",
    "_resolve_function_aliases": "shell_normalizer",
    "_resolve_local_assignments": "shell_normalizer",
    "_self_tokens": "shell_normalizer",
    "_shell_payload_walk": "shell_normalizer",
    "_shell_tokens": "shell_normalizer",
    "_xargs_reconstructed_command": "shell_normalizer",
    "normalize_shell_command": "shell_normalizer",
    # shell_normalizer_escapes
    "_ANSI_C_LITERAL_ESCAPES": "shell_normalizer_escapes",
    "_ANSI_C_NUMERIC_ESCAPE_RE": "shell_normalizer_escapes",
    "_ANSI_C_QUOTE_RE": "shell_normalizer_escapes",
    "_ANSI_C_SPACE_ESCAPES": "shell_normalizer_escapes",
    "_NUMERIC_ESCAPE_RE": "shell_normalizer_escapes",
    "_PRINTF_ESCAPES": "shell_normalizer_escapes",
    "_decode_ansi_c_body": "shell_normalizer_escapes",
    "_decode_printf_escapes": "shell_normalizer_escapes",
    "_escape_code_is_inert": "shell_normalizer_escapes",
    "_numeric_escape_char": "shell_normalizer_escapes",
    "_numeric_escape_code": "shell_normalizer_escapes",
    # shell_normalizer_globs
    "_GLOB_CHARS_RE": "shell_normalizer_globs",
    "_glob_could_expand_to": "shell_normalizer_globs",
    "_glob_to_regex": "shell_normalizer_globs",
    # shell_normalizer_programs
    "_DATA_CONSUMER_PROGRAMS": "shell_normalizer_programs",
    "_ENV_SPLIT_PROGRAMS": "shell_normalizer_programs",
    "_NESTED_SHELL_PROGRAMS": "shell_normalizer_programs",
    "_NESTED_SHELL_VERBS": "shell_normalizer_programs",
    "_PYTHON_INLINE_PROGRAM_FLAGS": "shell_normalizer_programs",
    "_PYTHON_OPERAND_FLAGS": "shell_normalizer_programs",
    "_PYTHON_PROGRAM_RE": "shell_normalizer_programs",
    # shell_normalizer_redirects
    "_ARRAY_ASSIGN_RE": "shell_normalizer_redirects",
    "_ARRAY_EXPAND_RE": "shell_normalizer_redirects",
    "_CARRIER_SPLIT_WINDOW": "shell_normalizer_redirects",
    "_OUTPUT_REDIRECT_RE": "shell_normalizer_redirects",
    "_REDIRECT_START_RE": "shell_normalizer_redirects",
    "_SHELL_COMMAND_FLAG_RE": "shell_normalizer_redirects",
    "_SHELL_COMMAND_GLUED_RE": "shell_normalizer_redirects",
    "_array_assignments": "shell_normalizer_redirects",
    "_glued_shell_command_payload": "shell_normalizer_redirects",
    "_here_string_payload": "shell_normalizer_redirects",
    "_heredoc_marker": "shell_normalizer_redirects",
    "_is_env_split_flag": "shell_normalizer_redirects",
    "_is_glued_shell_command_token": "shell_normalizer_redirects",
    "_is_herestring_token": "shell_normalizer_redirects",
    "_operand_span_end": "shell_normalizer_redirects",
    "_redirect_glue_point": "shell_normalizer_redirects",
    "_sed_exec_replacement": "shell_normalizer_redirects",
    "_shell_c_carrier_glued": "shell_normalizer_redirects",
    "_shell_c_carrier_payloads": "shell_normalizer_redirects",
    "_stdin_program_text": "shell_normalizer_redirects",
    "_stdin_redirect_carriers": "shell_normalizer_redirects",
    # shell_normalizer_values
    "_INDIRECT_VAR_USE_RE": "shell_normalizer_values",
    "_PARAM_TRANSFORM_RE": "shell_normalizer_values",
    "_protected_name_in_substitution": "shell_normalizer_values",
    # shell_normalizer_walk
    "_AMBIGUOUS_EXPANSION_RE": "shell_normalizer_walk",
    "_CMD_SEPARATOR_RE": "shell_normalizer_walk",
    "_CMD_SPLIT_RE": "shell_normalizer_walk",
    "_COMPUTED_VALUE_RE": "shell_normalizer_walk",
    "_CONTROL_OPERATOR_RE": "shell_normalizer_walk",
    "_EMPTY_QUOTE_RE": "shell_normalizer_walk",
    "_EMPTY_SUBST_RE": "shell_normalizer_walk",
    "_HOME_VAR_RE": "shell_normalizer_walk",
    "_LOCAL_ASSIGN_RE": "shell_normalizer_walk",
    "_ONE_CHAR_CLASS_RE": "shell_normalizer_walk",
    "_PARAM_DEFAULT_RE": "shell_normalizer_walk",
    "_PROCESS_SUBSTITUTION_OPENERS": "shell_normalizer_walk",
    "_PUSH_REDIRECTION_RE": "shell_normalizer_walk",
    "_SHELL_ACTIVE_CHARS": "shell_normalizer_walk",
    "_SHELL_ASSIGN_RE": "shell_normalizer_walk",
    "_SHELL_LINE_CONTINUATION_RE": "shell_normalizer_walk",
    "_SHELL_OPERATOR_CHARS": "shell_normalizer_walk",
    "_SHELL_SEGMENT_SEPARATORS": "shell_normalizer_walk",
    "_SHELL_VAR_NAMES": "shell_normalizer_walk",
    "_SHELL_VAR_RE": "shell_normalizer_walk",
    "_SHELL_WRAPPER_CHARS": "shell_normalizer_walk",
    "_ShellChar": "shell_normalizer_walk",
    "_ShellWalk": "shell_normalizer_walk",
    "_VAR_USE_RE": "shell_normalizer_walk",
    "_backtick_closer": "shell_normalizer_walk",
    "_continuation_width": "shell_normalizer_walk",
    "_cut_at_operator": "shell_normalizer_walk",
    "_debracket": "shell_normalizer_walk",
    "_dequote_token": "shell_normalizer_walk",
    "_ends_argv": "shell_normalizer_walk",
    "_fold_line_continuations": "shell_normalizer_walk",
    "_is_computed_value": "shell_normalizer_walk",
    "_is_shell_variable_reference": "shell_normalizer_walk",
    "_iter_shell_chars": "shell_normalizer_walk",
    "_matching_close_paren": "shell_normalizer_walk",
    "_push_option_matches": "shell_normalizer_walk",
    "_push_token_redirection": "shell_normalizer_walk",
    "_push_token_shell_read": "shell_normalizer_walk",
    "_redirect_consumes_next": "shell_normalizer_walk",
    "_resolve_param_defaults": "shell_normalizer_walk",
    "_shell_join_continuations": "shell_normalizer_walk",
    "_shell_quote_walk": "shell_normalizer_walk",
    "_split_glued_operators": "shell_normalizer_walk",
    "_split_push_command_segments": "shell_normalizer_walk",
    "_split_shell_words": "shell_normalizer_walk",
    "_strip_redirect": "shell_normalizer_walk",
    "_substitution_bodies": "shell_normalizer_walk",
    "_substitution_depth_delta": "shell_normalizer_walk",
    "_substitution_program": "shell_normalizer_walk",
    # text_redaction
    "StreamRedactor": "text_redaction",
    "_BEARER_ANCHOR_PARTIAL_RE": "text_redaction",
    "_BEARER_VALUE_CLASS": "text_redaction",
    "_CRED_CLASS": "text_redaction",
    "_JWT_SEGMENT_VALUE_CLASS": "text_redaction",
    "_PARTIAL_JWT_TAIL_RE": "text_redaction",
    "_PEM_HOLD_RE": "text_redaction",
    "_STREAM_DISCARD_MAX": "text_redaction",
    "_STREAM_DISCARD_RUN_RES": "text_redaction",
    "_STREAM_HOLDBACK_JWT_MAX": "text_redaction",
    "_STREAM_HOLDBACK_MAX": "text_redaction",
    "_complete_token_match_crossing": "text_redaction",
    "_partial_jwt_tail": "text_redaction",
    "redact": "text_redaction",
    "redact_and_truncate": "text_redaction",
    "redact_with_findings": "text_redaction",
    # vocabulary
    "_KILL_BY_NAME_PROGRAMS": "vocabulary",
    "_SELF_NAME_RE": "vocabulary",
    "_SELF_PROGRAM_RE": "vocabulary",
    "_SELF_PROGRAM_SPELLINGS": "vocabulary",
}


def _submodule(module: str) -> ModuleType:
    """Return a submodule of this package, read from where modules are stored.

    The single resolution site, used by the re-export protocol and by this
    module's OWN code: a function defined here resolves a bare global through this
    module's namespace directly, which ``__getattr__`` never sees, so it asks for
    the owner and reads the name off it instead.

    :data:`sys.modules` IS the one place a module is stored, so the read goes
    there and a purged or replaced owner is seen at once. ``import_module`` is
    what POPULATES that store, so it answers only the miss -- and keeping it off
    the resolved path matters beyond speed: it is an attribute of a module any
    caller can rebind, and a test that patches it for its own reasons
    (``patch("importlib.import_module")``, three sites in this repository) would
    otherwise reroute every read of every security gate here to that patch for as
    long as it is installed.

    An owner whose spec is still ``_initializing`` goes to ``import_module`` too: on
    another thread its names may be unbound, and the import system waits that out.

    A mapping of resolved owners kept in this module would be the second storage
    location this package exists to remove.
    """
    module_name = f"{__name__}.{module}"
    stored = sys.modules.get(module_name)
    if stored is None or getattr(getattr(stored, "__spec__", None), "_initializing", False):
        return importlib.import_module(module_name)
    return stored


def _owner(name: str) -> ModuleType:
    """Return the submodule that defines ``name``, resolved on each access."""
    return _submodule(_EXPORTS[name])


def __getattr__(name: str) -> Any:
    """Read a re-exported name from the submodule that owns it (:pep:`562`).

    A name this module does not hold reaches here, which is every re-exported
    name: the value is read from its owner on each access, so the owner's
    namespace is the only place it lives.

    A name outside the table raises ``AttributeError``, the answer a caller and
    ``getattr(..., default)`` both expect for a name that does not exist. A name
    IN the table whose owner cannot be imported raises the ``ImportError`` from
    that import instead, deliberately: these are security predicates, and
    ``getattr(security, "is_sensitive_path", None)`` swallows ``AttributeError``
    while letting ``ImportError`` through. Turning an unresolvable gate into a
    ``None`` a caller reads as falsy would grant what the gate exists to refuse,
    so the failure stays loud and the decision stays closed.

    A submodule of :data:`_ON_FIRST_USE` is imported here on its first read, under
    the import system's per-module lock, so two threads reading it at once get the
    one module. Its ``ImportError`` stays loud for the same reason.
    """
    if name in _ON_FIRST_USE:
        return _submodule(name)
    if name not in _EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(_owner(name), name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_EXPORTS) | _ON_FIRST_USE)


class _ReExportModule(ModuleType):
    """Send a write to a re-exported name to the submodule that owns it.

    Binding the name in this package's own namespace instead would shadow the
    owner permanently, because ``__getattr__`` runs only for a name the package
    does not already hold: the shadow would win every later read, and the owner's
    value would become unreachable through this package.

    That makes such a write undoable, which matters for the restore-by-reassign
    protocol a test harness uses (``pytest``'s ``monkeypatch`` reads the attribute
    to remember it, then assigns the remembered value back). Against a shadowing
    write, the value it reads is whatever the owner holds AT THAT MOMENT -- so a
    harness that patches the owner first remembers the patched value, and its
    restore installs that value in the package for the life of the process.
    Forwarding the write leaves one value to remember and one to put back.
    """

    def __setattr__(self, name: str, value: Any) -> None:
        if name in _EXPORTS:
            setattr(_owner(name), name, value)
        else:
            super().__setattr__(name, value)

    def __delattr__(self, name: str) -> None:
        if name in _EXPORTS:
            delattr(_owner(name), name)
        else:
            super().__delattr__(name)


# Installed last, so the forwarding is live for every caller but never runs while
# this module is still binding its own names.
sys.modules[__name__].__class__ = _ReExportModule

# The owners of the controls this package defines itself read ``_submodule`` (and
# ``deny_gate`` and ``memory_audit`` its ``logger``) from it, so they are imported once
# both are bound, and before ``__all__`` is derived so a star import names them too.
from . import (  # noqa: E402
    deny_gate,
    deny_gate_narrowing,
    display_safety,
    memory_audit,
    text_redaction,
)

# ``from kiro_crew.security import *`` consults this list and never reaches
# ``__getattr__``, so without it a star import would carry only the names this
# module binds itself and every re-exported predicate would be missing -- a
# ``NameError`` at the star-importer's first use. It is DERIVED from the two
# authorities rather than written out, so it is a projection of them and not a
# third list of names to keep in step: the table's keys, plus what this module
# binds, minus the private names a star import never carried.
__all__ = sorted(
    name for name in set(globals()) | set(_EXPORTS) | _ON_FIRST_USE if not name.startswith("_")
)


if TYPE_CHECKING:  # keep the names visible to type checkers and IDEs
    from kiro_crew.security.argv_floor import (  # noqa: F401
        _AMBIGUOUS_REFS,
        _AMBIGUOUS_REFSPEC_RE,
        _DEV_MODE_CONFIRM_FLAG,
        _EXPANSION_DEFAULT_RE,
        _GIT_ARG_FLAGS,
        _GIT_PUBLISH_DENY_LABEL,
        _GIT_PUBLISH_GLUE_RE,
        _GIT_PUBLISH_RE,
        _GIT_PUBLISH_SUBST_PROGRAM_RE,
        _HOSTNAME_SUBSTITUTION_HINTS,
        _HOSTNAME_VARIABLE_FORMS,
        _LOOPBACK_HOST_NAMES,
        _PROCESS_SUBSTITUTION_SAFE_CHARS,
        _PROTECTED_BRANCHES,
        _PUSH_ALL_BRANCHES_OPTS,
        _PUSH_NO_VALUE_OPTS,
        _PUSH_NO_VALUE_SHORTS,
        _PUSH_REPO_OPTS,
        _PUSH_VALUE_OPTS,
        _PUSH_VALUE_SHORTS,
        _QUOTED_SEP_SENTINELS,
        _RAW_ASSIGNMENT_RE,
        _RSYNC_RSH_ASSIGN_RE,
        _SELF_CLOUD_DESTRUCTIVE_VERBS,
        _SELF_FLOOR_MACHINERY_RE,
        _SELF_FLOOR_NAME_HINT_RE,
        _SELF_FLOOR_QUOTE_JUNK_RE,
        _SELF_GRANTS_OWNER_VERBS,
        _SELF_IMPORT_RE,
        _SELF_MODULE_SPELLINGS,
        _SHELL_RESERVED_WORDS,
        _SSH_COMMAND_OPTION_KEYS,
        _SSH_FAMILY_VERBS,
        _SSH_FORWARD_OPT_LETTERS,
        _SSH_ROUTING_OPTION_KEYS,
        _bare_kill_raw_bodies,
        _git_publish_floor_tags,
        _git_push_args,
        _host_is_self,
        _is_credential_mint,
        _is_dev_mode_out_of_root_confirm,
        _is_git_publish,
        _is_git_push_via_normalizer,
        _is_git_tar_to_self,
        _is_kill_by_name_program,
        _is_push_to_protected_branch,
        _is_self_cloud_destructive,
        _is_self_cron_remove,
        _is_self_gateway_restart,
        _is_self_grants_approve,
        _is_self_kill,
        _is_self_module_flag,
        _is_self_module_invocation,
        _is_self_restart,
        _is_self_service_disable,
        _is_self_service_uninstall,
        _is_self_skills_authority_retire,
        _is_self_stop,
        _is_self_update,
        _is_ssh_to_self,
        _kill_prefix_keeps_anchor,
        _mask_quoted_separators,
        _matches_self_subcommand,
        _normalize_ref,
        _operand_targets_self,
        _operands_lead_with,
        _own_host_names,
        _own_host_seed,
        _own_interface_addresses,
        _process_substitution_word_is_opaque,
        _proxyjump_value_targets_self,
        _push_segment_targets_protected,
        _resolve_own_host_names,
        _resolve_own_host_names_into_cache,
        _routing_option_key_value_targets_self,
        _routing_option_value_targets_self,
        _self_cli_operands,
        _self_floor_can_fire,
        _self_kill_span,
        _self_module_flag_scan,
        _self_module_name_index,
        _self_program_index,
        _self_token_frames,
        _SelfModuleScan,
        _shell_payload_sources,
        _ssh_family_verb,
        _static_substitution_output,
        _unmask_separators,
    )
    from kiro_crew.security.denied_rules import (  # noqa: F401
        _AWS_SECRET_VAR_NAMES,
        _AWS_SECRET_WORD_PREFIXES,
        _AWS_SECRET_WORDS,
        _AWS_VAR_SELECTOR,
        _DANGEROUS_AWS_FLAG_RUN,
        _DENY_EXCEPTIONS,
        _DENY_FALLBACK_SCAN_MAX_CHARS,
        _DENY_MATCHER_CACHE,
        _ENV_CRED_DENIAL_REASON,
        _ENV_CRED_PATTERNS,
        _ENV_CRED_SHARED_RULE_IDS,
        _ENV_CRED_SHARED_RULES,
        _ENV_DUMP_GREP_AWS_PATTERN,
        _ENV_DUMP_VERBS,
        _FLOOR_ENFORCED_RULE_IDS,
        _GIT_PUBLISH_FLOOR_BY_ID,
        _GIT_PUBLISH_FLOOR_NOTES,
        _GIT_PUBLISH_RULE_CATEGORY,
        _GIT_PUBLISH_RULE_PATTERNS,
        _GIT_PUBLISH_RULES,
        _GIT_PUBLISH_UNGATED,
        _GIT_PUBLISH_UNGATED_RULE_IDS,
        _INERT_SEARCH_GLOBS,
        _INERT_SEARCH_VERBS,
        _INTERPRETER_RULE_IDS,
        _INTERPRETER_RULE_PATTERNS,
        _LEGACY_RULE_ID_BY_PATTERN,
        _LINEARIZED_AWS_FLAG_RUN,
        _LITERAL_CONCAT_RE,
        _PRINTENV_AWS_SECRET_PATTERN,
        _RULE_ID_BY_PATTERN,
        _RULES_BY_ID,
        _SELF_PROTECTION_FLOOR_BY_ID,
        _SELF_PROTECTION_FLOOR_NOTES,
        _SELF_PROTECTION_FLOOR_PATTERNS,
        _SELF_PROTECTION_FLOOR_RULE_IDS,
        _SELF_PROTECTION_UNGATED_FLOOR_IDS,
        BUILTIN_DENIED_RULES,
        BUILTIN_DENY_PATTERNS,
        DENY_REASON_MATCH_PREFIX,
        DENY_REASON_PREFIX,
        SUSPICIOUS_BASH_PATTERNS,
        DeniedCommandRule,
        _aws_secret_word_prefix_alternation,
        _check_env_credential_access,
        _deny_matcher,
        _deny_pattern_matches,
        _deny_reason,
        _DenyMatcher,
        _exception_eligible,
        _frags_can_underconsume,
        _has_top_level_alternation,
        _linearize_deny_pattern,
        _matches_full_input,
        _polynomial_backtracking_prone,
        _redos_prone,
        _resolved_pin_ids,
        _rule_id_for_pattern,
        _split_deny_frags,
        builtin_denied_rules,
        catalog_effective_denied,
        compute_effective_denied,
        default_effective_denied,
        edition_denied_rules,
        enabled_rule_ids,
        floor_enforced_builtin_command_ids,
        is_safe_user_regex,
        owner_enabled_rule_ids,
        pinned_builtin_command_ids,
        pinned_builtin_command_ids_for_snapshot,
        unloadable_profile_pin_ids,
    )
    from kiro_crew.security.deny_gate import (  # noqa: F401
        _FORMAT_SPEC_RE,
        _INTERP_BINDING_RE,
        _INTERP_IDENT_RE,
        _PERCENT_FORMAT_RE,
        _QUOTED_FRAGMENT_RE,
        SecurityEventLog,
        _collapse_percent_format,
        _deny_pattern_passes,
        _deny_segment_views,
        _emit_deny_event,
        _emit_deny_exception_event,
        _emit_push_allow_event,
        _inline_interpreter_bindings,
        _schedule_push_allow_audit,
        _split_segments,
        audit_injection_dropped,
        is_denied,
        is_denied_synthesized_target,
        maintenance_executor,
        would_deny,
    )
    from kiro_crew.security.diagnostics import (  # noqa: F401
        REFUSAL_DIAGNOSTIC_PREFIX,
        RefusalDiagnostic,
        RefusalSpanShape,
        annotate_refusal,
        refusal_diagnostic,
        refusal_span_shape,
    )
    from kiro_crew.security.disk_targets import read_gate_disk_targets  # noqa: F401
    from kiro_crew.security.display_safety import (  # noqa: F401
        _SANITIZED_OAUTH_HOST_MAX_LEN,
        _SANITIZED_OAUTH_PATH_MAX_LEN,
        BINARY_MIME_ALLOWLIST,
        _contains_format_characters,
        _oauth_component_is_unsafe,
        sanitized_oauth_endpoint,
        sanitized_oauth_endpoint_display,
    )
    from kiro_crew.security.exfil import (  # noqa: F401
        _BASH_EXFIL_PATTERNS,
        _BASH_EXFIL_RES,
        _BASH_EXFIL_ROW_DISCRIMINATORS,
        _BASH_EXFIL_RULE_BY_LABEL,
        _BASH_EXFIL_RULE_BY_PATTERN,
        _CREDENTIAL_RE,
        _ENDPOINT_EXTENSION_CAP,
        _ENDPOINT_EXTENSION_ENTRIES_KEY,
        _EXFIL_PATTERNS,
        _EXFIL_PERCENT_RE,
        _EXFIL_QUERY_MIN_LEN,
        _HARD_CREDENTIAL_RE,
        _IMDS_IP,
        _IMDS_IPV6,
        _IP_CANDIDATE_RE,
        _IP_COMPONENT,
        _MAX_URL_DECODE_PASSES,
        _OAUTH_AUTHORIZATION_ENDPOINTS,
        _OAUTH_DIAGNOSTIC_PARAMETER_RE,
        _OAUTH_ENTROPY_QUERY_PARAMS,
        _OAUTH_EXTENSION_AUDITED,
        _OAUTH_EXTENSION_HOST_RE,
        _OAUTH_EXTENSION_MEMO,
        _OAUTH_EXTENSION_PATH_BAD,
        _OAUTH_EXTENSION_PATH_MAX_LEN,
        _OAUTH_QUERY_PARAMS,
        _OAUTH_S256_CHALLENGE_RE,
        _OAUTH_URL_SYMBOLS,
        _S3_PRESIGNED_PARAMS,
        _S3_PRESIGNED_RE,
        _SIGNATURE_RE,
        _SLACK_APP_CREATE_PARAMS,
        _STRUCTURAL_VALIDATORS,
        _STS_TOKEN_RE,
        _URL_RE,
        OAuthUrlCredentialDiagnostic,
        OAuthUrlShapeProfile,
        _approved_oauth_authorization_endpoint,
        _check_imds_access,
        _emit_oauth_extension_used_event,
        _exempt_exact_hosts,
        _exfil_exempt_hosts,
        _exfil_rule_id_for_match,
        _exfil_url_warning,
        _is_safe_presigned,
        _kirocrew_slack_app_link_alias,
        _load_operator_oauth_endpoints,
        _oauth_char_class,
        _oauth_credential_scan_target,
        _oauth_diagnostic,
        _oauth_entropy_form_is_protocol_shaped,
        _oauth_entropy_value_is_protocol_shaped,
        _oauth_query_diagnostic,
        _oauth_shape_profile,
        _oauth_url_payload_diagnostic,
        _safe_oauth_parameter_name,
        _slack_manifest_payload_re,
        _slack_manifest_re_slot,
        _valid_oauth_extension_path,
        _validate_operator_oauth_entries,
        audit_bash_exfiltration,
        canonicalize_ip,
        diagnose_oauth_url_credential,
        exfil_query_min_len,
        oauth_rejection_is_endpoint_exemptible,
        oauth_url_contains_credential,
        record_discovered_oauth_endpoint,
        redact_exfiltration_urls,
        redact_exfiltration_urls_then_credentials,
        refuses,
        scan_exfiltration_urls,
    )
    from kiro_crew.security.helpers import (  # noqa: F401
        _RLIMIT_DEFAULTS,
        _bias_child_oom_score,
        _contains_injection,
        _resource,
        apply_resource_limits,
        contains_injection,
        resource_limit_spec,
    )
    from kiro_crew.security.inline_payload import (  # noqa: F401
        _INLINE_DYNAMIC_EXEC_RE,
        _has_self_importing_inline_program,
        _inline_payload_reaches_cli,
    )
    from kiro_crew.security.memory_audit import (  # noqa: F401
        _MEMORY_AUDIT_EPISODIC_LIMIT,
        _MEMORY_AUDIT_VALUE_CHARS,
        LESSON_FINDING_TYPE,
        LESSONS_UNAUDITABLE,
        STORE_UNAUDITABLE,
        _lessons_files_to_scan,
        _memory_audit_matches,
        _memory_stores_to_scan,
        _scan_lessons_tier,
        _scan_memory_record_history,
        _scan_memory_store,
        _scan_store_lessons,
        _unauditable_finding,
        _unauditable_lessons_finding,
        audit_bash_command,
        scan_history,
        scan_memory,
        should_record_observe_history,
    )
    from kiro_crew.security.paths import (  # noqa: F401
        _CREW_HOME_PREFIXES,
        _CREW_SECRET_LEAVES,
        _HOME_TARGETS_TTL_COST_RATIO,
        _HOME_TARGETS_TTL_MAX_SECS,
        _HOME_TARGETS_TTL_SECS,
        _KEYSTONE_ARTIFACT_PARENTS,
        _KEYSTONE_ARTIFACT_SUFFIXES,
        _KIRO_AGENTS_DIR,
        _ON_WINDOWS,
        _OVERRIDE_ANCHORED_LEAVES,
        _OVERRIDE_ROOT_ENVS,
        _PATH_RESOLVE_COOLDOWN_MAX_SECS,
        _PATH_RESOLVE_COOLDOWN_SECS,
        _PATH_RESOLVE_TIMEOUT_SECS,
        _SENSITIVE_HOME_DIRS,
        _TTL_COST_RATIO_ENV,
        _TTL_MAX_SECS_ENV,
        _UNC_PREFIX_RE,
        _WRITE_PROTECTED_HOME_PATHS,
        DENIED_ROOT_PARTS,
        MAX_SCANNABLE_COMMAND_CHARS,
        MAX_SCANNABLE_SOURCE_BODY_CHARS,
        UNVERIFIABLE_PATH_PREFIX,
        PathResolutionStalled,
        _BuiltTargets,
        _candidate_forms,
        _env_float,
        _expanded_env_root,
        _home_dir_targets,
        _home_dir_targets_uncached,
        _home_targets_cache,
        _home_targets_ttl,
        _is_keystone_publish_artifact,
        _is_unc_path,
        _lexical_root,
        _mark_stalled,
        _oversize_refusal,
        _path_in_home_dirs,
        _path_resolve_clock,
        _path_resolve_degraded,
        _path_resolve_lock,
        _realpath_or_none,
        _rebuild_targets_bounded,
        _resolve_root_anchors,
        _resolved_env_root,
        _resolved_forms_bounded,
        _resolved_root_key,
        _resolved_spellings,
        _ResolvedRoots,
        _run_resolution_bounded,
        _stall_prefix,
        as_written_refusal,
        caller_canonicalised,
        canonical_path_refusal,
        credential_rule_targets,
        crew_home_prefixes,
        gate_expands_spelling,
        is_sensitive_bash_command,
        is_sensitive_canonical_path,
        is_sensitive_path,
        is_sensitive_resolved_path,
        is_sensitive_write_path,
        is_unverifiable_path_refusal,
        path_contains_sensitive,
        sandbox_credential_targets,
        sensitive_home_dirs,
        sensitive_path_refusal,
        sensitive_write_path_refusal,
        write_protected_home_paths,
        write_protected_home_targets,
    )
    from kiro_crew.security.redaction import (  # noqa: F401
        _B64_CHUNK_RE,
        _BARE_SECRET_RUN_RE,
        _CREDENTIAL_PATTERNS,
        _CREDENTIAL_PREFILTER_AUTHORIZATION_RE,
        _CREDENTIAL_PREFILTER_DISCORD_RE,
        _CREDENTIAL_PREFILTER_GH_RE,
        _CREDENTIAL_PREFILTER_LITERALS,
        _CREDENTIAL_PREFILTER_TELEGRAM_RE,
        _CREDENTIAL_PREFILTER_URI_RE,
        _ENTROPY_TERMS_KEY_LEN,
        _HEX_ONLY_RE,
        _LOCAL_PATH_PLACEHOLDER,
        _LOCAL_PATH_RE,
        _PREFILTER_MIN_LEN,
        _PRINTABLE_BYTES,
        _REDACTED_CREDENTIAL_TAG,
        _REDACTED_ENCODED_CREDENTIAL_TAG,
        _SECRET_ENTROPY_MIN,
        _SECRET_KEY_LEN,
        _SECRET_MAX_LOWER_RUN,
        _SECRET_MAX_SLASHES,
        _SECRET_MAX_VOWEL_RATIO,
        _SECRET_PRINTABLE_DECODE_RATIO,
        _TOKEN_PARAM_PARTIAL_RE,
        _TOKEN_PARAM_RE,
        _TOKEN_PARAM_VALUE_CLASS,
        _VOWELS,
        CREDENTIAL_REDACTION_TAGS,
        REDACTED_CREDENTIAL_TAG,
        _contains_bare_secret,
        _contains_fixed_credential,
        _decode_b64_chunk,
        _decode_b64_safe,
        _decodes_to_printable_text,
        _has_all_three_char_classes,
        _looks_like_secret_key,
        _lowercase_run_exceeds,
        _might_contain_credential,
        _shannon_entropy,
        _text_contains_bare_secret,
        _vowel_ratio,
        get_credential_patterns,
        iter_credential_matches,
        redact_credentials,
        redact_local_paths,
        redact_path_segments,
    )
    from kiro_crew.security.shell_normalizer import (  # noqa: F401
        _FUNC_DEF_RE,
        _SCRIPT_EXECUTES_RE,
        _argv_programs,
        _data_consumer_command_disqualified,
        _data_consumer_exempt,
        _decode_shell_quoted_literals,
        _is_mint_verb,
        _is_not_double_dash,
        _is_self_program,
        _is_shell_command_flag,
        _mint_verb_in_substitution,
        _nested_shell_payloads,
        _next_stop_indexes,
        _normalize_operand,
        _output_redirect_scan,
        _pipes_into_evaluator,
        _program_basename,
        _python_reads_stdin,
        _resolve_function_aliases,
        _resolve_local_assignments,
        _self_tokens,
        _shell_payload_walk,
        _shell_tokens,
        _xargs_reconstructed_command,
        normalize_shell_command,
    )
    from kiro_crew.security.shell_normalizer_escapes import (  # noqa: F401
        _ANSI_C_LITERAL_ESCAPES,
        _ANSI_C_NUMERIC_ESCAPE_RE,
        _ANSI_C_QUOTE_RE,
        _ANSI_C_SPACE_ESCAPES,
        _NUMERIC_ESCAPE_RE,
        _PRINTF_ESCAPES,
        _decode_ansi_c_body,
        _decode_printf_escapes,
        _escape_code_is_inert,
        _numeric_escape_char,
        _numeric_escape_code,
    )
    from kiro_crew.security.shell_normalizer_globs import (  # noqa: F401
        _GLOB_CHARS_RE,
        _glob_could_expand_to,
        _glob_to_regex,
    )
    from kiro_crew.security.shell_normalizer_programs import (  # noqa: F401
        _DATA_CONSUMER_PROGRAMS,
        _ENV_SPLIT_PROGRAMS,
        _NESTED_SHELL_PROGRAMS,
        _NESTED_SHELL_VERBS,
        _PYTHON_INLINE_PROGRAM_FLAGS,
        _PYTHON_OPERAND_FLAGS,
        _PYTHON_PROGRAM_RE,
    )
    from kiro_crew.security.shell_normalizer_redirects import (  # noqa: F401
        _ARRAY_ASSIGN_RE,
        _ARRAY_EXPAND_RE,
        _CARRIER_SPLIT_WINDOW,
        _OUTPUT_REDIRECT_RE,
        _REDIRECT_START_RE,
        _SHELL_COMMAND_FLAG_RE,
        _SHELL_COMMAND_GLUED_RE,
        _array_assignments,
        _glued_shell_command_payload,
        _here_string_payload,
        _heredoc_marker,
        _is_env_split_flag,
        _is_glued_shell_command_token,
        _is_herestring_token,
        _operand_span_end,
        _redirect_glue_point,
        _sed_exec_replacement,
        _shell_c_carrier_glued,
        _shell_c_carrier_payloads,
        _stdin_program_text,
        _stdin_redirect_carriers,
    )
    from kiro_crew.security.shell_normalizer_values import (  # noqa: F401
        _INDIRECT_VAR_USE_RE,
        _PARAM_TRANSFORM_RE,
        _protected_name_in_substitution,
    )
    from kiro_crew.security.shell_normalizer_walk import (  # noqa: F401
        _AMBIGUOUS_EXPANSION_RE,
        _CMD_SEPARATOR_RE,
        _CMD_SPLIT_RE,
        _COMPUTED_VALUE_RE,
        _CONTROL_OPERATOR_RE,
        _EMPTY_QUOTE_RE,
        _EMPTY_SUBST_RE,
        _HOME_VAR_RE,
        _LOCAL_ASSIGN_RE,
        _ONE_CHAR_CLASS_RE,
        _PARAM_DEFAULT_RE,
        _PROCESS_SUBSTITUTION_OPENERS,
        _PUSH_REDIRECTION_RE,
        _SHELL_ACTIVE_CHARS,
        _SHELL_ASSIGN_RE,
        _SHELL_LINE_CONTINUATION_RE,
        _SHELL_OPERATOR_CHARS,
        _SHELL_SEGMENT_SEPARATORS,
        _SHELL_VAR_NAMES,
        _SHELL_VAR_RE,
        _SHELL_WRAPPER_CHARS,
        _VAR_USE_RE,
        _backtick_closer,
        _continuation_width,
        _cut_at_operator,
        _debracket,
        _dequote_token,
        _ends_argv,
        _fold_line_continuations,
        _is_computed_value,
        _is_shell_variable_reference,
        _iter_shell_chars,
        _matching_close_paren,
        _push_option_matches,
        _push_token_redirection,
        _push_token_shell_read,
        _redirect_consumes_next,
        _resolve_param_defaults,
        _shell_join_continuations,
        _shell_quote_walk,
        _ShellChar,
        _ShellWalk,
        _split_glued_operators,
        _split_push_command_segments,
        _split_shell_words,
        _strip_redirect,
        _substitution_bodies,
        _substitution_depth_delta,
        _substitution_program,
    )
    from kiro_crew.security.text_redaction import (  # noqa: F401
        _BEARER_ANCHOR_PARTIAL_RE,
        _BEARER_VALUE_CLASS,
        _CRED_CLASS,
        _JWT_SEGMENT_VALUE_CLASS,
        _PARTIAL_JWT_TAIL_RE,
        _PEM_HOLD_RE,
        _STREAM_DISCARD_MAX,
        _STREAM_DISCARD_RUN_RES,
        _STREAM_HOLDBACK_JWT_MAX,
        _STREAM_HOLDBACK_MAX,
        StreamRedactor,
        _complete_token_match_crossing,
        _partial_jwt_tail,
        redact,
        redact_and_truncate,
        redact_with_findings,
    )
    from kiro_crew.security.vocabulary import (  # noqa: F401
        _KILL_BY_NAME_PROGRAMS,
        _SELF_NAME_RE,
        _SELF_PROGRAM_RE,
        _SELF_PROGRAM_SPELLINGS,
    )
