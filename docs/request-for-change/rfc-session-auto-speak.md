---
title: Auto-speak only in the chats I turn on (per-chat auto-speak, opt-in)
summary: "Nothing on main; answers [#56149](https://github.com/kirodotdev/KiroCrew/issues/56149) with an opt-in `voice_reply.auto_speak_only_chosen` (Settings → Voice → Auto-speak only in chats I turn on, off by default): while Auto-speak Responses (`voice_reply.auto_speak`) is also on, only the Sessions chats turned on from a new + menu row are read aloud. Verified at `031f5e02dc`: `autoSpeaks` in `website/src/hooks/websocket/voicePlayback.ts` follows one global switch for every Sessions chat, and only a view such as the desktop agent panel has its own."
status: draft
author: alijahnas, with Kiro Crew
created: 2026-12-21
last-audited: 2026-12-28
audited-at: 031f5e02dc
doc-pr: 62202
implementation-prs: []
tracking-issues: [56149]
supersedes: []
superseded-by: []
---

# RFC: Auto-speak only in the chats I turn on

**Status:** draft. This document changes no code. Statements about main were checked at `031f5e02dc` (2026-12-28); statements about the design describe the author's implementation, and the files it adds are not on main. Answers [#56149](https://github.com/kirodotdev/KiroCrew/issues/56149) (`tier:T3`), where a maintainer asked for a design sign-off before any code merges, because the first proposal turned Settings → Voice → Auto-speak Responses into a default that each chat could override. An implementation of this design is built and tested on the author's side and is not published yet; its PR opens after this decision.

## Summary

**By default, the same chats speak, in the same cases.** Settings → Voice → Auto-speak Responses keeps its meaning and its rules: on, any chat can be read, still subject to the after-dictation filter; off, none is. No existing key changes meaning. Three small things are visible without opting in: the new switch itself in Settings → Voice, off; a greyed-out row in the composer's **+** menu that says how to enable the feature (section 9, Q3); and a paused reading that stays paused while more audio for it is being made (section 5).

This RFC adds one opt-in switch under Auto-speak Responses, **Auto-speak only in chats I turn on** (`voice_reply.auto_speak_only_chosen`, off by default). While both are on, only the chats turned on from the new **Auto-speak replies** row in the **+** menu read their replies aloud, with the exceptions listed under Known limits (section 4). The desktop agent panel keeps following its own **Speak replies** switch, as on main.

**Decision asked of the maintainer:** accept the design in sections 4 and 5, with the defaults in section 9, so the implementation PR can be opened. Merging this draft does not accept it: please record acceptance in a comment or a review, and the status then moves to `accepted` with a link to it.

## 1. Motivation

### Current state on main

- `voice_reply.auto_speak` is the only dashboard auto-speak switch (Settings → Voice → **Auto-speak Responses**, `pages/settings/VoicePanel.tsx`). The playback hook reads it, among other times, once per socket and on each `voice` refresh frame (`refreshAutoSpeak` and `followVoiceConfig` in `website/src/hooks/websocket/voicePlayback.ts`). `autoSpeaks(slot)` then lets every Sessions chat be read, or none; playback follows the chat that is selected.
- `voice_reply.auto_speak_after_dictation` narrows that switch (only replies to dictated messages). It is a boolean under `auto_speak`, stored in the same block and served by `GET /api/voice/config` as `autoSpeakAfterDictation` (`dashboard/chat_voice.py`, `_VOICE_ATTR_TO_CONFIG_KEY`).
- A view can speak or silence one chat on its own switch: `speakRepliesOf` in `website/src/lib/autoSpeakSlots.ts`, used by the desktop agent panel. No such switch exists for a Sessions chat.
- Per-session user flags already exist and persist with the session: `muted` and `mutes_opened`, written through `_toggle_slot_user_flag` in `dashboard/chat_folders.py` and stored on the session's metadata line (`dashboard/slot_persistence/metadata_codec.py`).
- Telegram already has a per-conversation choice: `telegram.voice_replies` is the default and `/voice on|off` switches one conversation.

### The problem

People who use auto-speak usually want it in one chat, such as a hands-free chat they talk to while doing something else, and not in the chats where they read long technical answers. In Sessions, the only choice today is all chats or none, so they turn auto-speak on and off in Settings each time they switch chats.

