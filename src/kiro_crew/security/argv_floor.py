"""The argv-structural self-protection floor: a floor that reads argv, not text.

Always on, and deliberately not a regex tier. Every predicate here answers a
question about a command's STRUCTURE -- which token is the program, which token
is a subcommand, which token is a redirection target, which payload a nested
interpreter would actually run -- so the product's own name appearing somewhere
in a path, a search pattern or a commit message is not on its own an answer.
That distinction is the whole reason the floor exists beside the catalog: the
catalog matches text and can be pinned or opted out of, while these predicates
are the last word on the handful of actions that must never succeed no matter
what the settings say.

Four families make up the floor:

* Release detection, which recognises a publish invocation by its subcommand
  position rather than by the verb appearing anywhere, then decides whether the
  refspec it carries names a protected branch. It fails CLOSED: an invocation
  whose target cannot be read cleanly is refused rather than guessed at.
* Termination, restart, update and destructive-cloud subcommand floors, which
  recognise the product as the argv's own program and the action as its own
  subcommand.
* The credential-mint predicates, which follow a payload through the carriers
  that can hand it to an interpreter -- an inline program, a here-document, a
  standard-input redirection, a nested shell -- and ask whether the product's
  package is imported in it.
* The ssh self-target floor, which reads an ssh-family command's destination in
  operand position and refuses one that names this host: the agent's shell runs
  inside the sandbox and sshd does not.

Each family lives in an owner module beside this one, and this module is the
import path of every name they define: ``argv_floor_git`` holds release
detection, ``argv_floor_self`` the subcommand floors and the credential-mint
predicates, ``argv_floor_self_subcommand`` one predicate per privileged subcommand,
``argv_floor_self_service`` the service-manager self floor,
``argv_floor_ssh`` the ssh self-target floor, ``argv_floor_ssh_gate`` the
gate that decides whether a line can run an ssh verb, ``argv_floor_ssh_bodies`` that
floor's reading of substitution bodies, and
``argv_floor_hosts`` the names and addresses that floor counts as this host.
A read through this module answers with the owner's object, and a write
reaches every owner that binds the name (:mod:`kiro_crew._facade_mirror`).

Writes INTO the governance data home are not a floor here: the OS sandbox mounts
the keystone read-only in every mode, so an archive or copy destination flag
aimed at it is refused by the kernel rather than by a matcher over the command's
text.

Layer. The floor sits above the shell reader and reads its word layer, the
shared name vocabulary below it, and one sentinel the rule catalog owns for a
floor denial that no catalog pattern matches. It imports nothing from the package
facade, so the dependency runs one way.

The audit emitter for an allowed feature-branch push is NOT here. It belongs to
the tier that decides to allow, which is the evaluator, and it redacts the
command it records through the output-redaction side; keeping it beside the
evaluator is what keeps this module free of that edge.
"""

from __future__ import annotations

import importlib as _importlib
import logging
import sys as _sys
from typing import TYPE_CHECKING

from kiro_crew import _facade_mirror

from .host_addresses import (  # noqa: F401  (parser re-imported as a test entry point)
    _parse_netlink_addr_dump,
)

logger = logging.getLogger(__name__)


