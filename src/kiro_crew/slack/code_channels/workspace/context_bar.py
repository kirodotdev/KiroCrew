"""The channel's context bar: repo, branch, PR, the channel actions, the workers.

Slack keeps at most five items, keyed uniquely; ``context_bar_items`` is a FULL
replacement on every ``setProperties``, so the whole list is rebuilt and resent
each time. Keys follow Slack's documented conventions (``repo``, ``branch``,
``pr``); icons come from its fixed set; a key is at most 64 characters, a label
128 and a url 2048 (`Code channel properties`_).

An item is either a LINK (``url``) or an ACTION (``item_type: "action"``, no
url): Slack saves an item carrying both as plain info and warns, so
:func:`_action` never sets a url. A click on an action reaches the app as a
``code_channel_action`` event (:mod:`..actions`).

**The budget.** Slack keeps the FIRST five items of a longer list and only warns
(``too_many_context_bar_items``, `agents.conversations.setProperties`_), so the
bar is budgeted here instead of losing whatever happened to come sixth. In
priority order, each at most once:

1. ``workers`` -- a conductor-led channel's board in one line
   (:func:`..board.model.bar_label`: ``2 working · 1 needs you``,
   ``3 of 3 done``), linked to the pinned board message
2. ``repo`` (the folder, without git)
3. ``branch``
4. ``stop`` -- the Stop action, during the channel's own session's turn (it is
   that session the Stop stops, as Slack's own Stop button does; decided when the
   bar is sent, so a refresh racing a turn start or end never sends a stale one)
5. ONE pull-request slot: the channel's own PR with its CI (``PR #42 is open ·
   tests passing``); else, with no PR and commits on the channel's branch, the
   ``create-pr`` action; else the newest open PR a helper agent opened (below)

That is five at most, so the rest only ever take a slot nothing above wanted:
the agent's own items (``code_channel_set_context_bar``), then ``dashboard``
(Open in dashboard, a plain link, never a sign-in token). Without a board the
workspace's own items take at most four slots, so it fits unless the agent's
items fill the fifth; a conductor channel's board links the conductor's session
itself.

**A helper agent's PR.** In a conductor-led channel the PR is usually a
worker's, and the channel has none of its own; Slack's partners found that PR's
link buried in the reply text, with the bar left empty until someone asked the
agent to set it. So with no PR (and no Create PR) of the channel's own, the slot
shows the newest open (or draft) PR on the board: the highest number, since
every row's PR is in the channel's own repository. It comes from the board
snapshot alone, so it rides exactly where the Workers item does: a channel the
board's scope refuses (shared, Off, Review, archived ...) is sent the bar
without the board (:func:`..publishing.publish_bar`), and so without it. A PR
in another repository never reaches a row (``WorkerPrs._fill_worker_prs``), nor
does a number the forge could not confirm (no state). A merged or closed worker
PR drops off the bar (the board keeps it); the channel's own PR, in any state,
always takes the slot back.

CI shares the PR's item because five slots cannot hold repo, branch, PR, CI and
the actions the channel needs; the PR link still leads to its checks.

.. _agents.conversations.setProperties: https://docs.slack.dev/reference/methods/agents.conversations.setProperties

.. _Code channel properties: https://docs.slack.dev/ai/slack-code/code-channel-properties
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kiro_crew.platform.context import redact_via_context as redact
from kiro_crew.security import refuses
from kiro_crew.slack.code_channels.workspace.pr import PullRequest
from kiro_crew.slack.code_channels.workspace.remote import RepoRef

if TYPE_CHECKING:
    from kiro_crew.slack.code_channels.board.model import BoardSnapshot

MAX_ITEMS = 5
MAX_KEY = 64
MAX_LABEL = 128
MAX_URL = 2048

#: Slack's icon vocabulary for context-bar items.
ICONS = frozenset(
    {
        "branch",
        "folder",
        "hierarchy",
        "life-ring",
        "link",
        "globe",
        "terminal",
        "code",
        "search",
        "lock",
    }
)

#: Action keys this module places; :mod:`..actions` answers their clicks.
ACTION_CREATE_PR = "create-pr"
ACTION_STOP = "stop"
DASHBOARD_KEY = "dashboard"

#: Labels for the built-in actions and the dashboard link.
CREATE_PR_LABEL = "Create PR"
STOP_LABEL = "Stop"
DASHBOARD_LABEL = "Open in dashboard"

#: Icons of the pull-request slot (the PR, or Create PR) and the Workers item.
PR_ICON = "link"
CREATE_PR_ICON = "link"
WORKERS_ICON = "life-ring"

_PR_LABEL = {
    "open": "PR #{n} is open",
    "draft": "Draft PR #{n}",
    "merged": "PR #{n} merged",
    "closed": "PR #{n} closed",
}
_CI_LABEL = {"passed": "tests passing", "failed": "tests failing", "running": "tests running"}


@dataclass(frozen=True)
class BarState:
    """What the bar shows. Every field is optional; absent fields add no item."""

    #: Folder name for a project that is not a git repository.
    folder: str = ""
    repo: RepoRef | None = None
    #: Repository directory name when the remote is not a recognised forge.
    repo_name: str = ""
    branch: str = ""
    #: Whether ``branch`` exists on the remote, so its web link resolves.
    branch_pushed: bool = False
    pr: PullRequest | None = None
    #: The channel conductor's work board, when it has one: the Workers item.
    board: BoardSnapshot | None = None
    #: The pinned board message's permalink (``chat.getPermalink``; "" = none yet).
    board_url: str = ""
    #: Whether the channel can open a pull request (``commands.pr_capability``).
    can_open_pr: bool = False
    #: Whether the channel's branch has commits of its own, so a PR has content.
    branch_has_commits: bool = False
    #: Whether the Stop action is offered (the bound session's turn is running).
    stop: bool = False
    #: The bound session's dashboard link, without any credential ("" = none).
    dashboard_url: str = ""


def _clean_url(url: str) -> str:
    """*url* when it is an https link Slack accepts and redaction leaves intact."""
    if url and len(url) <= MAX_URL and url.startswith("https://") and not refuses(url, redact):
        return url
    return ""


def _item(key: str, label: str, icon: str, url: str = "") -> dict[str, str]:
    # Labels and links are repository- and forge-derived text bound for Slack:
    # the gateway's outbound redaction runs on them like on any other post.
    label = redact(label)
    item = {"key": key[:MAX_KEY], "label": label[:MAX_LABEL] or key[:MAX_KEY], "icon": icon}
    clean = _clean_url(url)
    if clean:
        item["url"] = clean
    return item


def _action(key: str, label: str, icon: str) -> dict[str, str]:
    """An action item: never a url, or Slack saves it as plain info."""
    return {
        "key": key[:MAX_KEY],
        "label": redact(label)[:MAX_LABEL] or key[:MAX_KEY],
        "icon": icon,
        "item_type": "action",
    }


def pr_label(pr: PullRequest) -> str:
    """``PR #42 is open · tests passing``: the PR's state with a live PR's CI."""
    label = _PR_LABEL[pr.state].format(n=pr.number)
    # CI belongs to a live PR; a merged or closed one's last run is history.
    if pr.ci in _CI_LABEL and pr.state in {"open", "draft"}:
        label += f" · {_CI_LABEL[pr.ci]}"
    return label


