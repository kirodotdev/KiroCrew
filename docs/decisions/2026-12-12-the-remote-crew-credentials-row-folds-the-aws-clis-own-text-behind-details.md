# The Remote Crew credentials row folds the AWS CLI's own text behind Details

Summary: On the Remote Crew checklist, the AWS CLI's own text under the sentence that names why the AWS credentials check failed goes behind a collapsed Details toggle.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-12

## Decision

On the Remote Crew checklist, the AWS CLI's own text under the sentence that names why the AWS credentials check failed goes behind a collapsed Details toggle.

## Why

- The maintainer's decision: "On the Remote Crew checklist, the AWS CLI's own text under the cause sentence will go behind a collapsed Details toggle, as this issue and #34694 asked."
- Issue #32095 expects the credentials row to state "the cause in plain words with its fix" and to put "the CLI's text behind a details toggle". #34694, folded into #32095, asked to "hide the raw error behind a details toggle, or leave it out" for a credential helper the CLI could not find.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/32095#issuecomment-7647252829 -- the maintainer's decision, posted from the maintainer's account by their agent on their order.
- https://github.com/kirodotdev/KiroCrew/issues/32095 -- the issue.
- https://github.com/kirodotdev/KiroCrew/issues/34694 -- the issue folded into it.
