# A workflow step's row on the Runs list opens its transcript read-only

Summary: On the Workflows Runs list a script step's row opens its transcript read-only beneath it (reasoning when streamed, each tool call with its status, the reply), kept only in memory for the newest 100 steps, 50,000 characters each, opened only from the dashboard; step sessions stay out of the sidebar's session list.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-29

## Decision

On the Workflows Runs list, clicking the row of a step a workflow script started opens a read-only view of that step's transcript beneath the row: its reasoning when the agent streams it, each tool call with its status (never the tool's output), and its reply, refreshed while the step runs. Kiro Crew keeps the transcript only in its running memory, for the newest 100 steps across all runs and up to the last 50,000 characters of each; only the dashboard can open it, never an agent or an app; it is gone after a restart, and a step a rerun replays or a task plan runs has none. Step sessions stay out of the sidebar's session list.

## Why

- A person watching a run needs to see why a step made a call, not only which tool it is in; nothing kept a step's conversation before.
- Memory only, behind the dashboard's own access and the run's scope check, adds no file to the data folder and no retention rule; the step's text is redacted as it streams, before any bound cuts it.
- The run's event stream does not grow, and the row keeps what the 2026-11-25 decision shows; it only gains the chevron that opens the view.

## Evidence

- Maintainer decision: https://github.com/kirodotdev/KiroCrew/issues/42127#issuecomment-7252737295
- Issue: https://github.com/kirodotdev/KiroCrew/issues/42127
