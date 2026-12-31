# Feature Tips

Kiro Crew can surface a compact feature tip while a chat turn is running, either beside "Thinking…" or above the composer, pointing at a feature you have not used yet. Composer cards are personalized from local preferences, active projects, and up to two days of recent history.

## How It Works

- The Thinking placement tries after 3 seconds; the composer placement requests a tip after 10 seconds. The first one that can actually render wins, so Thinking normally wins and the composer is the fallback. At most one placement shows in a turn, even after its tip is dismissed or hidden.
- This one-per-turn choice is a frontend latch scoped by the slot key, slot incarnation when present, and raw `{turn_gen}:{turn}` identity. A non-provisional run becomes eligible only after the dashboard row confirms it is running. If that confirmed run starts without a raw identity, the frontend creates one stable fallback; the first raw identity aliases to it, a later changed identity opens a new scope, and a previously seen identity maps back to its already-used scope. Only an authoritative idle observation resets the slot instance. The latch adds no wire field and is not persisted across page loads.
- The composer tip is an in-flow card in the composer's width wrapper: it takes real layout space and pushes the conversation upward instead of covering chat content.
- The composer card does not fetch or display in temporary sessions, split view, or the embedded sessions view, and it yields to functional above-composer surfaces such as question cards, queued messages, folder suggestions, and active subagent or workflow progress.
- Composer candidates are the hand-authored actionable tips and a catalog fallback built from allowlisted feature docs. With `dashboard.tips_generated` on, tips a background model call wrote from the local context join them; it is off by default, so the card shows only hand-written tips and no such model call is made. Selection blends random exploration with weighted, newer-biased selection.
- Each hand-written tip that has a page or setting to open carries a button for it; the two that have none (a chat-only script schedule and a terminal-installed service) show their text and doc link. The card opens from its one-line pill, and that first open of each tip is counted (`expanded`) so the step between seeing a tip and clicking it can be measured.
- Hand-authored tips show in the dashboard's language: the tip card and the Settings tip list look up each tip's title, body and button label in the language catalog by tip id. A tip whose served text differs from the catalog's English shows as served.
- A tip is picked at most twice per machine while another tip is eligible; the card then moves to tips you have not seen, the one most people click first. A fifth of installs, chosen by a fixed hash of the install id, keep the weighted-random pick so the change can be measured against them. `dashboard.tips_rotation: false` turns the rotation off for everyone. While the rotation picks, `dashboard.tips_explore_ratio` and `dashboard.tips_recency_decay` do not change which tip comes next (they still apply to the holdout, to `tips_rotation: false`, and to choosing among tips a contextual match found). A tip never picked on this install comes before one picked once, so a model-written tip with a new id comes before a hand-written tip picked once; among tips picked equally often, hand-written tips come first.
- At most one composer tip is offered at a time. The same offered tip is returned until feedback clears it.
- Displaying, acknowledging, dismissing, or snoozing a composer tip starts the card's cadence gate; the default minimum gap is six hours. The client also applies a 20-minute local display gate unless a shorter configured cadence applies.

## Tips beside Thinking

While a turn runs, the "Thinking…" line can also show one short tip about a dashboard control, such as Split View, Side Chat, or the Command Bar. These tips come from their own hand-written list and never appear in the card above the composer. If this line wins the turn's shared frontend latch, the composer card stays absent for that turn.

- One tip is picked at random when the turn starts and stays until the turn ends. It does not change mid-turn, and it shows only once the turn has run 3 seconds, so a shorter turn shows none.
- A tip shows only when its control works where you are: for example, the microphone tip needs a browser that can record, and the terminal tips need Terminal turned on.
- They show in the dashboard chat, not in an embedded or popped-out chat, a crew worker chat or a temporary session.
- On a phone (a window under 768 px wide) the tip sits on its own line under "Thinking…". It shows only when it fits on that one line; a longer tip is not shown. Tips for desktop-only controls (Split View, the Terminal rail, Focus mode) never show on a phone. The Focus mode tip does not show on a touch screen at any width either, because Focus mode is not offered there.
- Hover the tip and click its X to dismiss it for good. The Feature Tips switch turns these off too.
- Showing or dismissing one does not start the card's cadence gate.

