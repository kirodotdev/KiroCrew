#!/usr/bin/env python3
"""resolve_profile.py - resolve the kirocrew-prepare-pr project profile for a repo.

Emits the resolved profile as JSON on stdout so the kirocrew-prepare-pr skill can read
setup / gates / reviewers / conventions from DATA instead of hardcoding one
project's conventions in prose.

Resolution order (most-specific-wins):
  1. .prepare-pr.toml at the repo root   -> explicit config
  2. Kiro Crew markers present            -> bundled profiles/kirocrew.json,
                                            refused (exit 2) when it does not
                                            resolve to the base ref's copy of
                                            that file
  3. a detectable stack                  -> auto-detected gates + reviewers
     (pyproject / package.json /            globbed from .github/workflows
      Cargo.toml / go.mod / Makefile)
  4. nothing detectable                  -> generic fallback (empty profile;
                                            the other scripts still work)

Every resolved profile has the SAME shape:
  {
    "source":        "config" | "kirocrew" | "auto-detect" | "generic",
    "base_branch":   str | null,
    "single_commit": bool,
    "setup":         [str, ...],
    "gates":         [str, ...],
    "rule_files":    [str, ...],
    "reviewers":     [{"name","model","model_tier","contract","rubric"}, ...],
    "readiness":     {"status_context": str | null, "defer_label": str | null}
  }

Stdlib only; Python 3.10+ (the package floor), no 3.11-only syntax. Parsing an external .prepare-pr.toml needs
tomllib (Python 3.11+) or an importable `tomli`; on older interpreters without
either, a PRESENT .prepare-pr.toml is a hard error (exit 2) rather than being
silently ignored (so the profile is never quietly wrong).

Usage:  python3 resolve_profile.py [repo_root] [base_ref]
        (repo defaults to git toplevel or CWD; base_ref pins every profile
        input, and a branch name there means its origin copy. When omitted, the
        remote default branch is used if one exists; only a repo with no remote
        is read from the working tree.)
Exit:   0 resolved (JSON on stdout) - 2 env / parse / usage error, or a bundled
        profile that is not the base ref's
"""

import fnmatch
import importlib
import importlib.util
import json
import os
import posixpath
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PROFILES_DIR = os.path.join(os.path.dirname(HERE), "profiles")


def _sibling(filename, name):
    """``filename`` beside this script, loaded by path and without writing bytecode."""
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, filename))
    if spec is None or spec.loader is None:  # pragma: no cover - defensive
        raise ImportError("cannot import kirocrew-prepare-pr sibling " + filename)
    module = importlib.util.module_from_spec(spec)
    writes_bytecode, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = writes_bytecode
    return module


# argv[0] resolution and the batch-launcher guard ``run`` applies.
_tool_argv = _sibling("_tool_argv.py", "_prepare_pr_profile_tool_argv")
# How a base_ref argument is read, the same in every prepare-pr script.
_base_ref = _sibling("_base_ref.py", "_prepare_pr_profile_base_ref")
# The commands a refusal prints and their per-shell lines, the same ones
# local_review.py prints.
_quoting = _sibling("_review_quoting.py", "_prepare_pr_profile_quoting")

# Files whose combined presence identifies the Kiro Crew repo (or a faithful
# fork) with a very low false-positive rate. All must be present to match.
_KIROCREW_MARKERS = (
    "AUTOSDE.yaml",
    ".github/workflows/codex-review.yml",
    ".github/workflows/claude-review.yml",
)

# Where the Kiro Crew repository keeps the bundled profile, as git names the path.
_KIROCREW_PROFILE = posixpath.join(*_quoting.SKILL_REPO_PARTS, "profiles", "kirocrew.json")


def err(msg):
    sys.stderr.write(msg + "\n")


