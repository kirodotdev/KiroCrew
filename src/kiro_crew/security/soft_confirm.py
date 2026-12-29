"""Soft confirm: a cloud CLI command that cannot be undone asks a person once.

A row of the shipped catalog (``soft_confirm_catalog.json``) names one cloud CLI
command whose effect cannot be reversed (a stack delete, a bucket removal, an
instance termination). A shell call that runs one is not refused: it is held for a
person, as ``person_ask`` holds its other sources, so no Trust grant, trusted
pattern or Approve for me answers it on its own. YOLO is not held: the caller
passes ``soft_confirm=False`` to ``person_ask`` while YOLO reaches the chat. Under
Trust one yes covers every row of that CLI and service (:func:`service_label`,
``aws ec2``) for the rest of the session: the caller passes the services allowed so
far (``dashboard.session_approvals``) as *allowed*.

The owner turns a row off for good with the card's "Always allow" or in Settings >
Security; the ids live under :data:`OFF_IDS_KEY` in the keystone
``denied_commands.json``, which the deny-rule routes leave untouched. The card's
narrower tiers allow one parsed command (:data:`SCOPE_EXACT`) or one root command
with any arguments (:data:`SCOPE_ROOT`, ``aws s3 rb``); those live under
:data:`ALLOWS_KEY` in the same file. Both compare parsed words, never raw text,
and a global option that takes a value (``--region``, ``--profile``) is not part
of either. A surface
with nobody to ask (a headless sub-agent, the task runner, a cron agent turn, a
workflow step) runs the call as before and writes one audit row
(:func:`audit_unattended`).

Matching reads the parsed command (``shell_commands.read_commands``), never the raw
text, so a command that only mentions another (``echo``, ``grep``, a commit
message, a heredoc body) does not match. A cheap regex on the program word runs
first; only a hit parses, off the event loop. Rows are keyed by ``(cli, service
words)``, and the words after the program follow the catalog's own rule: global
options (and the value of one that takes a value) are stepped over, a gcloud
release track is skipped, and aliyun compares case-insensitively.

A function or a variable the line itself sets is read back where the line uses it
(:mod:`.soft_confirm_names`), so ``run() { "$@"; }; run aws s3 rb ...`` is held like
the command it runs.

Not covered, on purpose: SDK calls (boto3, Terraform, CDK), script cron bodies,
wrappers other than the few named in :data:`_WRAPPERS`, and a harness that runs a
shell call with no permission request. Those run as before.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import re
import shlex
from dataclasses import dataclass
from importlib import resources
from typing import Any

from .soft_confirm_names import LineNames

logger = logging.getLogger(__name__)

#: What ``person_ask.needs_person`` answers for a held call.
TERM = "soft_confirm"
#: The held limit as a prompt or a refusal words it.
HELD_PHRASE = "this cloud command cannot be undone, so a person confirms it once"
#: The high-risk line every card for a held call shows.
HIGH_RISK_LINE = "High risk: this cloud command cannot be undone."
#: The keystone ``denied_commands.json`` key holding the rows the owner turned off.
OFF_IDS_KEY = "soft_confirm_off_ids"
#: The one flag "Turn all off" sets: every row is off unless :data:`ON_IDS_KEY` names it.
OFF_ALL_KEY = "soft_confirm_off_all"
#: The rows the owner turned back on, one by one, while :data:`OFF_ALL_KEY` holds.
ON_IDS_KEY = "soft_confirm_on_ids"
#: The owner's narrower allows: ``{"scope", "rule", "words"}`` entries.
ALLOWS_KEY = "soft_confirm_allows"
#: This exact command (the program and its arguments, global value options dropped).
SCOPE_EXACT = "exact"
#: This root command (program, service, verb) with any arguments.
SCOPE_ROOT = "root"
SCOPES = (SCOPE_EXACT, SCOPE_ROOT)
#: The audit outcome for a matched call on a surface with nobody to ask.
UNATTENDED_OUTCOME = "soft_confirm_unattended"
#: Set on an event once its unattended row is written.
_AUDITED_ATTR = "_soft_confirm_audited"

_CATALOG_FILE = "soft_confirm_catalog.json"
#: Words that never run the command: help and a request skeleton.
_NEVER_RUNS = frozenset({"--help", "--generate-cli-skeleton"})
#: Global options that take a value, per CLI, so the value is not read as the
#: service or the verb (the catalog's own matching rule).
_VALUE_FLAGS: dict[str, frozenset[str]] = {
    "aws": frozenset(
        "--region --profile --output --endpoint-url --query --cli-read-timeout"
        " --cli-connect-timeout --color --ca-bundle --cli-binary-format".split()
    ),
    "az": frozenset("--subscription --output -o --query".split()),
    "gcloud": frozenset(
        "--project --account --configuration --format --verbosity"
        " --impersonate-service-account --billing-project --flags-file --trace-token"
        " --access-token-file --universe-domain".split()
    ),
    "gsutil": frozenset("-o -u -h -p -i".split()),
    "bq": frozenset("--project_id --location --dataset_id --format --api --job_id".split()),
    "oci": frozenset(
        "--region --profile --config-file --endpoint --output --query --auth --cli-rc-file"
        " --connection-timeout --read-timeout --max-retries --defaults-file --cert-bundle"
        " --auth-purpose --realm-specific-endpoint".split()
    ),
    "aliyun": frozenset(
        "--profile -p --region --language --version --output -o --cli-query --cli-output"
        " --cli-input-json --cli-sign-version".split()
    ),
}
#: The only global value options an exact allow ignores: they pick the account,
#: project, location or output, never what the command does. Every other word,
#: an options file (``--flags-file``, ``--cli-input-json``) included, stays in it.
_EXACT_IGNORED: dict[str, frozenset[str]] = {
    "aws": frozenset("--region --profile --output --query --color".split()),
    "az": frozenset("--subscription --output -o --query".split()),
    "gcloud": frozenset(
        "--project --account --configuration --format --verbosity --billing-project".split()
    ),
    "oci": frozenset("--region --profile --output --query".split()),
    "aliyun": frozenset("--profile -p --region --language --output -o".split()),
}
#: CLIs that read flags from places the words do not show wherever they stand
#: (absl's ``--flagfile`` and ``--bigqueryrc``, ``gsutil -I`` on stdin): an exact
#: allow never names a line of theirs.
_NO_EXACT = frozenset({"gsutil", "bq"})
#: A leading release track the CLI skips before the service word.
_RELEASE_TRACKS: dict[str, frozenset[str]] = {"gcloud": frozenset({"alpha", "beta", "preview"})}
#: CLIs whose service and verb words compare case-insensitively.
_CASE_INSENSITIVE = frozenset({"aliyun"})
#: Programs that run the next word as the command, with the flags that take a value.
_WRAPPERS: dict[str, frozenset[str]] = {
    "sudo": frozenset({"-u", "-g", "-C", "-h", "-p", "-r", "-t", "-U", "-D"}),
    "env": frozenset({"-u", "-C", "-S"}),
    "command": frozenset(),
    "exec": frozenset({"-a"}),
    "nohup": frozenset(),
    "time": frozenset({"-f", "-o"}),
    "nice": frozenset({"-n"}),
}
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
#: Programs that run the command in their arguments.
_RUNNERS = frozenset({"eval", *_SHELLS, *_WRAPPERS})
#: Words before the service that may be an unlisted global option's value.
_MAX_LEAD = 2
#: Reserved words that open a compound command; the next word is the program.
_KEYWORDS = frozenset({"if", "then", "else", "elif", "do", "while", "until", "!", "{", "("})
#: A shell option cluster that takes the command string (``-c``, ``-lc``, ``-ec``).
_SHELL_C_RE = re.compile(r"-[a-zA-Z]*c[a-zA-Z]*")
#: Per shell: the short option letters that take a value, whether that value may be
#: attached to the letter (zsh ``-oerrexit``), and the long options that take one.
_SHELL_VALUE_OPTIONS: dict[str, tuple[str, bool, tuple[str, ...]]] = {
    "bash": ("oO", False, ("--rcfile", "--init-file")),
    "sh": ("oO", False, ("--rcfile", "--init-file")),
    "dash": ("o", False, ()),
    "zsh": ("o", True, ("--emulate",)),
    "ksh": ("o", True, ()),
}
_ASSIGNMENT_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*=")
_MAX_NESTING = 2


@dataclass(frozen=True)
class Row:
    """One catalog row: ``cli service verb...`` cannot be undone.

    *verbs* are the command paths after the service, each a tuple of words; a
    call matches when its next words equal one of them (or the first starts with
    *verb_prefix*). Any *exclude_flags* present means no match; with
    *require_flags* at least one must be present (``--flag``, ``--flag=value``
    exact, ``--flag*=text`` contains, values case-insensitive).
    """

    id: str
    cli: str
    service: tuple[str, ...]
    verbs: tuple[tuple[str, ...], ...]
    verb_prefix: str
    exclude_flags: tuple[str, ...]
    require_flags: tuple[str, ...]
    why: str
    source: str


@dataclass(frozen=True)
class Hit:
    """One command of a line that runs *row*, with the words its allows compare.

    *root* is the program, service and verb words (``aws s3 rb``); *exact* is the
    program and every argument as run, less the global options that take a value,
    and empty unless the line is one plain command (:func:`_pinnable`), which no
    exact allow then names.
    """

    row: Row
    root: tuple[str, ...]
    exact: tuple[str, ...]

    def words(self, scope: str) -> tuple[str, ...]:
        return self.exact if scope == SCOPE_EXACT else self.root


@dataclass(frozen=True)
class _Catalog:
    rows: tuple[Row, ...]
    #: ``(cli, folded service words)`` -> rows; service lengths per cli.
    by_service: dict[tuple[str, tuple[str, ...]], tuple[Row, ...]]
    service_lengths: dict[str, tuple[int, ...]]
    prefilter: re.Pattern[str] | None


def _fold(cli: str, word: str) -> str:
    return word.lower() if cli in _CASE_INSENSITIVE else word


def _strings(raw: Any) -> tuple[str, ...]:
    return tuple(v for v in raw if isinstance(v, str) and v) if isinstance(raw, list) else ()


def _row(raw: Any) -> Row | None:
    if not isinstance(raw, dict):
        return None
    rid, cli, service = raw.get("id"), raw.get("cli"), raw.get("service") or ""
    prefix = raw.get("verb_prefix") or ""
    if not (isinstance(rid, str) and rid and isinstance(cli, str) and cli):
        return None
    if not isinstance(service, str) or not isinstance(prefix, str):
        return None
    cli = cli.lower()
    verbs = tuple(tuple(_fold(cli, w) for w in v.split()) for v in _strings(raw.get("verbs")))
    if not (verbs or prefix):
        return None
    return Row(
        id=rid,
        cli=cli,
        service=tuple(_fold(cli, w) for w in service.split()),
        verbs=verbs,
        verb_prefix=_fold(cli, prefix),
        exclude_flags=_strings(raw.get("exclude_flags")),
        require_flags=_strings(raw.get("require_flags")),
        why=str(raw.get("why") or ""),
        source=str(raw.get("source") or ""),
    )


def _with_defaults(raw: Any, defaults: Any) -> Any:
    """*raw* over its CLI's entry in the document's ``defaults``.

    A default string may name ``{service}`` (the service words) or
    ``{service_path}`` (the same words joined by ``/``); a field the row sets wins.
    """
    if not (isinstance(raw, dict) and isinstance(defaults, dict)):
        return raw
    base = defaults.get(str(raw.get("cli") or "").lower())
    if not isinstance(base, dict):
        return raw
    raw_service = raw.get("service")
    service = raw_service if isinstance(raw_service, str) else ""
    filled = {
        key: (
            value.replace("{service_path}", service.replace(" ", "/")).replace("{service}", service)
            if isinstance(value, str)
            else value
        )
        for key, value in base.items()
    }
    return {**filled, **raw}


def _build(document: Any) -> _Catalog:
    raw_rows = document.get("rows") if isinstance(document, dict) else None
    defaults = document.get("defaults") if isinstance(document, dict) else None
    rows: list[Row] = []
    for raw in raw_rows if isinstance(raw_rows, list) else []:
        row = _row(_with_defaults(raw, defaults))
        if row is None:
            logger.warning("soft confirm: a catalog row is malformed and was skipped")
        else:
            rows.append(row)
    by_service: dict[tuple[str, tuple[str, ...]], list[Row]] = {}
    lengths: dict[str, set[int]] = {}
    for row in rows:
        by_service.setdefault((row.cli, row.service), []).append(row)
        lengths.setdefault(row.cli, set()).add(len(row.service))
    clis = sorted(lengths)
    prefilter = (
        re.compile(r"(?i)(?<![\w.-])(?:" + "|".join(map(re.escape, clis)) + r")(?![\w-])")
        if clis
        else None
    )
    return _Catalog(
        tuple(rows),
        {k: tuple(v) for k, v in by_service.items()},
        {k: tuple(sorted(v)) for k, v in lengths.items()},
        prefilter,
    )


@functools.lru_cache(maxsize=1)
def catalog() -> _Catalog:
    """The shipped catalog, read once; an unreadable file holds no row."""
    try:
        text = resources.files("kiro_crew.security").joinpath(_CATALOG_FILE).read_text("utf-8")
        return _build(json.loads(text))
    except (OSError, ValueError):
        logger.warning("soft confirm: the catalog could not be read; no command is held")
        return _build({})


def reset_cache() -> None:
    """Drop the catalog and match caches (tests swap the catalog)."""
    catalog.cache_clear()
    _cached_rows.cache_clear()


#: ``env`` options whose value is the command line to run, split on blanks.
_ENV_SPLIT = frozenset({"-S", "--split-string"})


def _split_words(text: str) -> list[str]:
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


def _program(words: list[str]) -> tuple[str, list[str]]:
    """The program word and its arguments, past assignments and the named wrappers."""
    i = 0
    while i < len(words):
        word = words[i]
        if _ASSIGNMENT_RE.match(word):
            i += 1
            continue
        name = word.rsplit("/", 1)[-1].rsplit("\\", 1)[-1].lower()
        for suffix in (".exe", ".cmd", ".bat"):
            name = name.removesuffix(suffix)
        if word in _KEYWORDS:
            i += 1
            continue
        takes_value = _WRAPPERS.get(name)
        if takes_value is None:
            return name, words[i + 1 :]
        i += 1
        while i < len(words) and (words[i].startswith("-") or _ASSIGNMENT_RE.match(words[i])):
            if name == "env" and words[i] in _ENV_SPLIT and i + 1 < len(words):
                # ``env -S 'cmd args'`` runs the split string as the command.
                words = [*words[:i], *_split_words(words[i + 1]), *words[i + 2 :]]
                break
            i += 2 if words[i] in takes_value else 1
    return "", []


def _positional(cli: str, args: list[str]) -> tuple[list[str], list[bool]]:
    """The non-option words after the program, stepping over a global option's value.

    Beside each word: whether it came straight after an option this module does
    not know, so it may be that option's value (:func:`_starts`).
    """
    words: list[str] = []
    maybe_value: list[bool] = []
    skip = after_unknown = False
    for arg in args:
        if skip:
            skip = False
        elif arg.startswith("-"):
            known = arg in _VALUE_FLAGS.get(cli, frozenset())
            skip = "=" not in arg and known
            after_unknown = "=" not in arg and not known
            continue
        else:
            words.append(_fold(cli, arg))
            maybe_value.append(after_unknown)
        after_unknown = False
    if words and words[0] in _RELEASE_TRACKS.get(cli, frozenset()):
        words, maybe_value = words[1:], maybe_value[1:]
    return words, maybe_value


def _flag_present(spec: str, args: list[str]) -> bool:
    flag, contains, value = spec, False, None
    if "*=" in spec:
        flag, value = spec.split("*=", 1)
        contains = True
    elif "=" in spec:
        flag, value = spec.split("=", 1)
    flag = flag.lower()
    for at, arg in enumerate(args):
        low = arg.lower()
        got = None
        if low == flag:
            if value is None:
                return True
            got = args[at + 1] if at + 1 < len(args) else None
        elif low.startswith(flag + "="):
            if value is None:
                return True
            got = arg[len(flag) + 1 :]
        if got is not None and value is not None:
            have, want = got.lower(), value.lower()
            if (want in have) if contains else (have == want):
                return True
    return False


def _asks_help(cli: str, args: list[str], after_verb: list[str]) -> bool:
    """``aws <service> <verb> help`` prints help: a bare ``help`` ends the call.

    Only the AWS CLI reads a bare ``help`` there; ``gcloud`` and ``az`` take it as an
    operand (a resource named ``help``), so it is never exempt for them.
    """
    if cli != "aws" or after_verb != ["help"] or args[-1:] != ["help"]:
        return False
    return not (len(args) >= 2 and args[-2].startswith("-"))  # not an option's value


def _starts(cat: _Catalog, cli: str, maybe_value: list[bool]) -> list[tuple[int, int]]:
    """``(lead, service size)`` pairs to try: the service may follow up to
    :data:`_MAX_LEAD` words, each straight after an option this module does not
    know, so possibly its value (``gcloud --access-token-file F compute ...``).
    A word that follows no such option (``gcloud help compute ...``) is never
    skipped."""
    pairs = []
    for size in cat.service_lengths.get(cli, ()):
        for lead in range(0, _MAX_LEAD + 1):
            if lead + size > len(maybe_value) or not all(maybe_value[:lead]):
                break
            pairs.append((lead, size))
    return pairs


def _exact_args(cli: str, args: list[str]) -> tuple[str, ...]:
    """*args* less each :data:`_EXACT_IGNORED` option and its value."""
    flags = _EXACT_IGNORED.get(cli, frozenset())
    kept: list[str] = []
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg in flags:
            skip = True
        elif not (arg.startswith("-") and arg.split("=", 1)[0] in flags):
            kept.append(arg)
    return tuple(kept)


def _row_for(cat: _Catalog, cli: str, args: list[str]) -> Hit | None:
    if any(word in _NEVER_RUNS for word in args):
        return None
    words, maybe_value = _positional(cli, args)
    for lead, size in _starts(cat, cli, maybe_value):
        service = tuple(words[lead : lead + size])
        for row in cat.by_service.get((cli, service), ()):
            after = words[lead + size :]
            hit = next((v for v in row.verbs if tuple(after[: len(v)]) == v), None)
            if hit is None and row.verb_prefix and after and after[0].startswith(row.verb_prefix):
                hit = (after[0],)
            if hit is None or _asks_help(cli, args, after[len(hit) :]):
                continue
            if any(_flag_present(spec, args) for spec in row.exclude_flags):
                continue
            if row.require_flags and not any(_flag_present(s, args) for s in row.require_flags):
                continue
            return Hit(row, (cli, *service, *hit), (cli, *_exact_args(cli, args)))
    return None


def _shell_payload(args: list[str]) -> str | None:
    """The word after the first ``-c`` cluster (``-c``, ``-lc``, ``-ec`` ...) while every
    word before it is an option, or None."""
    for at, arg in enumerate(args):
        if _SHELL_C_RE.fullmatch(arg):
            return args[at + 1] if at + 1 < len(args) else None
        if not arg.startswith("-"):
            return None
    return None


def _shell_option_walk_payload(cli: str, args: list[str]) -> str | None:
    """The command string *cli* runs: options and the values they take are read first,
    then, with ``c`` among the options, the first operand is the payload (or None).

    ``bash -o pipefail -c X``, ``bash -oc pipefail X`` and ``bash -c -o pipefail X`` all
    run ``X``. zsh and ksh take a value attached to its letter (``-oerrexit``).
    """
    short, attached, long_values = _SHELL_VALUE_OPTIONS[cli]
    runs_c, at = False, 0
    while at < len(args):
        arg = args[at]
        at += 1
        if arg in ("--", "-"):
            break
        if arg in long_values:
            at += 1
        elif arg.startswith("--"):
            continue
        elif arg[:1] not in ("-", "+"):
            at -= 1
            break
        else:
            letters = arg[1:]
            for i, letter in enumerate(letters):
                if letter in short:
                    if attached and i + 1 < len(letters):
                        break
                    at += 1
                elif letter == "c" and arg[0] == "-":
                    runs_c = True
    return args[at] if runs_c and at < len(args) else None


def _shell_payloads(cli: str, args: list[str]) -> tuple[str, ...]:
    """Each command string a shell call may run: the first word after a ``-c`` cluster,
    and the payload the shell's own option rules give (:func:`_shell_option_walk_payload`).
    The first one comes first, so it is read on the line's budget before the other."""
    found = (_shell_payload(args), _shell_option_walk_payload(cli, args))
    return tuple(dict.fromkeys(p for p in found if p is not None))


