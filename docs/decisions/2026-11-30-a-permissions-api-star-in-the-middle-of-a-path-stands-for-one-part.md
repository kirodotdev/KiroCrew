# A permissions.api `*` in the middle of a path stands for one part of it

Summary: A `*` that is one whole part in the middle of a `permissions.api` entry stands for exactly one part of the request path, so `/api/crons/*/enable` lets an app pause and resume its own jobs and refuses every other cron route; the trust prompt and the app page's approval box say in one plain sentence what such a `*` stands for.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-30

## Decision

A `permissions.api` entry may use `*` as one whole part in the middle of a path, where it stands for exactly one part of the request path, so `/api/crons/*/enable` lets an app pause and resume its own jobs and refuses `DELETE /api/crons/<id>`, `POST /api/crons/<id>/run` and every other cron route; the trust prompt and the app page's approval box say in one plain sentence what such a `*` stands for.

## Why

- An app that only toggles its own jobs had to declare `/api/crons/*`, which also grants delete, update, run, cancel, history and script source of those jobs.
- Of the two shapes the issue offered, this one needs no new manifest field and no cron-specific code, and it works for any route under an id.
- `=` entries and the trailing `/*` and `*` forms keep their meaning, and a host below App Kit seam level 23 refuses the call.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/44764#issuecomment-7269125696 -- the maintainer's decision.
- https://github.com/kirodotdev/KiroCrew/issues/44764 -- the issue.
