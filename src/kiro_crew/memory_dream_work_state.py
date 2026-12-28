"""Dreaming's ``work_state`` rule: whether a ``project.*`` row is work state.

Work state is the status of one tracked item (a PR, an issue, a CI run, a branch,
a worktree) that GitHub, git or the work ledger already holds, so Dreaming
(:mod:`kiro_crew.memory_dream`) proposes retiring it. A lasting decision, rule or
contract about such a topic is a fact and is not proposed. :func:`is_work_state`
reads the key and the value; it is pure and reads no store.
"""

from __future__ import annotations

import re
from typing import Final

from kiro_crew import memory_kind_routing as _kind_log

_ASCII_DIGITS: Final = "0123456789"

#: Key words that mark a ``project.*`` row as work state: the status of a PR, issue,
#: CI run, branch, round or SHA, a next step, a blocker, a worktree or scratch path.
_STATE_WORDS: Final = frozenset(
    {
        "pr",
        "prs",
        "issue",
        "issues",
        "ci",
        "checks",
        "branch",
        "round",
        "sha",
        "head",
        "status",
        "pending",
        "blocked",
        "blocker",
        "worktree",
        "scratch",
        "wip",
        "await",
        "awaits",
        "awaiting",
        "waiting",
    }
)
_STATE_PAIRS: Final = frozenset(
    {
        "pr_number",
        "pr_status",
        "issue_number",
        "next_action",
        "next_step",
        "next_steps",
        "in_progress",
    }
)
#: The words of :data:`_STATE_WORDS` that name a status itself, not a topic.
_STATUS_WORDS: Final = frozenset(
    {
        "status",
        "pending",
        "blocked",
        "blocker",
        "sha",
        "head",
        "wip",
        "await",
        "awaits",
        "awaiting",
        "waiting",
    }
)
#: Key words that name a lasting decision, rule or contract (a kind routing ``fact``),
#: anywhere in the key, as in ``ci.error_code_contract_gate``,
#: ``prepare_pr.rule_files_decision`` or ``app_pr_10_design_decision_final``.
_DURABLE_HEADS: Final = frozenset(
    {
        "decision",
        "decisions",
        "contract",
        "contracts",
        "rule",
        "rules",
        "policy",
        "convention",
        "conventions",
        "gate",
        "gates",
        "invariant",
        "invariants",
        "design",
        "pattern",
        "protocol",
        "workflow",
        "approval",
        "guideline",
        "guidelines",
        "principle",
        "principles",
        "approach",
        "strategy",
        "rationale",
        "root_cause",
    }
)
#: Last key words that name a pointer to one item, as in ``owner_gate_branch`` or
#: ``apply_patch_gate_worktree``: whatever the value, it points at a branch or a
#: directory another system holds.
_POINTER_HEADS: Final = frozenset({"branch", "worktree", "scratch", "path"})
#: A value that says outright the item is still open: awaited, an open question, a
#: decision still needed, something it still needs. A rule rarely says these, so
#: such a value is work state whatever else the key or value says.
_VALUE_OPEN_RE: Final = re.compile(
    r"\b(await(s|ing|ed)?|not yet|to be decided|undecided|tbd|todo|"
    r"still (open|running|needs?)|(is|remains?|left) open|open question|"
    r"decision (is )?(still )?(needed|pending)|pending (\w+ )?decision)\b",
    re.IGNORECASE,
)
#: A whole value that is one absolute path: POSIX with no space, or Windows (drive
#: or UNC), where a directory name may hold a space.
_VALUE_PATH_RE: Final = re.compile(r"\s*((~|/)\S+|([A-Za-z]:[\\/]|\\\\)[^\n]+?)\s*")
#: A value that states a lasting conclusion: a decision, a rule, a policy, a root
#: cause, a design intent or a contract. It outranks every weaker sign below.
_VALUE_DURABLE_RE: Final = re.compile(
    r"\b(decisions?|decided|by design|design (intent|choice)|root cause|rules?|policy|"
    r"contract|invariant|convention|principle)\b",
    re.IGNORECASE,
)
#: Weaker signs of one item or run, which a rule can also name (\"never merge while
#: checks are pending\", \"adopted in the PR that added it\"): a pending or blocked step, a next
#: step, a PR number, a SHA, a pull URL, a local path, a PR or CI event, a review
#: cycle, an exit code, a check count. With a durable key word, which may only name
#: the feature (``memory_origin_gate_pr_34049_rebase``), they keep the row work
#: state when the value states no conclusion.
_VALUE_RUN_RE: Final = re.compile(
    r"(\b(pending|waiting (for|on)|in progress|blocked (on|by)|next (steps?|action)|"
    r"opened|merged|rebased|pushed|dispatched|posted|armed|re-?running|re-?run|ci running|"
    r"ready for (review|merge|override)|cycle \d+|exit \d+|\d+ checks?|\d+ of \d+)\b|"
    r"\bPR #?\d+|\b(?=[0-9]*[a-f])[0-9a-f]{9,40}\b|\bhead [0-9a-f]{7,}|/pull/\d+|"
    r"(^|\s)(~|/local|/home|/tmp|/Users|/private)/[\w./-]+|(?-i:\bOPEN\b))",
    re.IGNORECASE,
)

