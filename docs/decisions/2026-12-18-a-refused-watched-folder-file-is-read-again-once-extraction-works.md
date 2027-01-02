# A refused watched-folder file is read again once extraction works

Summary: While a harness refusal lasts, a refused watched-folder file still reads `failed` with the refusal's text and Retry, the scan still stops at the first refusal and each folder makes at most one refused read per sweep, a folder with no new or changed file included, with no ingestion job and no source status change for that read; once extraction works a later sweep reads the file again with no Retry, and a `failed` folder file whose content changes is read again once per change (supersedes, in part, the 2026-12-07 entry's Retry clause for a refused watched-folder file).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-18
Supersedes: 2026-12-07-a-knowledge-sweep-stops-reading-at-the-first-extraction-refusal.md (in part: "A refused watched-folder file still reads `failed` with that text and Retry")

## Decision

While a harness refusal lasts, a refused watched-folder file still reads `failed` with
the refusal's text, and Retry still works on it. The scan still stops at the first
refusal, and each folder still makes at most one refused read per sweep. A folder with
no new or changed file now spends that one read too: one refused read and one warning
per sweep for each folder that holds a refused file. That read adds no ingestion job
and leaves the source's status alone. Once extraction works, a later sweep reads the
file again with no Retry. Any `failed` folder file whose content changes is read again
once per change. The rest of the 2026-12-07 entry stands.

## Why

The `failed` row keeps the refusal's text, the one place the Knowledge page shows how
to fix the harness, for as long as the refusal lasts. The Retry clause left every
refused file `failed` after the refusal ended, even when edited, so search kept old
text or none for those files.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/55318#issuecomment-7846464226 -- the maintainer's decision, on the issue this change fixes.
- https://github.com/kirodotdev/KiroCrew/issues/55318 -- the report.
