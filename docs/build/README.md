# Build and release

Packaging, signing, and shipping Kiro Crew. For what gates a pull request before any
of this runs, see [../ci/](../ci/README.md).

| Document | Covers |
|---|---|
| [release.md](release.md) | Cutting a release: the workflows, the artifacts, where they publish, and how to verify. |
| [changelog.md](changelog.md) | Writing a `CHANGELOG.md` section: when it is written, the immutability rule, the heading shape, the format budget, and the review rounds (at least three) the prose passes. |
| [desktop-app.md](desktop-app.md) | The Electron desktop app build pipeline. |
| [signing-runbook.md](signing-runbook.md) | Code signing and notarization. |
| [gui-user-test.md](gui-user-test.md) | The advisory agentic GUI user-test lane: a Bedrock model driving a real browser on Xvfb by pixels; scenarios, cost, local reproduction, limits. |