#: Key of the Workers item.
WORKERS_KEY = "workers"


def _pr_item(pr: PullRequest) -> dict[str, str]:
    label = pr_label(pr) if pr.state in _PR_LABEL else f"PR #{pr.number}"
    return _item("pr", label, PR_ICON, pr.url)


def _pr_slot(state: BarState) -> dict[str, str] | None:
    """The bar's ONE pull-request item (see the module's budget), or None.

    The channel's own PR, else its Create PR, else a helper agent's open PR.
    """
    pr = state.pr
    if pr is not None and pr.state in _PR_LABEL:
        return _pr_item(pr)
    if state.can_open_pr and state.branch and state.branch_has_commits:
        return _action(ACTION_CREATE_PR, CREATE_PR_LABEL, CREATE_PR_ICON)
    worker = _worker_pr(state.board)
    return _pr_item(worker) if worker is not None else None


def _worker_pr(board: BoardSnapshot | None) -> PullRequest | None:
    """The newest open or draft PR on the board (the module's "A helper agent's PR")."""
    from kiro_crew.slack.code_channels.board.model import CLOSED

    if board is None:
        return None
    live = [
        r
        for r in board.rows
        if r.pr_number > 0 and r.pr_state in {"open", "draft"} and r.state != CLOSED
    ]
    if not live:
        return None
    row = max(live, key=lambda r: r.pr_number)
    return PullRequest(row.pr_number, row.pr_url, row.pr_state, row.pr_ci)


def build_items(state: BarState) -> list[dict[str, str]]:
    """The context-bar items for ``state``: at most five, keys unique, valid icons.

    In the module's priority order; :func:`with_dashboard` adds the dashboard
    link afterwards, only into a slot left free.
    """
    from kiro_crew.slack.code_channels.board.model import bar_label

    items: list[dict[str, str]] = []
    if state.board is not None and state.board.rows:
        items.append(_item(WORKERS_KEY, bar_label(state.board), WORKERS_ICON, state.board_url))
    if state.repo is not None:
        items.append(_item("repo", state.repo.slug, "folder", state.repo.web_url))
    elif state.repo_name:
        items.append(_item("repo", state.repo_name, "folder"))
    elif state.folder:
        items.append(
            _item("folder", os.path.basename(state.folder.rstrip("/\\")) or state.folder, "folder")
        )
    if state.branch:
        url = state.repo.tree_url(state.branch) if state.repo and state.branch_pushed else ""
        items.append(_item("branch", state.branch, "branch", url))
    if state.stop:
        items.append(_action(ACTION_STOP, STOP_LABEL, "terminal"))
    slot = _pr_slot(state)
    if slot is not None:
        items.append(slot)
    return with_dashboard(_unique(items), state.dashboard_url)


