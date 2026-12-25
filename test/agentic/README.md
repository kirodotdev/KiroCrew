# Stories for an AI tester

Each file here is one thing a person does with Kiro Crew: the steps, what must then be true, and what to
look out for. An AI tester reads it, plays it on a clean machine in a real browser and terminal, and says
for each line if it held.

The ordinary test suite does not run them:

- Without the `kiroagentic` package, pytest skips the files and says why. This is what you see today: the
  package is not public yet. Do not install a package of that name from PyPI or anywhere else: until this
  page links to it, it is not ours.
- With the package, a test is played only when somebody names a tester.

None of them can block a pull request or a release. They only report.

**Play these only on a throwaway machine or account. Stories about cloud crews cost money in your AWS
account.** Many steps change or delete what a real user has: chats, settings, the whole installation.

## Reading one

```python
@agentic.story(priority="P0", sign_in="idc")     # how important, and which test user
@linux                                           # the machine, from presets.py
@agentic.budget(minutes=45)
@agentic.variant("no-window", change="...")      # the same test with one thing changed
def test_chat_stop_turn(tester):
    tester.play("...")                           # what the user does
    tester.check("...")                          # what must be true
    tester.look_for("...")                       # what to report, whatever happens
```

`conftest.py` holds what most of them share: a machine where Kiro Crew is installed and signed in, and a
user who knows Kiro.

`known_issues` names pull requests and issues that touched the same place. Most are fixed. A tester that
meets one says so and does not report it as new.

## Changing one

Edit a file here when a step is wrong or out of date, or add a file in the same form, as with any other
test. No other step is needed.

A program made these files from a collection that is kept elsewhere, and it runs again when the collection
changes. It stops at each file that somebody edited or added here. That change then goes into the
collection first, so no edit is lost.

To report a wrong story without editing it, open an issue and name the file.
