# An app page open during an automatic update shows an "updated" warning above the running app

Summary: When an automatic update replaces an open app page's files, a dismissible warning above the running app says it was updated, with a Reload page button; it never reloads or replaces the app by itself, a kept background page shows it when back on screen, and an update a person starts is unchanged.
Decided by: Bolin Chen (bolichen97), maintainer and tech lead
Date: 2026-12-09

## Decision
When an automatic update replaces the files of an app whose page is open, the page shows a dismissible warning notice above the running app, with the existing "This app was updated. Reload the page to open the new version." text and a Reload page button; it never reloads by itself and never replaces or closes the running app, a page kept running in the background shows the notice when it comes back on screen, and an update a person starts behaves as today.

## Why
The automatic update leaves the page alone because a reload or a page swap nobody asked for would end what the page is doing; the notice keeps that while telling the person the page is running the old version against the new backend.

## Evidence
- https://github.com/kirodotdev/KiroCrew/issues/50080#issuecomment-7555208382 (bolichen97's "Maintainer decision:" comment)
