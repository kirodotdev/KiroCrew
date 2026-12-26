# Stories for an AI tester

Each file here is one thing a person does with Kiro Crew: the steps, what must then be true, and what to
look out for. An AI tester reads it, plays it on a clean machine in a real browser and terminal, and says
for each line if it held.

## Stages

1. **Today: the stories are here, and they are off.** pytest reads each file and checks its form, in under a second
   for all of them. It imports and plays nothing.
2. **Later: an AI tester plays them, and they only report.** None of them can block a pull request or a release.
3. **At the end: a few may block,** when the owner of Kiro Crew and the maintainers agree on each one.

The switch is in `conftest.py`. It turns on when the tester is installed and the call asks for it:

    pytest test/agentic/getting_started/install/test_cli_sh_local.py --agentic-play

The tester is not public yet. These files import it as `kiroagentic`. **Do not install a package of that name from
PyPI or anywhere else: until this page links to it, it is not ours.**

**Play these only on a throwaway machine or account.** Many steps change or delete what a real user has: chats,
settings, the whole installation.

## The folders

| Folder | What it covers |
|---|---|
| [`getting_started/install`](getting_started/install) | Put Kiro Crew on a machine, and get the first reply |
| [`getting_started/first_run`](getting_started/first_run) | The first start, my own MCP server, the first scheduled job |
| [`getting_started/sign_in`](getting_started/sign_in) | Sign in to Kiro |
| [`getting_started/update`](getting_started/update) | Update from the last stable release, uninstall |

A file's name leaves out what its folder says. The function has the whole name of its story, so
`pytest test/agentic -k test_login_social` finds `getting_started/sign_in/test_social.py`.

## Reading one

```python
@agentic.story(priority="P0", sign_in="google")  # how important, and which test user
@agentic.machines("macos-arm64")                 # where it is played
@agentic.variant("no-window", change="...")      # the same story with one thing changed
def test_what_the_user_does(tester):
    tester.play("...")                           # what the user does
    tester.check("...")                          # what must be true
    tester.look_for("...")                       # what to report, whatever happens
```

What a story leaves out comes from `agentic_defaults` in the `conftest.py` beside this page: the test user, the
machines, the minutes that one run may take, how the machine is before the first step (`preconditions`), and what a
person does for the tester (`operator_steps`). A story with `variants_only` is played only as one of its variants.

| `machine` in `preconditions` | What it means |
|---|---|
| `clean` | Kiro Crew is not on the machine |
| `crew-installed` | Kiro Crew is installed. Nobody has opened the dashboard or signed in |
| `crew-signed-in` | Kiro Crew is installed and signed in to Kiro. The first-run screens are still to come |

`known_issues` names pull requests and issues that touched the same place. Most are fixed. A tester that
meets one says so and does not report it as new.

## Changing one

Edit a file here when a step is wrong or out of date, or add a file in the same form, as with any other
test. You need to do nothing else.

No step prints a key or a password, or has one in a command. The only secret that a step can meet is the
dashboard's own sign-in link, which Kiro Crew prints for its user. The tester opens it and never reports it.

The stories come from a larger collection that is kept elsewhere. Where the two differ, the file here is right.

To report a wrong story without editing it, open an issue and name the file.
