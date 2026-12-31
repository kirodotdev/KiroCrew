"""No new markdown file outside the indexed doc trees unless the PR says so.

AGENTS.md (Specs and docs): "MUST NOT create additional markdown files unless
explicitly instructed." Under the docs-lint roots (``scripts/docs_lint.py``
``DOC_ROOTS``) a new doc must be linted and, in a curated tree, linked from its
index, so it cannot appear unnoticed. Everywhere else a stray note (``notes.md`` at
the repo root) passed every gate. This holds each such directory to its markdown
count: a new file fails until the PR raises the count here, which is the explicit
instruction made visible in the diff. A count that fell also fails, so the number
only shrinks.

Not counted: the docs-lint roots, skill trees (a skill is its markdown, checked by
the skill gates), fixtures and eval task cases (markdown there is test data).
"""

from __future__ import annotations

import ast
from collections import Counter
from pathlib import PurePosixPath

import source_corpus

#: Markdown files per directory, outside the trees named in the module docstring.
MARKDOWN_PER_DIR: dict[str, int] = {
    ".": 10,
    ".github": 1,
    ".github/review-prompts": 19,
    ".kiro/specs/agent-workspace-bindings": 1,
    ".kiro/specs/app-builder-kit": 3,
    ".kiro/specs/app-sdk-gateway-hooks": 3,
    ".kiro/specs/builtin-app-migration": 3,
    ".kiro/specs/builtin-app-optional-enable": 3,
    ".kiro/specs/config-schema": 3,
    ".kiro/specs/kirocrew-vision-and-tenets": 1,
    ".kiro/specs/pod-cli": 3,
    ".kiro/specs/subagent-session-cleanup": 3,
    ".kiro/specs/tool-approval-layer": 3,
    "deploy/helm/kiro-crew": 1,
    "evals": 1,
    "evals/tasks": 1,
    "native/kc_native": 1,
    "packages/crew-sdk": 1,
    "packages/crew-sdk/rust": 1,
    "packages/crew-sdk/typescript": 1,
    "packages/crew-ui/typescript": 1,
    "packages/kirocrew-client-py": 1,
    "packaging/kas-al2": 1,
    "packaging/kas-licenses/onnxruntime-node-1.21.0/node-addon-api-6.0.0": 1,
    "packaging/signing": 1,
    "scripts/feature-videos": 1,
    "scripts/gui-user-test/knowledge-notes": 3,
    "src/kiro_crew/_vendor": 1,
    "src/kiro_crew/_vendor/llama_cpp": 1,
    "src/kiro_crew/config": 1,
    "src/kiro_crew/dashboard_templates/builtin": 1,
    "src/kiro_crew/deploy": 1,
    "src/kiro_crew/eval": 1,
    "src/kiro_crew/pod": 1,
    "src/kiro_crew/providers/mirrors": 1,
    "temp-screenshots/16114-session-link-button": 1,
    "temp-screenshots/error-card-proxy-challenge": 1,
    "test": 1,
    "test/agentic": 1,
    "test/gui_user": 1,
    "test/scale_budget": 1,
    "test/security_line_budget": 1,
    "test/workflows/malicious": 1,
    "website": 3,
    "website/electron": 1,
    "website/src/apps/mochi": 1,
    "website/src/i18n": 1,
    "website/src/i18n/style": 12,
}

_EXEMPT_PREFIXES = ("evals/tasks/cases/",)
_EXEMPT_DIR_NAMES = frozenset({"skills", "builtin_skills", "fixtures", "tests_fixtures"})


def _doc_roots() -> tuple[str, ...]:
    """``DOC_ROOTS`` as ``scripts/docs_lint.py`` declares it, read without importing it."""
    tree = ast.parse((source_corpus.repo_root() / "scripts" / "docs_lint.py").read_text("utf-8"))
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", None) == "DOC_ROOTS":
            assert node.value is not None
            return tuple(f"{root}/" for root in ast.literal_eval(node.value))
    raise AssertionError("scripts/docs_lint.py must declare DOC_ROOTS")


def counted_dir(rel: str, doc_roots: tuple[str, ...]) -> str | None:
    """The directory *rel* counts against, or ``None`` when it is exempt."""
    path = PurePosixPath(rel)
    if path.suffix != ".md" or rel.startswith(doc_roots + _EXEMPT_PREFIXES):
        return None
    if _EXEMPT_DIR_NAMES.intersection(path.parent.parts):
        return None
    return path.parent.as_posix()


def _counts() -> Counter[str]:
    root = source_corpus.repo_root()
    doc_roots = _doc_roots()
    counts: Counter[str] = Counter()
    for file in source_corpus.repo_files():
        directory = counted_dir(file.relative_to(root).as_posix(), doc_roots)
        if directory is not None:
            counts[directory] += 1
    return counts


def test_no_directory_gains_a_markdown_file() -> None:
    grown = [
        f"{d}: {n} (pinned {MARKDOWN_PER_DIR.get(d, 0)})"
        for d, n in sorted(_counts().items())
        if n > MARKDOWN_PER_DIR.get(d, 0)
    ]
    assert grown == [], (
        "A new markdown file outside the docs-lint roots (AGENTS.md: MUST NOT create "
        "additional markdown files unless explicitly instructed). Delete it, move it "
        "under docs/ and index it, or, when the task asked for it, raise the count in "
        "MARKDOWN_PER_DIR:\n" + "\n".join(grown)
    )


def test_a_directory_that_lost_a_markdown_file_lowers_its_count() -> None:
    counts = _counts()
    shrunk = [
        f"{d}: {counts.get(d, 0)} (pinned {n})"
        for d, n in sorted(MARKDOWN_PER_DIR.items())
        if counts.get(d, 0) < n
    ]
    assert shrunk == [], "Lower the count in MARKDOWN_PER_DIR (delete the row at 0):\n" + "\n".join(
        shrunk
    )


def test_the_exemptions_cover_doc_roots_skills_and_test_data() -> None:
    roots = ("docs/",)
    assert counted_dir("notes.md", roots) == "."
    assert counted_dir("scripts/notes.md", roots) == "scripts"
    assert counted_dir("docs/guides/x.md", roots) is None
    assert counted_dir("src/kiro_crew/builtin_skills/a/SKILL.md", roots) is None
    assert counted_dir("test/fixtures/a/README.md", roots) is None
    assert counted_dir("evals/tasks/cases/simple/S1/base/x.md", roots) is None
    assert counted_dir("notes.txt", roots) is None
