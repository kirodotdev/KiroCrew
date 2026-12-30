"""Which paths and ``#`` names in a Bot chat message select a conditional steering guide."""

import json
import logging
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import member_essential_context_helpers
import pytest

from conftest import make_dir_link
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.member_essential_context import _MAX_DOCUMENTS, documents_for_member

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


@pytest.mark.parametrize(
    "text, named",
    [
        ("Use #api.v2 for this change", ["api.v2"]),
        ("Use #api.v2.", ["api.v2"]),
        ("Use #api for this change", ["api"]),
        ("Use #api.", ["api"]),
        ("Use #api.md for this change", ["api"]),
        ("Use #c++ here", ["c++"]),
        ("Use #c here", ["c"]),
        ("Use #react@18 here", ["react@18"]),
        ("Use #api(v2) here", ["api(v2)"]),
        ("Use #api(v2).md here", ["api(v2)"]),
        ("Use #api.md#usage here", ["api"]),
        ("Use #api.MD here", ["api"]),
        ("Use #api.md.bak here", []),
        ("Use #c++#style here", ["c++#style"]),
    ],
)
def test_manual_guide_is_named_by_its_whole_stem(env, text, named):
    stems = ("api", "api.v2", "api(v2)", "c", "c++", "c++#style", "style", "react", "react@18")
    for stem in stems:
        (env.project / f".kiro/steering/{stem}.md").write_text(
            f"---\ninclusion: manual\n---\nBODY {stem} END", encoding="utf-8"
        )
    documents = documents_for_member(
        "writer-template", str(env.project), conditional_index=True, trigger_text=text
    )
    bodies = " ".join(body for _, body in documents)
    assert [stem for stem in stems if f"BODY {stem} END" in bodies] == named


@pytest.mark.parametrize(
    "found, declared, text, named",
    [
        ("c", "c++", "Use #c++ here", ["c++"]),
        ("c", "c++", "Use #c here", ["c"]),
        ("api", "api(v2)", "Use #api(v2) here", ["api(v2)"]),
    ],
)
def test_a_declared_guide_is_named_by_its_whole_stem(env, found, declared, text, named):
    member_essential_context_helpers._write_template(
        env.project / ".kiro/agents", "writer-template", [f"file://docs/steering/{declared}.md"]
    )
    (env.project / "docs/steering").mkdir(parents=True)
    for guide in (
        env.project / f"docs/steering/{declared}.md",
        env.project / f".kiro/steering/{found}.md",
    ):
        guide.write_text(f"---\ninclusion: manual\n---\nBODY {guide.stem} END", encoding="utf-8")
    documents = documents_for_member(
        "writer-template", str(env.project), conditional_index=True, trigger_text=text
    )
    bodies = " ".join(body for _, body in documents)
    assert [stem for stem in (found, declared) if f"BODY {stem} END" in bodies] == named


@pytest.mark.parametrize("declares", ["writer-template", "task-template", "persona"])
def test_two_templates_keep_a_guide_pointer_unless_the_body_is_core(env, declares):
    from kiro_crew import steering_selection

    steering_selection.message_paths("Use #api(v2)", ())
    agents = env.project / ".kiro/agents"
    v2 = env.project / "docs/steering/api(v2).md"
    resources = ["file://docs/steering/api(v2).md"]
    persona = declares == "persona"
    member_essential_context_helpers._write_template(
        agents, "task-template" if persona else declares, resources
    )
    if persona:
        spec = {"name": "writer-template", "prompt": f"file://{v2}"}
        (agents / "writer-template.json").write_text(json.dumps(spec), encoding="utf-8")
    v2.parent.mkdir(parents=True)
    for guide in (env.project / ".kiro/steering/api.md", v2):
        guide.write_text(f"---\ninclusion: manual\n---\nBODY {guide.stem} END", encoding="utf-8")
    message = env.builder._build_v2_essentials(
        env.store,
        member=env.member,
        project=str(env.project),
        execution_template="task-template",
        conditional_index=True,
        trigger_text="Hello" if persona else "Use #api(v2)",
    )
    assert "BODY api(v2) END" in message and "BODY api END" not in message
    assert f"{env.project / '.kiro/steering/api.md'}#selection" in message
    assert steering_selection.message_paths.cache_info().currsize == 0


