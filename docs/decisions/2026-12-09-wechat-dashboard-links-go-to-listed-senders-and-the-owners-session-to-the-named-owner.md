# WeChat dashboard links go to listed senders, and the owner's session only to the named owner

Summary: WeChat's `/dashboard` sends a login link, opened within five minutes for a one-hour session, only to a sender in `weixin.allowed_user_ids` (an `open`-policy guest is refused); the link opens the owner's own dashboard session only for `weixin.owner_user_id`, and any other listed sender's link opens a session under their own id.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-09

## Decision

WeChat's `/dashboard` replies with a dashboard login link, to be opened within five minutes for a one-hour session, only to a sender listed in `weixin.allowed_user_ids` (a sender admitted only by `dm_policy: "open"` gets a short refusal and no link); the link opens the owner's own dashboard session only for the id `weixin.owner_user_id` names, and every other listed sender's link opens a session under their own id, which the reply says.

## Why

- The request is for the owner to check sessions, schedules and settings from WeChat when away from the machine, and a link under the sender's own id cannot open those.
- Every channel that sends a dashboard link gives the owner's session only to the id the owner named in that channel's owner setting; being the only listed id is not that proof, because an operator may list one other person.
- The request asks for allow-list membership as the gate, the guest refusal and a fixed lifetime; these are kept as asked.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/50014 -- the request.
- https://github.com/kirodotdev/KiroCrew/issues/50014#issuecomment-7550077496 --
  the maintainer decision on the issue.
