# A run that diff-based test selection narrows is coverage-free, and a push to main keeps its scope

Summary: When `TEST_SELECTION` is `enforce`, a pull request run whose Linux backend shards run only the selected files measures no backend coverage and Coverage Gate asserts none for it, with every floor unchanged for other runs; selection does not apply with the `ci-full-run` or `main-red-fix` label or to a diff adding a module under `src/`; a push to `main` keeps its scope and is not forced to the full Linux backend suite.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-04

## Decision

When the repository variable `TEST_SELECTION` is `enforce` and a pull request's Linux backend shards run only the files its verdict selects, that run measures no backend coverage and Coverage Gate asserts none for it, with every floor unchanged for the other runs; selection does not apply with the `ci-full-run` or `main-red-fix` label or to a diff that adds a module under `src/`; and a push to `main` keeps the scope it has without selection rather than being forced to the full Linux backend suite.

## Why

- A selected run is a subset, and a subset's coverage is not comparable to the floors or to a per-file baseline recorded on the full suite. The map links a changed function to the tests that ran it, so a test that covers another function of the same file can be skipped, and the file would read low on an ordinary pull request.
- Comparing only the selected run's files would need a new filter in the coverage scripts, and a baseline refresh printed from such a report would delete live baseline entries.
- An added module is the commonest way to bring a file below the per-file floor, and a full run measures it.
- A `main-red-fix` pull request has to show its check green on a full run, so it takes the full suite as `ci-full-run` does.
- The cost: a selected pull request merges with backend coverage unmeasured. A file below the per-file floor, a regression of a baselined file or a graduation it brings turns Coverage Gate red on the next push run to `main` that measures backend coverage, and on every later full-run pull request, until a fix lands. Turning the variable off stops new cases and repairs none.
- Forcing every push to `main` to the full Linux suite would add cost to the one run the backstop already gives, and is a separate change. A frontend-only push keeps the surface scope, so the next push that is not frontend-only is the one that measures.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/39687#issuecomment-7427151103 -- the maintainer's decision.
- https://github.com/kirodotdev/KiroCrew/issues/39687 -- the enforcement stage.
- docs/decisions/2026-11-23-diff-based-test-selection-never-narrows-a-push-to-main.md -- the backstop decision, which left the push-scope question to this stage.
- https://github.com/kirodotdev/KiroCrew/issues/39690 -- the staged rollout.
