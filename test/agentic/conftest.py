"""Kiro Crew's stories for an AI tester, and the one switch that keeps them off. README.md says more.

Off, as it is today, nothing here is run or imported. Each file gives one quick test that reads its form.
"""

import ast
import re
import warnings

import pytest

FORM = 1  # the form of these files


def is_on(config):
    """On only when a tester that reads this form is installed, and this pytest call asks for it."""
    tester = config.pluginmanager.getplugin("kiroagentic")
    if getattr(tester, "FORM", None) != FORM:
        return False
    try:
        return bool(tester.asked(config))
    except Exception as exc:  # noqa: BLE001 - a broken tester must not break this suite
        warnings.warn(f"[kiroagentic] failed, the stories stay off: {exc!r}", stacklevel=1)
        return False


def pytest_pycollect_makemodule(module_path, parent):
    return None if is_on(parent.config) else OnlyRead.from_parent(parent, path=module_path)


class OnlyRead(pytest.File):
    """A story while the switch is off."""

    def collect(self):
        form = Form.from_parent(self, name="form")  # not the story's name, as nobody played it
        source = self.path.read_text(encoding="utf-8", errors="replace")  # the test names a fault
        form.extra_keyword_matches.update(re.findall(r"^def (\w+)", source, re.M))  # -k finds it
        yield form


class Form(pytest.Item):
    """A story is a docstring and one test, and in it only sentences for the tester."""

    def runtest(self):
        tree = ast.parse(self.path.read_bytes(), self.path.name)
        other = [n for n in ast.walk(tree) if not is_story(n)]
        other += [n for n in tree.body[1:] if not isinstance(n, (ast.ImportFrom, ast.FunctionDef))]
        tests = [n for n in tree.body if isinstance(n, ast.FunctionDef)]
        imports = [ast.unparse(n) for n in tree.body if isinstance(n, ast.ImportFrom)]
        assert ast.get_docstring(tree), "a story starts with a docstring"
        assert imports == ["from kiroagentic import agentic"], "a story imports agentic only"
        assert len(tests) == 1, "a file holds one story"
        assert not other, f"a story holds no other code: {ast.unparse(other[0])[:80]}"
        test = tests[0]
        marks = [ast.unparse(m) for m in test.decorator_list]
        bare = [m for m in marks if not m.endswith(")")]
        assert not bare, f"a mark is called, with brackets: {bare[0]}"
        assert any(m.startswith("agentic.story(") for m in marks), "agentic.story is missing"
        varied = any(m.startswith("agentic.variant(") for m in marks)
        only = any("variants_only=True" in m for m in marks)
        assert varied or not only, "there is no variant to play"
        assert ast.unparse(test.args) == "tester", "a story takes the tester and nothing else"
        lines = test.body[1:] if ast.get_docstring(test) else test.body
        words = {spoken(line): ast.unparse(line)[:80] for line in lines}
        assert None not in words, f'not a whole tester.play("a sentence"): {words[None]}'
        assert {"play", "check"} <= set(words), "a story plays something and checks something"

    def reportinfo(self):
        return self.path, 0, f"{self.path.name}: the form of a story"


def spoken(line):
    """play, check or look_for, when the line is a whole tester.play("a sentence"). Else None."""
    match line:
        case ast.Expr(ast.Call(ast.Attribute(ast.Name("tester"), word), [ast.Constant(said)], [])):
            return word if isinstance(said, str) and said.strip() else None
    return None


PLAIN = (
    "Module ImportFrom alias Expr Constant arguments arg keyword Attribute Name Load List Dict"
).split()
CALLS = {
    "agentic": ("story", "machines", "budget", "variant"),
    "tester": ("play", "check", "look_for"),
}


def is_story(node):
    if isinstance(node, ast.Call):
        owner = getattr(node.func, "value", None)  # the "tester" of tester.play(...)
        return getattr(node.func, "attr", None) in CALLS.get(getattr(owner, "id", None), ())
    if isinstance(node, ast.FunctionDef):
        return node.name.startswith("test_")
    return type(node).__name__ in PLAIN


# What holds for each story that says nothing else.
agentic_defaults = {
    "sign_in": "builder_id",
    "machines": ["ubuntu-24.04-desktop", "macos-arm64", "windows-11"],
    "minutes": 45,
    "preconditions": {"machine": "clean", "kiro_cli": "absent", "network": "open"},
    "operator_steps": ["Approve the sign-in with the test identity."],
}


@pytest.fixture(scope="session")
def agentic_product():
    return {
        "name": "Kiro Crew",
        "install": "as the story says, else the build's own installer",
        "start": ["kirocrew", "service", "install"],
        "open": "http://127.0.0.1:5476",
        "rules": [
            "Use only what this user sees: the terminal, the dashboard, the app's window and its docs.",
            "Do each step as it is written. Do not read the source to find a way forward.",
            "Where a story does not name the first-run screens, go through them with the defaults.",
            "Windows: opening the desktop app starts Kiro Crew, and there is no service install.",
            "Windows: the desktop app puts no kirocrew on PATH. Its guide names the kirocrew.cmd.",
            "Ubuntu 24.04: agents run only after the command in the installer's NOTE has run once.",
            "Linux and macOS: sudo asks for no password on these machines.",
            "Never print a key or a password, and never type one into a command.",
            "The dashboard's sign-in link is a secret too: open it, and never report it.",
        ],
    }


@pytest.fixture(scope="session")
def agentic_sign_ins():
    return {
        "builder_id": "a test user with an AWS Builder ID",
        "external_idp": "a test user of an organization with its own identity provider",
        "github": "a test user of GitHub",
        "google": "a test user of Google",
    }


@pytest.fixture(scope="session")
def agentic_machines():
    return {
        "macos-arm64": "macOS 15, Apple silicon",
        "remote-linux-ssh": "Linux without a display, and a laptop with a browser and SSH to it",
        "ubuntu-24.04-desktop": "Ubuntu 24.04 desktop, with curl, git, make and python3-venv",
        "windows-11": "Windows 11 x64, a fresh user profile",
        "windows-11-wsl2": "Windows 11 x64 with WSL2 and Ubuntu 24.04",
    }
