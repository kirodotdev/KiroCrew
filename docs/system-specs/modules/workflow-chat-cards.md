# Workflow Chat Cards

## Behavior

Workflow launches and completions render as durable inline cards in chat. `transcriptRenderers.tsx::createTranscriptRenderers` is the single owner of card selection (rules `workflow_run_tool` and `workflow_completion`) for both the primary chat surface and SDK transcript hosts; ChatPage only calls it (from `pages/chat/page/transcriptRendering.tsx`). `TurnBlock.tsx` keeps those items outside collapsed tool and reasoning groups so a launch or completion remains available in either collapse mode.

### Launch card

`website/src/pages/chat/WorkflowRunCard.tsx` renders a launch card only for a `tool` message whose persisted `meta.output` yields a run ID through `extractWorkflowRunId`; `isWorkflowRunTool` enforces the role check. The detector matches the `Started workflow run ...` contract returned by `src/kiro_crew/mcp_tools/workflows.py::workflow_run` for source and intent launches. Exact saved-definition launches currently return `Started saved workflow ... as ...`, so they fall through to the generic tool row rather than rendering this card.

The card reads the live entry from `chat.workflowRuns`. `website/src/hooks/useWebSocket.ts` folds workflow event frames into that slice, and `website/src/hooks/websocket/workflowRuns.ts` reconciles it with the workflow-runs API: on every socket open, on a slow 15-second heal tick while a row shows running, and — because a hidden tab skips that tick — immediately on `visibilitychange` when the tab becomes visible again; `WorkflowRunCard` also uses `useRunSnapshot` when its live entry is not running. This makes the card useful both while a run is active and after an event frame was missed or the live entry has gone away.

The card sanitizes display text, switches to its own slot before opening the Workflows panel when rendered from a background pane, and dispatches `openActivityToTab('workflows')`. A finished run exposes the save-workflow flow; `WorkflowRunCard` requires a snapshot source before the library-promotion action is enabled.

That link does not go through the side panel's `+` menu or its empty-state launcher, which offer the Workflows row only once the chat has a run: one that `GET /api/workflows/runs` lists for the slot, or a live row in `chat.workflowRuns` (`hasWorkflowRuns` in `SidePanel.tsx`, applied by `newMenuSections`). The gate fails open while that list is unread or unreadable, and a Workflows tab already on the strip stays. A chat with a Kiro Workflows run, live or finished (in the shared state or the chat's own listing, `useKasChatHasRuns`), also gets the Workflows tab on its strip without the menu, behind the tab in front (`addPanelView` in `hooks/usePanelTabs.ts`), when the chat is shown or its first Kiro Workflows run appears; this does not fail open, and a tab the person closes stays closed until the chat is shown again. A Kiro Crew run (that list or a live row) only makes the menu offer the row and adds no tab, whether `agent.kas_workflows` is on or off.

### Completion card

`src/kiro_crew/dashboard/workflow_inject.py::_summarize` creates the completion header, and `inject_workflow_result` appends it as an `assistant` message to the originating slot, broadcasts it to the live chat, and persists the same message for replay. The broadcast includes a workflow-result kind, while the durable message is an assistant row; the renderer therefore detects the persisted content rather than relying on an event kind.

`website/src/lib/workflowCompletion.ts::parseWorkflowCompletion` parses the backend header and separates the display body. It removes the trailing agent-facing workflow-tool hint only from the rendered body; it does not mutate the message. The card sanitizes the workflow title, renders the body with `MarkdownRenderer`, starts with the completion body collapsed, and opens the Workflows panel through `openActivityToTab('workflows')`.

### Rendering invariants

**Parse-gated completion detection prevents data loss.** `isWorkflowCompletionMessage` accepts only an assistant message that `parseWorkflowCompletion` successfully parses. `transcriptRenderers.tsx`'s `workflow_completion` rule uses that predicate before selecting `WorkflowCompletionCard`; an unparseable header therefore falls through to ordinary markdown instead of selecting a card that returns no content. `WorkflowCompletionCard.test.tsx` pins this fallback.

**Launch detection has the same fallback.** `WorkflowRunCard.tsx::extractWorkflowRunId` returns no ID when persisted tool output does not match the launch contract. `transcriptRenderers.tsx` then renders the generic `ToolCallLine`: the `workflow_run_tool` rule does not match, and its renderer draws the tool line for a null ID too. This preserves the normal tool row while output is absent, malformed, or from another tool.

**Cards remain visible independently of turn folding.** `TurnBlock.tsx::isWorkflowRunItem` removes launch cards from the collapsed tool set, and `isWorkflowCompletionItem` includes completion cards in `isVisibleInline`. Without those classifications, the only chat anchor for a workflow lifecycle event can be hidden behind a turn disclosure.

## Tests

- `website/src/test/WorkflowRunCard.test.tsx` covers launch detection, live-state and intent fallback rendering, panel opening, slot retargeting, and saving a finished workflow.
- `website/src/test/sidePanelAddMenu.test.tsx` covers the `+` menu's Workflows gate: a run listed for another slot leaves the row out; one listed or live for this slot brings it back.
- `website/src/test/WorkflowCompletionCard.test.tsx` covers parsing, parse-gated fallback, rendering disclosure, panel opening, and completion-body containment.
- `website/src/test/transcriptRenderersRenderCov80.test.tsx` verifies that the shared transcript registry selects both cards and wraps their rows.
- `website/src/test/useWebSocket.workflowRunSync.test.ts` covers the reconcile against the workflow-runs API: first connect, reconnect, the heal tick and a failed read.
- `test/test_workflows_inject.py::test_summary_header_format_is_pinned_for_frontend` pins the header emitted by `_summarize` for the completion parser.
