# A pod on an attached host gets the pods' key only after the owner acknowledges it for that host

Summary: While pods sign in with the saved Kiro API key, a pod on an attached host gets it during `up`, sealed to the host for one wait, kept only in the host pods folder, and only after the machine owner acknowledged for that host the sentence that says so; every detach and every mode change away from the key removes it.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-22

## Decision
When pods sign in with the Kiro API key the owner saved for them, and the owner
acknowledged, for that attached host, the attach sentence that says a pod there receives
the pods' key (`attach_key_notice`), the key is delivered during the pod's `up`: sealed to
a key pair the host makes for that one wait, single use, on standard input only. It lives
only inside the host pods folder (`~/kirocrew-host-pods`) with owner-only permissions.
Every detach removes it. A change of the pods' sign-in mode away from the key is never
refused: reachable hosts lose the key at once, and an unreachable one is marked and loses
it before anything else on its next contact. A host attached under another mode gets the
key only after the owner acknowledges that sentence again (`host.check` with
`acknowledged: true`). Only the machine owner's own answer, or an approval mode on the
owner's own turn, records the acknowledgment; a sub-agent's call on that turn counts as
the turn, because a sub-agent follows its chat's Trust as well as its YOLO (#56881). A
teammate's answer, a mode on a teammate's turn and a standing grant record none. A pod on
an attached host never signs in with the machine's own sign-in.

## Why
An attached machine is the owner's own, and the pods' key is a credential that then sits
on it. The owner reads, for each host, that a pod there receives the key before it does,
and the key never outlasts the attachment or the owner's choice of sign-in mode.

## Evidence
The maintainer's statement on the pull request that adds this entry:
https://github.com/kirodotdev/KiroCrew/pull/57516#issuecomment-7984311632. An AI agent posted it from the maintainer's account on the maintainer's instruction; the maintainer did not type it. Implementation: `apps/host_pods_key.py`,
`cloud/host_pod_job_key.py`, `cloud/host_pod_key.py`, `cloud/api_key_seal.py`
(`pod_pack`), `owner_actions/kinds_hosts.py`.