#: A word an exact allow may pin: plain characters the shell passes through as
#: written. Quotes, ``$``, a backtick, ``~``, glob and brace characters, ``\\``,
#: ``<``, ``>``, ``|``, ``;``, ``&`` and parentheses are not in it.
_PLAIN_WORD = re.compile(r"[A-Za-z0-9_./:=,@+-]+")
#: Option names that read their value from somewhere else (a file, a document,
#: a URL, a config): ``--flags-file``, ``--flagfile``, ``--cli-input-json``.
_INPUT_OPTION_WORDS = ("file", "json", "yaml", "url", "input", "config")
#: URL schemes that name a cloud resource itself, not a document the CLI fetches.
_RESOURCE_SCHEMES = frozenset({"s3", "gs"})


def _names_input(cli: str, raw: str) -> bool:
    """Whether *raw* names an input the words do not hold, so an allow would pin
    the name and not what it holds: standard input, a descriptor or device, an
    ``@file``, a URL other than a cloud resource (``file://``, ``https://``), or
    an option that reads its value from elsewhere (:data:`_INPUT_OPTION_WORDS`)."""
    if raw == "-" or "/dev/" in raw or "/proc/" in raw or "@" in raw:
        return True
    name = raw.split("=", 1)[0].lower()
    ignored = name in _EXACT_IGNORED.get(cli, frozenset())  # ``--profile`` is not a file
    if raw.startswith("-") and not ignored and any(w in name for w in _INPUT_OPTION_WORDS):
        return True
    value = raw.split("=", 1)[1] if raw.startswith("-") and "=" in raw else raw
    return "://" in value and value.split("://", 1)[0].lower() not in _RESOURCE_SCHEMES