@pytest.mark.parametrize("skipped", ["linked folder", "not UTF-8"])
def test_a_guide_name_the_snapshot_skips_hides_no_guide(env, skipped):
    guide = "---\ninclusion: manual\n---\nBODY api(v2) END"
    if skipped == "linked folder":
        unread = env.project.parent / "linked-steering"
        unread.mkdir()
        (unread / "api(v2).md").write_text(guide, encoding="utf-8")
        rename_with_retry(env.project / ".kiro/steering", env.project / "old-steering")
        make_dir_link(env.project / ".kiro/steering", unread)
    else:
        (env.project / ".kiro/steering/api(v2).md").write_bytes(guide.encode("utf-16"))
    global_steering = Path.home() / ".kiro/steering"
    global_steering.mkdir(parents=True, exist_ok=True)
    (global_steering / "api.md").write_text(guide.replace("api(v2)", "api"), encoding="utf-8")
    documents = documents_for_member(
        "writer-template", str(env.project), conditional_index=True, trigger_text="Use #api(v2)"
    )
    bodies = " ".join(body for _, body in documents)
    assert "BODY api END" in bodies and "BODY api(v2) END" not in bodies


@pytest.mark.parametrize("declared", [True, False])
def test_a_persona_file_has_a_guide_name_only_when_declared_as_steering(env, declared):
    persona = env.project / "docs/steering/api(v2).md"
    persona.parent.mkdir(parents=True)
    for guide in (persona, env.project / ".kiro/steering/api.md"):
        guide.write_text(f"---\ninclusion: manual\n---\nBODY {guide.stem} END", encoding="utf-8")
    resources = ["file://docs/steering/api(v2).md"] if declared else []
    spec = {"name": "writer-template", "prompt": f"file://{persona}", "resources": resources}
    template = env.project / ".kiro/agents/writer-template.json"
    template.write_text(json.dumps(spec), encoding="utf-8")
    documents = documents_for_member(
        "writer-template", str(env.project), conditional_index=True, trigger_text="Use #api(v2)"
    )
    assert ("BODY api END" in " ".join(body for _, body in documents)) is not declared


def test_a_named_persona_guide_stays_core_under_another_spelling(env):
    (env.project / ".kiro/steering/sub").mkdir()
    persona = env.project / ".kiro/steering/zz-persona.md"
    persona.write_text("---\ninclusion: manual\n---\nPERSONA BODY", encoding="utf-8")
    spec = {"name": "writer-template", "prompt": f"file://{persona.parent}/sub/../{persona.name}"}
    template = env.project / ".kiro/agents/writer-template.json"
    template.write_text(json.dumps(spec), encoding="utf-8")
    core = set()
    select = {"conditional_index": True, "trigger_text": "Use #zz-persona"}
    documents_for_member("writer-template", str(env.project), **select, core_sources_out=core)
    assert str(persona) in core


@pytest.mark.parametrize("text, label", [("Hello", "#selection"), ("Use #zz-persona", "")])
def test_a_persona_guide_keeps_its_slot_when_the_document_cap_overflows(env, text, label):
    persona = env.project / ".kiro/steering/zz-persona.md"
    persona.write_text("---\ninclusion: manual\n---\nPERSONA BODY", encoding="utf-8")
    (env.project / "extra.md").write_text("EXTRA", encoding="utf-8")
    resources = ["file://extra.md"]
    spec = {"name": "writer-template", "prompt": f"file://{persona}", "resources": resources}
    template = env.project / ".kiro/agents/writer-template.json"
    template.write_text(json.dumps(spec), encoding="utf-8")

    def sources():
        documents = documents_for_member(
            "writer-template", str(env.project), conditional_index=True, trigger_text=text
        )
        return [source for source, _ in documents]

    # One guide more than the cap holds, all sorted before the persona guide.
    for n in range(_MAX_DOCUMENTS - len(sources()) + 1):
        (env.project / f".kiro/steering/filler-{n:03d}.md").write_text(
            "---\ninclusion: manual\n---\nFILLER", encoding="utf-8"
        )
    assert f"{persona}{label}" in sources()


def test_a_message_is_read_for_names_once_however_many_guides_it_is_checked_for(env, monkeypatch):
    from kiro_crew import steering_selection

    readings = []
    mention = steering_selection._MENTION

    def finditer(text):
        readings.append(text)
        return mention.finditer(text)

    monkeypatch.setattr(steering_selection, "_MENTION", SimpleNamespace(finditer=finditer))
    for n in range(40):
        (env.project / f".kiro/steering/guide-{n:03d}.md").write_text(
            f"---\ninclusion: manual\n---\nBODY guide-{n:03d} END", encoding="utf-8"
        )
    documents = documents_for_member(
        "writer-template", str(env.project), conditional_index=True, trigger_text="Use #guide-007"
    )
    assert readings == ["Use #guide-007"]
    inlined = [body for _, body in documents if "BODY guide-" in body]
    assert inlined == ["---\ninclusion: manual\n---\nBODY guide-007 END"]
