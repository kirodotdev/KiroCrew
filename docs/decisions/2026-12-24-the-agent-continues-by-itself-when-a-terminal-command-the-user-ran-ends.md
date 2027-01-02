# The agent continues by itself when a terminal command the user ran from a chat ends

Summary: In every chat except a Bot's own, when a command the user ran from the chat ends (the run-it-yourself card, a code block's Run button, or `!`), the agent continues by itself with one new turn that carries the output, in the chat's own approval mode; no turn after Stop, at a usage limit, in a closed chat, after a restart, or when its terminal tab was closed first.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-24

## Decision

In every chat except a Bot's own, when a command the user ran from the chat ends (the run-it-yourself card, a code block's Run button, or `!`), the agent continues by itself, with one new turn that carries the output.

What the yes covers, in the question's terms:

- One turn per run, started once the chat is idle. Runs that end close together share one turn. If the user writes first, their message carries the output and no extra turn starts.
- No turn after Stop, at a usage limit, in a closed chat, after a gateway restart, or when the terminal tab is closed before the command ends.
- The turn uses the chat's own approval mode. In a chat on Trust or YOLO, the agent can therefore act on the output without asking. The output is still marked as untrusted data and approves nothing itself.
- A Bot's own chat already starts a turn for the output, and that delivery stays as it is.

## Why

- The maintainer's answer, 2026-12-24, in full: "yes". It quotes the whole question, which asked: "When a command the user ran from a chat ends (the run-it-yourself card, a code block's Run button, or `!`), should the agent continue by itself, with one new turn that carries the output?"
- The question named what this changes: #56842 said "No auto-reply: no new turn is started for the output". That was a limit of that pull request, not an entry here; `docs/request-for-change/rfc-bot-hears-user-card-answers.md` section 2.1 records it, and its amendment of 2026-12-24 changes it.

How it reads where the question is silent; this part describes the change that is to build it (tracked in #58068) and is not the maintainer's ruling:

- This entry lands before that change. Until it lands, a command's output waits for the chat's next turn.
- Only a command a person runs (a click on the card or code block, or `!`) starts the turn; the agent's own shell commands, nudges and scheduled turns never do.
- The turn carries output, so a command whose output does not reach the chat starts none: one that was copied or did not run, one in a tab the gateway cannot read, one whose end the terminal does not show, and output held back because it looks like a credential.
- "After Stop" is about a command that was already running when the person pressed Stop. One they start after it continues the chat as usual, and in a dashboard chat their next message lifts the hold for a command that is still running.
- "Without asking" is within the table of `2026-12-21-trust-asks-once-a-session-and-yolo-asks-only-for-the-held-class-in-every-session.md`: what that entry still asks for under Trust or YOLO is asked for in this turn too.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/58068#issuecomment-8015946504 -- the maintainer's "yes", quoting the question in full.
- https://github.com/kirodotdev/KiroCrew/issues/58068#issuecomment-8015165648 -- the question.
- https://github.com/kirodotdev/KiroCrew/issues/58068 -- the issue, which links the change that builds it.
- `docs/request-for-change/rfc-bot-hears-user-card-answers.md`, "Amendment 2026-12-24" -- the design.
- https://github.com/kirodotdev/KiroCrew/pull/56842 -- the pull request whose "No auto-reply" this changes.
