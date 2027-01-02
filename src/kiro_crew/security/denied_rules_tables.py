"""The lookups and floor rule sets keyed to the built-in catalog rows.

The rule lookups by id and by pattern, the git-publish and self-protection rule
id sets the argv-structural floor enforces with the second-line notes a floor
denial prints, the interpreter-payload rule set, and the flat list of pattern
strings ``cli_commands`` imports. Each pattern table is built from the catalog
rows at import from the same rule ids as its id set, so the two cannot drift
apart. ``is_denied``'s floor branch reads these sets and notes; the argv floor
imports only the sentinel it reports for a push it cannot verify
(``_GIT_PUBLISH_UNGATED``).

:mod:`kiro_crew.security.denied_rules` is the import path of every name defined
here.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from .denied_rules_catalog import BUILTIN_DENIED_RULES, PIN_ONLY_DENIED_RULES

if TYPE_CHECKING:
    from .denied_rules_catalog import DeniedCommandRule


_RULES_BY_ID: dict[str, DeniedCommandRule] = {
    r.id: r for r in (*BUILTIN_DENIED_RULES, *PIN_ONLY_DENIED_RULES)
}

# Reverse map includes pin-only rows for persisted governance and SEL enrichment.
_RULE_ID_BY_PATTERN: dict[str, str] = {r.pattern: r.id for r in _RULES_BY_ID.values()}


# ── Git-publish rule patterns are NOT evaluated in the Python regex tier ──
# The ``git-publish`` category rules exist in the catalog for UI display /
# opt-out parity, but git-publish enforcement is done by the verb-anchored ``_is_git_publish``
# / ``_is_push_to_protected_branch`` floor (evaluated BEFORE the regex tiers), gated per catalog
# row: a disabled row stays disabled.  Only the ungated anti-obfuscation branch
# (``_GIT_PUBLISH_UNGATED``, reported as ``git-publish-push-brace-expansion-refspec``) ignores
# opt-out.  Their patterns were authored for
# kiro-cli's linear-time (RE2-style) engine; under Python's backtracking
# ``re`` the nested ``(?:...)*`` quantifiers are catastrophic (ReDoS) on
# pathological flag-spam input, so they must never reach ``re.search``.  The
# always-on floor already covers every case these patterns would (protected
# targets denied, feature branches allowed), so skipping them loses no coverage.
_GIT_PUBLISH_RULE_CATEGORY = "git-publish"
# Single filtered view of the catalog so the pattern set and the id set below
# cannot drift apart (both must cover exactly the git-publish rules).
_GIT_PUBLISH_RULES: tuple[DeniedCommandRule, ...] = tuple(
    r for r in BUILTIN_DENIED_RULES if r.category == _GIT_PUBLISH_RULE_CATEGORY
)
_GIT_PUBLISH_RULE_PATTERNS: frozenset[str] = frozenset(r.pattern for r in _GIT_PUBLISH_RULES)

# Tag returned by ``_git_publish_floor_tags`` for the anti-obfuscation branches
# (substitution glue, unparseable push, no clean push segment). Deliberately not
# a rule id: these are what make the gated rules non-bypassable, so no opt-out
# may reach them. The leading NUL-ish sentinel shape cannot collide with a slug.
_GIT_PUBLISH_UNGATED = "\x00git-publish-unverifiable"

# ``id -> pattern`` for the git-publish rules, so a floor denial can report the
# rule's own pattern (as the regex tier does) instead of an opaque label: the
# human string "git push" would map back to NO rule id in the SEL audit trail.
_GIT_PUBLISH_FLOOR_BY_ID: dict[str, str] = {r.id: r.pattern for r in _GIT_PUBLISH_RULES}

# Why a git-publish floor denial happened, in words. Same role as
# ``_SELF_PROTECTION_FLOOR_NOTES``: the floor routinely fires on input the
# catalog pattern does NOT literally match, because these patterns are kept out
# of ``re`` entirely (ReDoS) and the verb-anchored floor is the only enforcement.
# Presentation-only SECOND line — ``RecoveryCard.tsx`` parses the pattern from
# the first line with a per-line end-anchored regex.
_GIT_PUBLISH_FLOOR_NOTES: dict[str, str] = {
    "git-publish-push-bare": (
        "Matched structurally on the parsed push arguments, not by the pattern text above: "
        "the push names no branch, so it publishes whatever branch is checked out."
    ),
    "git-publish-push-single-arg": (
        "Matched structurally on the parsed push arguments, not by the pattern text above: "
        "the push names a remote but no branch, so it publishes to the configured upstream."
    ),
    "git-publish-push-protected-branch-name": (
        "Matched structurally on the parsed push arguments, not by the pattern text above: "
        "a refspec resolves to a protected branch after shell quoting is collapsed."
    ),
    "git-publish-push-protected-ref-path": (
        "Matched structurally on the parsed push arguments, not by the pattern text above: "
        "a refs/heads, heads/ or remotes/ ref path resolves to a protected branch."
    ),
    "git-publish-push-wildcard-refspec": (
        "Matched structurally on the parsed push arguments, not by the pattern text above: "
        "a wildcard refspec expands to many refs, which can include a protected branch."
    ),
    "git-publish-push-mirror-all": (
        "Matched structurally on the parsed push arguments, not by the pattern text above: "
        "--mirror/--all push every local ref regardless of any explicit refspec."
    ),
    "git-publish-push-ambiguous-ref": (
        "Matched structurally on the parsed push arguments, not by the pattern text above: "
        "the destination is a symbolic ref that only resolves when the push runs."
    ),
}

# The one git-publish rule whose coverage is an UNGATED branch: brace expansion
# is caught by ``_AMBIGUOUS_EXPANSION_RE`` inside the unverifiable-glue check, so
# disabling this row would change nothing and the Settings surface must keep
# rendering it locked (see ``floor_enforced_builtin_command_ids``).
_GIT_PUBLISH_UNGATED_RULE_IDS: frozenset[str] = frozenset(
    {"git-publish-push-brace-expansion-refspec"}
)

# The catalog rules the always-on environment-credential check
# (``denied_rules._check_env_credential_access``) runs by id, whatever the opt-out
# state. Held here, beside the floor set, so the check and the Settings lock read
# one tuple and cannot name different rules.
_ENV_CRED_SHARED_RULE_IDS: tuple[str, ...] = (
    "credential-exfil-env-grep-aws",
    "credential-exfil-env-awk-sed-aws",
    "credential-exfil-printenv-aws",
)

# Catalog rules whose ENFORCEMENT is an always-on floor that no opt-out reaches:
# the one explicit id in ``_GIT_PUBLISH_UNGATED_RULE_IDS`` (NOT the whole
# git-publish category: every other git-publish row is gated per row by the floor
# and stays opt-out-able) and the rules the environment-credential check shares.
_FLOOR_ENFORCED_RULE_IDS: frozenset[str] = _GIT_PUBLISH_UNGATED_RULE_IDS | frozenset(
    _ENV_CRED_SHARED_RULE_IDS
)


def floor_enforced_builtin_command_ids() -> frozenset[str]:
    """Built-in rule ids enforced by an always-on floor (not opt-out-able).

    These rules exist in the catalog for display parity, but their enforcement
    consults no opt-out state: the ungated anti-obfuscation branch of the
    verb-anchored git-publish floor (``_is_git_publish`` /
    ``_is_push_to_protected_branch``), and the environment-credential check
    (``_check_env_credential_access``), which runs its shared rules by id.  Both
    run before the configurable tiers.  Persisting one of these ids into
    ``disabled_ids`` changes nothing — the Settings surface must render them
    locked/forced-on and the toggle API must reject a disable, or the opt-out is a
    silent no-op (UI reports success, the floor still denies).

    DISPLAY/API accessor only: nothing in the enforcement path reads it, so it
    cannot weaken the floor.  Pure and deterministic (a module-scope constant
    naming the always-on rule ids), safe to call from any thread.
    """
    return _FLOOR_ENFORCED_RULE_IDS


# Self-protection rules that get the argv-structural floor (``_self_token_frames``
# -> a per-rule predicate), which sees the de-escaped, de-quoted argv that the
# raw-text regex tier cannot. Two enforcement stories share the mechanism:
#   * credential-mint / self-kill: floor-PRIMARY. Their catalog ``pattern`` is a
#     human-auditable SUBSET; a raw-string match cannot resolve shell quoting or
#     redirection, and a pattern loose enough to try would re-block ordinary
#     paths, so the floor carries enforcement.
#   * dev-mode confirm flag: regex+floor UNION. The regex catches the raw-text
#     literal; the floor additionally catches quote-splitting inside the token.
# All members stay in the regex tier (only git-publish is removed from ``re``);
# the floor is a union with it, never a replacement, and each predicate runs
# only while its row is in the effective set, so an operator-disabled rule stays
# disabled.
_SELF_PROTECTION_FLOOR_RULE_IDS: frozenset[str] = frozenset(
    {
        "credential-exfil-kirocrew-token",
        "self-protection-kill",
        "self-protection-dev-mode-out-of-root-confirm",
        "sandbox-escape-ssh-self",
        "sandbox-escape-git-tar-self",
    }
)
_SELF_PROTECTION_FLOOR_BY_ID: dict[str, str] = {
    r.id: r.pattern for r in BUILTIN_DENIED_RULES if r.id in _SELF_PROTECTION_FLOOR_RULE_IDS
}
_SELF_PROTECTION_FLOOR_PATTERNS: frozenset[str] = frozenset(_SELF_PROTECTION_FLOOR_BY_ID.values())

# The self-management SUBCOMMAND floors named in this set -- restart, update,
# gateway restart, cloud <destructive>, skills authority-retire, cron remove -- have NO
# catalog row and NO opt-out.  A regex
# row (``.*kiro.?crew ... restart.*`` and siblings) opening with an unbounded any-run would
# match the product name in a worktree path plus the verb word later, denying
# ``ls ~/kirocrew-wt/restart.log``, and adds nothing to the structural predicate, which requires
# the product to be the argv's own PROGRAM (console script or ``python -m kiro_crew``) and the
# action its LEADING subcommand.  So the floor carries the whole of enforcement -- ungated, like
# the git-publish anti-obfuscation branches: with no row there is no toggle, and a floor that
# consulted an opt-out no row can express would be a silent allow (an ``is_denied`` skipping a
# predicate whose id resolved to no pattern would never fire it).  These ids are what a refusal and
# its SEL event report; they are deliberately NOT catalog ids, and the two sets
# are pinned disjoint so a re-added row cannot silently gate a floor again.
_SELF_PROTECTION_UNGATED_FLOOR_IDS: frozenset[str] = frozenset(
    {
        "self-protection-restart",
        "self-protection-update",
        "self-protection-gateway-restart",
        "self-protection-stop",
        "self-protection-service-uninstall",
        "self-protection-service-disable",
        "self-protection-service-manager",
        "self-protection-cloud",
        "self-protection-skills-authority-retire",
        "self-protection-cron-remove",
        "self-protection-grants-approve",
    }
)

# Why a floor denial happened, in words, for the rules whose floor can fire on
# input the catalog ``pattern`` provably does NOT match.
#
# The refusal's first line reports that pattern (see the floor branch in
# ``is_denied``) so the reason and the SEL event still map back to a rule id.
# That identifier is not an explanation, though, and for a floor hit it is a
# misleading one: ``python -c "import kiro_crew"`` is denied by the argv floor,
# while the pattern it names requires a ``token`` word the command does not
# contain. A reader who trusts the line looks for the wrong thing — and the
# refusal reason is now handed to the MODEL in-band on a tool deny
# (``chat_runner._steer_policy_notice``), so a wrong explanation actively
# misdirects the agent's next attempt rather than merely reading oddly in a log.
#
# Presentation only, on the refusal's SECOND line, which both consumers ignore:
# ``RecoveryCard.tsx`` extracts the pattern with a per-line end-anchored regex
# and the suite's ``_denied_by`` partitions on the first line's separator.
#
# The ``_SELF_PROTECTION_UNGATED_FLOOR_IDS`` entries are the same shape, but
# for them the first line reports the ID itself (there is no catalog pattern to
# report), the way the gated git-publish floor does.  The opening phrase is the
# anchor ``deny_guidance`` classifies a self-protection refusal by, so every entry
# keeps it verbatim.
_SELF_PROTECTION_FLOOR_NOTES: dict[str, str] = {
    "credential-exfil-kirocrew-token": (
        "Matched structurally on the command's argv, not by the pattern text above: "
        "the product CLI is invoked to mint a dashboard token, or an inline "
        "interpreter program names the mint surface -- the CLI module, the token "
        "subcommand's module, or a token-producing product import (an imported CLI can "
        "construct the token verb itself, so no 'token' argv word need appear)."
    ),
    "self-protection-kill": (
        "Matched structurally on the command's argv, not by the pattern text above: "
        "the command signals or kills this gateway's own process."
    ),
    "self-protection-restart": (
        "Matched structurally on the command's argv: the product CLI is the argv's own "
        "program and its leading subcommand restarts this gateway. This floor has no "
        "catalog row and no opt-out."
    ),
    "self-protection-update": (
        "Matched structurally on the command's argv: the product CLI is the argv's own "
        "program and its leading subcommand self-updates this gateway. This floor has "
        "no catalog row and no opt-out."
    ),
    "self-protection-gateway-restart": (
        "Matched structurally on the command's argv: the product CLI is the argv's own "
        "program and its leading subcommands restart the gateway server. This floor has "
        "no catalog row and no opt-out."
    ),
    "self-protection-stop": (
        "Matched structurally on the command's argv: the product CLI is the argv's own "
        "program and its leading subcommand stops this gateway. This floor has no catalog "
        "row and no opt-out. A person can stop the gateway themselves: Quit in the Kiro "
        "Crew desktop app, or run the stop command of the kirocrew CLI in their own "
        "terminal."
    ),
    "self-protection-service-uninstall": (
        "Matched structurally on the command's argv: the product CLI is the argv's own "
        "program and its leading subcommands stop and remove this gateway's service. This "
        "floor has no catalog row and no opt-out. A person can stop the gateway "
        "themselves: Quit in the Kiro Crew desktop app, or run the stop command of the "
        "kirocrew CLI in their own terminal."
    ),
    "self-protection-service-disable": (
        "Matched structurally on the command's argv: the product CLI is the argv's own "
        "program and its leading subcommands stop this gateway's service and keep it from "
        "starting at boot or login. This floor has no catalog row and no opt-out. A person "
        "can stop the gateway themselves: Quit in the Kiro Crew desktop app, or run the "
        "service disable command of the kirocrew CLI in their own terminal."
    ),
    "self-protection-service-manager": (
        "Matched structurally on the command's argv: a service manager (systemctl or "
        "launchctl) is asked to stop, restart or remove this gateway's own service. This "
        "floor has no catalog row and no opt-out. A person can stop the gateway "
        "themselves: Quit in the Kiro Crew desktop app, or run the stop command of the "
        "kirocrew CLI in their own terminal."
    ),
    "self-protection-cloud": (
        "Matched structurally on the command's argv: the product CLI is the argv's own "
        "program and its leading subcommand is a destructive cloud lifecycle operation. "
        "This floor has no catalog row and no opt-out."
    ),
    "self-protection-skills-authority-retire": (
        "Matched structurally on the command's argv: the product CLI is the argv's own "
        "program and its leading subcommands retire the auto-skill authority. This "
        "stopped-installation recovery must run from the operator's own terminal, so "
        "this floor has no catalog row and no opt-out."
    ),
    "self-protection-cron-remove": (
        "Matched structurally on the command's argv: the product CLI is the argv's own "
        "program and its leading subcommands remove a scheduled job. The CLI removes any "
        "chat's job, so an agent's shell may not run it: remove a job this chat owns with "
        "the cron_remove or cron_remove_all tool, and any other job from the dashboard "
        "Schedule page or the user's own terminal. This floor has no catalog row and no "
        "opt-out."
    ),
    "self-protection-grants-approve": (
        "Matched structurally on the command's argv: the product CLI is the argv's own "
        "program and its leading subcommands approve an app's grant request (which "
        "creates a credential for that app), resume a paused grant or a paused Bot "
        "(resume-bot), or make or renew a credential for the owner's program on another "
        "machine (create-remote, renew-remote). Those are the "
        "machine owner's decisions, so an agent's shell may not run them or their help: "
        "tell the user the exact command to run in their own terminal. Reading, showing "
        "and denying requests stay allowed. This floor has no catalog row and no opt-out."
    ),
    "self-protection-dev-mode-out-of-root-confirm": (
        "Matched structurally on the command's argv, not by the pattern text above: "
        "shell de-escaping resolves an argument to the operator's "
        "`--confirm-out-of-install-root` attestation flag, which agent commands "
        "may never carry."
    ),
    "sandbox-escape-ssh-self": (
        "Matched structurally on the command's argv, not by the pattern text above: "
        "the ssh/scp/sftp/rsync target is THIS machine or is not classified yet; reaching "
        "this machine would re-enter the host outside the agent sandbox. (1) PENDING, "
        "retry: the first command naming a new DOTTED hostname in this gateway process is "
        "refused while a background DNS check runs, on Linux a non-loopback IP address "
        "is refused until this machine's address list loads, and outside Windows a dotless "
        "name is refused while a hosts file over 64 KiB is still being read in the "
        "background. Wait a few seconds and retry "
        "this exact command. If it is still refused, wait a minute, retry, and retry again "
        "a few seconds later: a retry after that wait can start a new check and be refused "
        "while it runs. The command runs once the target is classified as remote. (2) Still "
        "refused after those retries: a name that "
        "did not resolve (a failed lookup is never trusted as an allow), so use a name DNS "
        "can resolve or the host's IP address instead of an ssh_config-only alias (on "
        "Windows such an alias is checked only when the whole command is the system client "
        "by its full path, `C:/Windows/System32/OpenSSH/ssh.exe <alias> <command>`); an IP "
        "address while this machine's address list cannot be read, so use a resolvable "
        "name; a dotless name on Windows when the hosts file is over 64 KiB, since its "
        "content cannot be verified, so use the full hostname or an IP address; "
        "or the target is this machine (localhost, a loopback address or alias, or "
        "one of this host's own names or addresses), which is never allowed. (3) FORWARDED "
        "port: the "
        "port is part of the target, so a forwarded port on a loopback address (a container "
        "or VM behind `ssh -p 2222 localhost`) is denied like the host, since sshd here "
        "could listen on that port too. When that port is a tunnel the machine's owner "
        "holds open to another machine (a container, a VM, or a remote dev box behind a "
        "port forward), the owner, not the agent, can list it from their own terminal with "
        "`kirocrew security ssh-ports add <port>`; a listed port is allowed only on "
        "localhost, 127.0.0.1 or ::1 and only when the command names it explicitly (-p, "
        "-P, -o Port=, or rsync -e 'ssh -F none -p') and passes -F none (or -F /dev/null), "
        "since an ssh config file can send localhost to this machine's sshd; an ssh://, scp://, sftp:// or rsync:// URL "
        "stays refused whatever its port, and port 22 cannot be listed. (4) WILDCARD: "
        "a `*` word can be read as a possible ssh, and a later word that names this machine, "
        "such as a bare `0` (0.0.0.0, read as this machine), as its target. A backtick span "
        "is read this way even inside single quotes, so a cron schedule such as `0 3 * * 0` "
        "in backticks is refused; in a schedule, write Sunday as `7`."
    ),
    "sandbox-escape-git-tar-self": (
        "Matched structurally on the command's argv, not by the pattern text above: a git "
        "or tar command opens an ssh transport to THIS machine or runs a command that dials "
        "this host in place of the transport, which would re-enter the host outside the agent "
        "sandbox the way `ssh localhost` does. Refused forms: a scp-like `host:path`, an "
        "ssh/git+ssh/ssh+git URL, or (tar) a `host:file` whose host is this machine; and, "
        "whose value dials this host, `git clone ext::<command>`, a `-c core.sshCommand=` "
        "config or a `GIT_SSH`/`GIT_SSH_COMMAND` environment override, `tar --rsh-command`, "
        "or an `--upload-pack`/`--receive-pack` program. Only this host's literal names and "
        "addresses are refused, as a remote or as a host in one of those command values "
        "(localhost, 127.0.0.0/8, ::1, and this host's own cached names/FQDN; an unquoted "
        "glob host such as `local*` counts when it can match one, while a quoted glob, "
        "`github*` or a refspec such as `*:*` is not a host); there is no "
        "DNS lookup and no pending refusal, so a dotted remote such as github.com or a "
        "ProxyJump bastion is never refused by this floor and retrying the same command "
        "does not change the answer. "
        "Local use is allowed: git add/commit/status/log/diff, git clone of a local path or "
        "an http(s) URL, git fetch of a remote that is not this host, and tar of a local "
        "archive."
    ),
}

# The INTERPRETER-payload rules.  They are ordinary regex-tier rules, but an
# interpreter CONCATENATES adjacent string literals, so they are additionally matched
# against a copy of the text with those joins collapsed.
_INTERPRETER_RULE_IDS: frozenset[str] = frozenset(
    {
        "credential-exfil-kirocrew-token-argv",
        "self-protection-kill-interpreter",
        "self-protection-grants-approve-argv",
    }
)
_INTERPRETER_RULE_PATTERNS: frozenset[str] = frozenset(
    r.pattern for r in BUILTIN_DENIED_RULES if r.id in _INTERPRETER_RULE_IDS
)
# ``'p' + 'kill'`` is ONE string by the time the interpreter runs it.
_LITERAL_CONCAT_RE = re.compile(r"""['"]\s*\+\s*['"]""")

