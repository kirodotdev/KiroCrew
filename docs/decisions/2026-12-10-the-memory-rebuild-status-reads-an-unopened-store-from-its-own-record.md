# The memory rebuild status reads an unopened store from its own record

Summary: The Memory tab's rebuild status counts a store nothing has opened since the gateway started as rebuilt when its own record shows the current rebuild done with the current model and no memory left without a vector, else as waiting; its sentence no longer mentions a model change.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-10

## Decision

The Memory tab's rebuild status counts a memory store that nothing has opened
since the gateway started as rebuilt when the store's own record shows the
current rebuild done with the current model and no memory left without a
vector, and otherwise as still waiting; its sentence reads "The memory vector
rebuild is still in progress across all memory stores", with no mention of a
model change.

## Why

- After a gateway restart the status counted every store not yet opened as
  waiting, so a rebuild that had already finished read as never finishing until
  a chat opened each store.
- "Rebuild memory vectors" with the same model showed a sentence about a model
  change that had not happened.
- The status still never opens a store, and a store whose record does not show
  the current rebuild stays counted as waiting.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/46632#issuecomment-7604640527 --
  the maintainer's decision.
- https://github.com/kirodotdev/KiroCrew/issues/46632 -- the report.
- https://github.com/kirodotdev/KiroCrew/pull/48904 -- the apply that opens and
  rebuilds every store.
