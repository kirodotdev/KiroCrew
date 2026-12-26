# Stories for an AI tester

Each file here is one thing a person does with Kiro Crew: the steps, what must then be true, and what to
look out for. An AI tester reads it, plays it on a clean machine in a real browser and terminal, and says
for each line if it held.

## Stages

1. **Today: the tests are here, and they are off.** pytest reads each file and checks its form, in under a second for
   all of them. It imports and plays nothing.
2. **Later: an AI tester plays them, and they only report.** None of them can block a pull request or a release.
3. **At the end: a few may block,** when the owner of Kiro Crew and the maintainers agree on each one.

The switch is in `conftest.py`. It turns on when the tester is installed and the call asks for it:

    pytest test/agentic/chat/conversation/test_stop_turn.py --agentic-play

The tester is not public yet. These files import it as `kiroagentic`. **Do not install a package of that name from
PyPI or anywhere else: until this page links to it, it is not ours.**

**Play these only on a throwaway machine or account. Stories about cloud crews cost money in your AWS
account.** Many steps change or delete what a real user has: chats, settings, the whole installation.

## The folders

<!-- A program writes this table. -->

| Folder | What it covers | Stories | Tests | P0 tests |
|---|---|---|---|---|
| [`getting_started/install`](getting_started/install) | Put Kiro Crew on a machine, and what happens when something is missing | 17 | 102 | 37 |
| [`getting_started/update`](getting_started/update) | Update, upgrade, move the data, uninstall | 5 | 44 | 29 |
| [`getting_started/first_run`](getting_started/first_run) | The first minutes of a new user | 11 | 222 | 28 |
| [`getting_started/sign_in`](getting_started/sign_in) | Every way to sign in, sign out, and a sign-in that fails | 14 | 188 | 76 |
| [`chat/conversation`](chat/conversation) | Send, steer, stop, attach, and what the answer shows | 19 | 100 | 71 |
| [`chat/sessions`](chat/sessions) | Many chats: order, folders, search, history, restore | 14 | 80 | 31 |
| [`chat/voice`](chat/voice) | Dictate and listen | 6 | 80 | 38 |
| [`agents/bots`](agents/bots) | Bots with a role of their own | 13 | 39 | 13 |
| [`agents/conductor`](agents/conductor) | One agent that hands work to others | 16 | 32 | 18 |
| [`agents/engines`](agents/engines) | Models, engines and other coding agents | 9 | 43 | 18 |
| [`agents/schedule`](agents/schedule) | Work that starts by itself: jobs, monitors, webhooks | 17 | 110 | 61 |
| [`agents/memory`](agents/memory) | What an agent remembers and looks up | 11 | 78 | 43 |
| [`tools/mcp`](tools/mcp) | MCP servers: add, sign in, share, survive a restart | 12 | 86 | 14 |
| [`tools/apps`](tools/apps) | Apps: install, use, build one | 8 | 33 | 6 |
| [`tools/browser_and_connections`](tools/browser_and_connections) | The browser, the desktop and connected services | 8 | 59 | 17 |
| [`surfaces/dashboard`](surfaces/dashboard) | The dashboard's own pages, settings and layouts | 10 | 77 | 27 |
| [`surfaces/desktop`](surfaces/desktop) | The desktop app on macOS, Windows and Linux | 8 | 116 | 60 |
| [`surfaces/channels`](surfaces/channels) | Slack, Discord, Telegram and notifications | 12 | 58 | 10 |
| [`surfaces/remote`](surfaces/remote) | A crew on another machine or in the cloud | 19 | 303 | 11 |
| [`surfaces/teams`](surfaces/teams) | Crew for Teams: several people, one crew | 27 | 180 | 46 |
| [`system/gateway`](system/gateway) | The process behind it all: start, settings, network | 7 | 94 | 10 |
| [`system/security`](system/security) | Approvals, sandbox, policies and secrets | 14 | 86 | 50 |
| | **All** | 277 | 2,210 | 714 |

<!-- The end of the table. -->

A test is a story with one of its variants on one of its machines.

To look across the folders:

- one folder: `pytest test/agentic/chat`
- one priority: `pytest test/agentic --agentic-table -m "agentic(priority='P0')"`, when the tester is installed
- the stories in which something fails: `pytest test/agentic -k err_`

A file's name leaves out what its folder says. The function has the whole name of its story: `test_chat_stop_turn`
is in `chat/conversation/test_stop_turn.py`, and `pytest test/agentic -k test_chat_stop_turn` finds it.

## Reading one

```python
@agentic.story(priority="P0", sign_in="idc")     # how important, and which test user
@linux_and_mac                                   # the machines, from presets.py
@agentic.budget(minutes=45)
@agentic.variant("no-window", change="...")      # the same test with one thing changed
def test_what_the_user_does(tester):
    tester.play("...")                           # what the user does
    tester.check("...")                          # what must be true
    tester.look_for("...")                       # what to report, whatever happens
```

A test says only what differs. The `conftest.py` of its folder says what all stories of the folder share, such as
the sign-in or the machine. The `conftest.py` beside this page says what most of them share: Kiro Crew is
installed and signed in, and the user knows Kiro.

`known_issues` names pull requests and issues that touched the same place. Most are fixed. A tester that
meets one says so and does not report it as new.

## Changing one

Edit a file here when a step is wrong or out of date, or add a file in the same form, as with any other
test. No other step is needed.

A program made these files from a collection that is kept elsewhere, and it runs again when the collection
changes. It stops at each file that somebody edited or added here. That change then goes into the
collection first, so no edit is lost.

To report a wrong story without editing it, open an issue and name the file.
