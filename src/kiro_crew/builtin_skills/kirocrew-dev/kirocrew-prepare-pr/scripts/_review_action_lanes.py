"""Whole-change review lanes for local_review.py: UX, First Principles, Design, Security Scope.

These workflows hand a claude-code-action reviewer one or more inline ``prompt: |``
wrappers, a ``--append-system-prompt`` in ``claude_args``, at most one base-ref contract
file each (``git show "$BASE_SHA:.github/review-prompts/<file>"``), and data files under
``runner.temp``. This module lifts those pieces verbatim, stages the data files the
local run can build, decides from the workflow's own ``id: scope`` step whether the
lane runs on this diff at all, and splits a blind first stage (a stage whose grant is
only ``Read(<paths>)``) into its own brief so its reader never sees the diff.

Every helper takes ``host``, a view of local_review.py's module globals read at call
time, so a test that patches ``local_review.run`` reaches the calls made here too.
"""

import json
import os
import re
import subprocess
import sys
from typing import Any, Callable, NamedTuple, Optional

#: The profile ``shape`` that briefs a reviewer through this module.
SHAPE = "action-prompts"
#: The committed-screenshot conventions the UX and Design lanes read (current, legacy).
SHOT_DIRS = ("temp-screenshots/", ".github/screenshots/")
_IMAGE_EXT_RE = re.compile(r"\.(png|jpe?g|webp|gif)$", re.IGNORECASE)
_VIDEO_EXT_RE = re.compile(r"\.(webm|mp4|mov)$", re.IGNORECASE)

_STEP_RE = re.compile(r"^\s*-\s+name:\s*(.+?)\s*$", re.MULTILINE)
_SCOPE_ID_RE = re.compile(r"^\s*id:\s*scope\s*$", re.MULTILINE)
_GREP_RE = re.compile(r"\bgrep\s+-([A-Za-z]*E[A-Za-z]*)\s+'([^']+)'")
_SURFACE_RE = re.compile(r"#\s*SCOPE-SURFACE-BEGIN\s*\n(.*?)#\s*SCOPE-SURFACE-END", re.DOTALL)
_LABEL_RE = re.compile(r"contains\(github\.event\.pull_request\.labels\.\*\.name,\s*'([^']+)'\)")
_CONTRACT_RE = re.compile(r"git show \"\$BASE_SHA:(\.github/review-prompts/[A-Za-z0-9._-]+)\"")
_DATA_RE = re.compile(r"runner\.temp\s*\}\}/([A-Za-z0-9._-]+)")
_APPEND_RE = re.compile(r"--append-system-prompt\s+\"((?:[^\"\\]|\\.)*)\"")
_BLIND_GRANT_RE = re.compile(r"--allowedTools\s+\"Read\(")
#: What ``gh pr view`` says when the branch has no PR, or the repository no GitHub remote.
#: Exit 127 (no gh) means the same: no PR this run can see. Exit 4 (gh not signed in) is
#: not on this list: preflight.py refuses to start without a signed-in gh, so a sign-in
#: that lapses later leaves the labels unread, never empty.
_NO_PR_PHRASES = (
    "no pull requests found",
    "no git remotes",
    "none of the git remotes",
    "not on any branch",
)
_NO_IMAGE_RE = re.compile(r"printf '%s\\n' \"(BLIND READ NOT PERFORMED:[^\"]*)\"")
_BASE_TREE_RE = re.compile(
    r"checked-out\s+directory\s+is\s+the\s+UNMODIFIED\s+trusted\s+BASE\s+tree"
)
_WRITE_GRANT_RE = re.compile(r"--allowedTools\s+\"[^\"]*\bWrite\b")


class Host:
    """local_review.py's globals, looked up when used rather than when bound."""

    def __init__(self, namespace: dict[str, Any]) -> None:
        self._namespace = namespace

    def __getattr__(self, name: str) -> Any:
        return self._namespace[name]


class Scope(NamedTuple):
    """What the workflow's ``id: scope`` step runs the lane on."""

    step: str
    include: list[str]
    exclude: list[str]
    surface: list[str]
    label: Optional[str]


