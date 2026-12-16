# An app page open during an automatic update shows an "updated" warning above the running app

Decided by: Bolin Chen (bolichen97), maintainer and tech lead
Date: 2026-12-09

## Decision
When an automatic update replaces the files of an app whose page is open, the page shows a dismissible warning notice above the running app, with text that says some actions may fail until a reload and that a reload refreshes the whole dashboard (so unsaved work on the page should be saved first), and a Reload page button; it never reloads by itself and never replaces or closes the running app, a page kept running in the background shows the notice when it comes back on screen, and an update a person starts behaves as before.

## Why
The automatic update leaves the page alone because a reload or a page swap nobody asked for would end what the page is doing; the notice keeps that while telling the person the page is running the old version against the new backend.

## Evidence
- https://github.com/kirodotdev/KiroCrew/issues/50080 (bolichen97's comment on the issue that opens "Maintainer decision:", which carries this ruling)