#: Key words that record one event, as in ``final_design_complete``: a flag under
#: such a key is that item's status, even next to a durable word.
_EVENT_WORDS: Final = frozenset(
    {"complete", "completed", "done", "merged", "opened", "fixed", "applied", "verified", "landed"}
)
#: Rule language (\"must\", \"never\", \"only after\"). Under a durable key it spares a
#: value whose only sign of a run is an event word (\"must be merged only after
#: approval\"), unless the value names one item (:data:`_VALUE_ITEM_RE`).
_VALUE_RULE_RE: Final = re.compile(r"\b(must|never|always|only after)\b", re.IGNORECASE)
#: One item named outright: a PR number, a SHA, a pull URL.
_VALUE_ITEM_RE: Final = re.compile(
    r"\bPR #?\d+|\b(?=[0-9]*[a-f])[0-9a-f]{9,40}\b|/pull/\d+", re.IGNORECASE
)


def is_work_state(key: str, value: object) -> bool:
    """Whether ``project.*`` row *key* (with *value*) is work state another system holds.

    A status word (:data:`_STATUS_WORDS`, a pair in :data:`_STATE_PAIRS`) anywhere in
    the key makes it work state. Otherwise only a key with a topic word (a PR, CI,
    an issue, a branch) can be, and then the value decides with the key:

    * a bare number is a setting under a durable key (:data:`_DURABLE_HEADS`) and
      work state otherwise; a flag is work state unless the key has a durable word
      and no event word (:data:`_EVENT_WORDS`: complete, merged, fixed);
    * a key whose last word names a pointer (:data:`_POINTER_HEADS`: a branch, a
      worktree, a path) or a whole value that is one path (:data:`_VALUE_PATH_RE`)
      is work state;
    * a value that says outright it is still open (:data:`_VALUE_OPEN_RE`:
      awaiting, an open question, still needs) is work state, except under a
      durable key when it uses rule language (:data:`_VALUE_RULE_RE`: must, never,
      only after) without naming one item (:data:`_VALUE_ITEM_RE`);
    * a value that states a lasting conclusion (:data:`_VALUE_DURABLE_RE`: a
      decision, a rule, a policy, a root cause, by design) is not;
    * with no durable key word, any other value is work state, as a PR or CI note
      reads true only while it is open;
    * under a durable key, which makes the row a decision or contract about that
      topic even with a PR number in the key, it is work state only with a weaker
      sign of a run (:data:`_VALUE_RUN_RE`: pending, a PR number, a SHA, merged, a
      check count) and no such rule language.
    """
    if not key.startswith("project."):
        return False
    parts = key[len("project.") :].replace(".", "_").split("_")
    topic = durable = False
    for i, part in enumerate(parts):
        word = _before_digit(part)
        if word in _STATUS_WORDS:
            return True
        pair = f"{part}_{_before_digit(parts[i + 1])}" if i + 1 < len(parts) else ""
        if pair in _STATE_PAIRS:
            return True
        topic = topic or word in _STATE_WORDS
        durable = durable or word in _DURABLE_HEADS or pair in _DURABLE_HEADS
    if not topic:
        return False
    text = _kind_log._value_text(value)
    # Rule language under a durable key names a standing condition ("never merge
    # while a thread is open"), not one item's status, unless it names the item.
    rule = durable and bool(_VALUE_RULE_RE.search(text)) and not _VALUE_ITEM_RE.search(text)
    if isinstance(value, bool):
        return not durable or any(_before_digit(p) in _EVENT_WORDS for p in parts)
    if isinstance(value, (int, float)):
        return not durable
    if parts[-1] in _POINTER_HEADS or _VALUE_PATH_RE.fullmatch(text):
        return True
    if _VALUE_OPEN_RE.search(text) and not rule:
        return True
    if _VALUE_DURABLE_RE.search(text):
        return False
    if not durable:
        return True
    return bool(_VALUE_RUN_RE.search(text)) and not rule


def _before_digit(part: str) -> str:
    """*part* up to its first ASCII digit."""
    for i, c in enumerate(part):
        if c in _ASCII_DIGITS:
            return part[:i]
    return part