# This module is the import path of every name the argv floor offers. The definitions live
# in the owner modules below, and a write through this module (a patch) reaches every
# module holding the name (:mod:`kiro_crew._facade_mirror`). Owners never import this
# module. New work goes to the owner of its family:
#   ``argv_floor_self_python`` -- which Python programs on stdin only store or print
#   ``argv_floor_self_cli`` -- how the self floors read the product CLI's own leading words
#   ``argv_floor_self`` -- the product's own subcommand floors and the credential-mint
#   predicates
#   ``argv_floor_self_subcommand`` -- one floor predicate per privileged CLI subcommand
#   ``argv_floor_self_service`` -- systemctl or launchctl taking the gateway's own service down
#   ``argv_floor_hosts`` -- the names and addresses the ssh floor counts as this host
#   ``argv_floor_ssh_gate`` -- the gate that decides whether a line can run an ssh verb
#   ``argv_floor_ssh_operand`` -- the operand-position self-target reader and its brace
#   and run-time hostname-substitution helpers
#   ``argv_floor_ssh_assign`` -- the same-line variable-assignment reader the ssh and git/tar
#   floors resolve a variable reference with
#   ``argv_floor_ssh_words`` -- the separator unmask and the word helpers the git/tar floor reads
#   ``argv_floor_ssh_options`` -- the ssh-family option grammar and option-value readers
#   ``argv_floor_ssh_written`` -- the words as written the ssh floor gives its nested readings
#   ``argv_floor_ssh`` -- the ssh self-target floor
#   ``argv_floor_ssh_bodies`` -- the ssh floor's reading of substitution bodies
#   ``argv_floor_tar`` -- the tar grammar the git/tar floor reads a tar argv with
#   ``argv_floor_git_grammar`` -- the git grammar the git/tar floor reads a git argv with
#   ``argv_floor_git_tar_programs`` -- the program words the git/tar floor reads as git or tar,
#   whether a line could run git, tar or ssh beyond a git command that opens no transport, and
#   the cut of one frame's words into commands
#   ``argv_floor_git_tar_carried`` -- the git/tar floor's reads of a command git or tar carries
#   ``argv_floor_git_tar_local_forms`` -- the fixed local file-operation forms a whole line
#   is recognised by, for the git/tar floor's refusal of a line its two readings split on
#   ``argv_floor_git_tar`` -- the git/tar self-target floor
#   ``argv_floor_git`` -- release detection and the protected-branch push target
#: Owner modules, lowest layer first: the first holder of a name answers its reads.
_OWNERS = (
    "kiro_crew.security.argv_floor_self_python",
    "kiro_crew.security.argv_floor_self_cli",
    "kiro_crew.security.argv_floor_self",
    "kiro_crew.security.argv_floor_self_subcommand",
    "kiro_crew.security.argv_floor_self_service",
    "kiro_crew.security.argv_floor_hosts",
    "kiro_crew.security.argv_floor_ssh_gate",
    "kiro_crew.security.argv_floor_ssh_operand",
    "kiro_crew.security.argv_floor_ssh_assign",
    "kiro_crew.security.argv_floor_ssh_words",
    "kiro_crew.security.argv_floor_ssh_options",
    "kiro_crew.security.argv_floor_ssh_written",
    "kiro_crew.security.argv_floor_ssh",
    "kiro_crew.security.argv_floor_ssh_bodies",
    "kiro_crew.security.argv_floor_tar",
    "kiro_crew.security.argv_floor_git_tar_local_forms",
    "kiro_crew.security.argv_floor_git_tar_parallel",
    "kiro_crew.security.argv_floor_git_grammar",
    "kiro_crew.security.argv_floor_git_tar_programs",
    "kiro_crew.security.argv_floor_git_tar_carried",
    "kiro_crew.security.argv_floor_git_tar",
    "kiro_crew.security.argv_floor_git",
)  # the loop below imports them in this order
for _owner in _OWNERS:
    _importlib.import_module(_owner)
