"""The MCP ``instructions`` each small Kiro Crew server returns from ``initialize``.

A server's usage text travels with the server: every harness that mounts it, for
every agent, gets the text from the server's own handshake, and an agent that does
not mount it never sees it. The agent prompt keeps only what a server cannot say
about itself -- that an expected server is missing (the Computer Use pointer in
``context_assembly/sections.py``).

Each text opens with a one-line summary. pi shows only that line for a server it
does not declare directly, and tool search ranks a server by it, so it must stand
alone. Every text stays under :data:`MAX_INSTRUCTIONS_CHARS`: Claude Code cuts a
server's instructions there, and the DeepSeek Harness refuses ``session/new``
outright for instructions over 32,768 bytes.

pi does not put a directly declared server's instructions into the prompt, so its
gate extension appends them; :data:`BY_SERVER` is the table it is handed.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import Mapping

from kiro_crew import platform_compat

#: Claude Code's cut-off for one server's instructions, in characters.
MAX_INSTRUCTIONS_CHARS = 4096

#: pi's cut-off for the summary line it lists (``MAX_SERVER_DESCRIPTION_CHARS``).
MAX_SUMMARY_CHARS = 250

_CRON_TEMPLATE = (
    "Schedule recurring or one-shot jobs (reminders, polling, digests) and manage "
    "the jobs this session owns.\n"
    '- `cron_add`: recurring or one-shot jobs ("every", "daily", "remind me", '
    '"check regularly"). A plain "remind me to X" sets `notify_only=true`: the text '
    "reaches the user and no agent runs. {prefer} for deterministic polling. Register "
    "Python as "
    "`script='~/.kiro/crew/crons/file.py:function'`; read `ctx.message`, deliver "
    "with `ctx.notify()`, raise `Skip()` to retry, `Done(msg)` to deliver/remove, "
    "`Report(msg)` to deliver/keep. To test a script, add a one-shot `cron_add` job "
    "or `cron_trigger` an existing one; both are real runs. `kirocrew cron preview` is "
    "for the user's own terminal: from your shell its `ctx.call_tool` calls can fail "
    "inside your sandbox. The synchronous runner "
    "refuses `async def`. For wall-clock times pass an IANA `timezone`, or `local` to "
    "follow the user's computer; otherwise global config timezone, then `local`. Polling/scanner/digest: "
    "`persistent_session=false`, `minimal_context=true` (~200 tokens/wake, not "
    "30-55k), `hide_in_chat=true`; jobs that build on their own earlier runs keep "
    "all three defaults. `timeout` bounds the script/command subprocess; "
    "`timeout_secs` bounds the whole wake (default 1800, max 86400).\n"
    "- `cron_list`: THIS session's jobs only; empty does not mean none exist "
    "elsewhere. CLI/dashboard/other-session jobs require `kirocrew cron list` or "
    "Schedule. Mutating another session's id returns `job not found`; "
    "`cron_remove_all` reports no owned jobs. `verbose=true` returns full bodies; "
    '`ids=["<job_id>"]` drills in.\n'
    "- `cron_update(job_id=…)`: change schedule/message/agent/channel/flags without "
    "losing id/history; don't remove/re-add. `cron_trigger(job_id=…)` fires once "
    "now regardless of schedule; use to smoke-test new jobs. `cron_remove` / "
    "`cron_remove_all` / `cron_pause` / `cron_resume` manage jobs."
)

#: How the cron text recommends a no-LLM job. Native Windows refuses a ``command``
#: job at create (``mcp_cron_vet._command_cron_platform_refusal``), so there the text
#: names ``script`` alone.
CRON_PREFER = "Prefer no-LLM `script` or mutually exclusive `command`"
CRON_PREFER_WINDOWS = "Prefer a no-LLM `script` (native Windows refuses `command` jobs)"


def cron_instructions() -> str:
    """The cron server's usage text for the platform this process runs on."""
    prefer = CRON_PREFER_WINDOWS if platform_compat.IS_WINDOWS else CRON_PREFER
    return _CRON_TEMPLATE.replace("{prefer}", prefer)


CRON = cron_instructions()

GUIDE = (
    "Answers where-is, how-to and settings questions about Kiro Crew itself, and "
    "opens guides and cards in the dashboard.\n"
    "- `find_ui`, `search_docs`, guides, cards: for where-is, how-to and setting "
    "questions about Kiro Crew itself (including why a tool keeps asking for "
    "approval), call these first and follow each result's `next`; answer from what "
    "they return, never from a config key you recall or code you read. A result "
    "with a `guide_ref` goes to `guide_start` in the same turn, before the reply. "
    "Guides need a chat open in the dashboard; cards need a message the user sent "
    "there.\n"
    "- Write no text before these calls: the user reads every word, so a line such "
    'as "Let me check the layout first" is shown to them. Call the tool, then write '
    "only the answer, or offer the guide or card."
)