class Evidence(NamedTuple):
    """The operator's screenshots and PR body draft, for the lanes that read them."""

    screenshots: list[str]
    body_file: Optional[str]


class Media(NamedTuple):
    """The images as opaque staged copies with their origins, and the recordings' origins."""

    shots: list[tuple[str, str]]
    clips: list[str]


def evidence_of(host: Any, args: Any, worktree: str, options: list[str]) -> Evidence:
    """The parsed evidence flags; the explicit ones are appended to ``options`` for a rerun.

    With no ``--body-file`` the body is the one file ``diff_signals.py --check-body``
    checks, resolved the way it resolves it.
    """
    shots = [os.path.abspath(p) for p in args.screenshot]
    options += [arg for path in shots for arg in ("--screenshot", path)]
    if args.body_file:
        body_file = os.path.abspath(args.body_file)
        options += ["--body-file", body_file]
        return Evidence(shots, body_file)
    rc, git_dir, _ = host.run(["git", "rev-parse", "--absolute-git-dir"], cwd=worktree)
    if rc != 0 or not git_dir.strip():
        return Evidence(shots, None)
    diff_signals = host._load_sibling("_lr_diff_signals", "diff_signals.py")
    candidate = diff_signals.body_path(git_dir.strip())
    return Evidence(shots, candidate if os.path.isfile(candidate) else None)


def sample_count(value: Any) -> int:
    """A profile ``samples`` value as a count of at least 1; anything else is 1."""
    try:
        return max(1, int(value))
    except (TypeError, ValueError, OverflowError):
        return 1


LENSES_FILE = ".github/review-prompts/gpt-review-lenses.md"


def with_lenses(host: Any, lane: Any, workflow_text: str, show_base: Any) -> Any:
    """``lane`` with CI's discovery lenses in its first pass, one per numbered sample."""
    if os.path.basename(LENSES_FILE) not in workflow_text:
        return lane
    rc, text, _ = show_base(LENSES_FILE)
    if rc != 0 or not text.strip():
        raise host.ParityError(
            "the base commit's workflow reads {}, which that commit does not have, so CI's "
            "review stops there.".format(LENSES_FILE)
        )
    lines = ["LENS {}: {}".format(i, t.strip()) for i, t in enumerate(text.split("\n===\n"), 1)]
    label, first = lane.stages[0]
    ask = (
        "CI's first review runs this pass once per lens. Use the LENS your dispatcher "
        "numbered for you, or all of them when it gave no number."
    )
    return lane._replace(stages=[(label, "\n".join([first, ask, *lines])), *lane.stages[1:]])


MEMORY_SCRIPT = ".github/scripts/project_memory.py"
MEMORY_GUIDE = ".github/review-prompts/project-memory.md"
#: Where the staged run keeps what CI's ``round_decided`` adds to the RFC status list.
LINKED_DECISIONS = "linked-decisions.txt"


