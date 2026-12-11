"""Diagram-mode templates: worked examples of a whole board, with their conventions.

A template is a full example board written as ``canvas_apply`` steps, and the
"How to work this board" page that states its conventions. The conductor reads one
with ``canvas_summary(template=...)`` and draws its own board the same way, with its
own content, in one write. Every example is drawn by the same step engine as any
other write, and the tests hold each one to drawing on an empty diagram board with no
error and no shape over another.

* ``how-it-works`` explains a system: the map, one request through it, the decisions
  behind it, what is next and what is still open.
* ``flowchart`` maps a process step by step: where it starts, every decision and
  every way it can end.
"""

from __future__ import annotations

from typing import Any

_HOW_IT_WORKS_GUIDE = """## How to work this board
### The parts
- **The map**: one node per thing that runs or stores data, in frames by role (Clients, Edge, Services, Background, Data). A line joins only what calls, writes to or sends to what.
- **One request**: a numbered walk through the map, using the nodes' exact names.
- **Decisions**: one row per choice: what was chosen, why, and what it was chosen over.
- **Next**: a to-do list; tick what is done.
- **Open questions**: one lavender sticky each, under the pages, three or four at most. Once answered, the answer goes into Decisions and the sticky goes.
### For agents
- Keep every id; rename with a text step.
- After changing the map, send auto_layout again so it re-lays round the change.
- Frames go two levels deep at most."""

_HOW_IT_WORKS: list[dict[str, Any]] = [
    {"op": "add", "id": "title", "role": "title", "text": "How it works: Snapshot"},
    {
        "op": "add",
        "id": "subtitle",
        "role": "subtitle",
        "text": "A photo sharing app: people post photos and see their friends' feed",
    },
    {"op": "add", "id": "phone", "type": "client", "text": "Mobile app"},
    {"op": "add", "id": "web", "type": "client", "text": "Web app"},
    {"op": "frame", "id": "clients", "label": "Clients", "rows": [["phone"], ["web"]]},
    {"op": "add", "id": "cdn", "type": "external", "text": "CDN"},
    {"op": "add", "id": "gateway", "type": "api", "text": "API gateway"},
    {"op": "frame", "id": "edge", "label": "Edge", "rows": [["cdn"], ["gateway"]]},
    {"op": "add", "id": "auth", "type": "service", "text": "Auth"},
    {"op": "add", "id": "upload", "type": "service", "text": "Upload service"},
    {"op": "add", "id": "feed", "type": "service", "text": "Feed service"},
    {
        "op": "frame",
        "id": "services",
        "label": "Services",
        "rows": [["auth"], ["upload"], ["feed"]],
    },
    {"op": "add", "id": "events", "type": "queue", "text": "Photo events"},
    {"op": "add", "id": "thumbs", "type": "worker", "text": "Thumbnail worker"},
    {"op": "frame", "id": "background", "label": "Background", "rows": [["events", "thumbs"]]},
    {"op": "add", "id": "photos", "type": "storage", "text": "Photo storage"},
    {"op": "add", "id": "db", "type": "database", "text": "Postgres"},
    {"op": "add", "id": "cache", "type": "cache", "text": "Feed cache"},
    {"op": "frame", "id": "data", "label": "Data", "rows": [["photos"], ["db"], ["cache"]]},
    {"op": "connect", "from": "phone", "to": "cdn", "label": "images", "dash": True},
    {"op": "connect", "from": "phone", "to": "gateway"},
    {"op": "connect", "from": "web", "to": "gateway"},
    {"op": "connect", "from": "cdn", "to": "photos"},
    {"op": "connect", "from": "gateway", "to": "auth"},
    {"op": "connect", "from": "gateway", "to": "upload"},
    {"op": "connect", "from": "gateway", "to": "feed"},
    {"op": "connect", "from": "upload", "to": "photos"},
    {"op": "connect", "from": "upload", "to": "events", "label": "posted"},
    {"op": "connect", "from": "events", "to": "thumbs"},
    {"op": "connect", "from": "thumbs", "to": "photos"},
    {"op": "connect", "from": "auth", "to": "db"},
    {"op": "connect", "from": "feed", "to": "cache"},
    {"op": "connect", "from": "feed", "to": "db"},
    {
        "op": "add",
        "id": "request",
        "type": "page",
        "w": 360,
        "text": (
            "## One request\n"
            "1. Someone posts a photo in the **Mobile app**.\n"
            "2. The **API gateway** checks who they are with **Auth**.\n"
            "3. The **Upload service** saves the photo to **Photo storage**.\n"
            "4. It puts a 'posted' message on **Photo events**.\n"
            "5. The **Thumbnail worker** makes the small sizes in the background.\n"
            "6. Friends see it next time the **Feed service** reads the **Feed cache**."
        ),
    },
    {
        "op": "add",
        "id": "decisions",
        "type": "page",
        "w": 480,
        "text": (
            "## Decisions\n"
            "| Decision | Why | Instead of |\n"
            "|---|---|---|\n"
            "| Thumbnails in the background | Posting stays fast | Resizing during upload |\n"
            "| Images only through the CDN | Cheap and close to people | Serving from the API |\n"
            "| A feed cache | Feeds are read far more than written | Building each feed on read |\n"
            "| One Postgres | Small team, simple to run | A database per service |"
        ),
    },
    {
        "op": "add",
        "id": "next",
        "type": "page",
        "w": 280,
        "text": (
            "## Next\n"
            "- [x] Move images behind the CDN\n"
            "- [ ] Retry failed thumbnails\n"
            "- [ ] Expire old feed entries"
        ),
    },
    {"op": "add", "id": "guide", "type": "page", "w": 360, "text": _HOW_IT_WORKS_GUIDE},
    {
        "op": "add",
        "id": "q1",
        "kind": "sticky",
        "color": "lavender",
        "text": "Do we keep the original photo forever?",
    },
    {
        "op": "add",
        "id": "q2",
        "kind": "sticky",
        "color": "lavender",
        "text": "Who owns the feed cache when it goes stale?",
    },
    {"op": "auto_layout", "direction": "LR", "above": ["title", "subtitle"]},
    {"op": "arrange", "rows": [["q1", "q2"]], "align": "left", "place": "below request"},
]

