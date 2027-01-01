# A push-to-talk press that turns out to be a shortcut reports no failure

Summary: A push-to-talk key press discarded before the tap-or-hold cutoff (another key joins it, as Option+Left Arrow does) shows no error and plays no stopped-dictation sound for its own capture; a hold or a tap that turns dictation on reports the failure as before.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-15

## Decision

The push-to-talk key opens capture when it goes down, before the press is known
to be dictation. When that capture fails while the press is still undecided,
the failure waits for the press. A press discarded before the tap-or-hold
cutoff (another key joins it, as Option+Left Arrow does; a hold-only tap; focus
loss) shows no error and plays no stopped-dictation sound for its own capture.
A press that becomes a hold, or a tap that turns dictation on, reports the
failure as before. The mic button, and any error from an earlier dictation, are
unchanged.

## Why

- A word jump with the macOS default key is an ordinary keystroke, so a speech
  error after it reports a failure nobody asked for.
- A deliberate hold still learns why nothing records, so a missing model or a
  blocked microphone stays visible.
- Opening the microphone on the key press keeps the first word, and the
  default key stays; changing either is a separate design question.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/53821#issuecomment-7752533545 --
  the maintainer's decision and its scope.
- https://github.com/kirodotdev/KiroCrew/issues/53821 -- the issue.