def project_memory(
    host: Any,
    worktree: str,
    target: str,
    diff_path: str,
    stage_dir: str,
    show_base: Any,
    told: str,
) -> str:
    """The recorded decisions and running projects CI shows its lanes for this change.

    The records come from *target*, the tip of the target branch, as in CI, and *show_base*
    reads the script there. *told* is what :func:`stated` gave this run. Empty when the tip has no such script, and when the script
    fails: CI's review runs without the list then too."""
    staged = {}
    for path in (MEMORY_SCRIPT, MEMORY_GUIDE):
        rc, text, _ = show_base(path)
        if rc != 0 or not text.strip():
            return ""
        staged[path] = os.path.join(stage_dir, os.path.basename(path))
        with open(staged[path], "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
    about = os.path.join(stage_dir, "memory-intent.txt")
    body = os.path.join(stage_dir, "memory-description.txt")
    # As in CI: GPT's records come from the whole text, those of First Principles from the
    # part the lane reads.
    for path, text in ((about, _stripped(told)), (body, _captured(told))):
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
    # The script runs in the worktree, where a bare ``git`` can be the change's own file on Windows.
    git, refused = host._tool_argv.resolve(["git"])
    if refused:
        return ""
    command = [sys.executable, "-I", staged[MEMORY_SCRIPT], "--base", target, "--git", *git]
    decided = os.path.join(stage_dir, "decided")
    rc, text, _ = host.run([*command, "--linked", "--intent", body, "--out", decided], cwd=worktree)
    with open(
        os.path.join(stage_dir, LINKED_DECISIONS), "w", encoding="utf-8", newline="\n"
    ) as handle:
        handle.write(text if rc == 0 else "")
    command += ["--intent", about, "--patch", diff_path, "--guide", staged[MEMORY_GUIDE]]
    rc, text, _ = host.run([*command, "--out", os.path.join(stage_dir, "memory")], cwd=worktree)
    return text.strip() if rc == 0 else ""


def print_extras(summary: dict[str, Any]) -> None:
    for name, why in sorted(summary.get("skipped", {}).items()):
        print("  SKIPPED  : [{}] {}".format(name, why))
    for name, task in sorted(summary.get("pre_tasks", {}).items()):
        print(
            "  {:<8} -> {}  (blind stage first; save its reply at {})".format(
                name + "-blind", task["brief"], task["reply_to"]
            )
        )
    for name, count in sorted(summary.get("samples", {}).items()):
        if count > 1:
            print(
                "  SAMPLES  : [{}] dispatch {} parallel subagents on this one brief, "
                "and give each its own number".format(name, count)
            )


def scope_of(host: Any, workflow_text: str, scalars: list[Any], contract: str) -> Optional[Scope]:
    """The lane's own scope gate, or None when the workflow has none (it always runs)."""
    steps = list(_STEP_RE.finditer(workflow_text))
    name, chunk = None, ""
    for index, match in enumerate(steps):
        end = steps[index + 1].start() if index + 1 < len(steps) else len(workflow_text)
        if _SCOPE_ID_RE.search(workflow_text, match.end(), end):
            name, chunk = match.group(1).strip().strip("\"'"), workflow_text[match.end() : end]
            break
    if name is None:
        return None
    run_text = next((s.text for s in scalars if s.step == name and s.key == "run"), "")
    code = "\n".join(line for line in run_text.splitlines() if not line.lstrip().startswith("#"))
    include = [p for flags, p in _GREP_RE.findall(code) if "v" not in flags]
    exclude = [p for flags, p in _GREP_RE.findall(code) if "v" in flags]
    block = _SURFACE_RE.search(run_text)
    surface = re.findall(r"'([^']+)'", block.group(1)) if block else []
    label = _LABEL_RE.search(chunk)
    if not include and not surface:
        raise host.ParityError(
            "the `id: scope` step {!r} of {} carries neither a `grep -E '<paths>'` filter "
            "nor a SCOPE-SURFACE block, so whether the lane runs on this diff cannot be "
            "read from it.".format(name, contract)
        )
    return Scope(name, include, exclude, surface, label.group(1) if label else None)


def in_scope(
    scope: Optional[Scope],
    paths: list[str],
    labels: Callable[[], Optional[list[str]]],
    unpaired: Optional[list[str]] = None,
) -> bool:
    """Whether CI's scope step would run the lane on ``paths``, or on the PR's ``labels()``.

    ``unpaired`` is the diff listed with no rename pairing, both sides of a move, which
    the SCOPE-SURFACE entries are matched against: CI lists the surface with them as
    pathspecs, so a file moved out of the surface is a deletion there.
    """
    if scope is None:
        return True
    if scope.label is not None:
        seen = labels()
        # Unreadable labels may hide the force label: brief the lane rather than skip it.
        # Actions' contains() on a label list compares without case.
        if seen is None or scope.label.lower() in (name.lower() for name in seen):
            return True
    for path in unpaired if unpaired is not None else paths:
        if any(path == s or (s.endswith("/") and path.startswith(s)) for s in scope.surface):
            return True
    for path in paths:
        if any(re.search(p, path) for p in scope.include) and not any(
            re.search(p, path) for p in scope.exclude
        ):
            return True
    return False


def pr_labels(host: Any, worktree: str, pr_number: Optional[str]) -> Optional[list[str]]:
    """The labels on the branch's PR: [] when it has none (or no ``gh``), None when unreadable.

    ``pr_number`` is None when local_review.py could not read one; the branch is asked
    again here, so an outage stays unreadable instead of reading as "no PR".
    """
    argv = ["gh", "pr", "view"] + ([pr_number] if pr_number else []) + ["--json", "labels"]
    rc, out, errtext = host.run(argv, cwd=worktree)
    if (
        rc != 0
        and pr_number is None
        and (rc == 127 or any(phrase in errtext.lower() for phrase in _NO_PR_PHRASES))
    ):
        return []
    try:
        rows = json.loads(out).get("labels") if rc == 0 else None
    except (ValueError, AttributeError):
        return None
    if not isinstance(rows, list):
        return None
    return [str(r.get("name")) for r in rows if isinstance(r, dict)]


def lazy_labels(
    host: Any, worktree: str, pr_number: Optional[str]
) -> Callable[[], Optional[list[str]]]:
    """``pr_labels``, read on the first call only: most lanes no label can force on."""
    cache: list[Optional[list[str]]] = []

    def read() -> Optional[list[str]]:
        if not cache:
            cache.append(pr_labels(host, worktree, pr_number))
        return cache[0]

    return read


def skip_reason(scope: Scope, labels: Callable[[], Optional[list[str]]]) -> str:
    why = "its workflow's step {!r} skips this diff".format(scope.step)
    if scope.label is not None:
        why += " (the PR label `{}` would force it on)".format(scope.label)
    return why


def changed_paths(
    host: Any, worktree: str, base_sha: str, head_sha: str, renames: bool = True
) -> list[str]:
    pairing = [] if renames else ["--no-renames"]
    span = "{}...{}".format(base_sha, head_sha)
    rc, out, errtext = host.run(
        ["git", "diff", "--name-only", "-z"] + pairing + [span], cwd=worktree
    )
    if rc != 0:
        raise host.ParityError("git diff --name-only failed: {}".format(errtext.strip()))
    return [p for p in out.split("\0") if p]


def contract_specs(host: Any, workflow_text: str) -> list[Any]:
    """The base-ref contract files the wrappers read, staged where they name them."""
    wrappers = "\n".join(s.text for s in host.block_scalars(workflow_text, ("prompt",)))
    specs = []
    for src in dict.fromkeys(_CONTRACT_RE.findall(workflow_text)):
        base = os.path.basename(src)
        named = re.search(r"(\.review-[A-Za-z0-9._-]+/" + re.escape(base) + r")\b", wrappers)
        if named is not None:
            specs.append(
                host.FileSpec(src=src, dest=named.group(1), fallback=None, worktree_src=None)
            )
    return specs


def _data_names(text: str) -> list[str]:
    """The ``runner.temp`` files a stage names; a name with no extension is a directory."""
    names = (n.rstrip(".") for n in _DATA_RE.findall(text))
    return list(dict.fromkeys(n for n in names if "." in n))


class ActionLane(NamedTuple):
    lane: Any
    data: list[str]
    blind: Optional[tuple[str, str]]  # (stage text, the data file its reply becomes)
    #: What the workflow writes as the blind reply when there is no image to look at.
    no_image_report: Optional[str] = None
    scope: Optional[Scope] = None


def build(
    host: Any,
    name: str,
    contract: str,
    workflow_text: str,
    scalars: list[Any],
    local_model: str,
    fallback_model: str,
    values: dict[str, str],
    stage_dir: str,
    staged_contracts: list[str],
    scope: Optional[Scope] = None,
) -> ActionLane:
    wrappers = [s for s in scalars if s.key == "prompt"]
    grants = {s.step: s.text for s in scalars if s.key == "claude_args"}
    raw_stages: list[tuple[str, str, bool]] = []
    notes = []
    for wrapper in wrappers:
        grant = grants.get(wrapper.step, "")
        if _BASE_TREE_RE.search(wrapper.text):
            notes.append(
                "CI runs the stage {!r} in a checkout of the BASE tree; this worktree is the "
                "head. Read every repository file it names at the base: `git show "
                "{}:<path>`.".format(wrapper.step, values.get("github.event.pull_request.base.sha"))
            )
        if _WRITE_GRANT_RE.search(grant):
            notes.append(
                "CI lets the stage {!r} write files in its working directory. You are "
                "read-only: put each file it would write in your reply, under the file's "
                "name.".format(wrapper.step)
            )
        system = _APPEND_RE.search(grant)
        text = wrapper.text
        if system is not None:
            text = "SYSTEM PROMPT (CI's --append-system-prompt for this stage):\n{}\n\n{}".format(
                system.group(1).replace('\\"', '"'), text
            )
        raw_stages.append((wrapper.step, text, _BLIND_GRANT_RE.search(grant) is not None))
    data = _data_names("\n".join(t for _, t, _ in raw_stages))
    blind = None
    if len(raw_stages) > 1 and raw_stages[0][2]:
        later = _data_names("\n".join(t for _, t, _ in raw_stages[1:]))
        replies = [
            n for n in later if n not in _data_names(raw_stages[0][1]) and _builder(n) is None
        ]
        if len(replies) != 1:
            raise host.ParityError(
                "{} opens with a blind stage, but its later stages read {} files no local "
                "builder stages, so which one is the blind reply cannot be told.".format(
                    contract, len(replies)
                )
            )
        blind = (_render(host, raw_stages[0][1], values, stage_dir), replies[0])
        raw_stages = raw_stages[1:]
    stages = [
        (
            "STAGE {} of {} - {}".format(i, len(raw_stages), step),
            _render(host, text, values, stage_dir),
        )
        for i, (step, text, _) in enumerate(raw_stages, start=1)
    ]
    contracts = []
    for path in staged_contracts:
        with open(path, encoding="utf-8") as handle:
            raw = handle.read()
        # The workflow seds its own tokens (`__HEAD_SHA__`) into the staged contract, and
        # the wrapper sends the reviewer to that file, so the file gets them too. It is
        # this run's own staged copy, written moments ago into a fresh stage directory.
        seded = host.substitute_sed_placeholders(raw, workflow_text, values)
        if seded != raw:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(seded)
        body = host.remap_staged_paths(seded.rstrip(), stage_dir)
        contracts.append("# contract file (base ref): {}\n{}".format(path, body))
    ci_model = host._extract_ci_model(workflow_text, scalars)
    lane = host.Lane(
        name=name,
        contract=contract,
        shape=SHAPE,
        ci_model=ci_model,
        local_model=local_model,
        fallback_model=fallback_model,
        prompt="\n\n".join(contracts)
        or "(this workflow keeps its contract inline: the stages below.)",
        stages=stages,
        notes=host._model_note(ci_model, local_model) + notes,
        budget=None,
    )
    no_image = _NO_IMAGE_RE.search(workflow_text)
    return ActionLane(lane, data, blind, no_image.group(1) if no_image else None, scope)


def _render(host: Any, text: str, values: dict[str, str], stage_dir: str) -> str:
    return host.remap_staged_paths(host.substitute_expressions(text, values), stage_dir)


def _builder(name: str) -> Optional[str]:
    """Which local input a CI data file is built from, by its name."""
    if name.endswith((".patch", ".diff")):
        return "diff"
    if name == "pr-intent.txt":
        return "intent"
    if name.endswith(("screenshots.txt", "images.txt")):
        return "shots"
    if name.endswith(("screenshot-map.txt", "image-map.txt")):
        return "map"
    if name.endswith("recordings.txt"):
        return "clips"
    if name.endswith("evidence.txt"):
        return "evidence"
    if name == "rfc-status.txt":
        return "rfc"
    return None


#: CI's ceiling for one committed evidence blob (``pr-committed-evidence.sh``).
_MAX_EVIDENCE_BYTES = 10 * 1024 * 1024


def _head_blob(host: Any, worktree: str, head_sha: str, rel: str) -> Optional[bytes]:
    """The bytes of ``rel`` at the reviewed head, or None unless it is a regular file there.

    A blob over CI's 10 MB ceiling is None too, as CI refuses it before reading it.
    """
    rc, out, _ = host.run(
        ["git", "ls-tree", "-l", "-z", head_sha, "--", ":(literal)" + rel], cwd=worktree
    )
    fields = out.split("\t", 1)[0].split() if rc == 0 else []
    if len(fields) != 4 or fields[0] not in ("100644", "100755") or fields[1] != "blob":
        return None
    if not fields[3].isdigit() or int(fields[3]) > _MAX_EVIDENCE_BYTES:
        return None
    argv, refused = host._tool_argv.resolve(["git", "cat-file", "blob", fields[2]])
    if refused:
        return None
    done = subprocess.run(argv, cwd=worktree, capture_output=True, check=False)
    return done.stdout if done.returncode == 0 else None


def _moved_unchanged(host: Any, worktree: str, base_sha: str, head_sha: str) -> set[str]:
    """Evidence paths the head holds only as a byte-identical move or copy (R100, C100).

    CI refuses them: their bytes were on the base, so they show no change of this PR.
    """
    argv = ["git", "diff", "-z", "-M", "--name-status", "--diff-filter=d"]
    argv += ["{}...{}".format(base_sha, head_sha), "--"] + list(SHOT_DIRS)
    rc, out, _ = host.run(argv, cwd=worktree)
    fields = out.split("\0") if rc == 0 else []
    moved: set[str] = set()
    index = 0
    while index < len(fields) and fields[index]:
        status = fields[index]
        width = 2 if status[:1] in ("R", "C") else 1
        if status in ("R100", "C100") and index + width < len(fields):
            moved.add(fields[index + width])
        index += 1 + width
    return moved


def collect_media(
    host: Any,
    worktree: str,
    head_sha: str,
    evidence: Optional[Evidence],
    paths: list[str],
    stage_dir: str,
    base_sha: str,
) -> Media:
    """Stage each image under an opaque name, as CI does, so its filename says nothing.

    A given file is read where the operator points; a committed one is read from
    the reviewed head's blob, never the working tree, which may hold an unpushed retake.
    A committed file moved or copied with its bytes unchanged is left out, as CI does.
    """
    moved = _moved_unchanged(host, worktree, base_sha, head_sha)
    shots: list[tuple[str, str]] = []
    clips: list[str] = []

    def keep(data: bytes, ext: str, origin: str) -> None:
        name = "shot-{:02d}{}".format(len(shots) + 1, ext.lower())
        target = host._staged_target(stage_dir, os.path.join("evidence", name))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "xb") as handle:
            handle.write(data)
        shots.append((os.path.join(stage_dir, "evidence", name), origin))

    for given in evidence.screenshots if evidence else []:
        if not os.path.isfile(given):
            continue
        if _VIDEO_EXT_RE.search(given):
            clips.append(given)
        elif _IMAGE_EXT_RE.search(given):
            with open(given, "rb") as handle:
                keep(handle.read(), os.path.splitext(given)[1], given)
    for rel in paths:
        if not rel.startswith(SHOT_DIRS) or rel in moved:
            continue
        if _VIDEO_EXT_RE.search(rel) and _head_blob(host, worktree, head_sha, rel) is not None:
            clips.append(rel)
        elif _IMAGE_EXT_RE.search(rel):
            data = _head_blob(host, worktree, head_sha, rel)
            if data is not None:
                keep(data, os.path.splitext(rel)[1], rel)
    return Media(shots, clips)


