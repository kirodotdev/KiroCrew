# A Bot's running background tasks sit in its Sessions list, and its chat draws no Background tasks bar

Summary: A Bot's chat draws no Background tasks bar above its composer; the Bot's running background tasks are rows of the Sessions list in its profile and side panel, each with Stop (supersedes the 2026-12-21 entry that put the bar in a Bot's chat).
Decided by: Zezhen Xu (maintainer, @CrysisDeu)
Date: 2027-01-01
Supersedes: 2026-12-21-a-bots-chat-draws-the-background-tasks-bar.md

## Decision

A Bot's running background tasks are listed in the Sessions list of its profile, which the side panel's Sessions tab shares, and the Bot's chat no longer draws the Background tasks bar.

The agent that built it chose these details. Zezhen saw them only in the pictures, or not at all, and did not rule on them one by one:

- There is no Stop all on a Bot's page; each running task has its own Stop.
- A task that ended leaves the list. The side panel's Background tasks view keeps its output and exit code.
- The Sessions tab counts the sessions that wait on the person; with none waiting, it counts the sessions and tasks that run.
- The line under the Bot's name counts the running tasks only while the Bot itself is idle.
- A task the agent gave no name reads "Shell command", with the command under it.
- A Stop that failed is said above the list, or above the chat once the list is closed.

## Why

From a direct message on 2027-01-01. The quotes are exact; the English is the agent's translation:

- Zezhen found that the bar above the message box spoils the look of the Bot page, and asked:
  "不能直接集合进profile的session里面吗？" ("Can't they just be gathered into the sessions in the profile?")
- After pictures of the built design: "就这样" ("Like this.")

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/63781 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/63782 -- the change, with before and after pictures.
- TO FILL BEFORE MERGE: the link to Zezhen's statement on the pull request that adds this entry.
