"""The names that our stories share."""

from kiroagentic import agentic

linux = agentic.machines("ubuntu-24.04-desktop")
linux_and_mac = agentic.machines("ubuntu-24.04-desktop", "macos-arm64")
linux_mac_and_windows = agentic.machines("ubuntu-24.04-desktop", "macos-arm64", "windows-11")