def stated(
    host: Any,
    worktree: str,
    evidence: Optional[Evidence],
) -> str:
    """The PR body draft under the PR's title (the commit subject before the PR exists).

    Without a draft, the pull request's own text, else the commit message.
    """
    nothing = "(no description provided)"
    body_file = evidence.body_file if evidence else None
    if body_file and os.path.isfile(body_file):
        with open(body_file, encoding="utf-8", errors="replace") as handle:
            # As CI's capture keeps it: leading bytes kept, trailing newlines dropped.
            body = handle.read().rstrip("\n")
        body = body if body.strip() else nothing
        # An update publishes the body only, so an open PR keeps the title it has.
        rc, title, _ = host.run(
            ["gh", "pr", "view", "--json", "title", "-q", ".title"], cwd=worktree
        )
        if rc != 0 or not title.strip():
            rc, title, _ = host.run(
                ["git", "log", "-1", "--no-show-signature", "--pretty=%s"], cwd=worktree
            )
        return "Title: {}\n\nDescription:\n{}".format(title.strip(), body)
    return host.collect_intent(worktree, nothing)[0]


#: ``.github/scripts/pr-description-capture.sh``'s media strip, in its order.
_CAPTURE_STRIP = (
    (re.compile(r"!\[[^\]]*\]\([^)]*\)"), "[image removed]"),
    (re.compile(r"<img\b[^>]*>", re.IGNORECASE), "[image removed]"),
    (re.compile(r"<video\b.*?</video>", re.IGNORECASE | re.DOTALL), "[video removed]"),
    (re.compile(r"<source\b[^>]*>", re.IGNORECASE), "[media removed]"),
    (re.compile(r"https?://\S*user-attachments\S*"), "[media removed]"),
)
_CAPTURE_CAP = 8000
#: A lead byte with fewer continuation bytes than it declares: the tail the cap split.
_SPLIT_TAIL_RE = re.compile(
    rb"(?:[\xC2-\xDF]|[\xE0-\xEF][\x80-\xBF]?|[\xF0-\xF4][\x80-\xBF]{0,2})\Z"
)