# ``self-protection-grants-approve-argv`` is matched in code, not by a regex: its two
# alternatives as regexes had two and three unbounded gaps and backtracked
# polynomially on a long run of their own words, and a length cap on a gap let a
# padded payload through. Its catalog pattern never matches and is only its identity;
# ``_DenyMatcher`` and the interpreter copy in ``deny_gate`` call ``_grants_argv_hit``.
_GRANTS_ARGV_PATTERN = next(
    r.pattern for r in BUILTIN_DENIED_RULES if r.id == "self-protection-grants-approve-argv"
)
_QUOTE_RE = re.compile(r"""['"]""")
# A quoted name is ``[\w.:/\\-]*kiro[-._]?crew[\w.]*``, read in parts (``_is_quoted_name``).
_GRANTS_NAME_HEAD_RE = re.compile(r"[\w.:/\\-]*")
_GRANTS_NAME_CORE_RE = re.compile(r"kiro[-._]?crew", re.IGNORECASE)
_GRANTS_NAME_TAIL_RE = re.compile(r"[\w.]")
_GRANTS_WORD_RE = re.compile("grants", re.IGNORECASE)
_GRANTS_VERB_RE = re.compile("approve|resume|resume-bot|create-remote|renew-remote", re.IGNORECASE)
_GRANTS_GAP_RE = re.compile(r"[\s,\[\]\(\)+*'\"=\w-]*", re.IGNORECASE)
# A call that executes a string: the sink list of ``credential-exfil-kirocrew-token-argv``,
# then ``\s*\(?\s*[a-z]{0,2}`` and the string's opening quote. Read backwards from each
# quote, never as one forward regex: ``spawn\w*`` and its kin rescan a long word run
# from every start in it, which is quadratic. Every sink ends in a word character, so
# it ends exactly where the run of spaces and ``(`` before the quote begins.
# No letter or digit stands before a sink, so the tail of a longer word
# (``subsystem's``, ``recall(``) is not one. An underscore may: ``_run(``, ``my_system(``.
_GRANTS_SINK_FIXED_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:os\.system|os\.popen|check_call|check_output|popen\d?|getoutput"
    r"|getstatusoutput|commands\.getoutput|system|shell_exec|passthru|proc_open"
    r"|kernel\.system|io\.popen)\Z",
    re.IGNORECASE,
)
# ``run`` and ``call`` are also plain English: "run 'kirocrew grants approve'" in a
# commit message tells the owner what to type. They count as a sink only with their
# ``(``. ``call <command>`` as a cmd.exe line is a real run of the product, which the
# argv floor refuses.
_GRANTS_SINK_PAREN_RE = re.compile(r"(?<![A-Za-z0-9])(?:run|call)\Z", re.IGNORECASE)
_GRANTS_SINK_FIXED_MAX = len("commands.getoutput")
_GRANTS_LETTER_RE = re.compile(r"[a-z]", re.IGNORECASE)
_GRANTS_WORD_CHAR_RE = re.compile(r"\w")
_GRANTS_SPACE_RE = re.compile(r"\s")
_GRANTS_EXEC_RE = re.compile("exec", re.IGNORECASE)
_GRANTS_SPAWN_RE = re.compile("spawn|create_subprocess_", re.IGNORECASE)
_GRANTS_SYNC_RE = re.compile(r"sync\Z", re.IGNORECASE)
_GRANTS_EXEC_OWNER_RE = re.compile(r"(?:os|child_process)\.\Z", re.IGNORECASE)
_GRANTS_SINK_NAME_RE = re.compile(r"\b(?:kiro[-._]?crew|irocrew)\b", re.IGNORECASE)
_GRANTS_SINK_WORD_RE = re.compile(r"\bgrants\b", re.IGNORECASE)
_GRANTS_SINK_VERB_RE = re.compile(
    r"\b(?:approve|resume|resume-bot|create-remote|renew-remote)\b", re.IGNORECASE
)


