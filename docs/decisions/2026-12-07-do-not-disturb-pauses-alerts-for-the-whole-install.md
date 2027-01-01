# Do Not Disturb pauses notification alerts for the whole install, for a time or until turned off

Summary: Settings > Notifications > Desktop alerts has one Do Not Disturb for the whole install (For 1 hour, For 2 hours, Until 8:00, Until I turn it off): new notifications still wait in the bell, under Show muted, but add no unread count and raise no sound, banner, Web Push or chat app message, and nothing is replayed; critical alerts, approvals and a chat that stops to ask you something or fails still interrupt, a scheduled job's own posts still go out, and a badge beside the bell shows it is on and until when; on a Shared Crew it applies to everyone and anyone admitted can change it.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-07

## Decision

Settings > Notifications > Desktop alerts has one Do Not Disturb select for
the whole install: Off, For 1 hour, For 2 hours, Until 8:00 (the next one, in
the browser's local time) and Until I turn it off. While it is on, a new
notification still waits in the bell, under Show muted, but adds nothing to the
unread count and raises no sound, banner, Web Push or chat app message, and
nothing is replayed when it ends. A critical notification, an approval request,
and a chat that stops to ask you something or fails still interrupt. A scheduled
job's own posts to the destination it was set up with still go out. A timed choice
ends by itself; Until I turn it off lasts until someone picks Off, and a badge
beside the bell shows that it is on and until when. On a shared Crew it applies
to everyone on the install and anyone admitted can change it, as with a
channel's mute. The per-browser Mute sounds and sound hours settings are
unchanged.

## Why

- The issue asks for a phone-style Do Not Disturb: timed choices that resume on
  their own, a manual switch, and a clear sign that it is on.
- Silencing at the delivery sink reuses what a muted channel or session already
  gets, so a note is never lost and nothing is replayed out of order; holding
  deliveries for later is a separate request.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/12601#issuecomment-7493562590 -- the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/12601 -- the issue.
- https://github.com/kirodotdev/KiroCrew/pull/38762 -- the draft this builds on.