def _pinnable(lone: bool, cmd: Any, cli: str, depth: int) -> bool:
    """Whether *cmd*'s words are exactly what runs, so an exact allow may name them.

    shortcut: an allowlist, not a model of the shell. Only a line that is this one
    command, typed directly (no wrapper, assignment, ``bash -c``, pipe, list,
    redirect or nested command), whose every word is plain text
    (:data:`_PLAIN_WORD`) and none names an input (:func:`_names_input`), is
    pinned. Anything else still asks and offers the root and whole-rule tiers.
    Widen it only with a reader that keeps the shell's own word values.
    """
    if cli in _NO_EXACT:
        return False
    if depth or not lone or cmd.redirects or cmd.separator:
        return False
    raws = [word.raw for word in cmd.argv]
    if raws[0] != cli:
        return False
    return all(_PLAIN_WORD.fullmatch(r) and not _names_input(cli, r) for r in raws)


def _match(command: str, depth: int, names: LineNames | None = None) -> list[Hit]:
    from . import shell_commands
    from .shell_normalizer_walk import _fold_line_continuations

    cat = catalog()
    names = names or LineNames(lambda cli: cli in _RUNNERS or cli in cat.service_lengths)
    rows: list[Hit] = []
    # A backslash-newline is folded where the shell folds it, and ``heredocs=True``
    # reads on past a here-document, whose body stays data.
    cmds = list(shell_commands.read_commands(_fold_line_continuations(command), heredocs=True))
    # Counted once: a per-hit scan of the line would make a long chain quadratic.
    lone = sum(1 for c in cmds if c.argv) == 1
    for cmd in cmds:
        # One command that runs a row on many targets is one hit.
        hits: dict[tuple[str, tuple[str, ...]], Hit] = {}
        for words in names.words(cmd):
            for hit in _hits_of(cat, words, names, depth):
                hits.setdefault((hit.row.id, hit.root), hit)
        found = list(hits.values())
        if not (found and _pinnable(lone, cmd, found[0].row.cli, depth)):
            # The words read are not what runs, so they pin no exact allow.
            found = [Hit(hit.row, hit.root, ()) for hit in found]
        rows.extend(found)
    return rows


