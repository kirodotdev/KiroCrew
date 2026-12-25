"""Kiro Crew as a product for an AI tester, and what most of its stories have in common.

An AI tester plays these tests. The ordinary test suite never does: it skips them.
"""

import importlib.util

import pytest

if importlib.util.find_spec("kiroagentic") is None:

    class NotInstalled(pytest.File):
        def collect(self):
            pytest.skip(
                "kiroagentic is not installed: an AI tester plays these tests, not this suite",
                allow_module_level=True,
            )

    def pytest_pycollect_makemodule(module_path, parent):
        return NotInstalled.from_parent(parent, path=module_path)

else:
    from kiroagentic import agentic

    agentic_defaults = agentic.preset(
        agentic.story(
            preconditions={"machine": "crew-signed-in", "kiro_cli": "absent", "network": "open"},
            also={"tier": "manual", "persona": "kiro-user", "placement": "local"},
        )
    )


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