_FLOWCHART_GUIDE = """## How to work this board
### The parts
- **Start and end** (green and rose): where the process starts, and every way it can finish.
- **Step** (grey): one thing someone does, named with a verb.
- **Decision** (peach): a yes or no question. Each line out of it is labelled with the answer.
- **Data** (mint): where a step keeps or reads something.
### For agents
- One step per row, top to bottom; a decision's other branch goes in the next column.
- Label a decision's lines "yes" and "no"; leave other lines unlabelled.
- Keep to one level of detail: a step that has its own flow gets its own board or section."""

_FLOWCHART: list[dict[str, Any]] = [
    {"op": "add", "id": "title", "role": "title", "text": "Flowchart: Expense claims"},
    {
        "op": "add",
        "id": "subtitle",
        "role": "subtitle",
        "text": "Anyone who paid for something for work, from the receipt to being paid back",
    },
    {"op": "add", "id": "start", "type": "start", "text": "Receipt in hand"},
    {"op": "add", "id": "upload", "type": "step", "text": "Upload the receipt"},
    {"op": "add", "id": "check", "type": "step", "text": "Check it against policy"},
    {"op": "add", "id": "big", "type": "decision", "text": "Over $500?"},
    {"op": "add", "id": "manager", "type": "step", "text": "Manager approval"},
    {"op": "add", "id": "approved", "type": "decision", "text": "Approved?"},
    {"op": "add", "id": "reject", "type": "step", "text": "Send the rejection email"},
    {"op": "add", "id": "declined", "type": "end", "text": "Declined"},
    {"op": "add", "id": "run", "type": "step", "text": "Add to payment run"},
    {"op": "add", "id": "ledger", "type": "database", "text": "Ledger"},
    {"op": "add", "id": "advice", "type": "step", "text": "Send the remittance advice"},
    {"op": "add", "id": "paid", "type": "end", "text": "Paid"},
    {"op": "connect", "from": "start", "to": "upload"},
    {"op": "connect", "from": "upload", "to": "check"},
    {"op": "connect", "from": "check", "to": "big"},
    {"op": "connect", "from": "big", "to": "manager", "label": "yes"},
    {"op": "connect", "from": "big", "to": "run", "label": "no"},
    {"op": "connect", "from": "manager", "to": "approved"},
    {"op": "connect", "from": "approved", "to": "run", "label": "yes"},
    {"op": "connect", "from": "approved", "to": "reject", "label": "no"},
    {"op": "connect", "from": "reject", "to": "declined"},
    {"op": "connect", "from": "run", "to": "ledger"},
    {"op": "connect", "from": "run", "to": "advice"},
    {"op": "connect", "from": "advice", "to": "paid"},
    {"op": "add", "id": "guide", "type": "page", "w": 360, "text": _FLOWCHART_GUIDE},
    {
        "op": "add",
        "id": "why",
        "kind": "sticky",
        "color": "sky",
        "text": "Why $500: above it, finance needs a manager's name on the claim.",
    },
    {
        "op": "arrange",
        "rows": [
            ["start"],
            ["upload"],
            ["check"],
            ["big", "manager"],
            [None, "approved", "reject"],
            ["run", "ledger", "declined"],
            ["advice"],
            ["paid"],
        ],
        "above": ["title", "subtitle"],
        "beside": ["guide"],
        "below": ["why"],
    },
]

