# A Bot's Soul is shown as "Focus"

Summary: Every user-facing text and the model's header call a Bot's own Soul **Focus** (`[YOUR FOCUS]`), what the Bot pays attention to and how it replies, never a person-like name; the stored record, the `soul` field, the `/soul` API, its error codes and the project `SOUL.md` keep their names, and the shipped 0.16.0 changelog line is reworded in its own PR by the owner's decision (amends the 2026-12-06 Bot Soul entry in name only).
Decided by: Joe Guo (maintainer, @iamwhatever)
Date: 2026-12-18
Supersedes: 2026-12-06-a-bots-own-soul-sets-how-it-talks-over-the-reply-style.md (in part: the name only)

## Decision

The Bot editor section, the docs and the header the model reads
call a Bot's own Soul **Focus**. No user-facing text names it Soul or gives it a
name that frames the Bot as a person (Personality, Persona, Character, Voice,
Identity). Under the section's name a short hint says how it works: what the Bot
pays attention to and how it replies, added to its prompt as a description, not
a rule, and with the switch on it also takes the place of the reply style. The
model reads it as `[YOUR FOCUS]`, framed as what the Bot attends to and how it
replies, never as who it is. The rest of
`2026-12-06-a-bots-own-soul-sets-how-it-talks-over-the-reply-style.md` stands
unchanged: precedence, the reply-style switch and owner-only writes.

Stored names stay so nothing saved is lost and no client breaks: the
`member-records/member-soul/<slug>.json` record and its `soul` field,
`GET/PUT /api/members/{slug}/soul` and its error codes, the `members.soul.*`
audit labels, and the project `SOUL.md` file (an OpenClaw / Hermes convention).
The forged-header scrub covers both `[YOUR SOUL]` and `[YOUR FOCUS]`.

The shipped `CHANGELOG.md` 0.16.0 section is reworded to match in a separate
changelog-only pull request, by the owner's decision; `scripts/check_changelog_history.py`
fails on that one PR by design and the owner merges it.

## Why

- "Soul" sounds religious and anthropomorphic, which causes trouble in business
  settings. The owner ruled out every person-like name and picked "Focus".
- "Focus" is not a glossary term. The UI's other uses are "Focus mode" (the top
  bar's full-screen button) and the verb ("Focus search"), neither inside the Bot
  editor.
- This entry exists only to change the name the 2026-12-06 entry records; every
  other part of that entry stands.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/55345 -- the issue for the rename,
  opened from the maintainer's account with the ask.
- https://github.com/kirodotdev/KiroCrew/pull/55362#issuecomment-7848144330 -- the
  maintainer's restatement on the pull request that adds this entry, quoting their own
  words: "let us rename "souls" of Bot in setting. It can cause business troubles",
  "不要拟人化的称呼" and "I think it can be "Focus" then with short explanation about
  how it works".
