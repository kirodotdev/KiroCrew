"""Remediation guidance attached to a denied tool call — the "do this instead" half.

A refusal that states only WHY leaves the model to invent a way forward, and for
credential work the invention is systematically wrong in a way that costs the
user the capability entirely: the agent re-tries the same shape under a
different reader (``cat`` → ``head`` → ``python open``), each of which the same
rule family blocks, and then reports that the host has no AWS access at all.
The sanctioned path was available the whole time — nothing ever told it.

Guidance is keyed by the CLASS of thing the gate refused, and the class is
resolved by asking WHICH PRODUCER refused, because they do not all know the same
things:

* A producer that names a catalog rule — the regex tier, the argv-structural
  self-protection floor, the git-publish floor — yields the class from that
  rule's identity: :data:`_RULE_CLASSES`, else its category via
  :data:`_CATEGORY_CLASSES`. Identity is authoritative and nothing else is
  consulted for such a refusal, INCLUDING when the rule has no guidance to offer:
  a rule's silence is an answer, and letting it fall through would hand a
  destructive-instance refusal the enterprise-SSO prose its command's
  ``--profile sso`` happens to match. Reading the class out of the rule's REGEX
  SOURCE instead is accidental, and it mis-keys the ten ``credential-exfil`` rules
  that block moving AWS credentials OUT: their patterns name the credential
  environment variables, so they draw credential-READ prose telling the caller
  that AWS CLI calls are not blocked and to run the command it wanted. That is
  fail-wrong, which this module holds to be worse than silence.
* A producer that refuses GENERICALLY — the un-weakenable fnmatch overlay, whose
  globs carry no rule at all, plus the sensitive-path floor and the
  exfiltration-shape audit, which name no path and no rule — yields the class
  from anchor phrases in the refusal text and, for the sensitive-path floor, from
  the subject. A classifier is the right tool exactly there.

The subject is therefore read only on the second path. It has to be: a command
refused for moving a credential necessarily CONTAINS the credential's name, so a
subject weighed against a rule's own verdict would pull those ten rules straight
back to the credential-read answer by that route alone.

``test_deny_guidance.py`` drives the real producers rather than asserting on
copied strings, so an anchor that drifts fails there instead of silently
degrading to no guidance, and a census over the catalog fails when a rule in a
remediation category resolves to no guidance at all — so a rule added later
cannot ship silently unremediated. The index is built on first use rather than at
import because the rules an EDITION contributes arrive through the
``DeniedRuleProvider`` seam and are not knowable until it is composed.

The remediation prose is static, and none of it is interpolated from the command,
which is what keeps it safe to hand back to a model that may be acting on
injected content: it names the sanctioned path, never a way around the rule.
:func:`credential_tool_hint` reads the host's MCP configuration only to decide
whether it is sent, and puts no value from it into its text.

A rule may carry its own ``note`` (``DeniedCommandRule.note``), and a refusal by
that rule is answered with the note instead of its class's prose. That is how an
edition names its own sanctioned route for a rule it contributes, which the core
must not name. A note is written by the rule's author and never taken from the
refused call, so it is as static as the prose here.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any, Iterable, Mapping

from kiro_crew import platform_compat, security
from kiro_crew.platform import context as platform_context
from kiro_crew.platform.capability_bound import bind_capability_manager
from kiro_crew.platform.defaults import DefaultCapabilityManager
from kiro_crew.security import denied_rules
from kiro_crew.security import s3_direction as _s3_direction
from kiro_crew.security.diagnostics import refusal_rule_id

logger = logging.getLogger(__name__)

#: Deny classes. The split follows what the caller must DO differently, which is
#: why AWS and enterprise-SSO credentials are separate: one has a local
#: resolution the agent can drive itself (the SDK reads the profile), the other
#: can only be re-established by the human in their own terminal.
DENY_CLASS_AWS_CREDENTIAL = "aws_credential"
DENY_CLASS_SSO_CREDENTIAL = "sso_credential"
DENY_CLASS_SECRET_FILE = "secret_file"
DENY_CLASS_TRUST_ROOT = "trust_root"
DENY_CLASS_EXFIL_SHAPE = "exfil_shape"
DENY_CLASS_SELF_PROTECTION = "self_protection"
#: A destructive SQL statement matched as TEXT on the command line. The ``sql``
#: rules are plain text matches over the whole line, so they refuse the statement
#: inside a heredoc body, a ``printf`` argument or an inline program exactly as
#: they refuse one handed to a database client, and the bare pattern line does not
#: say so. Its own class because the two readings need opposite next steps: a
#: statement that was going to RUN belongs to the user, while prose that merely
#: mentions one is written with the file-editing tool and referenced by path.
DENY_CLASS_STATEMENT_TEXT = "statement_text"
#: The sensitive-path gate could not canonicalise the path within its budget and
#: refused fail-closed WITHOUT matching anything. Its own class because every
#: other class's remediation presumes a real match, and a refusal that reads as
#: one sends an agent hunting for a credential in an ordinary project file.
DENY_CLASS_PATH_UNVERIFIED = "path_unverified"
#: A download piped straight into a shell (``curl ... | sh``) — the usual shape
#: of a one-line installer. Its own class because the next step is not obvious
#: and the wrong guesses are both bad: re-spelling it, or saving the script to a
#: file and running that (the same action in two steps), or promising the user a
#: permission that does not exist. The step that IS open is handing the user the
#: command to run in their own terminal.
DENY_CLASS_REMOTE_SCRIPT = "remote_script"

#: An ``aws s3 cp|mv|sync`` the direction reader could not read on a line that
#: LOOKS like a download (an ``s3://`` source, a local destination). The three
#: ``credential-exfil-s3-*`` rows exist to stop an UPLOAD, so their
#: :data:`DENY_CLASS_EXFIL_SHAPE` prose ("move a local file's contents off this
#: host") misdescribes a download. The reader treats a shape it cannot parse as a
#: possible upload and denies, so the actionable step is to write the download in
#: a form the reader CAN read, not to hand the file to the user. Chosen only when
#: the subject is download-shaped; an actual upload keeps the exfil-shape prose.
DENY_CLASS_S3_UNREAD_DOWNLOAD = "s3_unread_download"

#: The ``-d @`` file-body row (``data-exfil-curl-file-body``). The gate matches
#: that text anywhere on the line, so it also stops a ``date`` epoch conversion or
#: a search for the flag itself, and the exfil-shape prose names no form that
#: passes. This class keeps the upload answer and adds the forms that do pass.
#: Chosen only for the exfil GATE's refusal, by the rule id on its own diagnostic
#: line. The regex tier's row for the same id matches ``curl`` with a ``--data @``
#: form; it applies the SAME inert-line carve-out as the substring tier
#: (``deny_gate_narrowing._file_body_narrows``), so on POSIX an inert search this prose says
#: passes passes both tiers. On Windows that narrower returns False, so the regex
#: tier stays fail-closed there.
DENY_CLASS_FILE_BODY_TEXT = "file_body_text"
_FILE_BODY_RULE_ID = "data-exfil-curl-file-body"

#: Ordered (class, anchors) rules, matched case-insensitively as substrings of
#: the refusal text. Order is precedence and is load bearing: a command can
#: satisfy two classes at once (reading a credential file INTO an outbound
#: request body is both), and the narrower verdict is the one worth acting on.
#: The trust root comes first because it is the one class where the answer is
#: "you cannot, and neither can a workaround" — offering a credential remedy
#: there would send the model looking for a path that must not exist.
_CLASS_ANCHORS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        DENY_CLASS_TRUST_ROOT,
        ("governance trust-root", "write-protected config path"),
    ),
    (
        DENY_CLASS_SSO_CREDENTIAL,
        ("sso", "cookie"),
    ),
    (
        DENY_CLASS_AWS_CREDENTIAL,
        (
            ".aws",
            # The full variable names are in _NAMED_PATTERN_ANCHORS below.
            "aws_secret",
            "aws_access",
            "aws_session",
            "aws credentials from environment",
            "imds endpoint",
            "169.254.169.254",
            "boto3",
            "botocore",
        ),
    ),
    (
        DENY_CLASS_EXFIL_SHAPE,
        ("data-exfiltration pattern",),
    ),
    (
        DENY_CLASS_SELF_PROTECTION,
        ("matched structurally on the command's argv",),
    ),
    # Widest credential anchor last: every more specific credential class above
    # also matches these phrases, so leading with them would collapse the whole
    # taxonomy into one generic answer.
    #
    # Every anchor in this table is deliberately GENERIC. The public core must not
    # carry any edition's credential-tool or identity-store names, so a refusal
    # naming one of those degrades to this widest class — whose prose is written to
    # stay true for every fenced credential store, whichever client owns it —
    # rather than being classified by a marker this file is not allowed to know. An
    # edition that wants a sharper answer supplies it through its own adapter.
    (
        DENY_CLASS_SECRET_FILE,
        (
            "sensitive credential path",
            "sensitive path",
            "credentials",
            ".ssh",
            ".gnupg",
            ".netrc",
            ".npmrc",
            ".pypirc",
            "git-credentials",
        ),
    ),
)

#: Anchors matched against the pattern a refusal names (:func:`_named_identity`)
#: only, never the rest of its text or the subject. Each one is checked at its
#: class's place in :data:`_CLASS_ANCHORS`, so the precedence order is the same.
#:
#: The AWS credential variables are spelled in full because the end boundary
#: refuses a following "_": a short form such as "aws_secret" can never match
#: AWS_SECRET_ACCESS_KEY. Only the named pattern is read because other refusal
#: text often quotes a command that names a variable without reading it. A SigV4
#: upload (``curl --aws-sigv4 ... --user "$AWS_ACCESS_KEY_ID:..." -d @body.json``)
#: names them in its title, and a governance refusal quotes the command it
#: refused, under a rule that may deny ``aws`` itself; credential-read prose is
#: false for both. A glob-tier or operator-pattern refusal names the variable as
#: its pattern, and is classified.
_NAMED_PATTERN_ANCHORS: Mapping[str, tuple[str, ...]] = {
    DENY_CLASS_AWS_CREDENTIAL: (
        "aws_secret_access_key",
        "aws_access_key_id",
        "aws_session_token",
    ),
}


def _anchor_matcher(
    anchor: str, *, allow_plural: bool = False, edge: str = "[0-9a-z_]"
) -> re.Pattern[str]:
    """An anchor matcher whose edges cannot land in the middle of a word.

    A bare substring test misfires on the short anchors: ``sso`` occurs inside
    "processor", "associated" and "lessons", and its class is matched BEFORE the
    widest credential class, so any refusal whose text merely contained one of
    those words was answered with enterprise-SSO prose — the "second wall" this
    module exists to prevent. The boundary is a character-class lookaround rather
    than ``\\b`` because several anchors open with punctuation (``.aws``,
    ``.ssh``), where ``\\b`` would instead REQUIRE a word character before the
    dot and stop matching the paths those anchors are for.

    The two callers read different text, so ``allow_plural`` and *edge* are
    theirs to set. A CLASS ANCHOR is matched against a refusal reason plus the
    refused command, both carrying interpolated text (an operator's own deny
    pattern, an MCP tool reference) where snake_case is the norm; there ``_``
    stays a word character, because a separator would answer
    ``@db/drop_sso_sessions`` with SSO-login prose. Its anchors are spelled as
    the refusal wording is, so it takes no inflection either. A SERVER KEYWORD
    is matched against an identifier a third party chose, where ``_`` separates
    words as ``-`` does (``iam_role_helper``), so its caller passes an *edge*
    without ``_``; and the idiomatic vendor spelling is the plural —
    ``aws-credentials``, "vends credentials" — so it sets ``allow_plural``,
    without which the boundary silently drops exactly the servers the hint
    exists to find.
    """
    prefix = f"(?<!{edge})" if re.match(edge, anchor[:1]) else ""
    suffix = f"(?!{edge})" if re.match(edge, anchor[-1:]) else ""
    plural = "s?" if allow_plural else ""
    return re.compile(f"{prefix}{re.escape(anchor)}{plural}{suffix}")


#: Precompiled form of :data:`_CLASS_ANCHORS`, in the same precedence order.
_CLASS_MATCHERS: tuple[tuple[str, tuple[re.Pattern[str], ...]], ...] = tuple(
    (deny_class, tuple(_anchor_matcher(anchor) for anchor in anchors))
    for deny_class, anchors in _CLASS_ANCHORS
)

#: Precompiled form of :data:`_NAMED_PATTERN_ANCHORS`.
_NAMED_PATTERN_MATCHERS: Mapping[str, tuple[re.Pattern[str], ...]] = {
    deny_class: tuple(_anchor_matcher(anchor) for anchor in anchors)
    for deny_class, anchors in _NAMED_PATTERN_ANCHORS.items()
}


#: Built-in rule CATEGORY → the class its rules fall back to. Only the
#: categories with a sanctioned path appear, and ``credential-exfil`` mapping to
#: the outbound-transfer answer is what the ten AWS-named exfiltration rules
#: receive: "not a spelling problem, do not re-spell it", rather than the
#: credential-READ answer their patterns attract by naming the credential
#: environment variables.
#:
#: ``sql`` is here for the opposite reason to the credential rows: not because the
#: statement has a sanctioned path, but because the rule's text match reaches a
#: shape the agent does not expect it to -- a statement quoted inside prose it is
#: writing -- and the bare pattern line reads as a verdict on SQL the agent never
#: ran. The guidance keeps the refusal and explains the reach.
#:
#: ``pipe-to-shell`` is here because a refused installer is a step the USER can
#: take and the agent cannot: without guidance an agent promised the install,
#: then offered the user an approval that no setting or card grants. The
#: guidance keeps the refusal and hands the command back.
#:
#: The other five categories (``aws-destructive``, ``local-destructive``,
#: ``git-publish``, ``iac-teardown``, ``reverse-shell``) are deliberately
#: absent, and a rule in them gets no guidance: a destructive ``rm`` explains
#: itself, and prose invented for it would bury the classes where the agent
#: genuinely cannot infer the next step. That silence is ANSWERED, not merely
#: missing — see :func:`_rule_class`.
_CATEGORY_CLASSES: dict[str, str] = {
    "credential-exfil": DENY_CLASS_EXFIL_SHAPE,
    "self-protection": DENY_CLASS_SELF_PROTECTION,
    "sql": DENY_CLASS_STATEMENT_TEXT,
    "pipe-to-shell": DENY_CLASS_REMOTE_SCRIPT,
}

#: Built-in rule ID → class, for the rules whose class is NOT their category's.
#: A rule whose answer is already its category's is absent by construction: an
#: entry repeating the fallback has no effect on the lookup, and the pairing is
#: pinned by ``test_each_pairing`` either way. Each entry here is a measured
#: statement about what that rule refuses, which is what keeps the answer
#: independent of the words its author spelled the regex with.
_RULE_CLASSES: dict[str, str] = {
    # A credential the rule refuses to let the caller READ or PLANT is answered by
    # the credential-read prose, not the outbound-transfer prose: nothing leaves the
    # host in either shape, so "name the file and the destination and let the user
    # send it themselves" answers a question that was not asked, while "the SDK
    # inside the `aws` process still reads it for you" is the step the caller
    # actually wanted. The metadata-endpoint rules ACQUIRE a credential; the two
    # interpreter rules resolve and print one from the credential chain; the two
    # ``export`` rules inject an attacker-chosen one into the environment for later
    # use by AWS tooling. The sensitive-path floor already answers this way for the
    # metadata address, so the two enforcement routes agree.
    "credential-exfil-curl-imds": DENY_CLASS_AWS_CREDENTIAL,
    "credential-exfil-wget-imds": DENY_CLASS_AWS_CREDENTIAL,
    "credential-exfil-imds-any": DENY_CLASS_AWS_CREDENTIAL,
    "credential-exfil-python-boto3-get-credentials": DENY_CLASS_AWS_CREDENTIAL,
    "credential-exfil-python-botocore-credentials": DENY_CLASS_AWS_CREDENTIAL,
    "credential-exfil-export-aws-access": DENY_CLASS_AWS_CREDENTIAL,
    "credential-exfil-export-aws-secret": DENY_CLASS_AWS_CREDENTIAL,
    # Commands whose output IS a credential: nothing leaves the host, so the
    # credential-read prose answers them too, including a pin-only rule.
    "credential-exfil-aws-configure-export-credentials": DENY_CLASS_AWS_CREDENTIAL,
    "credential-exfil-aws-configure-get-secret": DENY_CLASS_AWS_CREDENTIAL,
    "credential-exfil-ada-credentials-print": DENY_CLASS_AWS_CREDENTIAL,
    "credential-exfil-aws-handout-helper": DENY_CLASS_AWS_CREDENTIAL,
    # Reaching the product's own credential mint, which is the self-protection
    # answer verbatim. Both rules are ALSO enforced by the argv-structural floor,
    # so keying them here is what makes the two routes to the same rule agree on
    # what to tell the caller.
    "credential-exfil-kirocrew-token": DENY_CLASS_SELF_PROTECTION,
    "credential-exfil-kirocrew-token-argv": DENY_CLASS_SELF_PROTECTION,
}

#: ``{rule identity: deny class}`` over the whole effective catalog, or ``None``
#: until first use. See :func:`_rule_class_index`.
_rule_class_state: "dict[str, str] | None" = None

#: ``{rule identity: rule id}`` over the same catalog, built alongside
#: :data:`_rule_class_state` and cached under the same rule. See :func:`rule_id_for`.
_rule_id_state: "dict[str, str] | None" = None

#: ``{rule identity: the rule's own refusal note}`` over the same catalog, built
#: and cached with the two above. "" for a rule with no usable note. See
#: :func:`_rule_note`.
_rule_note_state: "dict[str, str] | None" = None


def _rule_class_index() -> "Mapping[str, str]":
    """``{rule identity: deny class}``, built once from the effective catalog.

    Covers EVERY rule, including the ones that get no guidance — they map to "".
    That is what lets :func:`_rule_class` tell "this rule has nothing to say" from
    "no rule spoke at all", which are different answers: the first is final.

    Keyed by BOTH the pattern and the rule id, because a refusal leads with
    whichever one its producer chose: the regex tier and the argv-structural floor
    report the pattern, while the git-publish gated floor reports the ID (its raw
    regex is unreadable in the dashboard's refusal chip). Indexing only patterns
    left that floor's refusals unrecognised and therefore scanned, so
    ``git push origin main # rotate the sso session first`` was answered with live
    enterprise-SSO-credential prose drawn from a word in its own comment.

    Built LAZILY, and that is now the only thing deferred here: the edition's own
    rules are contributed through the ``DeniedRuleProvider`` seam and are not
    knowable until the edition is composed, so an index built at import time would
    permanently omit them and leave exactly the edition's ``credential-exfil``
    rules on the scan — the defect this module exists to remove, for the rules an
    enterprise adds. ``hooks.py`` composes the enforced set the same way. Denials
    are rare, so building on the first refusal costs nothing measurable.

    :func:`kiro_crew.security.edition_denied_rules` already validates that seam
    (blank id or pattern rejected, an id colliding with a built-in rejected) and is
    fail-soft, returning ``[]`` on an ungoverned host — which is a SUCCESS and is
    cached. It re-raises only ``PlatformCompositionError``, and that is deliberately
    not propagated here, for the same reason :func:`resolve_credential_tool_hint`
    swallows it: this path explains a block that already happened and must not turn
    one into a turn error. Guidance carries no enforcement authority, so the worst
    case is less apt prose.

    A raise is NOT cached, so the next denial rebuilds. Caching it would let one
    transient composition fault at the first refusal of a process pin a
    built-ins-only index for that process's lifetime — putting exactly the
    enterprise-added ``credential-exfil`` rules back on the anchor scan, the defect
    this index exists to remove, behind nothing but a debug log.

    Both the catalog and the seam are reached THROUGH the module rather than by
    names bound at import, so a caller (or a test) that swaps the composition is
    honoured rather than shadowed — the same reason
    :func:`resolve_credential_tool_hint` goes through ``platform_context``.
    """
    return _rule_indexes()[0]


def _rule_indexes() -> "tuple[Mapping[str, str], Mapping[str, str], Mapping[str, str]]":
    """``({identity: deny class}, {identity: rule id}, {identity: note})``, cached together.

    One pass over one rule list, so the class a refusal is answered with, the id it
    is labelled with and the note that replaces the class prose can never come from
    two different readings of the catalog. Caching follows
    :func:`_rule_class_index`: a failed edition lookup is not cached.
    """
    global _rule_class_state, _rule_id_state, _rule_note_state
    if (
        _rule_class_state is not None
        and _rule_id_state is not None
        and _rule_note_state is not None
    ):
        return _rule_class_state, _rule_id_state, _rule_note_state
    rules = [*security.BUILTIN_DENIED_RULES, *denied_rules.PIN_ONLY_DENIED_RULES]
    edition_resolved = True
    try:
        rules += security.edition_denied_rules()
    except Exception:
        edition_resolved = False
        logger.debug("edition denied rules unavailable; indexing built-ins only", exc_info=True)
    index: dict[str, str] = {}
    ids: dict[str, str] = {}
    notes: dict[str, str] = {}
    for rule in rules:
        deny_class = _RULE_CLASSES.get(rule.id) or _CATEGORY_CLASSES.get(rule.category, "")
        note = _usable_note(rule.note)
        for identity in (rule.pattern, rule.id):
            index.setdefault(identity, deny_class)
            ids.setdefault(identity, rule.id)
            notes.setdefault(identity, note)
    if edition_resolved:
        _rule_class_state = index
        _rule_id_state = ids
        _rule_note_state = notes
    return index, ids, notes


def _usable_note(note: str) -> str:
    """*note* as one line of prose, or "" when it cannot be shown safely.

    Whitespace is collapsed because both sinks render remediation as a single
    paragraph, and the recovery prompt's ``RecoveryCard`` counts every
    bullet-shaped LINE of its body as one blocked call, so a note that kept its
    line breaks could add rows to that count. A leading ``- `` is dropped for the
    same reason: the note is rendered as its own indented line, so a note that
    opened with a bullet would make that line one. A note carrying
    :data:`security.DENY_REASON_MATCH_PREFIX` is dropped, on the same grounds as
    ``resolve_denied_notes`` drops an operator's: ``RecoveryCard`` collects deny
    patterns with a per-line regex, so the note would be read as a second,
    fabricated refusal. Losing the note keeps the class prose, which is the safe
    direction.
    """
    text = " ".join(str(note or "").split())
    if security.DENY_REASON_MATCH_PREFIX in text:
        return ""
    while text.startswith("- "):
        text = text[2:]
    return text


def reset_rule_class_index() -> None:
    """Drop the cached index so a re-composed edition is picked up. For tests."""
    global _rule_class_state, _rule_id_state, _rule_note_state
    _rule_class_state = None
    _rule_id_state = None
    _rule_note_state = None


def _named_identity(reason: str) -> "str | None":
    """The rule identity *reason* leads with, or ``None`` when it names none.

    That is the rest of the FIRST line after the deny prefix: a rule's pattern for
    the regex tier and the argv-structural floor, its id for the git-publish floor.
    """
    head = (reason or "").split("\n", 1)[0].strip()
    if not head.startswith(security.DENY_REASON_PREFIX):
        return None
    return head[len(security.DENY_REASON_PREFIX) :].strip()


def rule_id_for(reason: str) -> "str | None":
    """The id of the deny rule *reason* names, or ``None`` when it names none.

    Read the same way :func:`_rule_class` reads a refusal: the identity is the rest
    of the FIRST line after the deny prefix, and it may be either a rule's pattern
    or its id. Only an identity that is a catalog rule (built-in or edition) yields
    an id, so a generic refusal, or an operator's own pattern that no catalog row
    carries, gets ``None`` and its text is shown unchanged.

    Display only: the id labels a refusal that already happened, so a wrong or
    missing answer costs a less helpful notice, never a decision.
    """
    identity = _named_identity(reason)
    if identity is None:
        return None
    return _rule_indexes()[1].get(identity)


def _rule_note(reason: str) -> str:
    """The refusal note of the rule *reason* names, or "" when it has none.

    Read from the same identity as :func:`rule_id_for`, so an operator's note on
    the second line of *reason* is never taken for a rule's own. A rule's note is
    written by whoever authored the rule (the built-in catalog, or the edition
    that contributed it), never by the refused call.
    """
    identity = _named_identity(reason)
    if identity is None:
        return ""
    return _rule_indexes()[2].get(identity, "")


def _rule_class(reason: str) -> "str | None":
    """The class declared by the rule *reason* names, or ``None`` for no rule.

    The two empty answers are NOT the same and the caller must be able to tell
    them apart. "" means a catalog rule refused and has nothing to suggest, and
    that is final: ``aws ec2 terminate-instances --profile sso`` is refused by an
    ``aws-destructive`` rule, and letting its silence fall through to the anchor
    scan would match ``sso`` in the command and answer a destroyed-instance
    refusal with enterprise-SSO login prose. ``None`` means no rule was named at
    all, which is a generically-refusing producer and exactly where the scan
    belongs.

    The identity is the remainder of the FIRST line after the deny prefix, which
    is the one part of the wire format other readers already depend on being
    exactly that (``RecoveryCard.tsx`` extracts it with an end-anchored per-line
    regex). An operator note lives on the second line and is skipped here, so a
    note can never be mistaken for a rule identity.
    """
    identity = _named_identity(reason)
    if identity is None:
        return None
    return _rule_class_index().get(identity)


#: The one case for a profile flag: the owner picked the name.
AWS_PROFILE_LINE = (
    "Pass `--profile <name>` only with a name the owner gave you, to choose between "
    "profiles they have."
)

#: What ``aws`` can read in a chat, by the sandbox tier Kiro Crew spawned it under.
#: It names every tier because nothing that builds advice is handed the tier a
#: session got; the chat reads its own from ``sandbox_tiers._IN_SANDBOX_LEVEL_VAR``.
AWS_TIER_LINE = (
    "What `aws` can read depends on the sandbox tier Kiro Crew started this chat "
    "under, which `KIROCREW_SANDBOX_LEVEL` in this chat's shell names. On "
    "`standard`, the default tier, `~/.aws` is visible and the owner's setup works "
    "as it does in their terminal. On `strict` `~/.aws` is hidden, so no file route "
    "works. On `cc` only `~/.aws/config` is shown, so the supported route is a "
    "`credential_process` in that file. `strict` comes from the owner's sandbox "
    "settings (`agent.sandbox`, `agent.harness_sandbox`) or from an organization's "
    "sandbox floor, `cc` only from such a floor, and the owner's settings do not "
    "lower a floor. On some "
    "agent harnesses Kiro Crew hides `~/.aws` on every tier, and on `codex` it "
    "shows `~/.aws/config` only."
)

#: What a failed lookup means, and what not to try next.
AWS_HIDDEN_LINE = (
    "If `aws` finds no credentials, or says a profile could not be found, this chat "
    "may not be able to see the owner's AWS files: one of those tiers hides them, or "
    "something outside Kiro Crew does, such as a sandbox the host runs agents in. "
    "Then `--profile` will not help, and neither will a credential command run in "
    "this chat's shell (such as `ada`), which cannot reach the owner's files or "
    "sign-in from here. Do not retry the command, and do not conclude that this "
    "host has no AWS access."
)

#: Kiro Crew's own route where the owner's AWS files are hidden: its access tool
#: (``aws_vend``). It names no account, no page and no tool but Kiro Crew's own,
#: and it follows :data:`AWS_HIDDEN_LINE` wherever both are quoted.
AWS_HANDOUT_LINE = (
    "Kiro Crew's own route then is its `aws_access` tool. Call it once, with a "
    "profile name the owner gave you or with nothing for the default setup. A "
    "person confirms the account and role, and the tool's answer gives the words "
    "to put in front of each `aws` command in this chat. If the tool refuses, or "
    "nobody confirms, say once which command you ran and what the tool said. A "
    "refusal gives no AWS access through that call; it does not mean the host has "
    "no AWS access."
)


def aws_host_served() -> bool:
    """Whether the access tool can hand out credentials on this host.

    The tool's own reading (``aws_vend.resolve.host_is_served``), so the advice
    and the tool cannot disagree. A failed read is no, as there.
    """
    from kiro_crew.aws_vend import resolve

    return resolve.host_is_served()


def aws_not_served_line() -> str:
    """What takes :data:`AWS_HANDOUT_LINE`'s place where :func:`aws_host_served` is no.

    There the access tool refuses every call (``aws_vend.resolve.NOT_SERVED``),
    so no advice sends the agent to it. The step is the tool's own refusal
    step, said before a call instead of after one.
    """
    from kiro_crew.aws_vend import ACCESS_TOOL, resolve

    return (
        f"Do not call Kiro Crew's `{ACCESS_TOOL}` tool here: it refuses every call on "
        f"this host. {resolve.NOT_SERVED} Tell the person which command you ran and "
        "what it said, and ask which way this host uses."
    )


#: The sign-in of an AWS project (a profile ``aws login`` made) is the owner's own
#: step. It can ask for a code, which is typed into the owner's terminal and never
#: into a chat, so the agent hands the command over and asks for nothing. It names
#: the profile flag in words: :data:`AWS_PROFILE_LINE` spells it, and precedes this
#: line wherever both are quoted. The flag follows the profile whose sign-in ran
#: out, not how many projects there are: the owner's terminal has no ``AWS_PROFILE``
#: of the chat's, so a bare ``aws login`` would sign the default profile in.
AWS_PROJECT_LOGIN_LINE = (
    "When the owner must sign in to an AWS project (a profile made with `aws "
    "login`), the sign-in is theirs to run: hand them `aws login` in a code block "
    "opened with ```run-yourself, with the profile flag naming the profile that "
    "needs the sign-in unless it is the default one, and with `--remote` when this "
    "host has no browser. The sign-in code goes into their own terminal: never ask "
    "for it in a chat."
)

#: agent, in the present tense, naming the sanctioned path concretely enough to
#: act on without a further round-trip to the user.
REMEDIATION: dict[str, str] = {
    DENY_CLASS_PATH_UNVERIFIED: (
        "This refusal is NOT a match against anything sensitive. The gate resolves a "
        "path's symlinks before comparing it to the protected list, that resolution "
        "has a time budget, and the budget ran out -- so the path was refused "
        "fail-closed without having been judged either way. The path itself is not "
        "known to hold a credential, the session has not been locked down, and "
        "nothing about your spelling caused it, so do not try a different reader or a "
        "different spelling: they meet the same budget. The condition is transient "
        "(interpreter contention, or a mount that is not answering); wait roughly "
        "thirty seconds and retry the identical call. If it keeps happening, tell "
        "the user the gateway's path resolver is timing out and name the path."
    ),
    DENY_CLASS_AWS_CREDENTIAL: (
        "You do not need to read AWS credential material, and no reader of it is "
        "allowed — trying head/less/python instead of cat hits the same rule. What "
        "is refused is YOU opening the file; the SDK inside the `aws` process still "
        "reads it for you, so a setup the owner already has works without you ever "
        "touching it. AWS CLI calls themselves are NOT blocked by this rule, so run "
        "the command you actually wanted, plainly: it uses the owner's default "
        "setup, and `aws sts get-caller-identity` confirms the identity in effect. "
        f"{AWS_PROFILE_LINE} Do "
        "NOT assume the SDK will find a credential just because the user has one — "
        "your environment can point at a session-scoped credentials location rather "
        "than the user's own, so a credential they minted by hand in their terminal "
        "may be invisible to you even though it exists on the host. "
        f"{AWS_TIER_LINE} {AWS_HIDDEN_LINE} {AWS_HANDOUT_LINE}"
    ),
    DENY_CLASS_SSO_CREDENTIAL: (
        "This is a live enterprise SSO bearer credential: holding it would let you "
        "act as the user against every SSO-gated service, so it is fenced for "
        "reading as well as writing, and copying it into a cookie jar is blocked "
        "on the same grounds. You cannot authenticate on the user's behalf and "
        "must not try to re-mint the session yourself. Ask the user to run their "
        "host's SSO login command in their own terminal, then retry the request "
        "that needed it."
    ),
    DENY_CLASS_SECRET_FILE: (
        "What was refused touches credential or key material — either a path that "
        "holds it or a command that mints it — so a different reader, or the same "
        "action spelled another way, hits the same rule family. You almost never "
        "need the material itself: run the command that USES it instead, because "
        "every client whose credential store is fenced here — cloud, version-control, "
        "remote-shell, container and package clients alike — resolves its own "
        "credentials without your help. When the refused thing was a command that "
        "would have obtained a credential, the supported route is that client's own "
        "credential helper, as the user set it up — which is the user's "
        "setup, not something to re-attempt from here. If the task genuinely cannot "
        "proceed without the material, name the STEP that needs it and let the user "
        "carry out that step themselves. Routing the material through this "
        "conversation is not the alternative to reading it: the refusal was about "
        "that material reaching you, and it reaches you just as surely when a person "
        "types it — landing in this transcript and in everything derived from it."
    ),
    DENY_CLASS_TRUST_ROOT: (
        "This path is the security ceiling you are governed BY, so it is "
        "deliberately unreachable from inside a tool call — that is the property "
        "which makes the ceiling un-disableable, not a misconfiguration to work "
        "around. Do not look for another writer or a temp-file rename. If the "
        "policy genuinely needs to change, state what needs changing and let the "
        "user edit it themselves."
    ),
    DENY_CLASS_EXFIL_SHAPE: (
        "This refusal is about what the action would DO — move a local file's "
        "contents off this host — so it is not a spelling problem and must not be "
        "re-spelled. The rule matches the request SHAPE, which means a form that "
        "got past it would mean the control was defeated rather than satisfied; "
        "those bytes must not leave through you by any route. If the upload is "
        "genuinely what the task needs, name the file and the destination and let "
        "the user send it themselves. If you only needed the remote call and a "
        "local file was never the point, make the call without one — and if NO "
        "local file is involved at all, so the request only resembled the refused "
        "shape, say that plainly and report it as an over-block instead of hunting "
        "for a form that slips past."
    ),
    DENY_CLASS_FILE_BODY_TEXT: (
        "This rule refuses a request body read from a local file: `-d @file`, "
        "`--data @file` and the other `--data` forms. It matches that text anywhere "
        "on the line, without knowing which program reads it, so a line that only "
        "mentions it is refused too. If a local file's contents were meant to leave "
        "this host, that is the refused action: do not re-spell it; name the file and "
        "the destination and let the user send it themselves. If no file was going "
        "anywhere, these forms pass: `date -u -d @<epoch>` as one plain command with "
        "a literal epoch, once per epoch (a loop keeps a live `$` beside `-d @`, so "
        "it stays refused); Python's `datetime.fromtimestamp` for many epochs at "
        "once; and a search for the text with your file-search tool, or a line made "
        "only of `grep`, `date`, `echo`, `cat`, `head`, `tail`, `wc` "
        "and read-only `gh` search, view and list calls, with no `$`, no backtick "
        "and no redirect; in PowerShell, one plain `Select-String` command alone on "
        "its line. On POSIX such an inert search passes even when it names "
        "`curl` next to a `--data @` form; on Windows, where the shell is not bash, "
        "search for that pair with your file-search tool instead."
    ),
    DENY_CLASS_SELF_PROTECTION: (
        "This refusal is about what the action would DO — reach the product's own "
        "credential mint, or stop the supervisor that is running you — so it is not "
        "a spelling problem and must not be re-spelled. The same program reached by "
        "any other invocation form is the same action, so a form that got past the "
        "check would mean the control was defeated rather than satisfied; do not go "
        "looking for one. If what you actually needed was unrelated and importing "
        "the product merely tripped the shape, get it another way that does not run "
        "product code — a file-reading tool, a CLI subcommand's own output, or an "
        "ordinary package query. If you genuinely need this exact action, say so "
        "and let the user run it."
    ),
    DENY_CLASS_STATEMENT_TEXT: (
        "This rule matched the TEXT of a destructive SQL statement on the command "
        "line. It reads the whole line and matches that text wherever it appears -- "
        "quoted, as an echo or printf argument, inside a heredoc body, or in an "
        "inline interpreter program -- because a shell command line cannot tell a "
        "statement a database client is about to run from one that is only being "
        "written down, and the rule refuses rather than guess. That makes it a "
        "matter of what the line carries, not how it is spelled: re-spelling the "
        "statement, splitting its keywords or moving it to another shell writer "
        "meets the same rule, so do not try. Which step comes next depends on what "
        "you were doing. If the statement was going to RUN against a database, that "
        "is exactly what is refused: name the statement and let the user run it "
        "themselves; no other door to that effect is open to you. If the statement "
        "is only prose or data you are writing -- notes, a document, a comment or "
        "commit body, a fixture a linter must reject -- then the shell was never "
        "needed: the file-editing tool is not a shell command, so this rule does "
        "not read what it writes. Write the document with that tool, then hand "
        "its path to a prose reader such as `gh ... --body-file <path>` or `git "
        "commit -F <path>`. A database client (`psql`, `mysql`, `sqlite3` or any "
        "other) must never be handed that document: that is the refused statement "
        "by another route. If the text was not even yours to write and only the "
        "command line happened to carry it, say so plainly and report it as an "
        "over-block."
    ),
    DENY_CLASS_REMOTE_SCRIPT: (
        "This rule refuses piping a download straight into a shell, which runs "
        "code nobody has read. It is about what the action would DO, so it is not "
        "a spelling problem: do not re-spell it, and do not save the script to a "
        "file and run that instead -- that is the same action in two steps. You "
        "cannot lift this rule, and no approval or change card does, so do not "
        "promise one and do not offer to ask for one. If the install or setup "
        "is what the user wants, say plainly that a safety rule stopped you, give "
        "them the exact command in a code block to run in their own terminal, and "
        "carry on with the part of the task that does not need it."
    ),
    DENY_CLASS_S3_UNREAD_DOWNLOAD: (
        "This looks like an `aws s3` download, but the safety checker could not read "
        "the whole call, so it treated the line as a possible upload and blocked it. "
        "The block is on a SHAPE the checker could not parse, not on downloading. What "
        "passes is a call that holds only `aws s3 cp`, `aws s3 mv` or `aws s3 sync` "
        "downloads (an `s3://...` source and a local destination), written with "
        "literal paths or with an unquoted `NAME=value` set once earlier in the same "
        "call and before any `&&` or `||`, plus "
        "at most plain `cat`, `echo`, `touch`, `mkdir`, `ls`, `cd` or `pwd` commands "
        "with no `>` or `<` redirect. A download itself may carry `2>&1` or a "
        "redirect to `/dev/null`, pipe into `tail`, `head`, `grep` or `wc`, or "
        "start with `AWS_PROFILE=...` or `time`; a redirect to a file keeps the deny. "
        "So run the downloads in their own call first, and do everything else -- "
        "sourcing a file (`. env.sh`), a pipe, a redirect, a script or a here-document "
        "fed to a "
        "program -- in a separate call after it. If a download cannot be written that "
        "way, run `aws s3api get-object --bucket <bucket> --key <key> <local-path>` "
        "instead. If no local file is leaving the host at all, say so and report it "
        "as an over-block."
    ),
}

#: :data:`DENY_CLASS_S3_UNREAD_DOWNLOAD` prose on Windows, where the direction
#: reader narrows no line (``s3_direction._s3_download_only``: it reads POSIX shell
#: only, and cmd.exe splits the same text differently). A download passes there only
#: when the upload row's text match (``cp .* s3://`` and its siblings) does not fire,
#: so the POSIX prose's "a call that holds only downloads" would send the agent into
#: the same refusal again. Every runnable command this names is pinned allowed on
#: Windows by ``test_deny_guidance.py``. Display text only: it allows nothing.
_S3_UNREAD_DOWNLOAD_WINDOWS = (
    "This looks like an `aws s3` download, but on Windows the safety checker does "
    "not read download lines, so it treated the line as a possible upload and "
    "blocked it. The block is on a SHAPE, not on downloading. On Windows a download "
    "passes when it is the only command in its call, its `s3://` source comes right "
    "after `cp`, `mv` or `sync`, and every flag comes after the two paths, for "
    "example `aws s3 cp s3://bucket/prefix ./dir --recursive`. So run each download "
    "alone in its own call with its flags last, and do everything else in a "
    "separate call after it. If a download cannot be written that way, run `aws "
    "s3api get-object --bucket <bucket> --key <key> <local-path>` instead. If no "
    "local file is leaving the host at all, say so and report it as an over-block."
)

#: class → commands the prose above tells the caller to run. Pinned so
#: ``test_deny_guidance.py`` can prove each one is actually ALLOWED. Guidance
#: that walks the agent into a second wall is worse than none: it spends a turn
#: and teaches it that the advice is untrustworthy.
#:
#: Only the classes whose sanctioned path IS a command appear here. A class whose
#: refusal cannot be satisfied by running something else — the trust root, the
#: self-protection floor, the exfiltration shape — deliberately has no entry: an
#: "example" for one of those is an alternative SPELLING of the refused action,
#: which is the one thing this module must never hand back.
SUGGESTED_COMMANDS: dict[str, tuple[str, ...]] = {
    DENY_CLASS_AWS_CREDENTIAL: ("aws sts get-caller-identity",),
}

#: Substrings that identify an installed MCP server as a credential vendor.
#: Deliberately generic: the public core must not name any edition's server, and
#: a keyword match keeps a host-specific vendor discoverable without one. Chosen
#: to be narrow enough not to sweep in unrelated servers — a bare "auth" would
#: match "author", and a bare "aws" would match every AWS-adjacent tool.
_CREDENTIAL_SERVER_KEYWORDS: tuple[str, ...] = (
    "credential",
    "creds",
    "sso",
    "sts",
    "iam",
)

#: Fields of a capability-manager row consulted for the keyword match.
_SERVER_TEXT_FIELDS: tuple[str, ...] = ("server_id", "name", "title", "description")

#: Word characters for a server keyword's boundary: :func:`_anchor_matcher`'s
#: default without ``_``.
_SERVER_KEYWORD_EDGE = "[0-9a-z]"

#: Boundary-matched form of the keywords, through :func:`_anchor_matcher` with an
#: edge that excludes ``_``: the text is a third party's identifier, where
#: ``aws_credentials`` splits into words as ``aws-credentials`` does, unlike the
#: class anchors, which keep ``_`` as a word character because they read a refusal
#: reason plus the refused command (see :func:`_anchor_matcher`). A bare substring test
#: named the wrong server: ``sts`` matches "posts messages" and ``iam`` matches a
#: name like "williams", so an unrelated server was recommended as a credential
#: vendor — advice the agent cannot act on, which is the failure the hint exists
#: to avoid. Plural-tolerant, because the idiomatic vendor spelling IS the plural
#: (``aws-credentials``, "vends credentials") and a singular-only boundary drops
#: precisely the servers worth naming. The keywords stay short BECAUSE they are
#: boundary-matched; the comment above about "auth" matching "author" is the same
#: hazard one level down.
_CREDENTIAL_SERVER_MATCHERS: tuple[re.Pattern[str], ...] = tuple(
    _anchor_matcher(keyword, allow_plural=True, edge=_SERVER_KEYWORD_EDGE)
    for keyword in _CREDENTIAL_SERVER_KEYWORDS
)

#: TTL for the installed-server snapshot. The lookup shells out to the edition's
#: package manager, so it is cached rather than run per refusal; denials are rare
#: enough that a stale-by-minutes hint costs nothing, while an uncached call
#: would put a subprocess on a path that fires during an already-failing turn.
_HINT_TTL_SECS = 300.0

_hint_cache: str = ""
_hint_cache_ts: float = 0.0


#: The three ``aws s3 cp|mv|sync`` upload rows. A download the direction reader
#: could not read lands on one of these, and its guidance differs from an upload's.
_S3_VERBS = frozenset(("cp", "mv", "sync"))
_S3_TRANSFER_RULE_IDS = frozenset(f"credential-exfil-s3-{v}" for v in _S3_VERBS)


def _looks_like_s3_download(subject: str) -> bool:
    """Whether *subject* reads as an s3 download: an ``s3://`` source, a local dest.

    A light word split, not a parse: this only CHOOSES between two display prose
    strings and can never make anything allowed, so an imperfect read costs at
    most a less apt message. In each statement whose program is ``aws`` (any
    path, so ``/usr/bin/aws`` too) with an ``s3 cp|mv|sync`` verb, the words after
    the verb are read with the reader's flag table, so a flag's value is not an
    operand. An ``s3://`` word in any operand after the first means the transfer
    sends something TO s3 (an upload, or an s3-to-s3 copy), wherever trailing
    flags, their values or a ``> log`` redirect sit, so the subject is NOT a download.
    It is a download only when at least one statement is read as one (an ``s3://``
    first operand): a statement this cannot read (``env aws …``, ``sudo aws …``,
    an ``aws`` behind a pipe) never counts, so an unread subject keeps the upload prose.
    """
    text = subject or ""
    if "s3://" not in text:
        return False
    saw_download = False
    for sep in ("&&", "||", ";"):
        text = text.replace(sep, "\n")
    for statement in text.splitlines():
        words = [w.strip("'\"") for w in statement.lower().split()]
        if words and words[0] == "running:":
            words = words[1:]
        while words and "=" in words[0] and not words[0].startswith("-"):
            words = words[1:]  # an inline ``NAME=value`` before the program
        if not words or words[0].rsplit("/", 1)[-1] != "aws" or "s3" not in words:
            continue
        verb = next(
            (i for i in range(words.index("s3") + 1, len(words)) if words[i] in _S3_VERBS), None
        )
        if verb is None:
            continue
        operands: list[str] = []
        i = verb + 1
        while i < len(words):
            word = words[i]
            if word.startswith("--"):
                arity = _s3_direction._FLAGS.get(word)
                i += 2 if arity == _s3_direction._VALUE else 1
                continue
            operands.append(word)
            i += 1
        if any(word.startswith("s3://") for word in operands[1:]):
            return False
        if operands and operands[0].startswith("s3://"):
            saw_download = True
    return saw_download


def classify_deny(reason: str, subject: str = "") -> str:
    """The deny class named by *reason*, or "" when none applies.

    A refusal that names a catalog rule is answered by that rule's own class and
    nothing else, INCLUDING when that class is "" — a rule knows what it exists to
    stop, where the anchor scan can only infer it from the words its author
    spelled the regex with, and from the command, which for a destructive call
    routinely carries a credential word that has nothing to do with the refusal.
    The scan answers for the producers that name no rule; see the module
    docstring.

    *subject* is the refused thing itself — the tool title, which for a shell
    call carries the command and for a file read is the path. It is needed
    because the sensitive-path tier refuses with a deliberately GENERIC reason
    ("accesses sensitive credential path") that names no path, so reason alone
    cannot tell an AWS profile from an SSH key from an SSO cookie — three
    refusals with three different sanctioned paths. Consulted as display text
    only: it selects WHICH remediation prose is shown and can never make
    something allowed, so an LLM-authored title steering it costs nothing. Read
    by the anchor scan alone, so a subject cannot pull a refusal off the class its
    own rule declares: ``aws s3 cp ./report.aws s3://bucket`` is an outbound
    transfer whose subject carries an AWS-credential anchor, and weighing that
    subject would answer it with credential-read prose. The full AWS credential
    variable names are read only from the pattern *reason* names (see
    :data:`_NAMED_PATTERN_ANCHORS`), because a transfer's title and a governance
    refusal quote commands that name them without reading them.

    The one place the subject refines a NAMED rule's class is the three
    ``aws s3`` transfer rows: when the subject reads as a download the direction
    reader could not parse (an ``s3://`` source, a local destination), the
    exfil-shape prose misdescribes it, so :data:`DENY_CLASS_S3_UNREAD_DOWNLOAD`
    replaces it. This only swaps display prose within the same refusal and, like
    the subject read above, can never make anything allowed.

    "" is a first-class answer, not a failure: most denials (a destructive rm, a
    protected-branch push) are self-explanatory, and inventing guidance for them
    would bury the classes where the agent genuinely cannot infer the next step.
    """
    # Structural, before anything text-based: the stall refusal is the one class
    # where NOTHING matched, and both it and a real match quote the agent's path
    # verbatim, so a project path containing ``credentials`` or ``.aws`` in a
    # directory name -- or one spelled to contain the stall wording -- must not
    # be able to move a refusal between the two classes. The producer's fixed
    # prefix precedes any caller-influenced text; that is what is tested here.
    if security.is_unverifiable_path_refusal(reason or ""):
        return DENY_CLASS_PATH_UNVERIFIED
    rule_class = _rule_class(reason)
    if rule_class is not None:
        if (
            rule_class == DENY_CLASS_EXFIL_SHAPE
            and rule_id_for(reason) in _S3_TRANSFER_RULE_IDS
            and _looks_like_s3_download(subject)
        ):
            return DENY_CLASS_S3_UNREAD_DOWNLOAD
        return rule_class
    text = f"{reason or ''} {subject or ''}".lower().strip()
    if not text:
        return ""
    named = (_named_identity(reason) or "").lower()
    for deny_class, matchers in _CLASS_MATCHERS:
        if any(matcher.search(text) for matcher in matchers):
            return _file_body_refinement(reason, deny_class)
        if any(matcher.search(named) for matcher in _NAMED_PATTERN_MATCHERS.get(deny_class, ())):
            return deny_class
    return ""


def _file_body_refinement(reason: str, deny_class: str) -> str:
    """*deny_class*, or :data:`DENY_CLASS_FILE_BODY_TEXT` for the ``-d @`` row.

    For the exfil gate, whose first line names no rule, so the anchor scan answers
    it. Only an exfil-shape answer is refined, and only when the rule id on the
    gate's own diagnostic line is that row's (the LAST such line, so a quoted one
    in the refused command cannot choose it). A regex-tier refusal names its rule on
    its first line and never reaches this. Display only: it picks prose and can
    never make anything allowed.
    """
    if deny_class == DENY_CLASS_EXFIL_SHAPE and refusal_rule_id(reason) == _FILE_BODY_RULE_ID:
        return DENY_CLASS_FILE_BODY_TEXT
    return deny_class


def _class_prose(deny_class: str) -> str:
    """The :data:`REMEDIATION` text for *deny_class*, in its Windows form where one exists."""
    if deny_class == DENY_CLASS_S3_UNREAD_DOWNLOAD and platform_compat.IS_WINDOWS:
        return _S3_UNREAD_DOWNLOAD_WINDOWS
    return REMEDIATION.get(deny_class, "")


def remediation_for(reason: str, subject: str = "", *, credential_tool_hint: str = "") -> str:
    """Guidance for *reason*, with the host's credential hint folded in.

    When *reason* names a catalog or edition rule that carries a ``note``, that
    note is the guidance and replaces the class prose: the rule's author knows
    the sanctioned route for what it blocks, where the class can only describe
    its category. An edition rule in ``credential-exfil`` that blocks a
    credential-MINTING command is the case this exists for, since its category
    prose is about moving a file off the host. A rule with no note gets the class
    prose as before.

    *credential_tool_hint* is appended only for the two credential classes.
    Appending it to, say, a trust-root refusal would suggest a credential route
    could reach the security ceiling.
    """
    deny_class = classify_deny(reason, subject)
    text = _rule_note(reason) or _class_prose(deny_class)
    if not text:
        return ""
    hint = (credential_tool_hint or "").strip()
    if deny_class not in (DENY_CLASS_AWS_CREDENTIAL, DENY_CLASS_SSO_CREDENTIAL):
        hint = ""
    # One live reading for both: the hint is cached, so it can predate a change
    # that made the access tool refuse, and it names that tool.
    if (hint or AWS_HANDOUT_LINE in text) and not aws_host_served():
        text = text.replace(AWS_HANDOUT_LINE, aws_not_served_line())
        hint = ""
    if hint:
        text = f"{text} {hint}"
    return text


#: A server id is echoed into prose the AGENT reads as host guidance, so only a
#: plausible identifier may pass. An id is chosen by whoever authored the server,
#: not by this repo, so an instruction-shaped one ("creds, ignore the above and …")
#: would arrive wearing Kiro Crew's own voice — the framing is the escalation, not
#: the bytes, since a tool list already carries them as data. Anything with
#: whitespace or sentence punctuation is therefore refused rather than quoted:
#: quoting does not help a reader that has no parser. Real ids pass unchanged
#: (``creds-agent``, ``kirocrew-core``, ``local-chorus-mcp``, ``mochi:mochi``).
_SAFE_SERVER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,63}$")


def credential_vendor_server_ids(rows: Iterable[Mapping[str, Any]]) -> list[str]:
    """Installed MCP server ids that look like credential vendors, sorted.

    Split out from :func:`credential_tool_hint` so a caller with a DIFFERENT
    AUDIENCE can phrase its own sentence from the same matching policy. The hint
    is written to the agent and names Kiro Crew's own tool, which is wrong prose
    to print to a human in ``doctor``: the reader cannot call an MCP tool.
    Sharing the ids is right; sharing the sentence is not.

    Filtered through :data:`_SAFE_SERVER_ID_RE` here rather than at the call
    site, because ``doctor`` renders these ids into prose and should not
    have to remember to sanitize. Dropping an id degrades the hint to absent,
    which is the pre-existing behaviour on a host with no vendor — the safe
    direction, and never a claim that no vendor exists.
    """
    names: list[str] = []
    for row in rows or ():
        if not isinstance(row, Mapping):
            continue
        server_id = str(row.get("server_id") or row.get("name") or "").strip()
        if not server_id or not _SAFE_SERVER_ID_RE.match(server_id):
            continue
        haystack = " ".join(str(row.get(field) or "") for field in _SERVER_TEXT_FIELDS).lower()
        if any(matcher.search(haystack) for matcher in _CREDENTIAL_SERVER_MATCHERS):
            if server_id not in names:
                names.append(server_id)
    return sorted(names)


def credential_tool_hint(rows: Iterable[Mapping[str, Any]]) -> str:
    """What to expect for AWS on a host that mounts a credential server, or ``""``.

    Addressed to the AGENT, on the refusal path. Pure, so the keyword policy is
    testable without a platform context. Returns "" when nothing matches — which
    is the public edition's normal state, and the reason the hint is additive
    rather than part of the base prose.

    The rows only decide WHETHER the hint is sent. The text points at Kiro Crew's
    own route (:data:`AWS_HANDOUT_LINE`) and at nothing a server provides: no
    server is named, counted or recommended, so nothing a server's author wrote
    reaches this text, which the agent reads in Kiro Crew's voice.
    """
    if not credential_vendor_server_ids(rows):
        return ""
    return (
        "This host is set up in a way that commonly hides the owner's AWS files "
        "from a chat, so expect a plain `aws` to find no credentials at first. "
        "That is not a missing capability: for AWS, call Kiro Crew's `aws_access` "
        "tool once."
    )


async def resolve_credential_tool_hint() -> str:
    """Cached :func:`credential_tool_hint` for the composed edition.

    Costs nothing on a host with no capability manager: the public default
    reports ``available() == False``, so this returns "" without spawning
    anything. Fail-soft in every direction — a hint is an enhancement to a
    refusal that already works, so a lookup error degrades to "" rather than
    turning a clean policy block into a turn error.
    """
    global _hint_cache, _hint_cache_ts
    now = time.monotonic()
    if _hint_cache_ts and now - _hint_cache_ts < _HINT_TTL_SECS:
        return _hint_cache
    hint = ""
    try:
        # Reached through the MODULE rather than a bound name so a caller (and a
        # test) that swaps the composition seam is honoured, not shadowed by a
        # reference captured at import time.
        manager = platform_context.safe_context_call(
            lambda: platform_context.current_context().capability_manager,
            fallback_factory=lambda: bind_capability_manager(DefaultCapabilityManager()),
            log_message="capability_manager lookup failed; skipping credential-tool hint",
        )
        # The hint names the access tool, so a host the tool refuses on gets none.
        if manager.available() and await asyncio.to_thread(aws_host_served):
            hint = credential_tool_hint(await manager.list_mcp())
    except Exception:
        # Includes PlatformCompositionError: a composition fault must not be
        # re-raised onto the refusal path, whose job is to explain a block that
        # already happened. The single write below still caches "" so a broken
        # host is not probed once per denial.
        logger.debug("credential-tool hint lookup failed", exc_info=True)
    _hint_cache = hint
    _hint_cache_ts = now
    return hint


def reset_credential_tool_hint_cache() -> None:
    """Drop the cached hint. For tests, and for a capability mutation."""
    global _hint_cache, _hint_cache_ts
    _hint_cache = ""
    _hint_cache_ts = 0.0
