# Redaction masks a labelled assignment after a word, a comma, a quote or a bracket

Summary: The redactor masks a labelled `KEY=value` after a word, `,`, `'`, `"`, `[` or `{`; the earlier owner ruling not to widen the assignment reader for quoted strings is superseded for quoted and bracketed assignments.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-11-23

## Decision

The redactor masks a labelled `KEY=value` after a word, `,`, `'`, `"`, `[` or `{`, and the earlier owner ruling not to widen the assignment reader for quoted strings is superseded for quoted and bracketed assignments.

## Why

- The maintainer's ruling of 2026-11-23 on #40137: "accepted, quotes and brackets included".
- The earlier ruling was recorded only in the reader's module docstring and in a test that pinned a quoted assignment as a known false negative, not in this directory.
- The issue asks for these forms: a credential written that way can reach the security event log as written.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/40137#issuecomment-7115411343 -- the maintainer's 2026-11-23 decision.
- https://github.com/kirodotdev/KiroCrew/pull/40137 -- the change it accepted.
- https://github.com/kirodotdev/KiroCrew/issues/39957 -- the issue recording the request.
