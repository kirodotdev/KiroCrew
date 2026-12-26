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

    pytest test/agentic/getting_started/sign_in/test_api_key.py --agentic-play

The tester is not public yet. These files import it as `kiroagentic`. **Do not install a package of that name from
PyPI or anywhere else: until this page links to it, it is not ours.**

**Play these only on a throwaway machine or account.** Many steps change or delete what a real user has: chats,
settings, the whole installation.

## The folders

<!-- A program writes this table. -->

| Folder | What it covers | Stories | Tests | P0 tests |
|---|---|---|---|---|
| [`getting_started/install`](getting_started/install) | Put Kiro Crew on a machine, and what happens when something is missing | 17 | 103 | 37 |
| [`getting_started/update`](getting_started/update) | Update, upgrade, move the data, uninstall | 5 | 44 | 29 |
| [`getting_started/first_run`](getting_started/first_run) | The first minutes of a new user | 11 | 223 | 28 |
| [`getting_started/sign_in`](getting_started/sign_in) | Every way to sign in, sign out, and a sign-in that fails | 14 | 188 | 76 |
| | **All** | 47 | 558 | 170 |

<!-- The end of the table. -->

A test is a story with one of its variants on one of its machines. The count takes each machine by itself, also
where a story needs two of them at once.

To look across the folders:

- one folder: `pytest test/agentic/getting_started/sign_in`
- one priority: `pytest test/agentic --agentic-table -m "agentic(priority='P0')"`, when the tester is installed
- the stories in which something fails: `pytest test/agentic -k err_`

A file's name leaves out what its folder says. The function has the whole name of its story: `test_login_api_key`
is in `getting_started/sign_in/test_api_key.py`, and `pytest test/agentic -k test_login_api_key` finds it.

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

What a story leaves out comes from `agentic_defaults` in the `conftest.py` beside this page. A folder can have a
`conftest.py` with defaults of its own.

| Word | What it says |
|---|---|
| `preconditions` | how the machine is before the first step |
| `operator_steps` | what a person does for the tester, such as approving a code on a phone |
| `variants_only` | the story is played only as one of its variants |
| `also` | facts for people, such as what kind of user this is |

A check can name a rule for messages, such as "(rubric M1)":

| Rule | A message |
|---|---|
| M1 | says what went wrong in the user's words |
| M2 | says what to do next |
| M3 | is about the real cause |
| M4 | shows no raw traceback or internal name in a normal state |
| M5 | points to something that exists |
| M6 | lets the user recover in place |
| M7 | never shows a healthy state as an error |
| M8 | leaks no secret |

`known_issues` names pull requests and issues that touched the same place. Most are fixed. A tester that
meets one says so and does not report it as new.

## Changing one

Edit a file here when a step is wrong or out of date, or add a file in the same form, as with any other
test. You need to do nothing else.

A program makes these files, and the table above, from a collection that is kept elsewhere. It stops at each
file that somebody edited or added here. Whoever runs it then takes that change into the collection first.

To report a wrong story without editing it, open an issue and name the file.