#: Name the facade serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(_facade_mirror.install(_sys.modules[__name__], _OWNERS, excluded=()).served)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
#: What a star import binds: every public name of the unsplit module's namespace.
__all__ = sorted(n for n in set(globals()) | set(_EXPORTS) if not n.startswith("_"))
if TYPE_CHECKING:  # every owner-defined name in _EXPORTS, for type checkers and IDEs
    from kiro_crew.security.argv_floor_git import (  # noqa: F401
        _AMBIGUOUS_REFS,
        _AMBIGUOUS_REFSPEC_RE,
        _GIT_ARG_FLAGS,
        _GIT_PUBLISH_DENY_LABEL,
        _GIT_PUBLISH_GLUE_RE,
        _GIT_PUBLISH_RE,
        _GIT_PUBLISH_SUBST_PROGRAM_RE,
        _PROCESS_SUBSTITUTION_SAFE_CHARS,
        _PROTECTED_BRANCHES,
        _PS_BLOCK_COMMENT_RE,
        _PUSH_ALL_BRANCHES_OPTS,
        _PUSH_NO_VALUE_OPTS,
        _PUSH_NO_VALUE_SHORTS,
        _PUSH_REPO_OPTS,
        _PUSH_VALUE_OPTS,
        _PUSH_VALUE_SHORTS,
        _SHELL_RESERVED_WORDS,
        _git_publish_floor_tags,
        _git_push_args,
        _git_push_name_may_run,
        _git_push_view,
        _git_push_views,
        _has_git_push_word_pair,
        _is_git_program_word,
        _is_git_publish,
        _is_git_push_via_normalizer,
        _is_push_to_protected_branch,
        _normalize_ref,
        _process_substitution_word_is_opaque,
        _push_segment_targets_protected,
        _split_git_words,
        _windows_push_word_as_run,
        _windows_run_protected_tags,
        _windows_words_hold_git_push,
    )
    from kiro_crew.security.argv_floor_git_grammar import (  # noqa: F401
        _GIT_GREP_FLAG_LETTERS,
        _GIT_LOCAL_ONLY_VERBS,
        _GIT_NON_ESCAPE_SCHEMES,
        _GIT_NON_LOCAL_COMMANDS,
        _GIT_REMOTE_ANY_OPERAND_VERBS,
        _GIT_REMOTE_CONNECTING_SUBCOMMANDS,
        _GIT_REMOTE_FIRST_OPERAND_VERBS,
        _GIT_SSH_SCHEME_ALIASES,
        _config_entries,
        _config_parameter_entries,
        _git_alias_bodies,
        _git_ext_command,
        _git_glued_short_values,
        _git_grep_pagers,
        _git_may_dial,
        _git_nested_subcommand,
        _git_options_before_terminator,
        _git_remote_candidates,
        _git_remote_targets_self,
        _git_remote_word_dials_self,
        _git_shell_lines,
        _git_transport_modes,
        _git_verb_at,
        _is_transport_url_key,
    )
    from kiro_crew.security.argv_floor_git_tar import (  # noqa: F401
        _ESCAPED_TICK_END_RE,
        _EXACT_VARS,
        _FRAME_ESCAPE_RE,
        _FRAME_EXPANSION_RE,
        _GIT_TAR_REPLAY_WORK_CAP,
        _command_value_dials_self,
        _config_parameters_dial_self,
        _frame_cannot_run_git_tar,
        _frame_commands,
        _git_alias_dials_self,
        _git_command_targets_self,
        _git_rewritten_remotes_dial_self,
        _git_tar_read,
        _git_tar_read_passes,
        _git_tar_readings,
        _git_tokens_target_self,
        _is_git_tar_to_self,
        _observe_words,
        _read_at_both_splits,
        _script_commands,
        _shell_read_views,
        _sshcommand_config_dials_self,
        _tar_command_targets_self,
        _tar_words_target_self,
        _url_rewrite_base_dials_self,
        _value_runs_git_or_tar,
    )
    from kiro_crew.security.argv_floor_git_tar_carried import (  # noqa: F401
        _CARRIED_READ_CHAR_BUDGET,
        _GIT_COMMAND_ENV_NAMES,
        _GIT_SSH_ENV_NAMES,
        _GIT_SSHCOMMAND_CONFIG_PREFIX,
        _REENTRY_CHAIN,
        _VALUE_WORD_SUFFIX_CAP,
        _child_config_parameters,
        _env_for_reentry,
        _reenter_floors,
        _value_names_literal_self,
        _value_word_names_literal_self,
    )
    from kiro_crew.security.argv_floor_git_tar_local_forms import (  # noqa: F401
        _LOCAL_FORM_ASSIGNMENT_RE,
        _LOCAL_FORM_CHARS_RE,
        _LOCAL_FORM_EMPTY_COMMAND_RE,
        _LOCAL_FORM_MAX_LINE,
        _LOCAL_FORM_OWNED_NAMES,
        _LOCAL_FORM_OWNED_PREFIXES,
        _LOCAL_FORM_PATH_CHARS,
        _LOCAL_FORM_REFERENCE_RE,
        _is_known_local_line,
    )
    from kiro_crew.security.argv_floor_git_tar_parallel import (  # noqa: F401
        _GIT_TAR_WORD_CAP,
        _PARALLEL_REPLACE_LONG,
        _PARALLEL_REPLACE_UNSAFE,
        _PLACEHOLDER_RE,
        _SEPARATORS,
        _git_lead_without_paths,
        _is_parallel,
        _parallel_replacements,
        _parallel_runs,
        _rewrites_any,
        _unmasked,
    )
    from kiro_crew.security.argv_floor_git_tar_programs import (  # noqa: F401
        _CASED_C_OPERAND_RE,
        _FRAME_VERB_WORD_RE,
        _GLUE_MET,
        _GLUE_SPLIT,
        _LOCAL_GIT_READ,
        _PLAIN_STEP_RE,
        _SCRIPT_RUN,
        _STEP_END_RE,
        _can_name_git_tar,
        _case_folded_option_frames,
        _git_tar_verbs,
        _runnable_frames,
        _runs_git_tar_unseen,
        _split_frame,
    )
    from kiro_crew.security.argv_floor_hosts import (  # noqa: F401
        _CLIENT_ROUTE,
        _DNS_CANDIDATE_RE,
        _GLOB_CHARS,
        _HOST_ROUTE_PROOF_WAIT_KEY,
        _HOST_ROUTE_PROOF_WAIT_SECS,
        _HOST_VERDICT_ALLOW_TTL,
        _HOST_VERDICT_CACHE,
        _HOST_VERDICT_CACHE_CAP,
        _HOST_VERDICT_LOCK,
        _HOST_VERDICT_PENDING,
        _HOST_VERDICT_PROVING,
        _HOST_VERDICT_SETTLED,
        _HOST_VERDICT_STAMP,
        _HOST_VERDICT_WAIT_KEY,
        _HOST_VERDICT_WAIT_SECS,
        _HOSTS_FILE_CACHE,
        _HOSTS_FILE_READ_CAP,
        _HOSTS_FILE_READ_CHUNK,
        _HOSTS_KEY_MOVED_ATTEMPTS,
        _HOSTS_WARM_IN_FLIGHT,
        _HOSTS_WARM_LOCK,
        _LOOPBACK_HOST_NAMES,
        _NETLINK_ADDRS_PUBLISHED,
        _NETLINK_MISS_WARN_AT,
        _NETLINK_MISSES,
        _NO_SUCH_NAME_ERRNOS,
        _OWN_HOST_NAMES_CACHE,
        _OWN_HOST_REFRESH_SECS,
        _OWN_HOST_RESOLVE_BACKOFF_SECS,
        _OWN_HOST_RESOLVE_DONE,
        _OWN_HOST_RESOLVE_IN_FLIGHT,
        _OWN_HOST_RESOLVE_LOCK,
        _OWN_HOST_RESOLVE_NEXT_TRY,
        _OWN_HOST_RESOLVE_STAMP,
        _OWN_HOST_SETTLED,
        _fcntl,
        _glob_matches,
        _host_is_self,
        _host_verdict_wait_left,
        _hosts_file_key,
        _hosts_file_paths,
        _hosts_file_verdict,
        _hosts_file_warm_worker,
        _HostsKey,
        _kernel_says_own_address,
        _netlink_publish_waited,
        _note_netlink_result,
        _own_host_names,
        _own_host_seed,
        _own_interface_addresses,
        _parse_and_cache_for_key,
        _parse_hosts_file,
        _publish_netlink_addresses,
        _read_hosts_bytes,
        _resolve_host_verdict_into_cache,
        _resolve_own_host_names,
        _resolve_own_host_names_into_cache,
        _resolved_host_verdict,
        _route_verdict,
        _schedule_hosts_file_warm,
        _struct,
        _unlisted_ip_is_self,
        _unverifiable_hosts_file,
        _usable_verdict,
        _warm_hosts_file_cache,
        warm_own_host_names,
    )
    from kiro_crew.security.argv_floor_self import (  # noqa: F401
        _CALL_WRAPPER_WORDS,
        _CASE_BODY_KEYWORDS,
        _DEV_MODE_CONFIRM_FLAG,
        _DIR_LOOP_BODY_PROGRAMS,
        _ENV_ASSIGN_PREFIX_RE,
        _GLUED_ASSIGNMENT_RE,
        _HEREDOC_DATA_PROGRAMS,
        _HEREDOC_OPENER_RE,
        _PYTHON_INERT_OPTIONS,
        _RAW_ASSIGNMENT_RE,
        _SELF_FLOOR_MACHINERY_RE,
        _SELF_FLOOR_NAME_HINT_RE,
        _SELF_FLOOR_QUOTE_JUNK_RE,
        _SELF_IMPORT_RE,
        _SELF_MODULE_SPELLINGS,
        _TIMEOUT_DURATION_RE,
        _VALUE_REWRITE_RE,
        _any_decorated_heredoc_tag,
        _bare_kill_raw_bodies,
        _credential_mint_reading,
        _echo_output_words,
        _echo_placements,
        _for_list_directory_globs,
        _heredoc_data_view,
        _is_credential_mint,
        _is_dev_mode_out_of_root_confirm,
        _is_kill_by_name_program,
        _is_plain_cd,
        _is_plain_path,
        _is_self_kill,
        _is_self_module_flag,
        _is_self_module_invocation,
        _is_stored_script,
        _kill_prefix_keeps_anchor,
        _lines_read_as_typed,
        _powershell_assignment,
        _powershell_tokens,
        _python_stdin_program,
        _quoted_assignment_scripts,
        _reads_glued_assignments,
        _self_cli_operands,
        _self_floor_can_fire,
        _self_frames,
        _self_kill_span,
        _self_module_flag_scan,
        _self_module_name_index,
        _self_program_index,
        _self_subcommand_frames,
        _self_token_frames,
        _SelfModuleScan,
        _shell_payload_sources,
        _spaced_glued_assignments,
        _static_substitution_output,
        reads_quoted_separators,
    )
    from kiro_crew.security.argv_floor_self_cli import (  # noqa: F401
        _WORD_STOP,
        _assignment_prefix_end,
        _only_arguments_follow,
        _operands_lead_with,
        _quoted_end,
        _substitution_end,
        _written_chat_lead,
    )
    from kiro_crew.security.argv_floor_self_python import (  # noqa: F401
        _PYTHON_ACCEPTED_NAMES,
        _PYTHON_BODY_NODE_CAP,
        _PYTHON_COMMENT_LINE_RE,
        _PYTHON_COOKIE_RE,
        _PYTHON_INERT_CALL_NAMES,
        _PYTHON_INERT_CTORS,
        _PYTHON_WRITE_METHODS,
        _SUBMITTED_TEXT,
        _assign_target_rebinds,
        _ast_arg_is_constant,
        _ast_call_is_inert,
        _ast_expr_is_inert,
        _import_rebinds_accepted_name,
        _python_body_is_data,
        _python_declared_coding,
        _python_decoded_texts,
        _python_normal_coding_name,
        _python_text_is_inert,
        _submitted_body,
    )
    from kiro_crew.security.argv_floor_self_service import (  # noqa: F401
        _AMBIGUOUS_SHORTS,
        _GATEWAY_LAUNCHD_TARGETS,
        _GATEWAY_UNIT_FILES,
        _GATEWAY_UNIT_NAMES,
        _LAUNCHCTL_DOWN_VERBS,
        _LOWERED_FLAG_SHORTS,
        _LOWERED_VALUE_SHORTS,
        _SERVICE_MANAGER_PROGRAMS,
        _SHORT_VALUE_READINGS,
        _SYSTEMCTL_DOWN_VERBS,
        _SYSTEMCTL_FLAG_SHORTS,
        _SYSTEMCTL_LONG_OPTIONS,
        _SYSTEMCTL_NOW_VERBS,
        _SYSTEMCTL_VALUE_LONG_OPTIONS,
        _SYSTEMCTL_VALUE_SHORTS,
        _is_launchctl_option_group,
        _is_self_service_manager_stop,
        _launchctl_takes_gateway_down,
        _names_gateway_unit,
        _systemctl_long_option,
        _systemctl_reading,
        _systemctl_takes_gateway_down,
    )
    from kiro_crew.security.argv_floor_self_subcommand import (  # noqa: F401
        _SELF_CLOUD_DESTRUCTIVE_VERBS,
        _SELF_GRANTS_OWNER_VERBS,
        _cli_reading,
        _grants_words_reach_owner_verb,
        _is_self_cloud_destructive,
        _is_self_cron_remove,
        _is_self_gateway_restart,
        _is_self_grants_approve,
        _is_self_restart,
        _is_self_service_uninstall,
        _is_self_skills_authority_retire,
        _is_self_stop,
        _is_self_update,
        _matches_self_subcommand,
        _self_cli_calls,
    )
    from kiro_crew.security.argv_floor_ssh import (  # noqa: F401
        _ARITH_OPERAND_RE,
        _ARITH_SIDE_BY_SIDE_RE,
        _BINARY_COPY_VERBS,
        _CALL_ASSIGNMENT_RE,
        _ECHO_WORDS_MET,
        _EMPTY_EXPANSION_RE,
        _FLAT_SUBSTITUTION_RE,
        _FUNCTION_BIND_CAP,
        _FUNCTION_DEF_RE,
        _HEREDOC_RESET,
        _MAIN_READING,
        _MAX_SSH_READING_DEPTH,
        _PLAIN_ARITH_CHARS,
        _WHOLE_ECHO,
        _bind_positional_parameters,
        _body_stored_in_file,
        _bounded_ssh_reading,
        _case_pattern_globs,
        _escaped,
        _executed_value_forms,
        _expanded_dollar_offsets,
        _frame_verb_choices,
        _FrameEnvironment,
        _function_call_binds_self,
        _is_ssh_to_self,
        _judge_ssh_to_self,
        _mask_quoted_separators,
        _may_name_ssh_verb,
        _open_frame_could_run_git_tar,
        _plain_arithmetic_end,
        _plain_case_pattern_indices,
        _plain_case_patterns,
        _plain_case_word,
        _routing_option_key_value_targets_self,
        _routing_option_value_targets_self,
        _splice_static_substitutions,
        _squeeze_plain_arithmetic,
        _ssh_family_verb,
        _ssh_family_verbs,
        _ssh_floor_source_text,
        _ssh_floor_unmasked_text,
        _ssh_reading_depth,
        _ssh_to_self_union,
        _ssh_verb_basename,
        _unsubstituted,
        _verbs_of_words,
    )
    from kiro_crew.security.argv_floor_ssh_assign import (  # noqa: F401
        _FLAT_ARG_RE,
        _FLAT_ASSIGN_RE,
        _FLAT_SPECIAL_NAMES,
        _FLAT_WORD_RE,
        _LINE_ASSIGNMENT_RE,
        _SHELL_NAME_CLASS,
        _SHELL_VALUE_CHARS,
        _SHELL_VALUE_CLASS,
        _VAR_REFERENCE_RE,
        _exact_read_may_add_refusal,
        _flat_name_is_special,
        _flat_segment_is_assignments,
        _flat_segment_is_command,
        _is_flat_simple_sequence,
        _resolve_line_assignments,
    )
    from kiro_crew.security.argv_floor_ssh_bodies import (  # noqa: F401
        _line_may_name_ssh_verb,
        _live_substitutions,
        _reaches_self_over_ssh,
        _substitution_reaches_self,
    )
    from kiro_crew.security.argv_floor_ssh_gate import (  # noqa: F401
        _GATE_WORD_SEPARATORS,
        _QUOTED_SEP_SENTINELS,
        _SSH_FAMILY_VERBS,
        _cannot_name_ssh_verb,
        _gate_words,
        _glob_can_name_ssh_verb,
    )
    from kiro_crew.security.argv_floor_ssh_operand import (  # noqa: F401
        _ARITH_INT_LITERAL_RE,
        _BRACE_EXPANSION_CAP,
        _BRACE_GROUP_RE,
        _BRACE_RANGE_RE,
        _EXPANSION_DEFAULT_RE,
        _GIT_WORD,
        _HOSTNAME_SUBSTITUTION_HINTS,
        _HOSTNAME_VARIABLE_FORMS,
        _LITERAL_HOSTS,
        _URI_SCHEMES,
        _arith_int_literal_repl,
        _brace_alternatives,
        _brace_expansions,
        _operand_targets_self,
        _windows_name_is_host,
    )
    from kiro_crew.security.argv_floor_ssh_options import (  # noqa: F401
        _RSYNC_RSH_ASSIGN_RE,
        _SSH_COMMAND_OPTION_KEYS,
        _SSH_FORWARD_OPT_LETTERS,
        _SSH_ROUTING_OPTION_KEYS,
        _SSH_VALUELESS_SHORT_FLAGS,
        _VERB_FOLD_AMBIGUOUS_OPT_LETTERS,
        _VERB_VALUE_TAKING_OPT_LETTERS,
        _command_value_names_self_endpoint,
        _is_rsync_rsh_name,
        _proxyjump_value_targets_self,
        _remote_forward_value_targets_self,
        _rsync_rsh_assignment,
    )
    from kiro_crew.security.argv_floor_ssh_words import (  # noqa: F401
        _SENTINEL_RE,
        _decode_scp_host,
        _decode_url_authority,
        _dequoted,
        _env_assignment,
        _exported_environment,
        _git_config_override,
        _glob_word_spellings,
        _is_env_name,
        _mask_sq_apostrophes,
        _unmask_separators,
    )
    from kiro_crew.security.argv_floor_ssh_written import (  # noqa: F401
        _resolves_no_option_word,
        _shells_read_alike,
        _written_bodies,
        _written_nested,
        _written_scripts,
    )
    from kiro_crew.security.argv_floor_tar import (  # noqa: F401
        _GLOB_WORDS,
        _RAW_COMMAND,
        _READ_MEMO,
        _TAR_CASED_VALUE_SHORTS,
        _TAR_NO_VALUE_SHORTS,
        _TAR_OPERATION_OPTS,
        _TAR_OPERATION_SHORTS,
        _TAR_READ_VALUE_OPTS,
        _TAR_UPPER_NO_VALUE_SHORTS,
        _TAR_UPPER_VALUE_SHORTS,
        _TAR_VALUE_OPTS,
        _TAR_VALUE_SHORTS,
        _glob_host_is_self,
        _tar_archive_targets_self,
        _tar_bundle_archive_slot,
        _tar_bundle_spellings,
        _tar_operation_readings,
        _tar_option_takes_next_word,
        _tar_submitted_spellings,
    )