def _hits_of(cat: _Catalog, words: list[str], names: LineNames, depth: int) -> list[Hit]:
    """The hits of one command's *words*: its own, a shell payload's, or those of the
    line's own function it calls (:class:`LineNames`)."""
    cli, args = _program(words)
    if not cli:
        return []
    nested = depth < _MAX_NESTING
    if cli in _SHELLS:
        if not nested:
            return []
        payloads = _shell_payloads(cli, args)
        return [hit for text in payloads for hit in _match(text, depth + 1, names.payload())]
    if cli == "eval":
        return _match(" ".join(args), depth + 1, names) if nested else []
    row = _row_for(cat, cli, args)
    if row is not None:
        return [row]
    calls = names.runs(cli, args)
    return [hit for call in calls for hit in _hits_of(cat, call, names, depth)]


def matching_hits(command: str) -> tuple[Hit, ...]:
    """Every catalog hit *command* runs, in order. Fails toward none on a read error.

    Only a command up to :data:`_CACHED_COMMAND_LEN` characters is kept in the
    cache, so the cache holds at most 512 entries of that size; a longer one is
    read again on each call.
    """
    if len(command) > _CACHED_COMMAND_LEN:
        return _read_rows(command)
    return _cached_rows(command)


def matching_rows(command: str) -> tuple[Row, ...]:
    """Every catalog row *command* runs, in order."""
    return tuple(hit.row for hit in matching_hits(command))