def _stripped(text: str) -> str:
    for pattern, replacement in _CAPTURE_STRIP:
        text = pattern.sub(replacement, text)
    return text


def _captured(text: str) -> str:
    """``text`` as CI's description capture writes ``pr-intent.txt``: stripped, then capped."""
    raw = _stripped(text).encode("utf-8")
    kept = _SPLIT_TAIL_RE.sub(b"", raw[:_CAPTURE_CAP]).decode("utf-8", errors="replace") + "\n"
    if len(raw) > _CAPTURE_CAP:
        kept += "\n[description TRUNCATED at {} bytes]\n".format(_CAPTURE_CAP)
    return kept


def stage_data(
    host: Any,
    built: ActionLane,
    stage_dir: str,
    diff_path: str,
    intent_text: str,
    media: Media,
    worktree: str,
    base_sha: str,
) -> list[str]:
    """Write the data files the lane reads. Returns a note per file CI alone can build."""
    notes = []
    for name in built.data:
        kind = _builder(name)
        if built.blind is not None and name == built.blind[1]:
            continue
        if kind is None:
            notes.append(
                "CI writes `{}` in a step this local run does not mirror; read it as "
                "absent.".format(name)
            )
            continue
        if kind == "diff":
            with open(diff_path, "rb") as patch:
                host._write_staged(host._staged_target(stage_dir, name), patch.read())
            continue
        if kind == "intent":
            body = intent_text
        elif kind == "shots":
            body = "".join(p + "\n" for p, _ in media.shots)
        elif kind == "map":
            body = "".join("{}\t{}\n".format(os.path.basename(p), o) for p, o in media.shots)
        elif kind == "clips":
            body = "".join(c + "\n" for c in media.clips)
        elif kind == "evidence":
            body = "RENDERED EVIDENCE OF THIS REVISION -- written by local_review.py.\n"
            body += "images: {}, recordings: {}\n\nimages (opaque copies):\n".format(
                len(media.shots), len(media.clips)
            )
            body += "".join(p + "\n" for p, _ in media.shots) or "(none)\n"
            body += "\nrecordings:\n" + ("".join(c + "\n" for c in media.clips) or "(none)\n")
        elif kind == "rfc":
            rc, out, _ = host.run(
                [
                    "git",
                    "grep",
                    "-E",
                    "^status:[[:space:]]*[A-Za-z-]+",
                    base_sha,
                    "--",
                    ":(glob)docs/request-for-change/*.md",
                    ":(exclude)docs/request-for-change/README.md",
                ],
                cwd=worktree,
            )
            body = re.sub(r"(?m)^[0-9a-f]+:", "", out if rc == 0 else "")
            linked = os.path.join(stage_dir, LINKED_DECISIONS)
            if os.path.isfile(linked):
                with open(linked, encoding="utf-8") as handle:
                    body += handle.read()
        else:
            body = ""
        host._write_staged(host._staged_target(stage_dir, name), body)
    return notes


