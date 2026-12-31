# A bot's Sessions tab shows only that bot's own switch, which is off by default

Summary: The all-bots switch lives only in Settings > Chat > Sessions; a bot's Sessions tab shows only that bot's own switch, off by default, and both say in plain words that the bot's sessions also show in the list on the left, in its folder; while the Settings switch is on, the bot's switch says so in one line naming Settings (supersedes, in part, both 2026-11-23 bot sessions-list entries).
Decided by: Zezhen Xu (maintainer, @CrysisDeu)
Date: 2026-12-04
Supersedes: 2026-11-23-bot-sessions-can-be-listed-in-the-session-list-by-one-global-and-a-per-bot-switch.md (in part: "and at the top of every bot's Sessions list (Profile > Sessions and the bot page side panel's Sessions tab)", and "the per-bot switch shows on and cannot be pressed"); 2026-11-23-a-bots-own-show-in-my-sessions-switch-is-on-by-default.md (in part: its whole Decision, the per-bot switch being on by default)

## Decision
The global all-bots switch (`dashboard.show_bot_sessions_in_list`, off by default) lives only in Settings > Chat > Sessions; a bot's Sessions tab (Profile > Sessions and the bot page side panel's Sessions tab) shows only that bot's own switch (`show_sessions_in_list`), which is off by default and stays on for a bot whose person turned it on; both switches say in plain words that the sessions a bot opens also show in the list on the left, by that list's own heading, in the bot's folder; while the Settings switch is on, the bot's switch says so in one short line naming Settings instead of showing a pressed-in switch with no reason; every other rule of the two superseded entries stands, the global switch still overriding each bot's own switch while it is on.

## Why
- Two switches at the top of a bot's Sessions tab confused people: the all-bots switch does not belong on one bot's tab, and a bot's switch that read on and could not be pressed gave no reason.
- A new user could not tell from the old labels what the switch does or where the sessions would show.
- The owner wants each bot's sessions kept out of the person's list until the person asks for them.

## Evidence
- The maintainer's words, in the issue he filed: https://github.com/kirodotdev/KiroCrew/issues/47041 ("the all-bots switch should not be here; each bot should be off by default; this is very confusing." and "I mainly feel users may not know what this description means.")
- The maintainer's restatement on this entry's pull request: https://github.com/kirodotdev/KiroCrew/pull/47042#issuecomment-7402646730
