# A document read again on any path keeps a chunk the user edited or archived while its new version was extracted

Summary: The folder rule covers every read that replaces a document's group (single local file, web page, agent text, re-upload, remote sync, artifact, an agent's own document): an item edited or archived during the read keeps the old group, and the document's next read replaces it.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-28

## Decision

The rule of the 2026-11-25 folder entry covers every read that replaces a document's indexed group (a watched or synced single local file, a web page sync, text an agent fetched for a source, a re-upload, a remote sync, an artifact re-ingest and an agent's re-add of its own document): when an item of the old group is edited or archived while the new version is extracted, the read keeps the old group whole and drops its own new chunks, and the document's next read replaces the kept edit; on an agent's own document that add is not reported as stored, and the agent's next add, identical text included, reads again.

## Why

- The issue reported that on these paths an edit made during the read was lost and an archived chunk came back as active text, and asked for a decision per path, including which act wins on an agent's own update.
- The user's edit is the later act, the reason the folder entry gives, so one rule holds on every path.
- An agent's add reads again on its next add, so the person's edit wins only over the add already being read.

## Evidence

- Maintainer decision: https://github.com/kirodotdev/KiroCrew/issues/42815#issuecomment-7239298398
- Issue: https://github.com/kirodotdev/KiroCrew/issues/42815
- Extends, without superseding: 2026-11-25-a-folder-file-read-again-keeps-a-chunk-edited-during-extraction.md
