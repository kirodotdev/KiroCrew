"""Kiro Crew's stories for an AI tester, and the one switch that keeps them off. README.md says more.

Off, as it is today, nothing here is run or imported. Each file gives one quick test that reads its form.
"""

import ast
import re

import pytest

FORM = 1  # the form of these files


def is_on(config):
    """On only when a tester that reads this form is installed, and this pytest call asks for it."""
    tester = config.pluginmanager.getplugin("kiroagentic")
    asked = getattr(tester, "asked", None)
    return bool(asked) and getattr(tester, "FORM", None) == FORM and asked(config)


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
    """A story is a docstring and its tests, and in them only sentences for the tester."""

    def runtest(self):
        tree = ast.parse(self.path.read_bytes(), self.path.name)
        nodes = list(ast.walk(tree))
        other = [ast.unparse(n)[:80] for n in nodes if not is_story(n)]
        assert ast.get_docstring(tree), "a story starts with a docstring"
        assert any(isinstance(n, ast.FunctionDef) for n in nodes), "there is no test in it"
        assert not other, f"a story holds no other code: {other[0]}"

    def reportinfo(self):
        return self.path, 0, f"{self.path.name}: the form of a story"


PLAIN = "Module Expr Constant alias arguments arg keyword Attribute Name Load List Dict".split()
CALLS = {
    "agentic": ("story", "machines", "budget", "variant"),
    "tester": ("play", "check", "look_for"),
}


def is_story(node):
    if isinstance(node, ast.Call):
        owner = getattr(node.func, "value", None)  # the "tester" of tester.play(...)
        return getattr(node.func, "attr", None) in CALLS.get(getattr(owner, "id", None), ())
    if isinstance(node, ast.ImportFrom):
        return node.module in ("kiroagentic", "presets")
    if isinstance(node, ast.FunctionDef):
        return node.name.startswith("test_")
    return type(node).__name__ in PLAIN


agentic_defaults = {
    "preconditions": {"machine": "crew-signed-in", "kiro_cli": "absent", "network": "open"},
    "also": {"tier": "manual", "persona": "kiro-user", "placement": "local"},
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
        ],
    }


@pytest.fixture(scope="session")
def agentic_sign_ins():
    return {
        "any": "any of the sign-ins below",
        "api_key": "an API key of a test user",
        "builder_id": "a test user with an AWS Builder ID",
        "external_idp": "a test user of an organization with its own identity provider",
        "github": "a test user of GitHub",
        "google": "a test user of Google",
        "idc": "a test user of an organization in IAM Identity Center",
        "kiro_cli": "the sign-in that Kiro CLI already has on the machine",
    }


@pytest.fixture(scope="session")
def agentic_machines():
    laptop_aws = "with a browser and the AWS CLI, without the Session Manager plugin"
    teammate_aws = "with a browser, the AWS CLI and the Session Manager plugin"
    return {
        "al2023": "Amazon Linux 2023",
        "debian-12": "Debian 12",
        "fedora-41": "Fedora 41 workstation",
        "laptop-linux": "Ubuntu 24.04 desktop with a browser",
        "laptop-linux-aws": f"Ubuntu 24.04 desktop {laptop_aws}",
        "laptop-linux-teammate-aws": f"Ubuntu 24.04 desktop {teammate_aws}",
        "laptop-macos": "macOS with a browser",
        "laptop-macos-aws": f"macOS 15 {laptop_aws}",
        "laptop-windows": "Windows 11 with a browser and the built-in OpenSSH client",
        "laptop-windows-aws": f"Windows 11 {laptop_aws}",
        "laptop-windows-teammate-aws": f"Windows 11 {teammate_aws}",
        "macos-arm64": "macOS 15, Apple silicon",
        "macos-x64": "macOS 14 or 15, Intel",
        "old-glibc": "a Linux with a glibc below 2.34",
        "phone": "a phone's browser, iOS or Android",
        "remote-ec2-asg": "Amazon Linux 2023 on EC2, in an Auto Scaling group of one",
        "remote-ec2-graviton-ssm": "Amazon Linux 2023 on EC2, arm64, reached through Session Manager",
        "remote-ec2-no-instance-role": "Amazon Linux 2023 on EC2 without an instance profile",
        "remote-ec2-no-ssm-agent": "Linux on EC2 without the SSM agent",
        "remote-ec2-no-userns": "Amazon Linux 2023 on EC2 without unprivileged user namespaces",
        "remote-ec2-ssh": "Linux on EC2 with a public address, reached over SSH",
        "remote-ec2-ubuntu-ssm": "Ubuntu 24.04 on EC2, reached through Session Manager",
        "remote-linux-ssh": "Linux without a display, reached over SSH",
        "remote-linux-ssm": "Amazon Linux 2023, reached through Session Manager",
        "ubuntu-22.04": "Ubuntu 22.04 server",
        "ubuntu-24.04-desktop": "Ubuntu 24.04 desktop",
        "ubuntu-24.04-desktop-ssm": "Ubuntu 24.04 desktop on EC2, reached through Session Manager",
        "ubuntu-24.04-min": "Ubuntu 24.04 with only curl and its certificates",
        "ubuntu-24.04-server": "Ubuntu 24.04 server",
        "windows-11": "Windows 11 x64, a fresh user profile",
        "windows-11-arm64": "Windows 11 on ARM",
        "windows-11-wsl2": "Windows 11 x64 with WSL2 and Ubuntu 24.04",
    }
