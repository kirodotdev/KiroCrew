"""The quick test that each story in test/agentic gives finds a story that would check nothing."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

SWITCH = Path(__file__).parent / "agentic" / "conftest.py"

STORY = '''"""A story."""

from kiroagentic import agentic


@agentic.story(priority="P2")
@agentic.budget(minutes=5)
def test_say_hello(tester):
    """Say hello"""
    tester.play("Send hello.")
    tester.check("An answer comes.")
'''
PLAY = '    tester.play("Send hello.")\n'
CHECK = '    tester.check("An answer comes.")\n'


@pytest.fixture(scope="module")
def switch():
    spec = importlib.util.spec_from_file_location("agentic_switch", SWITCH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def read_form(switch):
    return lambda path: switch.Form.runtest(SimpleNamespace(path=path))


@pytest.mark.parametrize(
    ("tester", "on", "warned"),
    [
        pytest.param(None, False, 0, id="no plug-in"),
        pytest.param(SimpleNamespace(FORM=1), False, 1, id="one without asked"),
        pytest.param(SimpleNamespace(FORM=2, asked=lambda c: True), False, 0, id="another form"),
        pytest.param(SimpleNamespace(FORM=1, asked=lambda c: False), False, 0, id="it says no"),
        pytest.param(SimpleNamespace(FORM=1, asked=lambda c: 1 / 0), False, 1, id="it raises"),
        pytest.param(SimpleNamespace(FORM=1, asked=lambda c: True), True, 0, id="it says yes"),
    ],
)
def test_the_stories_are_on_only_when_a_tester_says_so(switch, recwarn, tester, on, warned):
    plugins = SimpleNamespace(getplugin={"kiroagentic": tester}.get)
    assert switch.is_on(SimpleNamespace(pluginmanager=plugins)) is on
    assert sum("[kiroagentic]" in str(w.message) for w in recwarn) == warned


@pytest.mark.parametrize("said", ['priority="P2"', "variants_only=False"])
def test_a_whole_story_passes(read_form, tmp_path, said):
    story = tmp_path / "test_story.py"
    story.write_text(STORY.replace('priority="P2"', said), encoding="utf-8")
    read_form(story)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        pytest.param(CHECK, "    tester.check\n", id="a check that is not called"),
        pytest.param(CHECK, '    tester.check\n    "An answer comes."\n', id="its sentence apart"),
        pytest.param(CHECK, "    tester.check()\n", id="a check of nothing"),
        pytest.param(CHECK, '    tester.check(" ")\n', id="a check of a blank"),
        pytest.param(CHECK, '    tester.check(["An answer comes."])\n', id="a check of a list"),
        pytest.param(CHECK, CHECK.lstrip(), id="a check outside the test"),
        pytest.param(CHECK, "", id="no check"),
        pytest.param(PLAY, "", id="no play"),
        pytest.param(PLAY + CHECK, "", id="only a docstring"),
        pytest.param("@agentic.budget(minutes=5)", "@agentic.budget", id="a mark not called"),
        pytest.param('@agentic.story(priority="P2")\n', "", id="no agentic.story"),
        pytest.param("from kiroagentic import agentic\n", "", id="no import"),
        pytest.param("agentic import agentic\n", "agentic import gate\n", id="another import"),
        pytest.param("test_say_hello(tester)", "test_say_hello()", id="no tester"),
        pytest.param('priority="P2"', "variants_only=True", id="no variant to play"),
        pytest.param(CHECK, CHECK + STORY[STORY.index("@agentic") :], id="two of one name"),
        pytest.param(CHECK, CHECK + "    import os\n", id="other code"),
        pytest.param(CHECK, CHECK + '    tester.shell("ls")\n', id="a call the form does not know"),
        pytest.param("@agentic.budget(", "@pytest.mark.timeout(", id="a mark from elsewhere"),
        pytest.param('"""A story."""\n\n', "", id="no docstring at the top"),
    ],
)
def test_a_story_that_would_check_nothing_fails(read_form, tmp_path, old, new):
    assert STORY.count(old) == 1
    story = tmp_path / "test_story.py"
    story.write_text(STORY.replace(old, new), encoding="utf-8")
    with pytest.raises(AssertionError):
        read_form(story)