## 2. Goals and non-goals

| Goal | Meaning |
|---|---|
| G1 | A person can have auto-speak in some chats and not in others, without opening Settings each time. |
| G2 | No change for anyone who does not turn the new switch on: the same chats speak, in the same cases, as on main. |
| G3 | A saved choice survives a page reload and a gateway restart, and does not change another chat (exceptions: Known limits). |
| G4 | What the composer shows is what will happen. |

Non-goals: Slack, Telegram and WhatsApp; voice choice per chat; a per-chat **off** while every chat speaks (section 9, Q1).

## 3. Prior art

- Telegram's `/voice on|off`: a global default with a per-conversation override. This is the shape of the first proposal (section 7, alternative A), which changed what the global switch means.
- `voice_reply.auto_speak_after_dictation`: an opt-in boolean that narrows `auto_speak` without changing it. This RFC follows that pattern.

## 4. Design

### Settings

Settings → Voice gains one switch, directly under **Auto-speak only replies to dictated messages**:

- **Auto-speak only in chats I turn on**, with the hint "Only chats you turn on from the + menu in the message box are read aloud".
- Greyed out while Auto-speak Responses is off, like the dictation switch.
- Stored as `voice_reply.auto_speak_only_chosen` (boolean, default `false`), written and served exactly like `auto_speak_after_dictation`: `PUT`/`GET /api/voice/config` field `autoSpeakOnlyChosen`, loaded by `load_voice_reply_config`. A non-boolean is refused with `field_not_boolean`.

### The rule

One function decides whether a chat auto-speaks, read by the playback hook, the menu row and the icon (`website/src/lib/sessionAutoSpeak.ts`):

| Auto-speak Responses | Only in chats I turn on | A chat is eligible for dashboard auto-speak when |
|---|---|---|
| off | either | never (as on main) |
| on | off | always, whatever it chose (as on main) |
| on | on | its own choice is on |

Eligible is not the whole story: as on main, only the selected chat (or an open crewmate thread) is read, and the after-dictation rule applies on top. `voice_reply.enabled` gates none of this, as on main. A view's own switch (`speakRepliesOf`) still decides for its chat in every case: on speaks it, off silences it, as on main.

### The composer

- The **+** menu of a Sessions chat gains an **Auto-speak replies** row. While chats are picked one by one, it turns this chat on or off ("Read this chat's new replies aloud" / "Stop reading this chat's replies aloud", with a check while on). Otherwise it does nothing and names the two Settings switches that enable it; it stays reachable by keyboard, so that text can be read there too.
- While a chat is turned on in that mode, a speaker icon sits beside the mic. It is a status icon, not a button. It never shows in the default mode, so existing setups see no new icon.
- A menu row rather than a composer button, because the composer's action row already holds the mic and Send.

### Storage

- The chat's choice is the session row's `auto_speak`: `true`, `false`, or `null` for no choice (the key is then absent from the metadata line). It is stored on the session's metadata line through the same user-only toggle path as `muted` (`PATCH /api/chat/slots/{slot}/auto-speak`, dashboard user only, persisted before the live flag flips, then sent as a `slot_patch` to clients that support it and in a full slot list to the others). A body without a boolean `auto_speak` is refused with 400, so a missing value never reads as an explicit off. The body also carries the clicked row's `incarnation`; a chat that took the key since answers 409, so a write queued for a closed chat does not become its replacement's choice (the exceptions are under Known limits).
- One exception: a new chat with no metadata line yet (an incognito chat before its first turn) holds the choice in memory, so a restart before its first turn loses it with the chat, and the chat's first save writes it. The chat takes the choice while the save still holds the transcript lock, so a first turn that writes the line right after includes it. If the chat is replaced before the write, the route answers 409; if the save fails before the chat takes the choice, it answers 503 and the chat keeps its old value.
- The key is written only for a chat that chose, so existing sessions are unchanged on disk. Two tabs can share one transcript (two workflow results of one chat): a tab with no choice keeps the one already stored. A local tab that takes a cron job's transcript drops its own choice and takes the one stored there. One that takes a workflow's transcript drops its own choice too, and keeps the stored one on disk, where the next load reads it.
- Crewmate threads (the Crewmates page) are left out: they have no per-chat row here, so they stay silent while chats are picked one by one, and speak as on main otherwise. A chat that lives on another person's gateway, opened in a Crew chat window, has no row and no icon either.