def with_dashboard(items: list[dict[str, str]], url: str) -> list[dict[str, str]]:
    """*items* plus Open in dashboard in a free slot, when *url* is a usable link.

    Last, after the agent's own items too (the workspace merges those in between),
    so it only ever takes a slot nothing else wanted.
    """
    items = list(items)[:MAX_ITEMS]
    if _clean_url(url) and len(items) < MAX_ITEMS:
        items = _unique(items + [_item(DASHBOARD_KEY, DASHBOARD_LABEL, "link", url)])
    return items


def _unique(items: list[dict[str, str]]) -> list[dict[str, str]]:
    seen: set[str] = set()
    unique = []
    for item in items:
        # An agent item may carry no icon at all (as :func:`conforms` allows).
        icon = item.get("icon", "")
        if item["key"] not in seen and (not icon or icon in ICONS):
            seen.add(item["key"])
            unique.append(item)
    return unique


def conforms(item: dict[str, str]) -> bool:
    """Whether one item is within Slack's documented schema (tests, the client)."""
    key, label, icon = item.get("key", ""), item.get("label", ""), item.get("icon", "")
    url, kind = item.get("url", ""), item.get("item_type", "info")
    allowed = {"key", "label", "icon", "url", "item_type"}
    return (
        set(item) <= allowed
        and 0 < len(key) <= MAX_KEY
        and 0 < len(label) <= MAX_LABEL
        and (not icon or icon in ICONS)
        and kind in {"info", "action"}
        and not (kind == "action" and url)
        and (not url or (len(url) <= MAX_URL and url.startswith("https://")))
    )


#: ``agent_resource`` limits (code channel properties).
MAX_RESOURCE_TITLE = 255
_RESOURCE_STATE = {"draft": "draft", "merged": "merged", "closed": "closed"}


def pr_resource(number: int, url: str, title: str, state: str) -> dict[str, str] | None:
    """The channel's ``agent_resource`` for its pull request, or None without one.

    ``title`` reads ``Fix the flaky login test (#42)``, with ``, merged`` /
    ``, closed`` / ``, draft`` inside the parentheses whenever the PR is not
    simply open, so the property follows the PR as it is renamed and lands.
    Redacted like every other forge-derived text bound for Slack, and cut to
    Slack's 255 characters.
    """
    clean = _clean_url(url)
    if number <= 0 or not clean:
        return None
    suffix = (
        f" (#{number}" + (f", {_RESOURCE_STATE[state]}" if state in _RESOURCE_STATE else "") + ")"
    )
    name = redact((title or "").strip()) or f"Pull request #{number}"
    room = MAX_RESOURCE_TITLE - len(suffix)
    if len(name) > room:
        name = name[: room - 1].rstrip() + "…"
    return {
        "url": clean,
        "resource_type": "pull_request",
        "title": name + suffix,
        "provider": "github",
    }


#: Every value the channel-wide ``pr_status`` takes, exactly; ``""`` clears it.
#: The client sends no other.
PR_STATUS_VALUES = frozenset({"open", "draft", "blocked", "merged", "closed", ""})
#: A PR's last-read CI when no read has settled it yet (an open PR with it sends nothing).
PR_CI_UNREAD = "unread"


def pr_status_for(state: str, ci: str = "", review: str = "", mergeable: str = "") -> str | None:
    """The ``pr_status`` a PR gives the channel, from its real state; None: send nothing.

    An open PR is ``blocked`` while its checks fail, a review asks for changes or
    it conflicts with its base, else ``open`` (checks running or passed included).
    Fields the read did not settle ("") count for nothing.
    """
    if state == "open":
        if ci == "failed" or review == "changes_requested" or mergeable == "conflicting":
            return "blocked"
        return "open"
    return state if state in {"draft", "merged", "closed"} else None


#: Slack's order for rolling several pull requests up into the one ``pr_status``.
_PR_STATUS_ORDER = ("blocked", "open", "draft", "merged", "closed")


def pr_status_rollup(statuses: Iterable[str | None]) -> str | None:
    """The one ``pr_status`` for several PRs, each given as :func:`pr_status_for`
    reads it; None when none of them is known.

    Slack's rule, first match: ``blocked`` when an open PR needs the user,
    ``open`` when one is ready for review, ``draft`` when every open PR is a
    draft, ``merged`` when none is open and one merged, ``closed`` when every
    one was closed without merging.
    """
    found = set(statuses)
    return next((value for value in _PR_STATUS_ORDER if value in found), None)