def needs_screenshots(built: ActionLane) -> bool:
    """A lane that reads a screenshot list cannot review a UI change with none."""
    return any(_builder(n) == "shots" for n in built.data) or built.blind is not None


def stage_lanes(
    host: Any,
    actions: dict[str, ActionLane],
    lanes: list[Any],
    evidence: Optional[Evidence],
    touched: list[str],
    worktree: str,
    base_sha: str,
    head_sha: str,
    stage_dir: str,
    diff_path: str,
    out_dir: str,
    claimed: dict[str, str],
    intents: dict[str, str],
    told: str,
) -> tuple[dict[str, str], dict[str, tuple[str, str, str]]]:
    """Stage every action lane's data, in place on ``lanes``, and claim its blind brief.

    Returns the lanes refused for want of screenshots (name -> why) and each blind
    stage's (brief path, brief text, reply path), which :func:`write_blind` writes once
    the lane's own brief is. ``intents`` gets the intent block of each lane CI hands the
    PR text as a data file.
    """
    refused: dict[str, str] = {}
    blind_jobs: dict[str, tuple[str, str, str]] = {}
    if not actions:
        return refused, blind_jobs
    media = collect_media(host, worktree, head_sha, evidence, touched, stage_dir, base_sha)
    intent_text = _captured(told)
    for index, lane in enumerate(lanes):
        built = actions.get(lane.name)
        if built is None:
            continue
        # A diff that only touches committed evidence has no UI to photograph: CI then
        # writes its no-image report for the blind stage and still runs the review.
        ui = in_scope(built.scope, [p for p in touched if not p.startswith(SHOT_DIRS)], list)
        if needs_screenshots(built) and not media.shots and ui:
            refused[lane.name] = (
                "the {} lane judges this UI change from its screenshots, and none was given. "
                "Pass each image the PR body will attach with --screenshot PATH (or commit them "
                "under temp-screenshots/), then run again. Its brief is not written; every other "
                "lane's is.".format(lane.name)
            )
            continue
        notes = stage_data(
            host, built, stage_dir, diff_path, intent_text, media, worktree, base_sha
        )
        if "pr-intent.txt" in built.data:
            intents[lane.name] = (
                "(CI hands this lane the PR title and description as a data file: read "
                "`{}`.)".format(os.path.join(stage_dir, "pr-intent.txt"))
            )
        if built.blind is not None and not media.shots:
            host._write_staged(
                host._staged_target(stage_dir, built.blind[1]),
                (built.no_image_report or "BLIND READ NOT PERFORMED: no image was given.") + "\n",
            )
        elif built.blind is not None:
            host._staged_target(stage_dir, built.blind[1])
            reply = os.path.join(stage_dir, built.blind[1])
            path = host._claim_brief_path(out_dir, lane.name + "-blind", claimed)
            blind_jobs[lane.name] = (
                path,
                render_blind(lane, built.blind[0], reply, head_sha),
                reply,
            )
            notes.append(
                "run `{}` first, in its own subagent on this lane's model, and save its reply "
                "verbatim at `{}`: the stages below read it there.".format(path, reply)
            )
        lanes[index] = lane._replace(notes=lane.notes + notes)
    return refused, blind_jobs


def write_blind(
    blind_jobs: dict[str, tuple[str, str, str]], written: dict[str, str]
) -> dict[str, dict[str, str]]:
    """Write the blind brief of each lane whose own brief was written; a refused lane gets none."""
    pre_tasks = {}
    for name, (path, text, reply) in blind_jobs.items():
        if name not in written:
            continue
        with open(path, "x", encoding="utf-8") as handle:
            handle.write(text)
        pre_tasks[name] = {"brief": path, "reply_to": reply}
    return pre_tasks


def render_blind(lane: Any, stage_text: str, reply_path: str, head_sha: str) -> str:
    """The blind stage's own brief: the screenshots and its prompt, nothing of the PR."""
    return "\n".join(
        [
            "# LOCAL PRE-PUSH REVIEW - {} lane, blind stage".format(lane.name),
            "",
            "Extracted by `local_review.py` from `{}` on the base commit. You see the "
            "screenshots and nothing else: open the list it names and each image on it, and "
            "no other file. You are read-only. Head `{}`.".format(lane.contract, head_sha),
            "",
            "The dispatching agent saves your reply verbatim at `{}`, where the {} brief "
            "reads it.".format(reply_path, lane.name),
            "",
            "=" * 74,
            stage_text,
            "",
        ]
    )
