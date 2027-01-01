# A widget's Open in new tab in a Remote Crew pane opens its artifact pop-out

Summary: In the desktop app, a widget's Open in new tab in a Remote Crew's pane opens the widget's artifact page in the framed pop-out window, not the bare widget; a local instance and the browser keep the bare widget, and a widget with no artifact of its own still shows the refusal notice.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-28

## Decision

In the desktop app, a chat widget's Open in new tab inside a Remote Crew's pane opens the artifact saved from that widget in the artifact pop-out window, the framed desktop window Pop out already opens for an artifact there, instead of the bare widget.

## Why

- The desktop shell opens a window only for a page from its own gateway, and the pane's widget window comes from the crew's port; the artifact pop-out already reaches the crew's page through the framed window, so no change to the shell is needed.
- The artifact page is the one the widget's own title already links to, so nothing new is shown.
- Only the artifact saved from the widget that was clicked is opened. A widget with no artifact of its own (an Incognito or Temporary chat, a widget that names an artifact the agent chose, a welcome brief's widget) keeps the bare-widget window the desktop app refuses, with its refusal notice.
- A local instance and the browser keep opening the bare widget.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/35598#issuecomment-7246197066 -- the maintainer's decision comment.
- https://github.com/kirodotdev/KiroCrew/issues/35598 -- the report this decision answers.
- [2026-11-22-a-remote-crew-pane-pops-out-into-a-framed-desktop-window.md](2026-11-22-a-remote-crew-pane-pops-out-into-a-framed-desktop-window.md) -- the framed pop-out window this reuses.
