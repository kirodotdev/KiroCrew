# A page's notice for a read it made by itself draws nothing while the connection banner shows

Summary: While the connection banner shows, a notice for a read the page made by itself draws nothing, its fixed sentence and its Retry included; a failed press, a failed save, an unsent message, and a failure that began before the outage or stays after it, still show. Supersedes the 2026-12-15 entry.
Decided by: buluoray (maintainer, @buluoray)
Date: 2026-12-24
Supersedes: 2026-12-15-a-pages-retry-beside-a-waiting-notice-hides-while-the-connection-banner-shows.md

## Decision

While the connection banner says the gateway cannot be reached, a notice for a
read the page made by itself draws nothing, its own fixed sentence and its Retry
included; a failed press, a failed save, an unsent message, and a failure that
began before the outage or stays after it, still show.

## Why

- During a gateway restart the page showed the banner plus several red notices
  with fixed sentences; the owner asked twice for one notice only.
- The banner already carries the one Retry for the outage.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/58158#issuecomment-8022121448 --
  the maintainer's decision.
- https://github.com/kirodotdev/KiroCrew/issues/34355 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/58158 -- the change that applies it.