#: The longest command :func:`matching_hits` keeps in its cache.
_CACHED_COMMAND_LEN = 4096


@functools.lru_cache(maxsize=512)
def _cached_rows(command: str) -> tuple[Hit, ...]:
    return _read_rows(command)


def _read_rows(command: str) -> tuple[Hit, ...]:
    cat = catalog()
    if cat.prefilter is None or not cat.prefilter.search(command):
        return ()
    try:
        return tuple(_match(command, 0))
    except Exception:  # noqa: BLE001 -- a soft card, never a refusal: run as before
        logger.warning("soft confirm: a command could not be read; it is not held")
        return ()


def matching_row(command: str) -> Row | None:
    """The first catalog row *command* runs, or None."""
    rows = matching_rows(command)
    return rows[0] if rows else None


@dataclass(frozen=True)
class OffState:
    """What the owner turned off: every row (:attr:`all_off`, less :attr:`on_ids`),
    else the rows in :attr:`off_ids`."""

    all_off: bool
    off_ids: frozenset[str]
    on_ids: frozenset[str]
    #: ``(scope, rule id, words)`` of each narrower allow (:data:`ALLOWS_KEY`).
    allows: frozenset[tuple[str, str, tuple[str, ...]]] = frozenset()

    def is_off(self, row_id: str) -> bool:
        return row_id not in self.on_ids if self.all_off else row_id in self.off_ids

    def lets_run(self, hit: Hit) -> bool:
        """Whether *hit* runs with no card: its row is off, or an allow names it."""
        return self.is_off(hit.row.id) or any(
            hit.words(scope) and (scope, hit.row.id, hit.words(scope)) in self.allows
            for scope in SCOPES
        )


