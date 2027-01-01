# The Security YOLO card turns auto-approve on and off

Summary: Settings > Security's YOLO card turns auto-approve on (after the chat picker's own confirmation, honouring its *Don't show again*; disabled while a policy forbids YOLO) and off for every session (a config or launch-option YOLO too, until the next start), leaving each chat's own Normal, Reads or Trust; the chat picker is unchanged.
Decided by: Bolin Chen (@bolichen97, maintainer)
Date: 2026-12-10

## Decision

Settings > Security's YOLO card has a Turn on / Turn off control: Turn on shows
the chat picker's own YOLO confirmation (honouring its *Don't show again*) and
turns YOLO on for every session with the duration saved on the card, under the
same approval-mode policy and until-shutdown lock, and is disabled while a policy
forbids YOLO; Turn off ends YOLO for every session, a YOLO set in the config file
or by the gateway's launch option included until the next start, and leaves each
chat's own Normal, Reads or Trust as it was; the chat picker stays as it is.

## Why

- The card set how long YOLO lasts and showed when it was active, but the only
  way to start it was the approval-mode picker inside one chat, and the only way
  to end it was to pick another mode there, which also reset that chat.
- Ending YOLO without touching chat modes matches what the channels' `/yolo off`
  already does.
- It takes one small dashboard endpoint (`POST /api/chat/yolo-off`), because
  picking Normal is the only dashboard off and it resets the chat.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/50705 -- the report.
- https://github.com/kirodotdev/KiroCrew/issues/50705#issuecomment-7597136066 --
  the maintainer's decision.