SESSION_CONTROL = (
    "Create, drive and close other chat sessions in the user's sidebar, for work "
    "that must outlive this turn and stay visible to the user.\n"
    "- `session_create` / `session_send` / `session_read_message` / `session_stop` "
    "/ `session_close` / `session_revive`, sidebar `chat_folder_*`. Use for work "
    "that must outlive your turn and stay visible for user takeover/closure. Seed "
    "a new session with `session_create`'s `message`, unless your prompt says it is "
    "refused for this agent (`message_needs_send_approval`): then create, then "
    "`session_send`; poll `session_read_message`. "
    "`session_revive` brings an ARCHIVED (history) session back into the sidebar "
    "with its transcript; use it instead of re-creating when a closed session is "
    "the right home."
)

COMPUTER = (
    "Read and drive the user's real desktop apps through the accessibility layer, "
    "for work outside a web page; macOS, Windows and Linux (X11, and a Wayland desktop "
    "by element only).\n"
    "\n"
    "For a web page use the browser tool, and for files the file tools: both are "
    "faster and more exact than driving a window. Do not assume the platform from your own knowledge — CALL the tool and act on "
    'what it returns: a "disabled" or "not supported" refusal is final (relay it and '
    "stop), while a refusal that names an alternative (an `element_index` instead of "
    'coordinates, `click_method: "global"` to accept bringing the window forward) is '
    "telling you the next call to make. On every platform, when an action moved the "
    "user's real cursor or took their keyboard focus, the result text says so, and you "
    "should pass that on rather than silently succeeding. With Kiro Crew's own Windows "
    "driver there is no per-process input, so a keystroke takes the user's keyboard "
    "focus, and a coordinate click presses the control under the point or is refused. "
    "With its own Linux driver a keystroke takes their keyboard focus too and a "
    "coordinate click reaches the window without moving the pointer; on a Wayland "
    "desktop only element-addressed actions run.\n"
    "\n"
    "**Tree first, always.** The loop is: snapshot, act on one element, read the "
    "refreshed tree. Call `computer_get_state(app=...)` before any action — it returns "
    "the window as a numbered element outline, and prefer addressing an element by its "
    "`element_index`: that is the only form the target can be checked against (a "
    "password field is refused by its index, not by its pixels). Every action returns "
    "a refreshed tree; READ it to confirm the change, and when the result says the "
    "effect could not be confirmed, check the tree before repeating the action (a "
    "repeat can toggle or double-fire). `computer_click` and `computer_drag` also "
    "accept `x`/`y` screen coordinates for the canvases, sliders and custom-drawn UI "
    "that expose no usable element. Delivery is in the background by default: no "
    "click, scroll or value change asks for the window to come forward, and **the "
    "user's real pointer does not move**. A window can still come forward, so never "
    "tell the user it stays behind theirs: an app `computer_launch_app` opens can "
    "come forward as it starts, an app can bring itself forward while it handles an "
    "action, and on Windows `computer_set_value` sends no keys but may still bring "
    "WPF, XAML and Chromium windows forward. "
    '`click_method: "global"` is the one click that uses real input, so it moves the '
    "pointer and brings the window forward. You must ask for it BY NAME (`auto` "
    "never picks it), so name it only "
    "when a background action was refused or a click has to be physically real, and "
    "tell the user before you do. When the app has no window yet, "
    '`computer_launch_app(app="Calculator")` opens it and returns the new window\'s '
    "tree, so no separate `computer_get_state` call is needed — give the OS's own app "
    "NAME, never a path or a command line, and never call it twice for one app (a cold "
    "start can take ten seconds). When the app already has a window, no second copy is "
    "opened: the refusal names that window and carries its tree to act on. "
    "`computer_list_apps()` lists what currently has an on-screen window when you do not "
    "know how the user names an app.\n"
    "When a screenshot is "
    "attached you get a **file path** — look at it only when the outline genuinely "
    "cannot answer the question: an image adds about 1,000 to 2,000 tokens to every "
    "later request, because it stays in the history. Pass `inline: true` to "
    "`computer_get_state` to get the image in the reply, and when the reply says the "
    "image was left out, open the path with the file-read tool. "
    "Password fields render as `<secure>` and their window is never captured. Kiro "
    "Crew's own dashboard is refused, for reading as well as typing, because driving it "
    "would let you change your own security settings.\n"
    "Read the `computer-use` skill before your first call."
)

#: Server name -> its instructions. The servers read their own entry; pi's gate
#: extension is handed the entries of the servers its session mounts.
BY_SERVER: Mapping[str, str] = MappingProxyType(
    {
        "kirocrew-cron": CRON,
        "kirocrew-guide": GUIDE,
        "kirocrew-dashboard": SESSION_CONTROL,
        "kirocrew-computer": COMPUTER,
    }
)
