# A json_schema turn's own result call needs no owner approval

Summary: On a `json_schema` turn of `POST /v1/responses`, the turn's own `submit_result` call runs without asking the owner, an app's grant turn included; no other tool or session gains anything, and a call only a person may approve still asks.
Decided by: Ray Xu (maintainer, @buluoray)
Date: 2026-12-18

## Decision

On a `POST /v1/responses` turn whose request sets `text.format` to `json_schema`, the
gateway gives that turn's session one tool, `submit_result` on `kirocrew-core`, and that
tool's call runs without asking the owner, an app's grant turn included. It is one exception
to item (2) of the Crew API RFC amendment of 2026-12-03 ("every tool call in it waits for
the owner's answer"), next to the Installed Apps one for `turns.unattended`.

The exception holds only for that tool on that turn:

- the call's identity, as the host read it from the frame, is `@kirocrew-core/submit_result`;
- the session runs a turn that asked for a result;
- the backend marks which calls are a sub-agent's, and this call is not one;
- the turn's governance gate fails closed, so a check it could not run refuses the call;
- a critical audit row is written first, and a call it cannot record goes to the owner.

A call only a person may approve (an operator confirm pattern, an ask rule) still asks. No
other tool and no other session gains anything. It does not read the approval-mode ceiling.

## Why

- The tool runs nothing but the gateway's check of its arguments against the request's
  schema, and keeps them as that turn's answer: it has no effect outside the turn.
- Apps use `json_schema` from their own grant turns. Asking the owner about the call that
  hands the answer back would leave every such turn waiting for a person, so an app could
  never get a checked result unattended.
- Each other tool call of an app's turn still waits for the owner as before.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/55548#issuecomment-7857389584 -- the
  maintainer decision.
- https://github.com/kirodotdev/KiroCrew/issues/55546 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/55548 -- the change that implements it.
- https://github.com/kirodotdev/KiroCrew/issues/55547 -- follow-ups, item 5 (the
  approval-mode ceiling).