def _is_quoted_name(inner: str) -> bool:
    r"""``[\w.:/\\-]*kiro[-._]?crew[\w.]*`` over all of *inner*, in linear time.

    As one regex, the leading class backtracks over a long word and retries the tail
    from each place, which is quadratic. The name's own characters are all in the
    leading class, so a name fits when it lies before the first character outside that
    class and reaches the run of ``[\w.]`` that closes *inner*. Two names never
    overlap (only the first letter is ``k``), so ``finditer`` sees every one.
    """
    lead = _GRANTS_NAME_HEAD_RE.match(inner)
    head = lead.end() if lead else 0
    tail = len(inner)
    while tail > 0 and _GRANTS_NAME_TAIL_RE.match(inner, tail - 1):
        tail -= 1
    return any(m.end() >= tail for m in _GRANTS_NAME_CORE_RE.finditer(inner, 0, head))


def _grants_argv_literal_hit(text: str) -> bool:
    r"""Whether *text* holds the name, ``grants`` and the verb as adjacent quoted words.

    It is the regex
      Q [\w.:/\\-]*kiro[-._]?crew[\w.]* Q  GAP*  Q grants Q  GAP*  Q VERB Q
    (Q a quote, GAP the separator class, VERB ``_GRANTS_VERB_RE``) read over the text between consecutive quote
    characters: each quoted word is such a span, and a gap is quotes plus spans made of
    GAP characters only. One pass over those spans, so the cost is linear in *text*
    with no length cutoff. The earliest name and the earliest ``grants`` after it are
    kept: a later one can only match where the earlier one already does. A word needs
    its own two quotes, so the next word starts two spans on.
    """
    quotes = [m.start() for m in _QUOTE_RE.finditer(text)]
    name = word = -1
    for span in range(len(quotes) - 1):
        inner = text[quotes[span] + 1 : quotes[span + 1]]
        if word >= 0 and span >= word + 2 and _GRANTS_VERB_RE.fullmatch(inner):
            return True
        if name >= 0 and word < 0 and span >= name + 2 and _GRANTS_WORD_RE.fullmatch(inner):
            word = span
        if not _GRANTS_GAP_RE.fullmatch(inner):
            name = word = -1
        if name < 0 and _is_quoted_name(inner):
            name = span
    return False