_EVENT_GUIDE = """## How to work this board
### The parts
- **The countdown**: one to-do page per stretch, six weeks out to the night itself. The owner goes in brackets at the end of each line.
- **Vendors**: one sticky per vendor, its first line who and what, its second where it stands. Green is confirmed, orange in progress, red not started.
- **The plan**: the budget (its total row last), the run of show, and the guest list.
- **To decide**: one lavender sticky per open choice.
### For agents
- Rename the title and the subtitle first, and fit the countdown to the event's date.
- Tick to-dos as they happen; never delete one that is done.
- When a vendor moves on, change its sticky's text and colour together.
- Anything overdue in the countdown becomes a To decide sticky."""


def _todo(stretch: str, items: list[tuple[str, bool]]) -> str:
    return f"## {stretch}\n" + "\n".join(f"- [{'x' if done else ' '}] {t}" for t, done in items)


_EVENT: list[dict[str, Any]] = [
    {"op": "add", "id": "title", "role": "title", "text": "Launch party: Orbit 2.0"},
    {
        "op": "add",
        "id": "subtitle",
        "role": "subtitle",
        "text": "120 guests · The Foundry, Pier 9 · Friday 6 March, 7pm · Maya",
    },
    *[
        {"op": "add", "id": pid, "type": "page", "w": 272, "text": _todo(stretch, items)}
        for pid, stretch, items in (
            (
                "w6",
                "6 weeks out",
                [("Book the venue (Maya)", True), ("Set the budget (Sam)", True)],
            ),
            (
                "w4",
                "4 weeks out",
                [
                    ("Send invites (Ana)", True),
                    ("Book catering (Sam)", False),
                    ("Book a band (Leo)", False),
                ],
            ),
            (
                "w2",
                "2 weeks out",
                [("Final guest count (Ana)", False), ("Order the banners (Leo)", False)],
            ),
            (
                "wk",
                "Week of",
                [("Confirm every vendor (Maya)", False), ("Print the run of show (Sam)", False)],
            ),
            (
                "night",
                "On the night",
                [("Doors at 7 (Maya)", False), ("Demo at 8 (Leo)", False)],
            ),
        )
    ],
    {
        "op": "frame",
        "id": "countdown",
        "label": "The countdown",
        "rows": [["w6", "w4", "w2", "wk", "night"]],
    },
    {
        "op": "add",
        "id": "venue",
        "kind": "sticky",
        "color": "green",
        "text": "Venue · The Foundry\nSigned, deposit paid",
    },
    {
        "op": "add",
        "id": "food",
        "kind": "sticky",
        "color": "orange",
        "text": "Catering · Bluebird\nMenu agreed, final count due",
    },
    {
        "op": "add",
        "id": "band",
        "kind": "sticky",
        "color": "red",
        "text": "Band · Night Owls\nNot booked yet",
    },
    {
        "op": "frame",
        "id": "vendors",
        "label": "Vendors",
        "subtitle": "green confirmed · orange in progress · red not started",
        "rows": [["venue", "food", "band"]],
    },
    {
        "op": "add",
        "id": "ask",
        "kind": "sticky",
        "color": "lavender",
        "text": "Open bar, or two drinks a head?",
    },
    {"op": "frame", "id": "decide", "label": "To decide", "rows": [["ask"]]},
    {
        "op": "add",
        "id": "budget",
        "type": "page",
        "w": 320,
        "text": (
            "## Budget\n| Item | Planned | Spent |\n|---|---|---|\n"
            "| Venue | $4,000 | $1,000 |\n| Catering | $6,000 | $0 |\n"
            "| Band | $1,500 | $0 |\n| **Total** | **$11,500** | **$1,000** |"
        ),
    },
    {
        "op": "add",
        "id": "show",
        "type": "page",
        "w": 320,
        "text": (
            "## Run of show\n| Time | What | Who |\n|---|---|---|\n"
            "| 7:00 | Doors open | Maya |\n| 7:45 | Welcome | Sam |\n"
            "| 8:00 | Demo | Leo |\n| 9:00 | Band | Night Owls |"
        ),
    },
    {
        "op": "add",
        "id": "guests",
        "type": "page",
        "w": 320,
        "text": (
            "## Guests\n| Group | Invited | Yes |\n|---|---|---|\n"
            "| Customers | 60 | 34 |\n| Press | 20 | 9 |\n| Team | 40 | 38 |"
        ),
    },
    {"op": "frame", "id": "plan", "label": "The plan", "rows": [["budget", "show", "guests"]]},
    {"op": "add", "id": "guide", "type": "page", "w": 320, "text": _EVENT_GUIDE},
    {
        "op": "arrange",
        "rows": [["countdown"], ["vendors", "decide"], ["plan"]],
        "above": ["title", "subtitle"],
        "beside": ["guide"],
    },
]