def run(args, cwd=None, env=None, verbatim=False):
    """``(returncode, stdout, stderr)``, stripped. ``verbatim`` keeps stdout as git
    wrote it, for ``-z`` output: text mode turns a CR inside a name into a newline,
    and strip drops a space a name starts with."""
    argv, refused = _tool_argv.resolve(args)
    if refused:
        return refused
    try:
        if not verbatim:
            p = subprocess.run(
                argv,
                cwd=cwd,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            return p.returncode, p.stdout.strip(), p.stderr.strip()
        raw = subprocess.run(argv, cwd=cwd, env=env, capture_output=True)
    except OSError:
        return 127, "", ""
    out, err = raw.stdout.decode("utf-8", "replace"), raw.stderr.decode("utf-8", "replace")
    return raw.returncode, out, err.strip()


def _git(root, *args, env=None):
    """``git -C root ...`` with ``root`` as the child's working directory too.

    ``-C`` already scopes git to the repository; ``cwd`` keeps the child from
    inheriting whatever directory the caller launched this script from. ABSOLUTE for
    both, because git resolves ``-C`` against the child's cwd: a relative ``root``
    handed to both is applied twice (``root/root``), so a valid nested repository
    reads as missing. A ``root`` that does not exist fails the spawn, which ``run``
    reports as 127 -- the same "no answer" every caller already handles.
    """
    where = os.path.abspath(root)
    return run(["git", "-C", where, *args], cwd=where, env=env)


def find_repo_root(start):
    """Return the git toplevel for ``start``, else ``start`` itself."""
    rc, out, _ = _git(start, "rev-parse", "--show-toplevel")
    if rc == 0 and out:
        return out
    return start


def _as_bool(value):
    """Coerce a profile value to bool WITHOUT the ``bool("false") is True`` trap.

    A TOML/JSON author who writes ``single_commit = "false"`` (a string) must not
    silently enable the destructive squash + force-push path.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes", "on")
    if isinstance(value, (int, float)):
        return bool(value)
    return False


def _safe_regular_file(path):
    """True only for an existing, non-symlink regular file.

    Profile inputs (.prepare-pr.toml, package.json) are read as data; refusing
    symlinks stops a symlinked path from redirecting the read at a file outside
    the repo (e.g. a credential file). Stdlib-only, so the script stays portable
    to repos without kiro_crew installed (it cannot import the gateway helpers).
    """
    return os.path.isfile(path) and not os.path.islink(path)


def load_toml(path):
    """Parse a TOML file to a dict. Raises RuntimeError if no parser exists."""
    toml = None
    # tomllib is stdlib on 3.11+; tomli is an optional backport for older ones.
    # Probe via import_module so there is no redefined bare `import X as _toml`.
    for name in ("tomllib", "tomli"):
        try:
            toml = importlib.import_module(name)
            break
        except ImportError:
            continue
    if toml is None:
        raise RuntimeError(
            "found {} but this Python has no TOML parser "
            "(need 3.11+ tomllib or the `tomli` package)".format(path)
        )
    with open(path, "rb") as fh:
        return toml.load(fh)


def load_toml_bytes(data, source):
    """Parse TOML bytes obtained from a pinned git object."""
    toml = None
    for name in ("tomllib", "tomli"):
        try:
            toml = importlib.import_module(name)
            break
        except ImportError:
            continue
    if toml is None:
        raise RuntimeError(
            "found {} but this Python has no TOML parser "
            "(need 3.11+ tomllib or the `tomli` package)".format(source)
        )
    return toml.loads(data.decode("utf-8"))


def normalize(raw, source):
    """Coerce a raw profile dict into the canonical shape with defaults.

    Accepts both the JSON bundled-profile shape (top-level ``setup`` / ``gates`` /
    ``reviewers`` / ``rule_files`` / ``readiness``) and the TOML
    ``.prepare-pr.toml`` shape ([project], [setup].commands, [gates].commands,
    [review] with [[review.reviewers]], [readiness]).
    """
    proj = raw.get("project") if isinstance(raw.get("project"), dict) else {}
    base_branch = raw.get("base_branch", proj.get("base_branch"))
    single_commit = _as_bool(raw.get("single_commit", proj.get("single_commit", False)))

    setup = raw.get("setup")
    if isinstance(setup, dict):  # TOML [setup].commands
        setup = setup.get("commands")
    setup = list(setup or [])

    gates = raw.get("gates")
    if isinstance(gates, dict):  # TOML [gates].commands
        gates = gates.get("commands")
    gates = list(gates or [])

    review = raw.get("review") if isinstance(raw.get("review"), dict) else None
    if review is not None:
        rule_files = list(review.get("rule_files") or [])
        reviewers_raw = review.get("reviewers") or []
    else:
        rule_files = list(raw.get("rule_files") or [])
        reviewers_raw = raw.get("reviewers") or []

    reviewers = []
    for r in reviewers_raw:
        reviewers.append(
            {
                "name": r.get("name"),
                "model": r.get("model"),
                "model_tier": r.get("model_tier"),
                "contract": r.get("contract"),
                "rubric": r.get("rubric"),
                "shape": r.get("shape"),
                "samples": r.get("samples"),
            }
        )

    rd = raw.get("readiness") if isinstance(raw.get("readiness"), dict) else {}
    readiness = {
        "status_context": rd.get("status_context"),
        "defer_label": rd.get("defer_label"),
    }

    return {
        "source": source,
        "base_branch": base_branch,
        "single_commit": single_commit,
        "setup": setup,
        "gates": gates,
        "rule_files": rule_files,
        "reviewers": reviewers,
        "readiness": readiness,
    }


def _ref_has(root, base_ref, rel):
    """True iff ``rel`` exists as a blob at ``base_ref`` (repo-relative, '/')."""
    rc, _, _ = _git(root, "cat-file", "-e", "{}:{}".format(base_ref, rel))
    return rc == 0


def _ref_read(root, base_ref, rel):
    """Blob content at ``base_ref:rel``, or None when absent."""
    rc, out, _ = _git(root, "show", "{}:{}".format(base_ref, rel))
    return out if rc == 0 else None


def _ref_ls(root, base_ref, reldir):
    """Repo-relative blob paths under ``reldir`` at ``base_ref`` ([] when absent)."""
    # `-z` prints each name verbatim: line output C-quotes a name holding a quote,
    # a backslash, a control character or a non-ASCII byte. ls-tree refuses a path
    # under the glob or icase pathspec mode, so a caller's export of either is dropped.
    where = os.path.abspath(root)
    env = _tool_argv.git_output_env(os.environ)
    argv = _tool_argv.git_output(
        ["git", "-C", where, "ls-tree", "-z", "--name-only", base_ref, reldir.rstrip("/") + "/"]
    )
    rc, out, _ = run(argv, cwd=where, env=env, verbatim=True)
    if rc != 0 or not out:
        return []
    return [name for name in out.split("\0") if name]


class TreeReader:
    """Read-only view of repository files, either from a pinned git ref or the worktree."""

    def has(self, rel: str) -> bool:
        """True iff ``rel`` exists (repo-relative path, '/')."""
        raise NotImplementedError

    def read(self, rel: str) -> str | None:
        """Text content of ``rel`` (repo-relative path), or None when absent."""
        raise NotImplementedError

    def ls(self, reldir: str) -> list[str]:
        """Repo-relative paths directly under ``reldir`` ([] when absent)."""
        raise NotImplementedError


class PinnedTreeReader(TreeReader):
    """Read files from a pinned git ref (e.g. ``origin/main``)."""

    def __init__(self, root: str, base_ref: str):
        self.root = root
        self.base_ref = base_ref

    def has(self, rel: str) -> bool:
        return _ref_has(self.root, self.base_ref, rel)

    def read(self, rel: str) -> str | None:
        return _ref_read(self.root, self.base_ref, rel)

    def ls(self, reldir: str) -> list[str]:
        return _ref_ls(self.root, self.base_ref, reldir)


class WorktreeReader(TreeReader):
    """Read files from the local filesystem checkout."""

    def __init__(self, root: str):
        self.root = root

    def has(self, rel: str) -> bool:
        return os.path.exists(os.path.join(self.root, rel))

    def read(self, rel: str) -> str | None:
        path = os.path.join(self.root, rel)
        if _safe_regular_file(path):
            with open(path, "r", encoding="utf-8") as fh:
                return fh.read()
        return None

    def ls(self, reldir: str) -> list[str]:
        d = os.path.join(self.root, reldir)
        if not os.path.isdir(d):
            return []
        paths = []
        for name in sorted(os.listdir(d)):
            p = os.path.join(d, name)
            if os.path.isfile(p):
                paths.append(os.path.relpath(p, self.root).replace("\\", "/"))
        return paths


def detect_kirocrew(reader: TreeReader) -> bool:
    """True iff all Kiro Crew marker files are present at the given tree reader."""
    return all(reader.has(m) for m in _KIROCREW_MARKERS)


def load_bundled(name):
    """Load a bundled profile (profiles/<name>.json) as a dict."""
    path = os.path.join(PROFILES_DIR, name + ".json")
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _counted(count, noun):
    return "{} {}{}".format(count, noun, "" if count == 1 else "s")


def _base_commit_profile(root, base_sha, pinned):
    """The base commit's copy of the Kiro Crew profile, normalized; None when it has none.

    ``git ls-tree`` answers an absent path with no output and exit 0, so a listing or a
    read that fails is an error, never an absent file: an unread base copy must not let
    the running copy through. The blob is read by its id, which needs no history and no
    path lookup.
    """
    listing = ["git", "ls-tree", "-z", "--full-tree", base_sha, "--", _KIROCREW_PROFILE]
    rc, listed, _ = _git(
        root, *_tool_argv.git_output(listing)[1:], env=_tool_argv.git_output_env(os.environ)
    )
    if rc != 0:
        raise RuntimeError("cannot list {} to compare the profile with it".format(pinned))
    listed = listed.rstrip("\0")
    if not listed:
        return None
    entry, _, path = listed.partition("\t")
    fields = entry.split()
    if path != _KIROCREW_PROFILE or len(fields) != 3 or fields[1] != "blob":
        raise RuntimeError("cannot read {}: git lists {!r}".format(pinned, listed))
    rc, text, _ = _git(root, "cat-file", "blob", fields[2])
    if rc != 0:
        raise RuntimeError("cannot read {} to compare the profile with it".format(pinned))
    return normalize(json.loads(text), "kirocrew")


def _refuse_a_bundled_profile_unlike_the_base(root, base_ref, base_sha, profile, rerun):
    """Raise RuntimeError unless ``profile`` is the profile ``base_ref``'s copy resolves to.

    ``profile`` is the normalized copy beside this script: usually the installed skill,
    sometimes the checkout's own copy, which is compared like any other because a branch
    that is behind the base, or edits the file, would otherwise gate itself with its own
    list. Every field is compared after ``normalize``, so line endings and formatting do
    not count and any other difference does. A copy no base commit held is refused too: a
    local edit of an earlier install carries an earlier gate list that only the content
    shows. A base ref with no file at that path has nothing to compare with. ``rerun`` is
    the ``(script, arguments)`` the refusal prints to run from the base commit's copy.
    """
    pinned = "{}:{}".format(base_ref, _KIROCREW_PROFILE)
    base = _base_commit_profile(root, base_sha, pinned)
    if base is None:
        return
    differ = [field for field in profile if profile[field] != base[field]]
    if not differ:
        return
    script, arguments = rerun
    rel = posixpath.join(*_quoting.SKILL_REPO_PARTS, "scripts", script)
    rc, base_script, _ = _git(root, "cat-file", "blob", "{}:{}".format(base_sha, rel))
    arguments, dropped = _quoting.forwardable(list(arguments), base_script if rc == 0 else "")
    commands = _quoting.base_copy_commands(os.path.abspath(root), base_sha, script, arguments)
    named = differ[0] if len(differ) == 1 else ", ".join(differ[:-1]) + " and " + differ[-1]
    lines = [
        "the kirocrew-prepare-pr profile beside this script is not the base ref's: it "
        "differs in {}.".format(named),
        "  running copy: {} ({})".format(
            os.path.join(PROFILES_DIR, "kirocrew.json"), _counted(len(profile["gates"]), "gate")
        ),
        "  base ref:     {} ({})".format(pinned, _counted(len(base["gates"]), "gate")),
        "Rebase onto {} first if this branch is behind it, then run the base commit's "
        "copy of the skill:".format(base_ref),
    ]
    if dropped:
        lines.append(
            "The base copy takes no {}, so the command below leaves it out.".format(
                " or ".join(dropped)
            )
        )
    raise RuntimeError("\n".join(lines + _quoting.shell_lines(commands, windows=os.name == "nt")))


def detect_gates(reader: TreeReader) -> list[str]:
    """Infer local gate commands from ecosystem marker files."""
    gates = []
    if reader.has("pyproject.toml") or reader.has("setup.cfg"):
        gates.append("python -m pytest -q")
    scripts: dict = {}
    try:
        pkg_text = reader.read("package.json")
        if pkg_text is not None:
            scripts = (json.loads(pkg_text) or {}).get("scripts") or {}
    except (OSError, ValueError):
        scripts = {}
    if "build" in scripts:
        gates.append("npm run build")
    if "test" in scripts:
        gates.append("npm test")
    if reader.has("Cargo.toml"):
        gates.append("cargo test")
    if reader.has("go.mod"):
        gates.append("go test ./...")
    if not gates and reader.has("Makefile"):
        gates.append("make test")
    return gates


def detect_reviewers(reader: TreeReader) -> list[dict]:
    """One contract-backed reviewer per .github/workflows/*review*.{yml,yaml}."""
    reviewers = []
    for rel in reader.ls(".github/workflows"):
        name = os.path.basename(rel)
        if not (fnmatch.fnmatch(name, "*review*.yml") or fnmatch.fnmatch(name, "*review*.yaml")):
            continue
        reviewers.append(
            {
                "name": os.path.splitext(name)[0],
                "model": None,
                "model_tier": None,
                "contract": rel,
                "rubric": None,
            }
        )
    return reviewers


def resolve(root, base_ref=None, rerun=None):
    """Apply the resolution order and return a normalized profile dict.

    With ``base_ref``, EVERY profile input -- the config file, the Kiro Crew
    markers, and gate/reviewer auto-detection -- is read from that pinned ref,
    never the branch checkout, so a branch under review cannot edit its own
    review authority. The bundled Kiro Crew profile is read from this script's
    own copy, and :func:`_refuse_a_bundled_profile_unlike_the_base` refuses one
    that does not resolve to the pinned ref's copy. ``rerun`` is the
    ``(script, arguments)`` that refusal prints to run from the base commit's
    copy of the skill; it defaults to this script with ``root`` and
    ``base_ref``. Without ``base_ref`` (standalone CLI use), the working tree is
    read as before.
    """
    base_sha = None
    if base_ref:
        # An unresolvable ref is a hard error, never a silent fallback that
        # would quietly hand resolution back to the branch checkout. ``~0`` peels to
        # a commit as ``^{commit}`` does, without the ``^`` _tool_argv refuses for a
        # batch-launcher git.
        rc, base_sha, _ = _git(root, "rev-parse", "--verify", base_ref + "~0")
        if rc != 0:
            raise RuntimeError("cannot resolve base ref {!r}".format(base_ref))
        reader: TreeReader = PinnedTreeReader(root, base_ref)
    else:
        reader = WorktreeReader(root)

    raw = reader.read(".prepare-pr.toml")
    raw_config = None
    if raw is not None:
        source_name = (
            "{}:.prepare-pr.toml".format(base_ref)
            if base_ref
            else os.path.join(root, ".prepare-pr.toml")
        )
        raw_config = load_toml_bytes(raw.encode("utf-8"), source_name)

    if raw_config is not None:
        profile = normalize(raw_config, "config")
        # A partial config must not silently blank out gates/reviewers (which
        # would make the Phase 2 local gate a no-op) — fill any omitted section
        # from auto-detection.
        if not profile["gates"]:
            profile["gates"] = detect_gates(reader)
        if not profile["reviewers"]:
            profile["reviewers"] = detect_reviewers(reader)
        return profile
    if detect_kirocrew(reader):
        profile = normalize(load_bundled("kirocrew"), "kirocrew")
        if base_ref:
            if rerun is None:
                rerun = (os.path.basename(__file__), [os.path.abspath(root), base_ref])
            _refuse_a_bundled_profile_unlike_the_base(root, base_ref, base_sha, profile, rerun)
        return profile
    gates = detect_gates(reader)
    reviewers = detect_reviewers(reader)
    if gates or reviewers:
        return normalize({"gates": gates, "reviewers": reviewers}, "auto-detect")
    return normalize({}, "generic")


def default_base_ref(root):
    """Trusted default base for CLI use: git's own record of the remote default
    branch, else origin/main when it resolves, else None (no remote to pin to,
    so the working tree is the only source there is).  Both answers are full
    refs: a short ``origin/main`` resolves a local branch, tag or other ref of
    that name first."""
    rc, out, _ = _git(root, "symbolic-ref", "refs/remotes/origin/HEAD")
    if rc == 0 and out:
        return out
    rc, _, _ = _git(root, "rev-parse", "--verify", "refs/remotes/origin/main~0")
    if rc == 0:
        return "refs/remotes/origin/main"
    return None


def main(argv):
    if any(a in ("-h", "--help") for a in argv[1:]):
        print(__doc__)
        return 0
    unknown = [a for a in argv[1:] if a.startswith("-")]
    if unknown:
        # Read as the repo root, a flag resolves a profile for a path that does not exist.
        err("ERROR: unrecognized argument '{}'. Run with --help for usage.".format(unknown[0]))
        return 2
    start = argv[1] if len(argv) > 1 else os.getcwd()
    base_ref = argv[2] if len(argv) > 2 else None
    root = find_repo_root(start)
    if base_ref is None:
        # Never default to the branch checkout when there is a remote base to
        # pin to -- the checkout is the input profile resolution distrusts.
        base_ref = default_base_ref(root)
    else:
        base_ref = _base_ref.base_revision(base_ref, lambda args: _git(root, *args)[0])
    try:
        profile = resolve(root, base_ref=base_ref)
    except RuntimeError as exc:
        err("ERROR: " + str(exc))
        return 2
    except (OSError, ValueError, AttributeError, TypeError) as exc:
        err("ERROR: could not resolve profile: " + str(exc))
        return 2
    print(json.dumps(profile, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
