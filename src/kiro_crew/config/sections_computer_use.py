"""The ``computer_use`` section: how much one accessibility walk and one screenshot hold.

The switch that turns computer use on is not a field here; the class docstring says
why. ``computer_use.live`` is the owner's live view of the driven window, a display
preference read like ``browser.live``. ``computer_use.desktop_agent`` holds the desktop
agent panel's preferences; the desktop agent's screenshot switch is a keystone leaf, not
a field here. An owner of the :mod:`kiro_crew.config.sections` facade; it never imports the
facade. ``config.integration_sections`` re-exports ``ComputerUseConfig``, so code that
imports it from there keeps the same class.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from kiro_crew.computer_use.types_screenshot import (
    DEFAULT_ATTACH_SCREENSHOT as _CU_DEFAULT_ATTACH_SCREENSHOT,
)
from kiro_crew.computer_use.types_screenshot import (
    DEFAULT_SCREENSHOT_JPEG_QUALITY as _CU_DEFAULT_SCREENSHOT_JPEG_QUALITY,
)
from kiro_crew.computer_use.types_screenshot import (
    DEFAULT_SCREENSHOT_MAX_PX as _CU_DEFAULT_SCREENSHOT_MAX_PX,
)
from kiro_crew.computer_use.types_tools import DEFAULT_MAX_TREE_DEPTH as _CU_DEFAULT_MAX_TREE_DEPTH
from kiro_crew.computer_use.types_tools import DEFAULT_MAX_TREE_NODES as _CU_DEFAULT_MAX_TREE_NODES
from kiro_crew.computer_use.types_tools import DEFAULT_TEXT_LIMIT as _CU_DEFAULT_TEXT_LIMIT
from kiro_crew.config.fields import _meta, _safe_bool

#: Frame-rate ceilings ``computer_use.live.max_fps`` accepts. The stream's duty cap
#: keeps the achieved rate lower on a large window; this is only the ceiling.
COMPUTER_USE_LIVE_MAX_FPS_CHOICES = (1, 2, 5)
COMPUTER_USE_LIVE_MAX_FPS_DEFAULT = 5


def computer_use_live_max_fps_resolution(value: object) -> int:
    """The ceiling ``computer_use.live.max_fps`` of *value* selects. Pure; never raises.

    A bool is not a frame rate even though Python counts it as an int; a JSON ``2.0``
    and a typed ``"2"`` name the same choice as ``2``. Anything else reads as the
    default.
    """
    if isinstance(value, bool):
        return COMPUTER_USE_LIVE_MAX_FPS_DEFAULT
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, str) and value.strip().isdecimal() and len(value.strip()) <= 2:
        value = int(value.strip())
    if isinstance(value, int) and value in COMPUTER_USE_LIVE_MAX_FPS_CHOICES:
        return value
    return COMPUTER_USE_LIVE_MAX_FPS_DEFAULT


@dataclass
class ComputerUseLiveConfig:
    """``computer_use.live``: the owner's live view of the window the agent drives.

    A display preference, not an enable. It grants no capability: frames reach only
    the owner's dashboard, and each frame is a window ``computer_get_state`` could
    already capture, under the same floors. Off by default.
    """

    enabled: bool = field(
        default=False,
        metadata=_meta(
            "Stream the driven window",
            "While a session drives a window and you watch its Computer Use panel, "
            "the panel shows that window live instead of only the agent's "
            "screenshots. Each frame passes the same checks as the agent's own "
            "screenshot. Off shows only the agent's screenshots.",
        ),
    )
    max_fps: int = field(
        default=COMPUTER_USE_LIVE_MAX_FPS_DEFAULT,
        metadata=_meta(
            "Max frame rate",
            "Frames per second the live view never exceeds: 1, 2 or 5. A large "
            "window streams slower, because each frame reads the window first.",
            enum=list(COMPUTER_USE_LIVE_MAX_FPS_CHOICES),
        ),
    )

    @classmethod
    def from_raw(cls, section: object) -> "ComputerUseLiveConfig":
        """Build from a raw ``computer_use.live`` dict; a non-dict builds the defaults.

        A value that is not a real ``true`` reads as off, so a hand-written
        ``"true"`` or a number never turns the stream on.
        """
        if not isinstance(section, dict):
            return cls()
        return cls(
            enabled=_safe_bool(section.get("enabled"), False),
            max_fps=computer_use_live_max_fps_resolution(section.get("max_fps")),
        )


#: The approval modes a new Ask Kiro Crew chat can start on, the strictest first. Trust is not
#: one: a person picks it in a chat.
DESKTOP_AGENT_START_MODES = ("normal", "trust_reads", "approve_for_me")
DESKTOP_AGENT_START_MODE_DEFAULT = "approve_for_me"


def desktop_agent_start_mode(value: object) -> str:
    """The start mode a stored *value* names. One nobody can read was meant as something else
    than the default, so it is the strictest. Pure; never raises."""
    known = isinstance(value, str) and value in DESKTOP_AGENT_START_MODES
    return str(value) if known else DESKTOP_AGENT_START_MODES[0]


@dataclass
class ComputerUseDesktopAgentConfig:
    """``computer_use.desktop_agent``: the desktop agent panel's preferences.

    Preferences, not an enable or a scope: ``speak_replies`` grants no capability, and
    ``start_mode`` is the owner's choice, where the policy permits that mode. Whether the
    desktop agent's results carry screenshots is the keystone
    ``desktop_agent_screenshots`` leaf, never a field here, for the same reason
    :class:`ComputerUseConfig` holds no ``enabled``. They apply live.
    """

    speak_replies: bool = field(
        default=False,
        metadata=_meta("Speak replies", "Read the desktop agent's replies aloud."),
    )
    start_mode: str = field(
        default=DESKTOP_AGENT_START_MODE_DEFAULT,
        metadata=_meta(
            "Ask Kiro Crew start mode",
            "The approval mode a new Ask Kiro Crew chat starts on. 'approve_for_me' lets the "
            "engine run the steps it judges safe, where the chat can hold it, and is 'normal' "
            "elsewhere; 'trust_reads' runs read-only tools without asking; 'normal' asks before "
            "the agent's tools make changes. Short desktop tasks have their own switch and show no "
            "card in any mode. Chats that exist keep their mode. Normal turned on for all chats, "
            "and Reads as the new-chat default, win where they are stricter.",
            enum=list(DESKTOP_AGENT_START_MODES),
        ),
    )

    @classmethod
    def from_raw(cls, section: object) -> "ComputerUseDesktopAgentConfig":
        """Build from a raw ``computer_use.desktop_agent`` dict; a non-dict builds the defaults.

        A ``speak_replies`` that is not a real ``true`` reads as off.
        """
        if not isinstance(section, dict):
            return cls()
        return cls(
            speak_replies=_safe_bool(section.get("speak_replies"), False),
            start_mode=desktop_agent_start_mode(
                section.get("start_mode", DESKTOP_AGENT_START_MODE_DEFAULT)
            ),
        )


@dataclass
class ComputerUseConfig:
    """Computer-use DISPLAY and LIMIT knobs — deliberately no ``enabled`` field.

    The primary enable is NOT here. It lives on the keystone
    ``computer_use.json`` (see :func:`computer_use_state_path`) because turning
    computer use on grants full desktop observation plus input synthesis, which
    is a security ceiling rather than a preference: ``config.json`` is writable
    by an auto-approved agent shell (``is_sensitive_bash_command`` does NOT block
    ``echo … > config.json``), so an enable stored here could be flipped by
    prompt injection. Adding an ``enabled`` field to this dataclass would
    silently re-open that hole — do not.

    Everything modelled here is safe for the agent to read and, at worst,
    annoying for it to change: how many accessibility nodes one walk returns, how
    deep it goes, how much text per node, and the screenshot's size/quality. The
    ceilings (``*_LIMIT`` in ``computer_use.types``) are enforced independently by
    the MCP tool schemas, so a hand-edited config cannot ask for an unbounded
    walk. ``live.enabled`` is a display preference, not an enable: it grants no
    capability, frames reach only the owner's dashboard, and each frame is a window
    ``computer_get_state`` can already capture.
    """

    max_tree_nodes: int = field(
        default=_CU_DEFAULT_MAX_TREE_NODES,
        metadata=_meta(
            "Controls read per window",
            "Accessibility nodes one window walk may return before truncating.",
        ),
    )
    max_tree_depth: int = field(
        default=_CU_DEFAULT_MAX_TREE_DEPTH,
        metadata=_meta("Max Tree Depth", "How deep one accessibility walk descends."),
    )
    text_limit: int = field(
        default=_CU_DEFAULT_TEXT_LIMIT,
        metadata=_meta("Text Limit", "Characters kept per element title/value."),
    )
    attach_screenshot: bool = field(
        default=_CU_DEFAULT_ATTACH_SCREENSHOT,
        metadata=_meta(
            "Automatic screenshots in chats",
            "Capture the target window and relay the image path alongside the tree. "
            "The accessibility tree is always the primary channel.",
        ),
    )
    screenshot_max_px: int = field(
        default=_CU_DEFAULT_SCREENSHOT_MAX_PX,
        metadata=_meta(
            "Screenshot Width",
            "Longest edge of the downscaled screenshot, in pixels.",
        ),
    )
    screenshot_jpeg_quality: int = field(
        default=_CU_DEFAULT_SCREENSHOT_JPEG_QUALITY,
        metadata=_meta("Screenshot Quality", "JPEG quality 1-100 for the screenshot."),
    )
    cursor_motion: bool = field(
        default=False,
        metadata=_meta(
            "Cursor Motion",
            "Draw a visible cursor gliding to each target before a real-pointer "
            "click, so the operator can see what the agent is doing. macOS and "
            "Windows; purely visual and never a permit: the drawn cursor is not the "
            "pointer, and turning this on grants no new capability.",
        ),
    )
    refresh_diff: bool = field(
        default=False,
        metadata=_meta(
            "Changed-Rows Refresh",
            "Let an action's refreshed tree list only the rows that changed since the "
            "window's last state, when every index stayed put; otherwise the whole tree "
            "is sent. macOS and Windows only. Off sends the whole tree every time.",
        ),
    )
    live: ComputerUseLiveConfig = field(
        default_factory=ComputerUseLiveConfig,
        metadata=_meta(
            "Live view",
            "The owner's live view of the window the agent drives.",
        ),
    )
    desktop_agent: ComputerUseDesktopAgentConfig = field(
        default_factory=ComputerUseDesktopAgentConfig,
        metadata=_meta(
            "Desktop agent",
            "The desktop agent panel's preferences.",
        ),
    )
