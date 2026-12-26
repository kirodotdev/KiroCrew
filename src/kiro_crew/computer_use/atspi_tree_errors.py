"""The errors the AT-SPI client raises, and the texts they carry.

Owned here, read through :mod:`kiro_crew.computer_use.atspi_tree`, which imports every
name below and stays the import path. Each class keeps that module as its
``__module__``, because error text and reprs render it.
"""

from __future__ import annotations

from typing import ClassVar

from kiro_crew.computer_use.types import ComputerUseError

DEFAULT_APP_LABEL = "the application"

ERR_NO_FRAME = (
    "{app} publishes no accessibility tree for this window, so Kiro Crew cannot read its "
    "controls or prove it has no password field. It cannot be read or captured; coordinate "
    "clicks still work"
)
ERR_FRAME_AMBIGUOUS = (
    "{app} has more than one window that matches this one equally well in its "
    "accessibility tree, so Kiro Crew cannot tell which controls belong to it. Close the "
    "other windows of {app}, then try again"
)
ERR_APP_UNRESPONSIVE = (
    "{app} stopped answering accessibility requests, so its tree could not be read. Try "
    "again when it responds"
)
ERR_ELEMENT_GONE_GENERIC = "the element is no longer in the application's tree"
ERR_FRAMES_CUT = (
    "the window of {app} was not among the windows Kiro Crew read: the desktop has more "
    "apps or windows, hidden ones included, than one read takes in, or some did not "
    "answer in time. Close some windows, then try again"
)


class _AppError(ComputerUseError):
    template: ClassVar[str] = ""

    def __init__(self, app: str = "") -> None:
        self.app = app or DEFAULT_APP_LABEL
        super().__init__(self.template.format(app=self.app))


class AtspiNoFrame(_AppError):
    """No AT-SPI frame of the window's pid matches the window."""

    template = ERR_NO_FRAME


class AtspiNoApplication(AtspiNoFrame):
    """No application on the bus has the window's pid, so its process publishes no tree."""


class AtspiFramesCut(AtspiNoFrame):
    """No frame matched, and some applications or top-level children went unread."""

    template = ERR_FRAMES_CUT


class AtspiFrameAmbiguous(_AppError):
    """Two frames of the window's pid match it equally well, so neither is taken."""

    template = ERR_FRAME_AMBIGUOUS


class AtspiAppUnresponsive(_AppError):
    """The application stopped answering within the walk's bounds."""

    template = ERR_APP_UNRESPONSIVE


class AtspiElementGone(ComputerUseError):
    """A re-read node is defunct, or its object or its application is gone from the bus."""

    def __init__(self) -> None:
        super().__init__(ERR_ELEMENT_GONE_GENERIC)


for _error in (
    _AppError,
    AtspiNoFrame,
    AtspiNoApplication,
    AtspiFramesCut,
    AtspiFrameAmbiguous,
    AtspiAppUnresponsive,
    AtspiElementGone,
):
    _error.__module__ = "kiro_crew.computer_use.atspi_tree"
del _error
