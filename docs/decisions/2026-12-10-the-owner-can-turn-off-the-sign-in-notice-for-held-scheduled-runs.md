# The owner can turn off the notice for a scheduled run held for the host's sign-in

Summary: `cron.sign_in_notice`, on by default; off, a scheduled run held because the host's own sign-in expired tells nobody (no bell note, conversation or channel message, or direct message) for every job on the gateway, while the run stays held, reads as an error with the sign-in remedy on the Schedules page and keeps its history rows.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-10

## Decision

`cron.sign_in_notice`, on by default, decides whether a scheduled run held because the
host's own sign-in has expired tells anyone; off, it tells nobody (no bell note, no
message in the job's conversation or channel, no direct message) for every job on the
gateway, silent jobs, Bot check-ins and jobs other people scheduled included, while
the run is still held, the job still reads as an error with the sign-in remedy on the
Schedules page and its history rows stay the same.

## Why

- The request was one switch that stops this notice, with held runs still shown on
  the Schedules page: the person knows the sign-in expires every day and the notice
  adds nothing for them.
- Default on keeps the design where each held job tells its own conversation for
  everyone who does not choose otherwise. The remedy in every one of these notices is
  the owner's own sign-in on the host, and only the owner writes the setting.
- Off stops the bell note too: on an install without a chat app the bell is the whole
  notice, so a switch that kept it would change nothing there.
- One notice per sign-in expiry for the whole gateway would change that design for
  everyone and still notify every day; letting a job's `silent` flag cover it would
  change what every silent job gets today; a notification-source mute reaches only the
  bell, not the job's own conversation, channel or direct message.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/50767#issuecomment-7595069986 -- the
  maintainer's decision.
- https://github.com/kirodotdev/KiroCrew/issues/50767 -- the request.