def allow_entries(raw: Any) -> list[dict[str, Any]]:
    """The well-formed entries of a stored :data:`ALLOWS_KEY` list; junk is dropped."""
    entries: list[dict[str, Any]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or item.get("scope") not in SCOPES:
            continue
        rule, words = item.get("rule"), item.get("words")
        if not (isinstance(rule, str) and rule and isinstance(words, list) and words):
            continue
        # An argument may be empty (``--exclude ''``); the program word may not.
        if all(isinstance(w, str) for w in words) and words[0]:
            entries.append({"scope": item["scope"], "rule": rule, "words": list(words)})
    return entries


def allow_for(scope: str, rule_id: str, command: str) -> dict[str, Any] | None:
    """The :data:`ALLOWS_KEY` entry allowing *command*'s run of *rule_id* at *scope*.

    For :data:`SCOPE_EXACT`, *command* is parsed as any held call is, so the stored
    words are the parser's, never the caller's. For :data:`SCOPE_ROOT`, *command*
    is the root itself (``aws s3 rb``), checked against the row's own program,
    service and verbs. None when *command* does not run *rule_id*.
    """
    if scope == SCOPE_ROOT:
        return _root_allow(rule_id, command)
    if scope not in SCOPES:
        return None
    hit = next((h for h in matching_hits(command) if h.row.id == rule_id), None)
    words = hit.words(scope) if hit else ()
    return {"scope": scope, "rule": rule_id, "words": list(words)} if words else None


def _root_allow(rule_id: str, command: str) -> dict[str, Any] | None:
    """The root entry for *command* when it is *rule_id*'s program, service and one verb."""
    row = next((r for r in catalog().rows if r.id == rule_id), None)
    words = command.split()
    if row is None or not words or words[0].lower() != row.cli:
        return None
    head = (row.cli, *row.service)
    folded = tuple(_fold(row.cli, w) for w in words[1:])
    if folded[: len(row.service)] != row.service:
        return None
    verb = folded[len(row.service) :]
    matches = verb in row.verbs or (
        bool(row.verb_prefix) and len(verb) == 1 and verb[0].startswith(row.verb_prefix)
    )
    return {"scope": SCOPE_ROOT, "rule": rule_id, "words": [*head, *verb]} if matches else None


def allow_label(scope: str, words: Any) -> str:
    """How an allow reads: ``aws s3 rb s3://b`` exact, ``aws s3 rb`` for a root (any arguments)."""
    return shlex.join(words) if scope == SCOPE_EXACT else " ".join(words)


def _ids(raw: Any) -> frozenset[str]:
    return (
        frozenset(i for i in raw if isinstance(i, str) and i)
        if isinstance(raw, list)
        else frozenset()
    )


def off_state() -> OffState:
    """The owner's choices, from the keystone ``denied_commands.json``."""
    from kiro_crew.hooks import _coerce_bool, load_denied_commands_state

    state = load_denied_commands_state()
    return OffState(
        all_off=_coerce_bool(state.get(OFF_ALL_KEY, False), default=False),
        off_ids=_ids(state.get(OFF_IDS_KEY)),
        on_ids=_ids(state.get(ON_IDS_KEY)),
        allows=frozenset(
            (e["scope"], e["rule"], tuple(e["words"])) for e in allow_entries(state.get(ALLOWS_KEY))
        ),
    )


def event_command(event: Any) -> str:
    """The shell command *event* runs, or ``""`` for any other call.

    An ACP event's own recovery (``AcpEvent.shell_command``) comes first: it also
    rebuilds a structured ``use_aws`` call as the ``aws <service> <operation>``
    line it runs, which has no ``command`` field to read.

    A call that is not a shell event (the DeepSeek Harness sends its ``bash`` as kind
    ``other``) is read from the same ``command``/``cmd`` argument the gate's deny
    tier judges (``tool_identity.raw_shell_commands``). That only adds a confirm card or
    an audit row; it grants nothing.
    """
    if not getattr(event, "is_shell", False):
        from kiro_crew.hooks import ToolCall, raw_shell_commands

        commands = raw_shell_commands(ToolCall.from_event(event))
        return commands[0] if commands else ""
    recovered = getattr(event, "shell_command", None)
    if isinstance(recovered, str) and recovered:
        return recovered
    from kiro_crew.trust_patterns import extract_bash_command

    tool_input = getattr(event, "tool_input", "")
    return extract_bash_command(tool_input) if isinstance(tool_input, str) else ""


def service_label(row: Row) -> str:
    """The CLI and service *row* belongs to (``aws ec2``): what one yes under Trust covers."""
    return " ".join([row.cli, *row.service])


def held_hits(event: Any, allowed: frozenset[str] = frozenset()) -> list[Hit]:
    """Every hit *event* runs that neither the owner nor the session's *allowed* services
    (:func:`service_label`) let run. Reads the keystone."""
    command = event_command(event)
    hits = matching_hits(command) if command else ()
    if not hits:
        return []
    off = off_state()
    return [h for h in hits if not off.lets_run(h) and service_label(h.row) not in allowed]


async def held_services(event: Any, allowed: frozenset[str] = frozenset()) -> tuple[str, ...]:
    """The services a yes to held *event* covers under Trust, in command order. Off the loop."""
    hits = await asyncio.to_thread(held_hits, event, allowed)
    return tuple(dict.fromkeys(service_label(hit.row) for hit in hits))


def held_hit(event: Any, allowed: frozenset[str] = frozenset()) -> Hit | None:
    """The first of :func:`held_hits`, or None."""
    return next(iter(held_hits(event, allowed)), None)


def _may_match(event: Any) -> bool:
    cat = catalog()
    command = event_command(event)
    return bool(command and cat.prefilter is not None and cat.prefilter.search(command))


async def _held_hit(event: Any, allowed: frozenset[str] = frozenset()) -> Hit | None:
    """:func:`held_hit` off the event loop, the catalog's first load included."""
    if not await asyncio.to_thread(_may_match, event):
        return None
    return await asyncio.to_thread(held_hit, event, allowed)


async def _held_row(event: Any, allowed: frozenset[str] = frozenset()) -> Row | None:
    hit = await _held_hit(event, allowed)
    return hit.row if hit is not None else None


async def held(event: Any, allowed: frozenset[str] = frozenset()) -> str:
    """:data:`TERM` when a person must confirm *event*, else ``""``. Reads off the loop."""
    return TERM if await _held_row(event, allowed) is not None else ""


async def card_mark(event: Any, allowed: frozenset[str] = frozenset()) -> dict[str, str]:
    """The card fields naming the held row, so the card can offer Always allow."""
    row = await _held_row(event, allowed)
    return {"soft_confirm": row.id, "soft_confirm_why": row.why} if row is not None else {}


def rule_label(row: Row) -> str:
    """Every command *row* covers, as Settings lists them (``aws s3 rb, rm``)."""
    verbs = [" ".join(v) for v in row.verbs] + ([f"{row.verb_prefix}*"] if row.verb_prefix else [])
    return " ".join([row.cli, *row.service, ", ".join(verbs)])


async def tier_labels(event: Any, allowed: frozenset[str] = frozenset()) -> dict[str, str]:
    """How each Always allow tier reads on the owner's card.

    The whole-rule and root tiers name catalog words only, so they are always
    offered; the exact tier is left out unless the line pins it (:func:`_pinnable`).
    """
    hit = await _held_hit(event, allowed)
    if hit is None:
        return {}
    # The row id lets the caller check these labels name the row its card holds.
    labels = {
        "soft_confirm": hit.row.id,
        "soft_confirm_rule": rule_label(hit.row),
        "soft_confirm_root": allow_label(SCOPE_ROOT, hit.root),
    }
    if hit.exact:
        labels["soft_confirm_exact"] = allow_label(SCOPE_EXACT, hit.exact)
    return labels


async def audit_unattended(event: Any, *, session_key: str, agent: str, surface: str) -> None:
    """Write the audit row for a matched call on a surface with nobody to ask; it still runs.

    Once per call: a ladder and the approver it hands the call to may both audit,
    so the event is marked after its row is written.
    """
    if getattr(event, _AUDITED_ATTR, False):
        return
    row = await _held_row(event)
    if row is None:
        return
    try:
        setattr(event, _AUDITED_ATTR, True)
    except AttributeError:
        pass
    try:
        from kiro_crew.sel import sel

        sel().log_tool_invocation(
            session_key=session_key,
            agent=agent or "kirocrew",
            tool_name=str(getattr(event, "title", "") or ""),
            tool_kind=str(getattr(event, "tool_kind", "") or ""),
            outcome=UNATTENDED_OUTCOME,
            request_id=getattr(event, "request_id", "") or "",
            metadata={"rule": row.id, "surface": surface},
        )
    except Exception:  # noqa: BLE001 -- the row is a record, the call runs as before
        logger.warning("soft confirm: the unattended audit row was not written", exc_info=True)


def person_drives(session_key: str) -> bool:
    """Whether a person drives the dashboard chat *session_key* names.

    A ``dashboard:`` key whose slot is an app's unattended worker
    (``_ChatSlot.unattended``) is not driven by a person; any other key is not a
    dashboard chat. Used by surfaces that decide for a sub-agent by its root.
    """
    if not session_key.startswith("dashboard:"):
        return False
    from kiro_crew.dashboard.chat_utils_slots import dashboard_slot_key
    from kiro_crew.slack.handler import get_dashboard_state

    state = get_dashboard_state()
    get_slot = getattr(state, "get_slot", None)
    slot = get_slot(dashboard_slot_key(session_key)) if callable(get_slot) else None
    return slot is None or not getattr(slot, "unattended", False)