if TYPE_CHECKING:  # names it serves from outside its owners, from their homes
    from kiro_crew.atomic_write import on_event_loop as _event_loop_running  # noqa: F401
    from kiro_crew.security import argv_rules as _argv_rules  # noqa: F401
    from kiro_crew.security import inline_payload as _inline_payload  # noqa: F401
    from kiro_crew.security import shell_commands as _shell_commands  # noqa: F401
    from kiro_crew.security import shell_normalizer as _shell_normalizer  # noqa: F401
    from kiro_crew.security.call_views import (  # noqa: F401
        once_per_call,
        substitution_budget,
        substitution_budget_spent,
    )
    from kiro_crew.security.denied_rules import (  # noqa: F401
        _GIT_PUBLISH_UNGATED,
    )
    from kiro_crew.security.deny_audit_rows import (  # noqa: F401
        note_outside_read,
        unread,
    )
    from kiro_crew.security.host_addresses import (  # noqa: F401
        _darwin_interface_addresses,
        _linux_netlink_addresses,
        _windows_interface_addresses,
    )
    from kiro_crew.security.hosts_file import (  # noqa: F401
        _ctime_is_creation_time,
        _decoded_chunks,
        _hosts_content_digest,
        _HostsFileTooLarge,
        _HostsFileUnreadable,
        _parse_hosts_chunks,
    )
    from kiro_crew.security.inline_payload import (  # noqa: F401
        _INLINE_DYNAMIC_EXEC_RE,
        _decoded_b64_literal_sources,
        _has_self_importing_inline_program,
    )
    from kiro_crew.security.self_kill_windows import _windows_self_kill  # noqa: F401
    from kiro_crew.security.shell_commands import (  # noqa: F401
        _double_quoted_substitution_bodies,
        _double_quoted_substitution_spans,
        _heredoc_body_substitutions,
        _is_message_line,
        _proven_body_spans,
        _without_quoted_heredoc_text,
        heredoc_text_spans,
        read_commands,
    )
    from kiro_crew.security.shell_normalizer import (  # noqa: F401
        _AMBIGUOUS_EXPANSION_RE,
        _PROCESS_SUBSTITUTION_OPENERS,
        _PYTHON_INLINE_PROGRAM_FLAGS,
        _PYTHON_OPERAND_FLAGS,
        _PYTHON_PROGRAM_RE,
        _REDIRECT_START_RE,
        _SHELL_WRAPPER_CHARS,
        _argv_programs,
        _backtick_closer,
        _cased_payload,
        _cut_at_operator,
        _data_consumer_exempt,
        _debracket,
        _decode_printf_escapes,
        _decode_shell_quoted_literals,
        _dequote_token,
        _ends_argv,
        _glob_could_expand_to,
        _is_mint_verb,
        _is_self_program,
        _iter_shell_chars,
        _matching_close_paren,
        _nested_shell_payloads,
        _only_single_quoted_openers,
        _opens_comment,
        _program_basename,
        _push_option_matches,
        _push_token_redirection,
        _push_token_shell_read,
        _redirect_consumes_next,
        _resolve_param_defaults,
        _self_tokens,
        _shell_join_continuations,
        _shell_payload_walk,
        _shell_quote_walk,
        _split_push_command_segments,
        _split_shell_words,
        _strip_redirect,
        _substitution_bodies,
        _substitution_depth_delta,
        _xargs_here_string_rebuild,
    )
    from kiro_crew.security.shell_normalizer_escapes import reads_escapes  # noqa: F401
    from kiro_crew.security.shell_normalizer_walk import _BACKTICK_BODY_ESCAPE_RE  # noqa: F401
    from kiro_crew.security.shell_normalizer_windows_paths import (  # noqa: F401
        _COMMAND_SEPARATORS,
        _PATH_SEPARATOR_BACKSLASH_RE,
        _PROGRAM_WORD_RE,
        _with_backslash_path_separators,
    )
    from kiro_crew.security.vocabulary import (  # noqa: F401
        _KILL_BY_NAME_PROGRAMS,
        _SELF_NAME_RE,
    )