## Controls

| Action | Effect |
|--------|--------|
| Click the X on a tip | Permanently dismisses that tip. For a composer card, its associated feature documentation is also dismissed when available. |
| Settings → Chat → Discovery → Feature Tips | Turns Feature Tips off or back on. The toggle is disabled with an instance-config hint when `dashboard.tips_enabled` is false. |
| Settings → Chat → Discovery → All tips | Lists every hand-written tip, including ones you dismissed, each with its own button to open its setting. Browsing it does not change which tip appears next. Empty when `dashboard.tips_enabled` is false. |
| `dashboard.tips_enabled: false` in config | Instance-wide kill switch. |
| `dashboard.tips_generated: true` in config | Lets tips the model wrote join the card's pool. Off by default. |
| `dashboard.tips_rotation: false` in config | Picks card tips at random instead of rotating them. On by default. |
| `dashboard.tips_contextual: true` in config | Picks the tip from what you just did instead of at random. Off by default. See below. |

## Contextual tips

With `dashboard.tips_contextual` on, a curated tip whose moment has come is shown instead of a random one. The moments are: you first used scheduled tasks, artifacts or parallel chats in the last 24 hours; you have never used a feature the tip is about, such as skills or workflows; Kiro is rate-limiting you right now; or you are typing in the message box while the agent works (the line beside "Thinking..."). When no moment matches, the pick is the same random pick as with the setting off.

While an Explore row is open, the card does not show the tip that introduces that same feature. "Never used" is read only while usage data is on, and only from use counted since this install began counting.

The step reads fixed values the gateway already keeps (first-use times, days of use, the rate-limit flag) and, in the browser, whether the message box is empty. It never reads the text of a message, a chat or memory, and no such text is sent. With usage data on, each pick adds one count of which kind of moment chose the tip (`kirocrew.tips.context_pick`), and the tip reactions carry whether a moment chose the tip (`pick`). The model-written tips are not changed. The map of moments to tips is `src/kiro_crew/data/tips_context.json`.

## Privacy

With `dashboard.tips_generated` on, tip generation reads local preferences, projects, and recent history, then uses the configured `dashboard.tips_model` (default `auto`) to generate candidates. The local `tips_state.json` file is written with owner-only permissions and contains generated tips plus their feedback state. Temporary sessions do not fetch or display memory-personalized tips.

With usage data on, each install also sends one count a day naming its rotation arm (`kirocrew.tips.arm`: `treatment`, `holdout` or `other`). The arm is worked out on the machine from its install id, and the count carries no more identity than the other usage counts.

## Regenerating the tip order

`data/tips_rank.json` lists tip ids, best first, and the rotation reads only that order. It was built from the tip reaction counts (`kirocrew.tips.feedback`) of 14 days, one row per tip:

1. `shown` is the number of machines that had a `shown` reaction for the tip, and `clicked` is the number that had an `ack` reaction for it (the tip's button or doc link; only those send `ack`).
2. `P0` is the overall rate, the sum of `clicked` over the sum of `shown` across the listed tips, and `W` is the mean `shown` per tip.
3. The rate is `(clicked + W * P0) / (shown + W)`, so a tip with a handful of clicks is pulled toward the mean instead of ranked on noise.
4. Tips are sorted by rate, highest first, ties by id. A tip that had no button during the window, or that the window never showed, is left out: its old rate says nothing about it now, and the rotation ranks an unlisted tip in the middle.

Rerun the same steps on a fresh window when tips gain buttons or the list grows, and replace the file as a whole.

## Configuration

```yaml
dashboard:
  tips_enabled: true          # instance-wide switch
  tips_cadence_hours: 6       # minimum gap after tip feedback
  tips_snooze_hours: 48       # delay before a snoozed tip is eligible again
  tips_recency_decay: 0.6     # newer-tip weighting
  tips_model: auto            # model for candidate generation
  tips_explore_ratio: 0.2     # random-selection probability
  tips_rotation: true         # at most two picks per tip, then tips not yet seen
  tips_contextual: false      # pick the tip from what you just did
  tips_generated: false       # let model-written tips join the card's pool
```

See [Configuration Reference](configuration.md) for the full list.