def _sink_ends_at(text: str, end: int, paren: bool) -> bool:
    """Whether one of the sinks ends at *end* (a word run's end, or a fixed name).

    *paren* says a ``(`` follows; ``run`` and ``call`` are sinks only then.
    """
    start = max(0, end - _GRANTS_SINK_FIXED_MAX)
    if _GRANTS_SINK_FIXED_RE.search(text, start, end):
        return True
    if paren and _GRANTS_SINK_PAREN_RE.search(text, start, end):
        return True
    run = end
    while run > 0 and _GRANTS_WORD_CHAR_RE.match(text, run - 1):
        run -= 1
    # ``spawn\w*`` and ``create_subprocess_\w*``: the name anywhere in the word run.
    if _GRANTS_SPAWN_RE.search(text, run, end):
        return True
    # ``exec\w*sync``: ``exec``, then ``sync`` closing the run.
    if _GRANTS_SYNC_RE.search(text, run, end) and _GRANTS_EXEC_RE.search(text, run, end - 4):
        return True
    # ``os.exec\w*`` and ``child_process.exec\w*``: the run opens with ``exec``.
    return bool(
        _GRANTS_EXEC_RE.match(text, run, end)
        and _GRANTS_EXEC_OWNER_RE.search(text, max(0, run - len("child_process.")), run)
    )


