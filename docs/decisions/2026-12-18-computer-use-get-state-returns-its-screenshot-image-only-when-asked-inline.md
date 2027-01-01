# `computer_get_state` returns its screenshot as an image only when the call asks with `inline: true` and the RFC's conditions hold

Summary: Supersedes, in part, the 2026-11-23 browser-screenshot entry: `computer_get_state` with an opt-in `inline: true` also returns its in-memory capture as an image when every condition in section 5.3 of `rfc-computer-use-inline-screenshots` holds (an attested macOS session on a harness in `ACP_BACKENDS_TOOL_RESULT_IMAGES`, starting as KAS only, with image support, past the capture floors, governance permitting a read of the spooled file, the frame fitting the budgets unchanged), also for a call approved without a person; phase 1 documents a `filesystem.read` deny on the spool directory as stopping the image and the file-read tool, not as keeping pixels out, which only turning Computer Use off does; the browser op's rule is unchanged and no other tool returns an image.
Decided by: Bolin Chen (bolichen97), Kiro Crew maintainer, 2026-12-18
Date: 2026-12-18
Supersedes: 2026-11-23-a-browser-screenshot-returns-its-image-only-when-asked-inline.md (in part: "No other tool returns an image" no longer holds for `computer_get_state` under the conditions below; the browser `screenshot` op's rule is unchanged, and every other tool still returns no image)

## Decision

`computer_get_state` takes an opt-in `inline: true`. With it, the tool result carries the in-memory capture as one image after the unchanged text, only when every condition in section 5.3 of [`rfc-computer-use-inline-screenshots`](../request-for-change/rfc-computer-use-inline-screenshots.md) holds: an attested session on macOS whose live runtime runs a harness in `ACP_BACKENDS_TOOL_RESULT_IMAGES`, which starts as `{ACP_BACKEND_KAS}`, with image support, past the capture floors, with governance permitting a read of the spooled file for the gate's identity, and a frame that fits the budgets unchanged; otherwise the result is the `screenshot: true` text plus a warning line. A call an approver answers without a person gets the image under the same conditions. Phase 1 documents a governance `filesystem.read` deny on the spool directory as stopping the image and the file-read tool, not as the way to keep pixels out while Computer Use stays on, and names only turning Computer Use off (the keystone opt-in or `capabilities.computer_use`) as keeping pixels out. If phase 1's probe does not show a dashboard KAS session resolving conditions 3 to 6 from real session facts, the harness set ships empty. The browser `screenshot` op's rule is unchanged, and no other tool returns an image.

## Why

The maintainer's approving review of the RFC, quoted:

- "Decision: yes to 10.1, with item 3 answered no."
- Item 1: "The step 0 decision entry may supersede 'No other tool returns an image' for `computer_get_state` only, under the 5.3 conditions."
- Item 2: "`ACP_BACKENDS_TOOL_RESULT_IMAGES` starts as `{ACP_BACKEND_KAS}`, and images attach on macOS only. Each other harness or platform is its own pull request with its own probe, as 10.2 says."
- Item 3: "Do not document a governance `filesystem.read` deny on the spool directory as the way to keep pixels out while Computer Use stays on, because a shell read still reaches the file (section 8). Phase 1 documents that rule as stopping the image and the file-read tool, and names only turning Computer Use off (the keystone opt-in or `capabilities.computer_use`) as keeping pixels out."
- Item 4: "A call an approver answers without a person gets the image under the same conditions. The reason: that same approved call already sends the window's text tree to the provider, so the image adds pixels to an observation the approver already allowed."
- "The yes holds only if the phase 1 probe passes. If the dashboard KAS session does not resolve conditions 3 to 6 from real session facts, the set ships empty (section 6)."

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/24210#pullrequestreview-6416691213 -- the decision, as a maintainer listed in `MAINTAINERS.md`, approving the RFC at `f53a76b42f`.
- https://github.com/kirodotdev/KiroCrew/pull/24210 -- the RFC, merged as `7fda60e4a8`.
- https://github.com/kirodotdev/KiroCrew/issues/24212 -- the request.