#: Each template: its name, when to use it, and its example board as steps.
TEMPLATES: dict[str, dict[str, Any]] = {
    "how-it-works": {
        "name": "How it works",
        "use_for": "explaining a system: its parts, one request through it, why it is built so",
        "steps": _HOW_IT_WORKS,
    },
    "flowchart": {
        "name": "Flowchart",
        "use_for": "a process step by step: a runbook, an approval, onboarding",
        "steps": _FLOWCHART,
    },
    "event-plan": {
        "name": "Event plan",
        "use_for": "planning an event from weeks out to the night: a launch, an offsite, a party",
        "steps": _EVENT,
    },
}


def listing() -> str:
    """One line per template, for the brief and the board summary."""
    return "\n".join(f"- {tid}: {t['name']}, for {t['use_for']}" for tid, t in TEMPLATES.items())


def detail(template_id: str) -> dict[str, Any] | None:
    """A template in full, as ``canvas_summary`` returns it, or None for an unknown id."""
    t = TEMPLATES.get(template_id)
    if t is None:
        return None
    return {
        "id": template_id,
        "name": t["name"],
        "use_for": t["use_for"],
        "how_to_use": (
            "This is a whole example board. Draw yours the same way in one canvas_apply "
            "call: the same parts, frames, pages and layout steps, with your own content "
            "and ids. Keep the 'How to work this board' page, its parts written for "
            "your board."
        ),
        "steps": t["steps"],
    }
