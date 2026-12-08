# A Knowledge Library sweep stops reading at the first extraction refusal

Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-07

## Decision

When the extraction pool refuses a read (Kiro CLI or Kiro signed out, the computer low on
memory, or the knowledge spec not confirmed), the background sweep reads no other single
file until the next sweep, and a watched folder's scan refused on a new or changed file reads
no other file until the next sweep; each logs one warning with the refusal's text. A refused
single file is read again on the next sweep. A refused watched-folder file still reads
`failed` with that text and Retry, and the files the scan did not reach are read on a later
sweep, so while a refusal lasts each folder gains at most one `failed` file per sweep. A
refused backfill re-read keeps its own handling.

## Why

A refusal says nothing about the file, so reading the next file only repeats it (one more
refused worker start and one more error each), and the folder file's `failed` row is the one
place the Knowledge page shows how to fix the harness.

## Evidence

- The maintainer decision on issue 48363:
  https://github.com/kirodotdev/KiroCrew/issues/48363#issuecomment-7471794767
