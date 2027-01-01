# A pod signs in with this computer's Kiro Crew sign-in or with a Kiro API key, as the owner picks

Summary: Besides the saved Kiro API key, the machine owner can choose `host_login` for pods, so a pod borrows this computer's Kiro Crew sign-in (access tokens only, through the existing lend and its checks) without the Feature Preview; only the owner's own dashboard request turns it on the first time or withdraws it, an app or agent tool may switch between modes the owner already made usable, an LTS build never lends, and `host` stays today's behaviour.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-21

## Decision

Besides the saved Kiro API key (`api_key`), the machine owner can choose `host_login` for pods (`pods.sign_in`). A pod in that mode then borrows this computer's Kiro Crew sign-in from `kirocrew kas login`: an access token only, through the existing lend and all its checks, with no Feature Preview to find. Turning it on the first time is the machine owner's own dashboard request, which records `pods.host_login_allowed`. An app or agent tool may switch pods between modes the owner has already made usable, but may never turn the lend on the first time. Only the owner withdraws it. An LTS build never lends. The default mode `host` keeps today's behaviour.

## Why

- The maintainer's words on 2026-12-21: "sign in 既可以用 kirocrew kas login 也可以用 api key" (a pod can sign in with `kirocrew kas login` as well as with an API key).
- An owner who signed in with `kirocrew kas login` and picked "This computer's sign-in" got a pod that was not signed in, because the lend answered only while the `pod_host_sign_in` Feature Preview was on, and nothing said why.
- The owner's own choice is the consent the preview stood in for. The checks that keep sandboxed shells, other users and other processes from the lend stay as they are.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/57090#issuecomment-7947985236 -- the maintainer's decision, restated for the record on the pull request
  that adds this entry. An AI agent posted it from the maintainer's account on the
  maintainer's instruction; the maintainer did not type it. It decides that a pod borrows this computer's sign-in only when the owner explicitly turns that on, besides the saved key or no sign-in at all.
- https://github.com/kirodotdev/KiroCrew/issues/57061 -- the issue it answers.