### Live behaviour

- Turning a chat off stops that chat's automatic reading at once. A message read aloud by hand keeps playing, as Stop reading is the control for that. Turning the chat back on during the same reply normally starts with the next reply, as after Stop: the row says "new replies". If nothing of that reply had been queued for speech when the chat was turned off, or a manual Read aloud is playing or was played in the same reading, the same reply can still be read.
- Another tab's change reaches this tab through the `slot_patch` and stops that chat's automatic reading there too.
- The row shows a new choice at once and keeps it while the write is pending, so a `slot_patch` serialized before the write committed cannot make a chat just turned off speak. Each change of the choice, and each slot's creation and load, takes a revision from one counter in the gateway, sent with the value in every `slot_patch` that carries the choice, every row of a full slot list and the write's own answer; a tab keeps the value at the highest revision it has seen, so an older patch, another tab's change and a late answer are ordered in any arrival order. When the write settles, the row takes that newest value. A new socket clears what the tab has seen, because a restarted gateway counts from 1 again; an answer to a write sent before that socket opened is ignored, so the old process's revision cannot outrank the new one's values. A refused write rolls back to a newer gateway value received while it was pending, or else to the value shown before the click; playback then stops the chat's automatic reading only if, under the current settings, the chat no longer auto-speaks.
- Turning **Auto-speak only in chats I turn on** on, from any writer, applies at once in the tab where it is clicked. Main's `voice` refresh frame tells the other open tabs to reread the voice settings; once that read succeeds, chats now left out stop their automatic reading there, and a manual Read aloud keeps playing (until then, see the first known limit). Turning Auto-speak Responses off still stops all reading, as on main.

### Known limits

- **Another open tab applies the new switch only once it has reread the voice settings.** Until then, or if that read fails, chats that are not turned on can still be read aloud in that tab. A failed read is not retried by itself: the tab reads the settings again when it reconnects, when they change again, or when the page is reloaded. Turning Auto-speak Responses off has the same gap on main, through the same read.
- **A chat list read over HTTP arrives late.** The HTTP list skips the revision ordering above. Read while an "off" is being saved, it can show the old "on" until the save finishes; overtaken by a newer list from the socket, for example across a reconnect, until the gateway next sends that chat's choice. Text that streams in meanwhile can be read aloud. Mute has the same gap on main.
- **A brand-new chat is clicked before its first update from the gateway, and another chat takes its key before the request goes out.** The page has no `incarnation` to send yet, so the choice is saved on the chat that took the key, and stays until someone changes it. The gap is normally milliseconds; it lasts longer if the browser is offline and the request waits. The row of that chat shows the choice, where it can be changed. The same happens if, before the request arrives, a cron job or a workflow result takes over a local tab that has its tab name: the tab keeps its `incarnation`, so the choice is saved on the chat it now shows.
- **The gateway restarts during a save.** The row shows the value clicked while the request is unanswered. If that request fails, it goes back to the earlier value with an error, even if the save had gone through. If the restarted gateway's chat list arrived first, the row usually keeps that list's value instead. The list shows the saved value.
- **Two workflow result tabs of one chat share one stored choice.** Each tab keeps its own choice while open, and the last one saved is read when that conversation is opened again. A later save of one tab's settings, such as pinning it, can store its older choice again, so an older "on" can replace a newer "off". Mute and pin work the same way on main.
- **A new tab for a cron job or a workflow result can show a saved "on" as off.** The page gets the tab before its saved choice is loaded, so the chat stays silent until the gateway's next update of the chat list. Its pin and tags arrive the same way on main. If the first read of such a tab's saved choice fails or is skipped, the tab stays silent until it is closed and opened again, or turned on from the row.
- **A Slack conversation is linked to a tab at the moment the row is clicked.** The click can answer 409 with nothing saved. Clicking again sets it. Mute can fail the same way on main.
- **An error notice for an earlier chat can stay on screen until it is dismissed.** It changes nothing that is saved or read aloud.

## 5. Backward compatibility

