"""Which paths in a Bot chat message select a ``fileMatch`` steering guide."""

import logging
import os
import sys

import member_essential_context_helpers
import pytest

from conftest import make_dir_link
from kiro_crew.member_essential_context import documents_for_member

# The shared fixtures, bound here by name so pytest registers them for this module.
_close_skills_loaders = member_essential_context_helpers._close_skills_loaders
env = member_essential_context_helpers.env


def _selects(env, pattern, text, project=None):
    (env.project / ".kiro/steering/match.md").write_text(
        f"---\ninclusion: fileMatch\nfileMatchPattern: '{pattern}'\n---\nMATCH_SECRET",
        encoding="utf-8",
    )
    documents = documents_for_member(
        "writer-template", project or str(env.project), conditional_index=True, trigger_text=text
    )
    return any("MATCH_SECRET" in body for _, body in documents)


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="a Windows absolute path has a drive letter and backslashes, which are read as typed",
)
@pytest.mark.parametrize("spelling", ["as named", "resolved"])
def test_file_match_selects_an_absolute_spelling_of_a_project_file(env, spelling):
    linked = env.project.parent / "linked project"
    make_dir_link(linked, env.project)
    root = linked if spelling == "as named" else os.path.realpath(env.project)
    assert _selects(env, "src/**/*.py", f"Fix {root}/src/app/a.py", project=str(linked))


@pytest.mark.parametrize(
    "spelling",
    [
        "/elsewhere/src/app/a.py",
        "{project}-copy/src/app/a.py",
        "{project}/src/../../elsewhere/src/app/a.py",
        "/archive/(old){project}/src/app/a.py",
        "/archive/c++{project}/src/app/a.py",
    ],
)
def test_file_match_never_selects_an_absolute_path_outside_the_project(env, spelling):
    assert not _selects(env, "src/**/*.py", "Fix " + spelling.format(project=env.project))


@pytest.mark.parametrize(
    "pattern, path",
    [
        ("src/**/*.py", "src/app/a.py"),
        ("src/*.py", "src/app/a.py"),
        ("src/**/*.py", "src/a.py"),
        ("src/**/**/*.py", "src/a.py"),
        ("packages/*/src/**/*.ts", "packages/@acme/ui/src/main.ts"),
    ],
)
def test_file_match_reads_the_pattern_as_a_glob(env, pattern, path):
    assert _selects(env, pattern, f"Fix {path}")


@pytest.mark.parametrize(
    "pattern, path",
    [
        ("src/**/*.py", "lib/app/a.py"),
        ("src/**/*.py", "src/app/a.txt"),
        ("test/**", "test"),
        ("src/**/*.py", "src/parser.py~"),
        ("src/*.py", "./src/main.py~"),
        ("src/**/main.*", "[the docs in src/docs](lib/main.py)"),
    ],
)
def test_file_match_leaves_a_path_the_glob_does_not_cover_unmatched(env, pattern, path):
    assert not _selects(env, pattern, f"Fix {path}")


def test_file_match_reads_a_crafted_pattern_only_to_its_bounds_and_says_so(caplog):
    # Imported here, so the other tests still collect on a tree without this module.
    from kiro_crew import steering_selection

    long = "src/**/" + "*" * steering_selection._MAX_PATTERN + ".py"
    listing = " ".join(f"lib/{n}.py" for n in range(steering_selection._MAX_COMPARISONS))
    deep = "/**/".join("a" * (steering_selection._MAX_FOLDER_SKIPS + 2)) + ".py"
    collapsing = "src" + "/**" * (steering_selection._MAX_FOLDER_SKIPS + 2) + "/*.py"
    name = steering_selection.__name__
    with caplog.at_level(logging.WARNING, logger=name):
        assert not steering_selection.file_match_selected(long, "Fix src/a.py")
        assert steering_selection.file_match_selected("src/**/*.py", listing + " src/app/late.py")
        assert not steering_selection.file_match_selected("src/**/*.py", listing + " src/late.py")
        assert not steering_selection.file_match_selected(deep, "Fix a/a/a/a/a.py")
        assert steering_selection.file_match_selected(collapsing, "Fix src/a.py")
    warned = " ".join(r.getMessage() for r in caplog.records if r.name == name)
    assert "longer than" in warned and "compared with the first" in warned
    assert warned.count("the rest need a folder") == 1


@pytest.mark.parametrize(
    "pattern, text",
    [
        ("src/**/*.py", "Fix ./src/app/a.py"),
        ("src/**/*.py", "Please fix src/app/a.py."),
        ("app/**/*.tsx", "Fix app/(auth)/login/page.tsx please"),
        ("app/**/*.tsx", "Fix app/[id]/page.tsx please"),
        ("packages/**/*.ts", "Bump packages/@acme/ui/src/index.ts"),
        ("app/**/*.tsx", "See the login page (app/(auth)/login/page.tsx)."),
        ("app/**/*.tsx", "Fix [the page](app/[id]/page.tsx)"),
        ("src/**/*.cpp", "Fix src/c++/parser.cpp"),
    ],
)
def test_file_match_reads_a_path_whole_as_written_in_a_sentence(env, pattern, text):
    assert _selects(env, pattern, text)
