# Reading state on each host

Moved verbatim from the babysit skill's "Read state from the host" section.

On GitHub, read the repo's aggregate commit status when present, otherwise the
full `statusCheckRollup` (`gh pr view <n> --json
state,mergeable,mergeStateStatus,reviewDecision,statusCheckRollup`), and read
review threads plus comments/reviews for the current head separately. The rollup
is a `CheckRun | StatusContext` union: classify `.conclusion` AND `.state`,
respecting the repo's named aggregate status. A same-named CheckRun is not that
commit status.

Other-host guidance is not live-verified here. On another host (GitLab, Bitbucket,
an enterprise forge) derive the same two answers, lifecycle plus aggregate merge
verdict and a separate review-thread axis, from that host's own verdict fields,
using its CLI or API help rather than field names remembered from elsewhere. Wait
states, hidden allowed-failure jobs and "no single merge verdict" hosts all fail
closed until you have confirmed the mapping on the actual host.