- `auto_speak_only_chosen` defaults to `false`; a config without it, or with any value but JSON `true`, behaves as on main.
- One playback change reaches every mode: when streamed WAV audio runs out or a request ends, a paused reading stays paused while a speech request for the selected chat is still pending, so Resume still works. The same chats speak, in the same cases.
- No existing key changes meaning. `auto_speak` still means "every chat" unless the new switch is on.
- Sessions gain an optional key on their metadata line only once a person uses the row. An older gateway ignores it.
- Back-out: turning the switch off makes every chat eligible again, as today, in each tab once it applies the setting; a reply already stopped can stay silent until its turn ends; a revert of the implementation PR removes the switch, the row and the key handling, and leftover `auto_speak` keys on metadata lines are ignored.

## 6. Security considerations

- The per-chat write is a dashboard-user-only route, like `muted`: an agent caller is refused before any write.
- One new route, `PATCH /api/chat/slots/{slot}/auto-speak`, sits behind the dashboard's existing authentication. The choice (`true`, `false` or `null`) and its revision go to the dashboard's own clients, in a `slot_patch`, a full slot list or the write's own answer, and to an installed app's client for the chats that app may see. The short list a page loads first carries only whether the saved choice is on, without a revision. Nothing is sent to any other service.

## 7. Alternatives considered

- **A. Global default plus per-chat override (the first proposal).** `auto_speak` becomes the default for chats that never chose, and each chat can turn itself on or off. This matches Telegram, but it changes what Auto-speak Responses means, which is what the maintainer pushed back on in #56149.
- **B. Per-chat mute only.** With auto-speak on everywhere, a chat can be turned off. It does not answer the request, which is to have auto-speak in one chat only.
- **C. A three-way Auto-speak Responses choice (Off / Every chat / Only chats I turn on).** Same behaviour as this RFC, but it replaces an existing switch with a new control and a new config shape. The extra boolean is smaller and follows `auto_speak_after_dictation`.

## 8. Tests in the implementation

Built and passing locally:

- Backend: the per-chat route (user only, persisted before publish, 409 on a replaced chat), the metadata round-trip and the new config key (PUT, GET, loader, non-boolean refused).
- Frontend: the rule table above; the row and icon in each mode; the Settings switch; the playback hook reading every chat in the default mode, only chosen chats in the new mode, stopping only automatic reading when a chat is turned off, and following a `voice` refresh frame.
- Real-browser captures of the composer and Settings, against a mocked gateway (below). They mount the composer without voice input, so the mic is not in the frame.

| | |
|---|---|
| ![Settings → Voice with the new switch on](assets/session-auto-speak/01-settings-switch.png) | ![The + menu row, chat not turned on](assets/session-auto-speak/02-pick-chat-off.png) |
| ![The + menu row after turning the chat on](assets/session-auto-speak/03-pick-chat-on-menu.png) | ![The speaker icon in the message box; the mic is not mounted in this capture](assets/session-auto-speak/04-pick-chat-on-icon.png) |
| ![Default mode: the row is disabled with its note](assets/session-auto-speak/05-every-chat-disabled.png) | |

## 9. Open questions, with proposed defaults

- **Q1. A per-chat off while every chat speaks?** Proposed: no, not in the first version. It would bring back alternative A's change of meaning. It can be added later as its own decision.
- **Q2. Should turning the new switch on turn on the chat that is open?** Proposed: no. A person turns chats on explicitly, so nothing starts speaking on its own.
- **Q3. Should the row stay in the + menu when chats are not picked one by one?** Proposed: yes, disabled, with the note naming the two switches, so the feature can be found from the chat.
- **Q4. Should the pause change in section 5 be its own small PR?** Proposed: no. It sits in the playback code this feature changes, but it can be split out if a maintainer prefers.
- **Q5. Should the revision ordering cover every per-chat flag, such as mute?** Proposed: this flag first, because a wrong "on" is heard aloud. Mute can move to it later.

## 10. PR plan

One implementation PR, after acceptance: the config key, the Settings switch, the + menu row and icon, the per-chat route and storage, docs (`src/kiro_crew/docs/configuration.md` Voice replies, `docs/system-specs/modules/voice-streaming.md`), tests and translations. Exit criteria: every row of the rule table holds in the tests, and with the switch off, the existing voice tests keep their assertions (three fixtures gain the new field).