def _sink_opens(text: str, quote: int) -> bool:
    r"""Whether ``SINK \s*\(?\s*[a-z]{0,2}`` ends right before the quote at *quote*."""
    for letters in range(3):
        cut = quote - letters
        if cut < 0 or (letters and not _GRANTS_LETTER_RE.match(text, cut)):
            return False
        end, parens = cut, 0
        while end > 0 and (text[end - 1] == "(" or _GRANTS_SPACE_RE.match(text, end - 1)):
            parens += text[end - 1] == "("
            end -= 1
        if parens <= 1 and _sink_ends_at(text, end, parens == 1):
            return True
    return False


def _grants_sink_string_hit(text: str) -> bool:
    r"""Whether a quoted string handed to an executing call names ``<name> grants <verb>``.

    It is the regex ``SINK \s*\(?\s*[a-z]{0,2} Q [^Q]* name [^Q]* grants [^Q]* verb``
    with each word bounded by ``\b``. Each quote is tested once for a sink before it,
    and each string such a quote opens, up to the next quote, is read with one forward
    search per word from where the last one ended: the earliest match of each word
    ends no later than any other, so it never loses a match. Linear, no cutoff.

    A string ends at the next quote of its own character that no backslash precedes,
    so the verb in inner quotes (``"kirocrew grants \"approve\" x"``,
    ``'kirocrew grants "approve" x'``) is still read. Only a quote with a sink before
    it is read to its end; such strings of one quote character never overlap, so no
    character is read more than twice.
    """
    quotes = [m.start() for m in _QUOTE_RE.finditer(text)]
    closes: dict[str, int] = {}
    ends = []
    for quote in reversed(quotes):
        ends.append(closes.get(text[quote], len(text)))
        if quote == 0 or text[quote - 1] != "\\":
            closes[text[quote]] = quote
    for quote, end in zip(quotes, reversed(ends)):
        if not _sink_opens(text, quote):
            continue
        found = _GRANTS_SINK_NAME_RE.search(text, quote + 1, end)
        if found:
            found = _GRANTS_SINK_WORD_RE.search(text, found.end(), end)
        if found:
            found = _GRANTS_SINK_VERB_RE.search(text, found.end(), end)
        if found:
            return True
    return False


def _grants_argv_hit(text: str) -> bool:
    """``self-protection-grants-approve-argv``: either alternative, each linear."""
    return _grants_argv_literal_hit(text) or _grants_sink_string_hit(text)


# ── Back-compat alias ──
# Retained as a DERIVED flat string list so ``platform/security_authority`` and
# ``cli_commands`` keep importing a ``list[str]``.  Its members are now REGEX
# strings (string identity only — the match semantics moved to ``re.search``).
BUILTIN_DENY_PATTERNS: list[str] = [r.pattern for r in BUILTIN_DENIED_RULES]
